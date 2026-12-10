"""Outlet-owned merchant credentials. Ciphertexts are bound to the account and purpose."""
import base64
from contextlib import contextmanager
import os
import secrets
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.db import transaction

from api.db import execute, one
from api.errors import DomainError
from api.gateway.provider import GatewayError
from api.gateway.razorpay import RazorpayGateway
from api.services import audit


def _keys():
    try:
        keys = {}
        for entry in settings.SECRETS_KEYS.split(","):
            version, encoded = entry.strip().split(":", 1)
            number = int(version)
            key = base64.b64decode(encoded, altchars=b"-_", validate=True)
            if not 0 < number <= 65535 or number in keys or len(key) != 32:
                raise ValueError
            keys[number] = key
        return keys
    except ValueError:
        raise GatewayError("GATEWAY_KEYS_UNAVAILABLE") from None


def _aad(account, kind):
    return f"dinebridge:{account['tenant_id']}:{account['outlet_id']}:{account['id']}:{kind}".encode()


def _seal(account, kind, value):
    keys = _keys()
    version = max(keys)
    nonce = os.urandom(12)
    return version.to_bytes(2, "big") + nonce + AESGCM(keys[version]).encrypt(nonce, value.encode(), _aad(account, kind))


def _open(account, kind, value):
    value = bytes(value)
    try:
        key = _keys()[int.from_bytes(value[:2], "big")]
        return AESGCM(key).decrypt(value[2:14], value[14:], _aad(account, kind)).decode()
    except (KeyError, ValueError, InvalidTag):
        raise GatewayError("GATEWAY_KEYS_UNAVAILABLE") from None


@contextmanager
def gateway(account_id):
    account = one("SELECT * FROM gateway_account WHERE id = %s", [account_id])
    if not account:
        raise GatewayError("ACCOUNT_NOT_FOUND")
    old = account["previous_webhook_secret_cipher"]
    previous = (_open(account, "webhook", old), account["previous_webhook_secret_until"].timestamp()) if old else None
    with RazorpayGateway(account["public_key_id"], _open(account, "api", account["api_secret_cipher"]),
                         _open(account, "webhook", account["webhook_secret_cipher"]), previous) as adapter:
        yield adapter


def resolve_hook(slug):
    return one("SELECT * FROM resolve_payment_hook(%s)", [slug])


def note_webhook(account_id):
    execute("SELECT note_payment_hook(%s)", [account_id])


def sandbox_enabled():
    """Merchant tests can run on staging without enabling test keys for guest bills."""
    return settings.RAZORPAY_SANDBOX_ENABLED or settings.ALLOW_TEST_GATEWAY


def checkout_settings(outlet_id):
    if not settings.ONLINE_PAYMENTS_ENABLED:
        return None
    return one("""SELECT a.id AS gateway_account_id, a.public_key_id, s.allow_part_payment, s.tip_presets_bp,
                         s.tip_max_paise, b.tip_enabled
                  FROM outlet_payment_settings s
                  JOIN gateway_account a ON a.id = s.gateway_account_id AND a.outlet_id = s.outlet_id
                  JOIN outlet_billing_settings b ON b.outlet_id = s.outlet_id
                  WHERE s.outlet_id = %s AND s.online_payments = 'ON' AND b.billing_mode = 'DINEBRIDGE'
                    AND (a.mode = 'LIVE' OR %s)""", [outlet_id, settings.ALLOW_TEST_GATEWAY])


def details(outlet_id):
    row = one("""SELECT s.online_payments, s.allow_part_payment, s.tip_presets_bp, s.tip_max_paise, s.version,
                         a.id AS account_id, a.label, a.mode, a.public_key_id, a.hook_slug, a.verified_at,
                         a.last_webhook_at, b.billing_mode
                  FROM outlet_payment_settings s
                  JOIN outlet_billing_settings b ON b.outlet_id = s.outlet_id
                  LEFT JOIN gateway_account a ON a.id = s.gateway_account_id
                  WHERE s.outlet_id = %s""", [outlet_id])
    result = {key: row[key] for key in ("online_payments", "allow_part_payment", "tip_presets_bp", "tip_max_paise",
                                      "version", "billing_mode")}
    result["enabled"] = settings.ONLINE_PAYMENTS_ENABLED
    result["account"] = ({**{key: row[key] for key in ("label", "mode", "public_key_id", "verified_at", "last_webhook_at")},
                          "id": row["account_id"], "provider": "razorpay", "status": "VERIFIED",
                          "webhook_path": f"/api/v1/hooks/pay/{row['hook_slug']}"}
                         if row["account_id"] else None)
    return result


