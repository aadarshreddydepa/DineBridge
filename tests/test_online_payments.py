import base64
import hashlib
import hmac
import json
import os
from uuid import uuid4

import pytest
from django.test import Client
from django.db import transaction

from api.db import execute, one
from api.gateway import accounts, attempts, refunds
from api.gateway.provider import AccountCheck, GatewayError, OrderHandle, PaymentState, RefundState
from api.gateway.razorpay import RazorpayGateway
from tests import billing
from tests.factory import login, make_staff, patch, post, scan, set_ctx

PAY = "/api/v1/bill/pay"


@pytest.fixture
def merchant(alpha, monkeypatch, settings):
    settings.ONLINE_PAYMENTS_ENABLED = True
    settings.ALLOW_TEST_GATEWAY = True
    settings.SECRETS_KEYS = "1:" + base64.urlsafe_b64encode(os.urandom(32)).decode()
    billing.enable_billing(alpha, tip_enabled=True)
    orders, paid, returned = {}, {}, {}
    secret = uuid4().hex
    key_id = "rzp_test_" + uuid4().hex

    class LocalGateway(RazorpayGateway):
        def verify_credentials(self):
            return AccountCheck(True, self.mode)

        def create_order(self, *, receipt, amount_paise, notes):
            assert receipt not in orders
            order = OrderHandle(f"order_{uuid4().hex}", key_id, amount_paise, "INR")
            orders[receipt] = order
            return order

        def lookup_order(self, *, receipt, amount_paise):
            return orders.get(receipt)

        def fetch_order_payments(self, order_id):
            return paid.get(order_id, [])

        def fetch_refund(self, *, provider_payment_id, receipt):
            return returned.get((provider_payment_id, receipt))

        def refund(self, *, provider_payment_id, amount_paise, receipt):
            state = RefundState(provider_payment_id, f"rfnd_{uuid4().hex}", "PROCESSED", amount_paise, receipt)
            returned[(provider_payment_id, receipt)] = state
            return state

    monkeypatch.setattr(accounts, "RazorpayGateway", LocalGateway)
    owner = Client()
    login(owner, alpha.owner_email)
    root = f"/api/v1/staff/outlets/{alpha.outlet_id}"
    connected = post(owner, f"{root}/gateway-accounts", {
        "label": "Local test", "public_key_id": key_id, "api_secret": secret, "expected_version": 1,
    })
    assert connected.status_code == 201, connected.content
    config = connected.json()
    enabled = patch(owner, f"{root}/payment-settings", {"online_payments": "ON", "expected_version": config["version"]})
    assert enabled.status_code == 200, enabled.content
    return owner, config, secret, paid, returned


def _phone(alpha):
    _, bill_id = billing.billed_visit(alpha)
    guest = Client()
    scan(guest, alpha)
    assert guest.get(PAY).json()["enabled"]
    return guest, bill_id


def _begin(guest, amount=62800, tip=0, key="payment-key-001"):
    result = post(guest, PAY + "/attempts", {"amount_paise": amount, "tip_paise": tip}, HTTP_IDEMPOTENCY_KEY=key)
    assert result.status_code in (200, 201), result.content
    return result.json()


def _notify(config, attempt, payment_id, amount, event="payment.captured", signature=None):
    body = json.dumps({"event": event, "payload": {"payment": {"entity": {
        "id": payment_id, "order_id": attempt["provider_order_id"], "amount": amount, "currency": "INR",
        "status": "captured" if event == "payment.captured" else "failed", "method": "upi",
        "email": "never-store-this@example.invalid",
    }}}}).encode()
    signature = signature or hmac.new(config["webhook_secret"].encode(), body, hashlib.sha256).hexdigest()
    return Client(enforce_csrf_checks=True).post(config["account"]["webhook_path"], body, content_type="application/json",
                                                HTTP_X_RAZORPAY_SIGNATURE=signature)


def test_a_bill_the_till_is_checking_for_upi_cannot_be_paid_online_too(alpha, merchant):
    billing.enable_billing(alpha, upi_id="smoke@okhdfcbank")
    guest, bill_id = _phone(alpha)
    both = guest.get("/api/v1/bill").json()
    assert both["online_payment"] and both["upi"]["claim"] is None
    assert post(guest, "/api/v1/bill/upi-paid", {}).status_code == 202
    assert "online_payment" not in guest.get("/api/v1/bill").json()
    assert guest.get(PAY).json()["available_paise"] == 0
    refused = post(guest, PAY + "/attempts", {"amount_paise": 62800, "tip_paise": 0}, HTTP_IDEMPOTENCY_KEY="payment-key-twice")
    assert refused.json()["code"] == "AMOUNT_NOT_AVAILABLE"


