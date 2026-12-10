import hashlib
import hmac
import json
from uuid import uuid4

import httpx
import pytest
from django.test import Client
from django.urls import get_resolver

from api.billing import whatsapp
from api.db import all_rows, one
from api.logs import redact, scrub_event
from tests import billing
from tests.factory import login, make_staff, make_table, post, scan, set_ctx

ROUTE = "/api/v1/bill/receipt/whatsapp"
HOOK = "/api/v1/hooks/whatsapp"
PHONE = "9123456789"
FROM = f"91{PHONE}"
REQUEST = {"phone": PHONE, "consent": True, "consent_version": "v1"}


@pytest.fixture
def provider(settings, monkeypatch):
    settings.GUEST_WHATSAPP_RECEIPTS = True
    settings.WHATSAPP_ACCESS_TOKEN = uuid4().hex
    settings.WHATSAPP_VERIFY_TOKEN = uuid4().hex
    settings.WHATSAPP_APP_SECRET = uuid4().hex
    settings.WHATSAPP_PHONE_NUMBER_ID = "1234567890"
    settings.RECEIPT_HASH_KEY = uuid4().hex
    seen = {"uploads": [], "messages": [], "timeout": False}

    def transport(request):
        assert request.url.host == "graph.facebook.com"
        assert request.url.path.startswith("/v25.0/1234567890/")
        assert request.headers["Authorization"] == f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"
        if request.url.path.endswith("/media"):
            seen["uploads"].append(request.read())
            return httpx.Response(200, json={"id": "12345"})
        assert request.url.path.endswith("/messages")
        seen["messages"].append(json.loads(request.read()))
        if seen["timeout"]:
            raise httpx.ReadTimeout("remote outcome uncertain", request=request)
        return httpx.Response(200, json={"messages": [{"id": f"wamid.synthetic{len(seen['messages'])}"}]})

    monkeypatch.setattr(whatsapp, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(transport)))
    return seen


def _phone(restaurant, qr=None):
    guest = Client()
    scan(guest, restaurant, qr)
    return guest


