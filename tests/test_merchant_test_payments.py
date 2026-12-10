import hashlib
import hmac
from uuid import uuid4

from django.test import Client

from api.db import one
from api.gateway import refunds
from api.gateway.provider import PaymentState
from tests.factory import login, make_staff, patch, post, set_ctx
from tests.test_online_payments import _notify, merchant


def _path(restaurant):
    return f"/api/v1/staff/outlets/{restaurant.outlet_id}/gateway-accounts/test-payment"


def _start(owner, path, *, live=False, key="merchant-checkout-01"):
    return post(owner, path, {"confirm_live_charge": live}, HTTP_IDEMPOTENCY_KEY=key)


def _signature(secret, order_id, payment_id):
    return hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()


def _connect(owner, alpha, mode, key, version):
    root = f"/api/v1/staff/outlets/{alpha.outlet_id}/gateway-accounts"
    response = post(owner, root, {"label": "Verification merchant", "public_key_id": f"rzp_{mode}_{uuid4().hex}",
                                  "api_secret": key, "expected_version": version})
    assert response.status_code == 201, response.content
    return response.json()


def test_sandbox_verification_is_owner_only_and_has_no_guest_tender(alpha, beta, merchant, settings):
    owner, _, _, paid, returned = merchant
    settings.ALLOW_TEST_GATEWAY = False
    settings.RAZORPAY_SANDBOX_ENABLED = True
    secret = uuid4().hex
    config = _connect(owner, alpha, "test", secret, 3)
    path = _path(alpha)
    settings_path = f"/api/v1/staff/outlets/{alpha.outlet_id}/payment-settings"
    assert patch(owner, settings_path, {"online_payments": "ON", "expected_version": 4}).json()["code"] == "TEST_MODE_ACCOUNT"
    assert owner.get(path).json()["payment"] is None

    manager = Client()
    make_staff(alpha, "MANAGER", "test-pay-manager@alpha.invalid")
    login(manager, "test-pay-manager@alpha.invalid")
    assert manager.get(path).status_code == 403
    assert _start(manager, path).status_code == 403
    foreign = Client()
    login(foreign, beta.owner_email)
    assert _start(foreign, path).status_code == 403

    response = _start(owner, path)
    assert response.status_code == 201, response.content
    test = response.json()["payment"]
    assert test["amount_paise"] == 100 and test["status"] == "PENDING" and test["mode"] == "TEST"
    assert _start(owner, path).json()["payment"]["id"] == test["id"]
    assert _start(owner, path, key="another-test-key").json()["payment"]["id"] == test["id"]
    assert owner.get(path).json()["payment"]["provider_order_id"] == test["provider_order_id"]
    order_id, payment_id = test["provider_order_id"], "pay_merchant_sandbox"
    signature = _signature(secret, order_id, payment_id)
    confirm_path = f"{path}/{test['id']}/confirm"
    callback = {"provider_order_id": order_id, "provider_payment_id": payment_id, "signature": signature}
    assert post(owner, confirm_path, {**callback, "signature": "0" * 64}).json()["code"] == "INVALID_SIGNATURE"
    assert not owner.get(path).json()["payment"]["browser_verified"]

    # Checkout proof alone cannot assert a capture, and polling cannot assert webhook delivery.
    confirmed = post(owner, confirm_path, callback)
    assert confirmed.status_code == 200, confirmed.content
    assert confirmed.json()["payment"]["browser_verified"] and confirmed.json()["payment"]["status"] == "PENDING"
    paid[order_id] = [PaymentState(order_id, payment_id, "CAPTURED", 100, "INR", "card")]
    status = post(owner, f"{path}/{test['id']}/recheck", {}).json()["payment"]
    assert status["status"] == "CAPTURED" and not status["webhook_received"]
    assert _notify(config, test, payment_id, 100).status_code == 204
    after = owner.get(path).json()["payment"]
    assert after["browser_verified"] and after["webhook_received"] and after["status"] == "CAPTURED"
    assert after["order_reference"] == order_id and after["provider_order_id"] is None and after["key_id"] is None
    ordinary = f"/api/v1/staff/outlets/{alpha.outlet_id}/online-payments/{test['id']}/recheck"
    assert post(manager, ordinary, {}).status_code == 404
    set_ctx(alpha.tenant_id, alpha.owner_id)
    row = one("SELECT purpose, bill_id, browser_access_id FROM payment_attempt WHERE id = %s", [test["id"]])
    assert row == {"purpose": "TEST", "bill_id": None, "browser_access_id": None}
    assert one("SELECT count(*) AS n FROM payment")["n"] == 0
    assert one("SELECT count(*) AS n FROM gateway_refund")["n"] == 0
    assert not returned


def test_live_verification_queues_one_refund_and_tracks_webhook_and_browser_separately(alpha, merchant):
    owner, _, _, _, returned = merchant
    secret = uuid4().hex
    config = _connect(owner, alpha, "live", secret, 3)
    path = _path(alpha)
    assert _start(owner, path).json()["code"] == "CONFIRM_LIVE_CHARGE"
    response = _start(owner, path, live=True)
    assert response.status_code == 201, response.content
    payment = response.json()["payment"]
    order_id = payment["provider_order_id"]
    payment_id = "pay_merchant_live"
    assert _notify(config, payment, payment_id, 100).status_code == 204
    assert _notify(config, payment, payment_id, 100).status_code == 204
    current = owner.get(path).json()["payment"]
    assert current["status"] == "CAPTURED" and current["webhook_received"] and not current["browser_verified"]
    assert current["refund_status"] == "REQUESTED"
    callback = {"provider_order_id": order_id, "provider_payment_id": payment_id,
                "signature": _signature(secret, order_id, payment_id)}
    assert post(owner, f"{path}/{payment['id']}/confirm", callback).json()["payment"]["browser_verified"]

    set_ctx(alpha.tenant_id)
    row = one("SELECT id, amount_paise FROM gateway_refund")
    assert row["amount_paise"] == 100
    refunds.process(row["id"])
    refunds.process(row["id"])
    assert len(returned) == 1
    result = owner.get(path).json()["payment"]
    assert result["refund_status"] == "PROCESSED"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT kind, status FROM refund_request") == {"kind": "TEST", "status": "COMPLETED"}
    assert one("SELECT count(*) AS n FROM payment")["n"] == 0