def test_signed_capture_settles_once_and_keeps_tip_separate(alpha, merchant):
    _, config, _, _, _ = merchant
    guest, bill_id = _phone(alpha)
    attempt = _begin(guest, tip=500)
    assert _begin(guest, tip=500)["id"] == attempt["id"]
    assert _notify(config, attempt, "pay_first", 63300, signature="0" * 64).status_code == 400
    for _ in range(2):
        assert _notify(config, attempt, "pay_first", 63300).status_code == 204
    assert _notify(config, attempt, "pay_first", 63300, event="payment.failed").status_code == 204
    assert guest.get(f"{PAY}/attempts/{attempt['id']}").json()["status"] == "CAPTURED"
    assert guest.get("/api/v1/bill").json()["bill"]["status"] == "PAID"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) n, sum(amount_paise) total FROM payment WHERE bill_id = %s", [bill_id]) == {"n": 1, "total": 62800}
    assert one("SELECT amount_paise, method, recorded_by_id FROM tip WHERE bill_id = %s", [bill_id]) == {
        "amount_paise": 500, "method": "UPI_ONLINE", "recorded_by_id": None}
    assert one("SELECT count(*) n FROM gateway_event")["n"] == 2


def test_reserved_amount_cannot_overlap_and_cash_race_returns_late_capture(alpha, merchant):
    _, config, _, _, returned = merchant
    guest, bill_id = _phone(alpha)
    late = _begin(guest, amount=35000)
    other = Client()
    scan(other, alpha)
    taken = post(other, PAY + "/attempts", {"amount_paise": 35000}, HTTP_IDEMPOTENCY_KEY="another-payment")
    assert taken.json()["code"] == "AMOUNT_NOT_AVAILABLE"
    billing.pay(alpha, bill_id, 62800)
    assert _notify(config, late, "pay_late", 35000).status_code == 204
    assert guest.get(f"{PAY}/attempts/{late['id']}").json()["status"] == "UNAPPLIED"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    item = one("SELECT id, amount_paise FROM gateway_refund")
    assert item["amount_paise"] == 35000
    refunds.process(item["id"])
    refunds.process(item["id"])
    assert len(returned) == 1
    assert one("SELECT status FROM gateway_refund WHERE id = %s", [item["id"]])["status"] == "PROCESSED"
    assert one("SELECT count(*) n FROM payment WHERE bill_id = %s", [bill_id])["n"] == 1


@pytest.mark.parametrize("interrupted", [False, True])
def test_checkout_confirmation_requires_fetched_capture_and_gateway_credit(alpha, merchant, monkeypatch, interrupted):
    owner, config, secret, paid, returned = merchant
    guest, bill_id = _phone(alpha)
    attempt = _begin(guest)
    order_id = attempt["provider_order_id"]
    payment_id = "pay_checkout"
    signature = hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
    path = f"{PAY}/attempts/{attempt['id']}/confirm"
    body = {"provider_order_id": order_id, "provider_payment_id": payment_id, "signature": signature}
    assert post(guest, path, body).json()["status"] == "PENDING"
    paid[order_id] = [PaymentState(order_id, payment_id, "CAPTURED", 62800, "INR", "card")]
    confirmed = post(guest, path, body)
    assert confirmed.status_code == 200, confirmed.content
    assert confirmed.json()["status"] == "CAPTURED"
    url = f"/api/v1/staff/bills/{bill_id}/credit-note"
    assert post(owner, url, {"reason": "Full refund", "refunds": []}, HTTP_IDEMPOTENCY_KEY="online-credit").json()["code"] == "ONLINE_TENDER"
    queued = post(owner, url, {"reason": "Full refund", "via": "GATEWAY"}, HTTP_IDEMPOTENCY_KEY="online-credit")
    assert queued.status_code == 202, queued.content
    history = f"/api/v1/staff/outlets/{alpha.outlet_id}/online-payments"
    rows = owner.get(history, {"search": payment_id, "refund": "OPEN"}).json()["attempts"]
    assert len(rows) == 1 and not rows[0]["cleared"]
    assert owner.get(history, {"page": 2}).json()["attempts"] == []
    recover = f"{history}/{rows[0]['refund_request_id']}/recover"
    assert post(owner, recover, {}).status_code == 409
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) n FROM credit_note")["n"] == 0
    with monkeypatch.context() as patcher, transaction.atomic():
        if interrupted:
            from api.errors import DomainError
            def refused(*args, **kwargs):
                raise DomainError("DENIED", "Manager removed.", 403)
            patcher.setattr(refunds.payments.PaymentService, "credit_note", refused)
        refunds.process(one("SELECT id FROM gateway_refund")["id"])
    if interrupted:
        assert owner.get(history, {"refund": "NEEDS_ATTENTION"}).json()["attempts"][0]["cleared"]
        assert post(owner, recover, {}).status_code == 200
        assert post(owner, recover, {}).status_code == 200
        set_ctx(alpha.tenant_id, alpha.owner_id)
    assert len(returned) == 1
    assert one("SELECT count(*) n FROM credit_note")["n"] == 1
    assert one("SELECT sum(amount_paise) total FROM payment WHERE bill_id = %s", [bill_id])["total"] == 0