def connect(target, outlet_id, actor, data):
    _keys()
    webhook_secret = secrets.token_urlsafe(32)
    with RazorpayGateway(data["public_key_id"], data["api_secret"], webhook_secret) as adapter:
        result = adapter.verify_credentials()
    if not result.ok:
        raise DomainError("GATEWAY_NOT_VERIFIED", "Razorpay could not verify those credentials.", 422)
    if result.mode == "TEST" and not sandbox_enabled():
        raise DomainError("TEST_MODE_ACCOUNT", "Razorpay sandbox credentials are not enabled here.", 422)
    account = {"id": uuid4(), "tenant_id": target.tenant_id, "outlet_id": outlet_id}
    with transaction.atomic():
        _check_version(outlet_id, data["expected_version"])
        execute("""INSERT INTO gateway_account(id, tenant_id, outlet_id, label, mode, public_key_id,
                     api_secret_cipher, webhook_secret_cipher, hook_slug, created_by_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [account["id"], target.tenant_id, outlet_id, data["label"], result.mode, data["public_key_id"],
                 _seal(account, "api", data["api_secret"]), _seal(account, "webhook", webhook_secret),
                 secrets.token_urlsafe(24), actor])
        execute("""UPDATE outlet_payment_settings SET gateway_account_id = %s, online_payments = 'OFF',
                   version = version + 1, updated_at = now(), updated_by_id = %s WHERE outlet_id = %s""",
                [account["id"], actor, outlet_id])
        audit(target.tenant_id, outlet_id, actor, "payments.account_connected", "outlet", outlet_id,
              after={"account_id": str(account["id"]), "mode": result.mode})
    return {**details(outlet_id), "webhook_secret": webhook_secret}


def _check_version(outlet_id, version):
    # Billing configuration can turn online payments off. Use the same lock order as that trigger.
    one("SELECT outlet_id FROM outlet_billing_settings WHERE outlet_id = %s FOR SHARE", [outlet_id])
    row = one("SELECT * FROM outlet_payment_settings WHERE outlet_id = %s FOR UPDATE", [outlet_id])
    if row["version"] != version:
        raise DomainError("REVISION_CONFLICT", "Payment settings changed. Reload and try again.", 409)
    return row


def update(target, outlet_id, actor, data):
    with transaction.atomic():
        current = _check_version(outlet_id, data["expected_version"])
        merged = {**current, **data}
        if merged["online_payments"] == "ON":
            public = details(outlet_id)
            if public["billing_mode"] != "DINEBRIDGE" or not public["account"]:
                raise DomainError("GATEWAY_NOT_VERIFIED", "Enable DineBridge billing and connect Razorpay first.", 409)
            if public["account"]["mode"] != "LIVE" and not settings.ALLOW_TEST_GATEWAY:
                raise DomainError("TEST_MODE_ACCOUNT", "A test account cannot settle live bills.", 409)
        fields = ("online_payments", "allow_part_payment", "tip_presets_bp", "tip_max_paise")
        execute("""UPDATE outlet_payment_settings SET online_payments = %s, allow_part_payment = %s,
                   tip_presets_bp = %s, tip_max_paise = %s, version = version + 1,
                   updated_at = now(), updated_by_id = %s WHERE outlet_id = %s""",
                [*[merged[key] for key in fields], actor, outlet_id])
        audit(target.tenant_id, outlet_id, actor, "payments.settings_updated", "outlet", outlet_id,
              after={key: merged[key] for key in fields})
    return details(outlet_id)


def rotate(target, outlet_id, actor, version):
    secret = secrets.token_urlsafe(32)
    with transaction.atomic():
        current = _check_version(outlet_id, version)
        account = one("SELECT * FROM gateway_account WHERE id = %s", [current["gateway_account_id"]])
        if not account:
            raise DomainError("GATEWAY_NOT_VERIFIED", "Connect Razorpay first.", 409)
        execute("""UPDATE gateway_account SET previous_webhook_secret_cipher = webhook_secret_cipher,
                    previous_webhook_secret_until = now() + interval '48 hours', webhook_secret_cipher = %s
                   WHERE id = %s""", [_seal(account, "webhook", secret), account["id"]])
        execute("""UPDATE outlet_payment_settings SET version = version + 1, updated_at = now(), updated_by_id = %s
                   WHERE outlet_id = %s""", [actor, outlet_id])
        audit(target.tenant_id, outlet_id, actor, "payments.webhook_rotated", "outlet", outlet_id)
    return {**details(outlet_id), "webhook_secret": secret}
