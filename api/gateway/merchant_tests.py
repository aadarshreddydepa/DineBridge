"""A fixed ₹1 owner checkout isolated from bills, visits, and the money ledger."""
from django.db import transaction
from django.utils import timezone

from api.db import execute, one
from api.errors import DomainError
from api.gateway import accounts, refunds
from api.gateway.provider import GatewayError
from api.services import _check_key, audit

AMOUNT = 100


def _account(outlet_id, *, lock=False):
    sql = """SELECT a.id, a.mode, a.public_key_id FROM outlet_payment_settings s
             JOIN gateway_account a ON a.id = s.gateway_account_id
             WHERE s.outlet_id = %s"""
    return one(sql + (" FOR UPDATE OF s" if lock else ""), [outlet_id])


def _latest(account_id):
    return one("""SELECT * FROM payment_attempt WHERE gateway_account_id = %s AND purpose = 'TEST'
                   ORDER BY created_at DESC, id DESC LIMIT 1""", [account_id])


def _active(row):
    return row["status"] in {"CREATED", "PENDING"} and row["expires_at"] > timezone.now()


def latest(outlet_id):
    account = _account(outlet_id)
    row = _latest(account["id"]) if account else None
    return view(row, account) if row else None


def reserve(target, outlet_id, actor_id, key, confirm_live_charge):
    _check_key(key)
    with transaction.atomic():
        account = _account(outlet_id, lock=True)
        if not account:
            raise DomainError("GATEWAY_NOT_VERIFIED", "Connect Razorpay before running a test payment.", 409)
        if account["mode"] == "TEST" and not accounts.sandbox_enabled():
            raise DomainError("TEST_MODE_ACCOUNT", "Razorpay sandbox credentials are not enabled here.", 409)

        prior = one("""SELECT * FROM payment_attempt WHERE outlet_id = %s AND idempotency_key = %s""",
                    [outlet_id, key])
        if prior:
            if prior["purpose"] != "TEST" or prior["gateway_account_id"] != account["id"]:
                raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to another payment.", 409)
            return prior, False

        current = _latest(account["id"])
        if current and _active(current):
            return current, False
        if account["mode"] == "LIVE" and not confirm_live_charge:
            raise DomainError("CONFIRM_LIVE_CHARGE", "Confirm the live ₹1 payment before continuing.", 422)

        row = one("""INSERT INTO payment_attempt(tenant_id, outlet_id, gateway_account_id, amount_paise,
                         started_by_id, purpose, idempotency_key, next_check_at)
                     VALUES (%s, %s, %s, %s, %s, 'TEST', %s, now() + interval '15 seconds')
                     ON CONFLICT (outlet_id, idempotency_key) DO NOTHING RETURNING *""",
                  [target.tenant_id, outlet_id, account["id"], AMOUNT, actor_id, key])
        if not row:
            raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to another payment.", 409)
        audit(target.tenant_id, outlet_id, actor_id, "payments.merchant_test_started", "outlet", outlet_id,
              after={"attempt_id": str(row["id"]), "mode": account["mode"]})
        return row, True


def get(outlet_id, attempt_id):
    row = one("""SELECT * FROM payment_attempt WHERE outlet_id = %s AND id = %s AND purpose = 'TEST'""",
              [outlet_id, attempt_id])
    if not row:
        raise DomainError("ATTEMPT_NOT_FOUND", "Test payment not found.", 404)
    return row


def view(row, account=None):
    account = account or one("""SELECT mode, public_key_id FROM gateway_account WHERE id = %s""",
                             [row["gateway_account_id"]])
    active = _active(row)
    status = row["status"]
    if not active and status in {"CREATED", "PENDING"}:
        status = "EXPIRED"
    ready = active and bool(row["provider_order_id"])
    returned = one("""SELECT status FROM gateway_refund WHERE attempt_id = %s AND provider_payment_id = %s
                       AND automatic""", [row["id"], row["provider_payment_id"]]) if row["provider_payment_id"] else None
    return {"id": row["id"], "status": status, "mode": account["mode"], "amount_paise": row["amount_paise"],
            "currency": row["currency"], "expires_at": row["expires_at"], "failure_code": row["failure_code"],
            "order_reference": row["provider_order_id"],
            "provider_order_id": row["provider_order_id"] if ready else None,
            "key_id": account["public_key_id"] if ready else None,
            "browser_verified": bool(row["browser_verified_at"]), "webhook_received": bool(row["webhook_received_at"]),
            "refund_status": returned["status"] if returned else None}


def note_browser_confirmation(row):
    execute("""UPDATE payment_attempt SET browser_verified_at = now()
               WHERE id = %s AND purpose = 'TEST' AND browser_verified_at IS NULL""", [row["id"]])


def apply_capture(attempt_id, captured, *, from_webhook=False):
    """Finalize one test capture and queue live money for return in the same transaction."""
    with transaction.atomic():
        row = one("""SELECT a.*, g.mode FROM payment_attempt a JOIN gateway_account g ON g.id = a.gateway_account_id
                     WHERE a.id = %s AND a.purpose = 'TEST' FOR UPDATE OF a""", [attempt_id])
        if not row or row["provider_order_id"] != captured.provider_order_id:
            raise GatewayError("ORDER_MISMATCH")
        if row["status"] in {"CAPTURED", "UNAPPLIED"}:
            if row["provider_payment_id"] != captured.provider_payment_id:
                if row["mode"] == "LIVE":
                    refunds.enqueue_test_return(row, captured)
            elif from_webhook:
                execute("""UPDATE payment_attempt SET webhook_received_at = now()
                           WHERE id = %s AND webhook_received_at IS NULL""", [attempt_id])
            return

        matches = captured.amount_paise == AMOUNT and captured.currency == row["currency"]
        execute("""UPDATE payment_attempt SET status = %s, failure_code = %s, provider_payment_id = %s,
                   captured_paise = %s, captured_method = %s, captured_at = now(), next_check_at = NULL,
                   webhook_received_at = CASE WHEN %s THEN now() END WHERE id = %s""",
                ["CAPTURED" if matches else "UNAPPLIED", None if matches else "CAPTURE_MISMATCH",
                 captured.provider_payment_id, captured.amount_paise, captured.method[:32], from_webhook, attempt_id])
        if row["mode"] == "LIVE":
            refunds.enqueue_test_return(row, captured)
        audit(row["tenant_id"], row["outlet_id"], None, "payments.merchant_test_captured", "outlet", row["outlet_id"],
              reason="gateway:razorpay", after={"attempt_id": str(attempt_id), "amount_paise": captured.amount_paise,
                                               "expected_amount": matches, "automatic_return": row["mode"] == "LIVE"})