def test_merchant_settings_keep_secrets_private_and_owner_only(alpha, beta, merchant):
    owner, config, secret, _, _ = merchant
    root = f"/api/v1/staff/outlets/{alpha.outlet_id}/payment-settings"
    visible = owner.get(root)
    assert config["webhook_secret"].encode() not in visible.content and secret.encode() not in visible.content
    manager = Client()
    make_staff(alpha, "MANAGER", "payment-manager@alpha.invalid")
    login(manager, "payment-manager@alpha.invalid")
    assert manager.get(root).status_code == 200
    assert patch(manager, root, {"online_payments": "OFF", "expected_version": 3}).status_code == 403
    foreign = Client()
    login(foreign, beta.owner_email)
    assert foreign.get(root).status_code == 403
    set_ctx(alpha.tenant_id, alpha.owner_id)
    cipher = one("SELECT api_secret_cipher FROM gateway_account")["api_secret_cipher"]
    assert secret.encode() not in bytes(cipher)


def test_due_attempt_recovers_without_browser_or_webhook_and_returns_tip(alpha, merchant):
    owner, _, _, paid, returned = merchant
    guest, bill_id = _phone(alpha)
    attempt = _begin(guest, tip=750)
    order = attempt["provider_order_id"]
    paid[order] = [PaymentState(order, "pay_job", "CAPTURED", 63550, "INR", "upi")]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE payment_attempt SET next_check_at = now() WHERE id = %s", [attempt["id"]])
    set_ctx(alpha.tenant_id)
    assert attempts.run_due(attempt["id"])["status"] == "CAPTURED"
    assert attempts.run_due(attempt["id"]) is None
    set_ctx(alpha.tenant_id, alpha.owner_id)
    tip = one("SELECT id, amount_paise FROM tip WHERE bill_id = %s", [bill_id])
    assert tip["amount_paise"] == 750
    tips_path = f"/api/v1/staff/outlets/{alpha.outlet_id}/my-tips"
    assert owner.get(tips_path).json()["amount_paise"] == 750
    path = f"/api/v1/staff/bills/{bill_id}/tips/{tip['id']}/refund"
    response = post(owner, path, {"reason": "Guest asked for the tip back"}, HTTP_IDEMPOTENCY_KEY="return-online-tip")
    assert response.status_code == 202, response.content
    set_ctx(alpha.tenant_id)
    with transaction.atomic():
        refunds.process(one("SELECT id FROM gateway_refund")["id"])
    assert len(returned) == 1
    assert owner.get(tips_path).json()["amount_paise"] == 0
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT status FROM refund_request")["status"] == "COMPLETED"
    assert one("SELECT status FROM bill WHERE id = %s", [bill_id])["status"] == "PAID"
    assert one("SELECT sum(amount_paise) amount FROM payment WHERE bill_id = %s", [bill_id])["amount"] == 62800


def test_order_timeout_recovers_by_receipt_without_a_second_create(alpha, merchant, monkeypatch):
    _, _, _, paid, _ = merchant
    guest, _ = _phone(alpha)
    gateway = accounts.RazorpayGateway
    received = {}
    create = gateway.create_order

    def timed_out(self, **kwargs):
        received["order"] = create(self, **kwargs)
        raise GatewayError("NETWORK", retryable=True)

    monkeypatch.setattr(gateway, "create_order", timed_out)
    current = _begin(guest)
    assert current["status"] == "CREATED" and current["failure_code"] == "GATEWAY_UNAVAILABLE"
    assert _begin(guest)["id"] == current["id"]
    recover = post(guest, f"{PAY}/attempts/{current['id']}/recheck", {})
    assert recover.status_code == 200, recover.content
    assert recover.json()["provider_order_id"] == received["order"].provider_order_id
    assert paid == {}
