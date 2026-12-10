"""Paid bill emails, including the actual PDF, guest isolation and a concurrent retry."""
from hashlib import sha256
from threading import Barrier, Thread
from uuid import uuid4

import pytest
from django.core import mail
from django.db import close_old_connections, connection
from django.test import Client

from api.db import all_rows, one
from tests import billing
from tests.factory import access_of, make_restaurant, make_table, post, scan, set_ctx

ROUTE = "/api/v1/bill/receipt"
ADDRESS = "receipt@example.invalid"
REQUEST = {"email": ADDRESS, "consent": True, "consent_version": "v1"}


@pytest.fixture
def email_enabled(settings):
    settings.GUEST_EMAIL_RECEIPTS = True
    settings.RECEIPT_HASH_KEY = "independent-receipt-test-key-long-enough"
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"


def phone(restaurant, qr=None):
    client = Client()
    scan(client, restaurant, qr)
    return client


def test_paid_bill_email_contains_pdf_at_most_once_and_retains_no_address(alpha, email_enabled):
    billing.enable_billing(alpha)
    _, bill_id = billing.billed_visit(alpha)
    first, second = phone(alpha), phone(alpha)
    assert "receipt_email" not in first.get("/api/v1/bill").json()
    billing.pay(alpha, bill_id)
    assert first.get("/api/v1/bill").json()["receipt_email"] == {"consent_version": "v1"}

    sent = post(first, ROUTE, REQUEST)
    assert sent.status_code == 202, sent.content
    assert sent.json() == {"status": "ACCEPTED"}
    replay = post(second, ROUTE, {**REQUEST, "email": ADDRESS.upper()})
    assert replay.status_code == 202 and replay.json() == sent.json()
    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == [ADDRESS]
    filename, pdf, mimetype = message.attachments[0]
    assert filename.endswith(".pdf") and pdf.startswith(b"%PDF-") and mimetype == "application/pdf"
    set_ctx(alpha.tenant_id)
    rows = all_rows("SELECT * FROM bill_email_receipt WHERE bill_id = %s", [bill_id])
    assert len(rows) == 1
    assert rows[0]["status"] == "SENT" and rows[0]["document_sha256"] == sha256(pdf).digest()
    assert rows[0]["consent_version"] == "v1" and ADDRESS not in repr(rows)


def test_only_a_paid_visit_may_email_with_explicit_consent(alpha, beta, email_enabled):
    billing.enable_billing(alpha)
    _, bill_id = billing.billed_visit(alpha)
    guest = phone(alpha)
    assert post(guest, ROUTE, REQUEST).status_code == 409
    assert post(guest, ROUTE, {**REQUEST, "consent": False}).status_code == 400
    assert post(guest, ROUTE, {**REQUEST, "consent_version": "stale"}).status_code == 400

    _, other_qr = make_table(alpha, "Next table")
    other = phone(alpha, other_qr)
    outsider = phone(beta)
    billing.pay(alpha, bill_id)
    for client in (other, outsider, phone(alpha)):
        assert post(client, ROUTE, REQUEST).status_code == 409
    assert post(Client(), ROUTE, REQUEST).status_code == 401
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM bill_email_receipt")["n"] == 0


def test_bill_recipient_cap_does_not_expose_which_addresses_were_used(alpha, email_enabled, monkeypatch):
    billing.enable_billing(alpha)
    _, bill_id = billing.billed_visit(alpha)
    guests = [phone(alpha) for _ in range(3)]
    billing.pay(alpha, bill_id)
    monkeypatch.setattr("api.billing.receipts.document.render", lambda *args: b"%PDF-test")
    for index, guest in enumerate(guests):
        answer = post(guest, ROUTE, {**REQUEST, "email": f"recipient{index}@example.invalid"})
        assert answer.status_code == 202 and answer.json() == {"status": "ACCEPTED"}
    assert len(mail.outbox) == 2


@pytest.mark.django_db(transaction=True)
def test_concurrent_guests_cannot_reserve_the_same_delivery_twice(email_enabled):
    restaurant = make_restaurant(f"receipt-{uuid4().hex[:8]}")
    billing.enable_billing(restaurant)
    _, bill_id = billing.billed_visit(restaurant)
    guests = [phone(restaurant) for _ in range(2)]
    access_ids = [access_of(guest, restaurant)["id"] for guest in guests]
    billing.pay(restaurant, bill_id)
    barrier = Barrier(2)
    outcomes = []

    def reserve(access_id):
        close_old_connections()
        try:
            set_ctx(restaurant.tenant_id)
            barrier.wait(5)
            row = one("SELECT reserve_bill_email(%s, %s, %s, 'v1') AS id",
                      [access_id, bill_id, sha256(ADDRESS.encode()).digest()])
            outcomes.append(row["id"])
        except Exception as exc:
            outcomes.append(exc)
        finally:
            connection.close()

    jobs = [Thread(target=reserve, args=(access_id,)) for access_id in access_ids]
    for job in jobs:
        job.start()
    for job in jobs:
        job.join(10)
    assert all(not job.is_alive() for job in jobs)
    assert len(outcomes) == 2 and outcomes.count(None) == 1 and not any(isinstance(x, Exception) for x in outcomes)


def test_an_ambiguous_smtp_failure_is_not_retried(alpha, email_enabled, monkeypatch, caplog):
    billing.enable_billing(alpha)
    _, bill_id = billing.billed_visit(alpha)
    guest = phone(alpha)
    billing.pay(alpha, bill_id)
    monkeypatch.setattr("api.billing.receipts.document.render", lambda *args: b"%PDF-test")
    attempts = []

    def lose_reply(message):
        attempts.append(message.to)
        raise TimeoutError(f"SMTP reply lost for {ADDRESS}")

    monkeypatch.setattr("api.billing.receipts.EmailMessage.send", lose_reply)
    assert post(guest, ROUTE, REQUEST).status_code == 202
    assert post(guest, ROUTE, REQUEST).status_code == 202
    assert attempts == [[ADDRESS]] and ADDRESS not in caplog.text
    set_ctx(alpha.tenant_id)
    assert one("SELECT status FROM bill_email_receipt")["status"] == "UNCERTAIN"


def test_global_address_cap_returns_the_same_acknowledgment(alpha, beta, email_enabled, monkeypatch):
    monkeypatch.setattr("api.billing.receipts.document.render", lambda *args: b"%PDF-test")
    for restaurant in (alpha, beta):
        billing.enable_billing(restaurant)
        for index in range(3):
            set_ctx(restaurant.tenant_id, restaurant.owner_id)
            _, qr = make_table(restaurant, f"Receipt {index}")
            _, bill_id = billing.billed_visit(restaurant, qr_raw=qr, key=f"receipt-cap-{index}")
            guest = phone(restaurant, qr)
            billing.pay(restaurant, bill_id)
            response = post(guest, ROUTE, REQUEST)
            assert response.status_code == 202 and response.json() == {"status": "ACCEPTED"}
    assert len(mail.outbox) == 5
