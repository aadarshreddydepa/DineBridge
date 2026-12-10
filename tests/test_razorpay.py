"""Recorded-shape payment provider tests. All HTTP traffic terminates in MockTransport."""
import hashlib
import hmac
import json

import httpx
import pytest

from api.gateway.provider import GatewayError, InvalidSignature
from api.gateway.razorpay import RazorpayGateway

RECEIPT = "b" * 32
ORDER = {"id": "order_example", "amount": 33600, "receipt": RECEIPT, "currency": "INR"}
PAYMENT = {"id": "pay_example", "order_id": ORDER["id"], "amount": 33600, "currency": "INR", "method": "upi",
           "status": "captured", "email": "guest@example.invalid", "contact": "9999999999", "vpa": "guest@example"}
REFUND = {"id": "rfnd_example", "payment_id": PAYMENT["id"], "amount": 33600, "receipt": RECEIPT, "status": "processed"}


def adapter(handle=None, previous_webhook=None):
    transport = httpx.MockTransport(handle) if handle else None
    return RazorpayGateway("rzp_test_example", "api-test-secret", "webhook-test-secret", previous_webhook,
                           transport=transport)


def signed(body, secret="webhook-test-secret"):
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_webhook_verifies_exact_bytes_and_discards_contact_fields(monkeypatch):
    body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": PAYMENT}}}).encode()
    monkeypatch.setattr("api.gateway.razorpay.time.time", lambda: 1000)
    with adapter(previous_webhook=("previous-key", 1001)) as gateway:
        event = gateway.parse_webhook(headers={"x-razorpay-signature": signed(body, "previous-key"),
                                               "x-razorpay-event-id": "evt_1"}, body=body)
        assert event.kind == "PAYMENT_CAPTURED"
        assert event.event_id == "evt_1" and event.body_sha256 == hashlib.sha256(body).digest()
        assert event.payment.status == "CAPTURED" and event.payment.amount_paise == 33600
        assert "guest" not in repr(event) and "9999999999" not in repr(event)
        with pytest.raises(InvalidSignature):
            gateway.parse_webhook(headers={"x-razorpay-signature": signed(body)}, body=body + b" ")
        with pytest.raises(InvalidSignature):
            gateway.parse_webhook(headers={"x-razorpay-signature": "坏" * 64}, body=body)
        monkeypatch.setattr("api.gateway.razorpay.time.time", lambda: 1001)
        with pytest.raises(InvalidSignature):
            gateway.parse_webhook(headers={"x-razorpay-signature": signed(body, "previous-key")}, body=body)


def test_signed_invalid_json_and_checkout_callback_are_separate():
    with adapter() as gateway:
        headers = {"x-razorpay-signature": signed(b"broken-json")}
        with pytest.raises(GatewayError, match="INVALID_WEBHOOK"):
            gateway.parse_webhook(headers=headers, body=b"broken-json")
        signature = signed(b"order_example|pay_example", "api-test-secret")
        assert gateway.verify_callback(provider_order_id=ORDER["id"], provider_payment_id=PAYMENT["id"],
                                       signature=signature)
        assert not gateway.verify_callback(provider_order_id="order_different", provider_payment_id=PAYMENT["id"],
                                           signature=signature)


def test_order_recovery_never_reposts_and_checks_the_exact_receipt_and_amount():
    calls = []

    def handle(request):
        calls.append(request.method)
        if request.method == "POST":
            assert request.url.path == "/v1/orders"
            payload = json.loads(request.content)
            assert payload == {"receipt": RECEIPT, "amount": 33600, "currency": "INR", "partial_payment": False,
                               "notes": {"invoice_number": "INV/000002"}}
            raise httpx.ReadTimeout("private response", request=request)
        assert request.url.params["receipt"] == RECEIPT
        return httpx.Response(200, json={"items": [ORDER]})

    with adapter(handle) as gateway:
        result = gateway.create_order(receipt=RECEIPT, amount_paise=33600,
                                      notes={"invoice_number": "INV/000002", "private_guest_name": "Irrelevant"})
    assert calls == ["POST", "GET"]
    assert result.provider_order_id == ORDER["id"] and result.amount_paise == 33600


def test_authorised_payment_is_captured_or_reread_without_a_second_capture():
    requests = []

    def handle(request):
        requests.append((request.method, request.url.path))
        if request.url.path.endswith("/payments"):
            return httpx.Response(200, json={"items": [{**PAYMENT, "status": "authorized"}]})
        if request.url.path.startswith("/v1/orders/"):
            return httpx.Response(200, json=ORDER)
        if request.method == "POST":
            assert json.loads(request.content) == {"amount": 33600, "currency": "INR"}
            return httpx.Response(400)
        return httpx.Response(200, json=PAYMENT)

    with adapter(handle) as gateway:
        assert gateway.fetch_order_payments(ORDER["id"])[0].status == "CAPTURED"
    assert requests[-2:] == [("POST", "/v1/payments/pay_example/capture"), ("GET", "/v1/payments/pay_example")]


def test_refund_uses_provider_idempotency_and_lookup_checks_amount():
    def handle(request):
        assert request.url.path == ("/v1/payments/pay_example/refund" if request.method == "POST"
                                    else "/v1/payments/pay_example/refunds")
        if request.method == "POST":
            assert request.headers["X-Refund-Idempotency"] == RECEIPT
            assert json.loads(request.content) == {"amount": 33600, "speed": "normal", "receipt": RECEIPT}
            return httpx.Response(200, json=REFUND)
        return httpx.Response(200, json={"items": [{**REFUND, "receipt": "another-refund"}, REFUND]})

    with adapter(handle) as gateway:
        refund = gateway.refund(provider_payment_id=PAYMENT["id"], amount_paise=33600, receipt=RECEIPT)
        assert refund.status == "PROCESSED"
        assert gateway.fetch_refund(provider_payment_id=PAYMENT["id"], receipt=RECEIPT) == refund


@pytest.mark.parametrize(("status", "code"), [(401, "AUTH_FAILED"), (400, "AUTH_FAILED"), (429, "PROVIDER_UNAVAILABLE")])
def test_provider_errors_return_codes_without_the_provider_payload(status, code):
    with adapter(lambda _: httpx.Response(status, text="private provider payload")) as gateway:
        check = gateway.verify_credentials()
        assert not check.ok and check.error == code and check.mode == "TEST"