def _notice(settings, value, signature=None):
    body = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": {
        "metadata": {"phone_number_id": settings.WHATSAPP_PHONE_NUMBER_ID}, **value,
    }}]}]}).encode()
    signature = signature or "sha256=" + hmac.new(settings.WHATSAPP_APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return Client(enforce_csrf_checks=True).post(HOOK, body, content_type="application/json", HTTP_X_HUB_SIGNATURE_256=signature)


def test_pdf_template_is_sent_once_and_recipient_is_never_retained(alpha, provider):
    billing.enable_billing(alpha)
    _, bill_id = billing.billed_visit(alpha)
    first, second = _phone(alpha), _phone(alpha)
    assert "receipt_whatsapp" not in first.get("/api/v1/bill").json()
    billing.pay(alpha, bill_id)
    assert first.get("/api/v1/bill").json()["receipt_whatsapp"] == {"consent_version": "v1"}
    for guest, number in ((first, PHONE), (second, f"+91 {PHONE[:5]}-{PHONE[5:]}")):
        result = post(guest, ROUTE, {**REQUEST, "phone": number})
        assert result.status_code == 202, result.content
        assert result.json() == {"status": "ACCEPTED"}
        assert result["Cache-Control"] == "no-store"
    upload, = provider["uploads"]
    assert b"%PDF-" in upload and b"application/pdf" in upload and FROM.encode() not in upload
    sent, = provider["messages"]
    assert sent["to"] == FROM and sent["type"] == "template"
    assert sent["template"]["language"] == {"code": "en"}
    assert sent["template"]["name"] == "bill_receipt_v1"
    header, body = sent["template"]["components"]
    assert header["parameters"][0]["document"]["id"] == "12345"
    assert header["parameters"][0]["document"]["filename"].endswith(".pdf")
    assert body["parameters"][2] == {"type": "text", "text": "INR 628.00"}
    set_ctx(alpha.tenant_id)
    row, = all_rows("SELECT * FROM bill_whatsapp_receipt WHERE bill_id = %s", [bill_id])
    assert row["status"] == "SENT" and row["document_sha256"] and row["consent_version"] == "v1"
    assert row["provider_message_hash"] == hashlib.sha256(b"wamid.synthetic1").digest()
    assert not any(value in repr(row) for value in (PHONE, FROM, "wamid.synthetic1", "%PDF-"))


def test_guest_and_staff_whatsapp_requests_stay_in_their_scope(alpha, beta, provider):
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    guest = _phone(alpha)
    assert post(guest, ROUTE, REQUEST).status_code == 409
    _, qr = make_table(alpha, "Other table")
    outsider = _phone(beta)
    other = _phone(alpha, qr)
    invalid_guests = [_phone(alpha) for _ in range(4)]
    billing.pay(alpha, bill_id)
    assert post(outsider, ROUTE, REQUEST).status_code == 409
    assert post(other, ROUTE, REQUEST).status_code == 409
    assert post(_phone(alpha), ROUTE, REQUEST).status_code == 409  # next generation
    invalid_inputs = ({"consent": False}, {"consent": "true"}, {"phone": "+44 1234567890"}, {"consent_version": "v0"})
    for phone, invalid in zip(invalid_guests, invalid_inputs):
        assert post(phone, ROUTE, {**REQUEST, **invalid}).status_code == 400

    staff_route = f"/api/v1/staff/bills/{bill_id}/receipt/whatsapp"
    make_staff(alpha, "WAITER", "whatsapp-waiter@test.invalid")
    waiter = Client()
    login(waiter, "whatsapp-waiter@test.invalid")
    assert post(waiter, staff_route, REQUEST).status_code == 403
    assert "receipt_whatsapp" not in waiter.get(f"/api/v1/staff/bills/{bill_id}").json()
    cashier = Client()
    make_staff(alpha, "CASHIER", "whatsapp-till@test.invalid")
    login(cashier, "whatsapp-till@test.invalid")
    for url in (f"/api/v1/staff/bills/{bill_id}", f"/api/v1/staff/visits/{order['visit_id']}/bill"):
        assert cashier.get(url).json()["receipt_whatsapp"] == {"consent_version": "v1"}
    assert post(cashier, staff_route, REQUEST).status_code == 202
    assert post(guest, ROUTE, REQUEST).status_code == 202
    assert len(provider["messages"]) == 1
    set_ctx(alpha.tenant_id)
    row = one("SELECT access_id, requested_by_id FROM bill_whatsapp_receipt")
    assert row["requested_by_id"] and row["access_id"] is None


def test_signed_callback_reconciles_timeout_and_ignores_stale_status(alpha, provider, settings):
    billing.enable_billing(alpha)
    _, bill_id = billing.billed_visit(alpha)
    guest = _phone(alpha)
    billing.pay(alpha, bill_id)
    provider["timeout"] = True
    assert post(guest, ROUTE, REQUEST).status_code == 202
    assert post(guest, ROUTE, REQUEST).status_code == 202
    sent, = provider["messages"]
    delivered = {"id": "wamid.synthetic1", "status": "delivered",
                 "biz_opaque_callback_data": sent["biz_opaque_callback_data"]}
    status = {"statuses": [delivered]}
    assert _notice(settings, status, signature="sha256=" + "a" * 64).status_code == 403
    assert _notice(settings, status | {"metadata": {"phone_number_id": "wrong"}}).status_code == 200
    set_ctx(alpha.tenant_id)
    assert one("SELECT status FROM bill_whatsapp_receipt")["status"] == "UNCERTAIN"
    assert _notice(settings, status).status_code == 200
    for event in ("sent", "failed", "read"):
        assert _notice(settings, {"statuses": [{"id": delivered["id"], "status": event}]}).status_code == 200
    set_ctx(alpha.tenant_id)
    row = one("SELECT status, delivered_at FROM bill_whatsapp_receipt")
    assert row["status"] == "DELIVERED" and row["delivered_at"]


def test_stop_erases_fingerprint_and_blocks_future_bill_sends(alpha, provider, settings):
    billing.enable_billing(alpha)
    _, bill = billing.billed_visit(alpha)
    guest = _phone(alpha)
    billing.pay(alpha, bill)
    assert post(guest, ROUTE, REQUEST).status_code == 202
    stopped = {"messages": [{"from": FROM, "type": "text", "text": {"body": "  StOp "}}]}
    assert _notice(settings, stopped).status_code == 200
    set_ctx(alpha.tenant_id)
    assert one("SELECT recipient_hash FROM bill_whatsapp_receipt")["recipient_hash"] is None
    _, next_bill = billing.billed_visit(alpha, key="next-whatsapp-bill")
    second = _phone(alpha)
    billing.pay(alpha, next_bill)
    assert post(second, ROUTE, REQUEST).json() == {"status": "ACCEPTED"}
    assert len(provider["messages"]) == 1


def test_webhook_challenge_secrets_are_redacted(provider, settings):
    params = {"hub.mode": "subscribe", "hub.verify_token": settings.WHATSAPP_VERIFY_TOKEN, "hub.challenge": "42"}
    client = Client()
    accepted = client.get(HOOK, params)
    assert accepted.status_code == 200 and accepted.content == b"42"
    assert client.get(HOOK, params | {"hub.verify_token": "wrong"}).status_code == 403
    assert settings.WHATSAPP_VERIFY_TOKEN not in redact(f"{HOOK}?hub.verify_token={settings.WHATSAPP_VERIFY_TOKEN}")
    scrubbed = scrub_event({"request": {"headers": {"x-hub-signature-256": "secret"}}}, {})
    assert not scrubbed["request"]["headers"]
    signed = {str(route.pattern) for route in get_resolver().url_patterns if getattr(route.callback, "signed_hook", False)}
    assert signed == {"api/v1/hooks/pay/<str:hook_slug>", "api/v1/hooks/whatsapp"}
