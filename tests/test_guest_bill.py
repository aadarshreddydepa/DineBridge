"""What a guest sees of a bill, and the link that opens one bill for whoever holds it."""
import hashlib
import io
import logging

from django.test import Client
from pypdf import PdfReader

from api import logs, streams
from api.billing import document, service
from api.db import execute, one
from tests import billing
from tests.factory import make_table, member, post, scan, set_ctx

TOTAL = billing.BASE["total_paise"]
NAVIGATION = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"   # what a browser tab sends


def text_of(response):
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf", response.content[:200]
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(response.content)).pages)


def guest_at(r, qr_raw=None):
    client = Client()
    scan(client, r, qr_raw)
    return client


def test_a_guest_sees_the_estimate_then_the_bill_and_still_after_the_table_has_closed(alpha):
    billing.enable_billing(alpha)
    order = billing.served_visit(alpha)
    guest = guest_at(alpha)   # a second phone at the table: it never ordered, and sees the table's bill
    before = guest.get("/api/v1/bill").json()
    assert (before["mode"], before["table_label"], before["visit_status"], before["bill"]) == (
        "DINEBRIDGE", "T1", "CHECKOUT", None)
    assert before["estimate"]["total_paise"] == TOTAL and before["estimate"]["lines"][0]["item_name"] == "Biryani"
    assert guest.get("/api/v1/bill/pdf").status_code == 404     # an estimate is not a document

    bill_id = billing.issue(alpha, order["visit_id"])
    number = one("SELECT invoice_number FROM bill WHERE id = %s", [bill_id])["invoice_number"]
    issued = guest.get("/api/v1/bill").json()
    assert issued["estimate"] is None
    assert (issued["bill"]["invoice_number"], issued["bill"]["status"], issued["bill"]["due_paise"]) == (
        number, "ISSUED", TOTAL)
    assert "void_reason" not in issued["bill"] and "tips" not in issued
    # What the slip on the phone needs to say the same as the paper.
    assert issued["bill"]["timezone"] == "Asia/Kolkata" and issued["bill"]["total_words"] == document.amount_in_words(TOTAL)
    assert issued["bill"]["invoice_number"] in text_of(guest.get("/api/v1/bill/pdf", HTTP_ACCEPT=NAVIGATION))

    billing.pay(alpha, bill_id)   # the visit closes and every phone at the table is signed out
    assert guest.get("/api/v1/table").status_code == 401
    after = guest.get("/api/v1/bill")
    assert after.status_code == 200
    assert (after.json()["visit_status"], after.json()["bill"]["status"], after.json()["bill"]["paid_paise"]) == (
        "CLOSED", "PAID", TOTAL)
    assert "PAID" in text_of(guest.get("/api/v1/bill/pdf?template=A4"))
    assert guest.get("/api/v1/bill/pdf?template=LETTER").status_code == 422
    assert Client().get("/api/v1/bill").status_code == 401       # no access cookie at all


def test_a_guest_never_sees_a_void_bill_a_reason_or_another_visits_bill(alpha, beta):
    billing.enable_billing(alpha)
    billing.enable_billing(beta)
    second_table, second_qr = make_table(alpha, "T2")
    order, bill_id = billing.billed_visit(alpha)
    here, next_table, other_restaurant = guest_at(alpha), guest_at(alpha, second_qr), guest_at(beta)
    for stranger in (next_table, other_restaurant):
        body = stranger.get("/api/v1/bill").json()
        assert (body["visit_status"], body["estimate"], body["bill"]) == (None, None, None)
        assert stranger.get("/api/v1/bill/pdf").status_code == 404
    # Voided: the guest is back to an estimate and reads nothing of the void bill.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    service.void_bill(bill_id, alpha.owner_id, "Wrong table charged")
    body = here.get("/api/v1/bill").json()
    assert body["bill"] is None and body["estimate"]["total_paise"] == TOTAL
    assert "Wrong table" not in here.get("/api/v1/bill").content.decode()
    # Reissued and paid. A phone that scans the table afterwards belongs to the next visit: nothing.
    paid = billing.issue(alpha, order["visit_id"])
    billing.pay(alpha, paid)
    latecomer = guest_at(alpha)
    assert latecomer.get("/api/v1/bill").json()["bill"] is None
    assert latecomer.get("/api/v1/bill/pdf").status_code == 404
    # The next visit gets its own bill; the first visit's phone keeps seeing only its own.
    next_order, next_bill = billing.billed_visit(alpha, key="next-visit")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    numbers = {row: one("SELECT invoice_number FROM bill WHERE id = %s", [row])["invoice_number"]
               for row in (paid, next_bill)}
    assert here.get("/api/v1/bill").json()["bill"]["invoice_number"] == numbers[paid]
    assert latecomer.get("/api/v1/bill").json()["bill"]["invoice_number"] == numbers[next_bill]


def test_an_outlet_that_bills_elsewhere_shows_guests_no_estimate(alpha):
    billing.served_visit(alpha)
    body = guest_at(alpha).get("/api/v1/bill").json()
    assert (body["mode"], body["visit_status"], body["estimate"], body["bill"]) == ("EXTERNAL", "CHECKOUT", None, None)


def test_guest_downloads_are_limited_per_phone(alpha, frozen_limit_clock):
    billing.enable_billing(alpha)
    billing.billed_visit(alpha)
    guest = guest_at(alpha)
    assert [guest.get("/api/v1/bill/pdf").status_code for _ in range(11)] == [200] * 10 + [429]
    assert guest.get("/api/v1/bill").status_code == 200          # reading the bill is not a download


def link_for(client, bill_id):
    return post(client, f"/api/v1/staff/bills/{bill_id}/share-links", {})


def path_of(url):
    return url[url.index("/api/v1/shared-bills/"):]


def test_a_share_link_opens_one_bill_until_it_expires_or_is_revoked(alpha, beta):
    billing.enable_billing(alpha)
    billing.enable_billing(beta)
    order, bill_id = billing.billed_visit(alpha)
    _, other_bill = billing.billed_visit(beta)
    _, cashier = member(alpha, "CASHIER", "kiran")
    assert link_for(member(alpha, "WAITER", "ravi")[1], bill_id).status_code == 403
    assert link_for(cashier, other_bill).status_code == 403      # another tenant's bill
    created = link_for(cashier, bill_id)
    assert created.status_code == 201, created.content
    path = path_of(created.json()["url"])
    token = path.rsplit("/", 1)[1]
    assert len(token) >= 43                                      # 32 random bytes, URL-safe
    set_ctx(alpha.tenant_id, alpha.owner_id)
    stored = one("SELECT token_hash, expires_at - created_at AS life FROM bill_share_link")
    assert bytes(stored["token_hash"]) == hashlib.sha256(token.encode()).digest() and stored["life"].days == 30
    assert token not in str(one("SELECT after_state FROM audit_event WHERE action = 'bill.share_link_created'"))
    number = one("SELECT invoice_number FROM bill WHERE id = %s", [bill_id])["invoice_number"]

    anyone = Client()   # no cookie of any kind
    opened = anyone.get(path, HTTP_ACCEPT=NAVIGATION)
    assert number in text_of(opened)
    assert (opened["Cache-Control"], opened["Referrer-Policy"]) == ("private, no-store", "no-referrer")
    assert anyone.get(f"{path}?template=THERMAL_80").status_code == 200
    # Every wrong token looks the same: 404, no detail.
    missing = anyone.get("/api/v1/shared-bills/" + "x" * 43)
    assert (missing.status_code, missing.json()) == (404, {"code": "NOT_FOUND", "message": "Not found."})
    assert anyone.get("/api/v1/shared-bills/café").json() == missing.json()
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("""INSERT INTO bill_share_link(tenant_id, outlet_id, bill_id, token_hash, created_by_id, created_at, expires_at)
               VALUES (%s, %s, %s, sha256('expired-token-expired-token-expired-token-1'::bytea), %s,
                       now() - interval '31 days', now() - interval '1 day')""",
            [alpha.tenant_id, alpha.outlet_id, bill_id, alpha.owner_id])
    assert anyone.get("/api/v1/shared-bills/expired-token-expired-token-expired-token-1").json() == missing.json()
    revoked = cashier.delete(f"/api/v1/staff/bills/{bill_id}/share-links")
    assert (revoked.status_code, revoked.json()) == (200, {"revoked": 1})   # the expired one was already dead
    assert anyone.get(path).json() == missing.json()
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'bill.share_link_revoked'")["n"] == 1


def test_shared_links_are_limited_per_address_and_never_logged(alpha, caplog, frozen_limit_clock):
    token = "S3cret-Share_Token" * 3
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    anyone = Client()
    statuses = [anyone.get(f"/api/v1/shared-bills/{token}").status_code for _ in range(31)]
    assert statuses == [404] * 30 + [429]
    assert any(record.name == "django.request" for record in caplog.records)
    for record in caplog.records:
        for line in (logs.JsonFormatter().format(record), logs.TextFormatter("%(levelname)s %(name)s %(message)s").format(record)):
            assert token not in line, line
    access = [record for record in caplog.records if record.name == "dinebridge.access"]
    assert access and access[0].route == "api/v1/shared-bills/<str:token>"
    assert logs.redact(f"GET /api/v1/shared-bills/{token}?template=A4") == "GET /api/v1/shared-bills/[redacted]?template=A4"
    assert logs.redact(f"/q/{token}") == "/q/[redacted]"


def test_guests_hear_that_the_bill_changed_and_nothing_about_money_or_tips():
    visit = "0b8f5a3e-0000-4000-8000-000000000001"

    def frame(event_type):
        return streams.guest_frame({"id": 7, "type": event_type, "visit_id": visit, "payload": {"total_paise": 1}}, visit)

    for event_type in ("bill.issued", "bill.voided", "bill.paid", "visit.adjustments_changed", "visit.closed"):
        assert frame(event_type) == f'id: 7\ndata: {{"id":7,"type":"{event_type}"}}\n\n', event_type
    for event_type in ("payment.recorded", "payment.reversed", "tip.recorded", "credit_note.issued"):
        assert frame(event_type) is None, event_type


# --- beyond the plan: what exactly a guest's copy holds, for how long, and what the logs keep --------

STAFF_ONLY_KEYS = {"reason", "void_reason", "created_by_id", "created_by_name", "granted_by_id", "granted_at", "issued_by_id",
                   "received_by_id", "voided_by_id", "recorded_by_id", "staff_user_id", "tips", "served_by", "staff",
                   "previous_bills", "content_hash", "seller_snapshot", "visit_adjustment_id", "idempotency_key"}


def keys_of(value):
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in keys_of(item)}
    if isinstance(value, list):
        return {key for item in value for key in keys_of(item)}
    return set()


def test_a_guests_copy_names_no_member_of_staff_and_gives_no_reason(alpha):
    billing.enable_billing(alpha)
    order = billing.served_visit(alpha)
    visit_id = order["visit_id"]
    manager_id, manager = member(alpha, "MANAGER", "meera")
    cashier_id, cashier = member(alpha, "CASHIER", "kiran")
    guest = guest_at(alpha)
    staff_words = [str(alpha.owner_id), str(manager_id), str(cashier_id), "Meera", "Kiran", "Tester", "alpha owner",
                   "Friend of the owner", "Wrong table charged", "Charged twice by mistake", "Keyed twice"]

    def clean(response):
        assert response.status_code == 200, response.content
        text = response.content.decode()
        assert not [word for word in staff_words if word in text]
        assert not keys_of(response.json()) & STAFF_ONLY_KEYS, keys_of(response.json()) & STAFF_ONLY_KEYS
        return response.json()

    discount = {"kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 1800, "reason": "Friend of the owner"}
    assert post(manager, f"/api/v1/staff/visits/{visit_id}/adjustments", discount).status_code == 201
    estimate = clean(guest.get("/api/v1/bill"))["estimate"]
    assert estimate["total_paise"] == billing.DISCOUNTED["total_paise"] and estimate["adjustments"][0]["amount_paise"] == 1800
    assert set(clean(guest.get("/api/v1/bill"))) == {"mode", "table_label", "visit_status", "estimate", "bill"}

    first = billing.issue(alpha, visit_id)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    service.void_bill(first, manager_id, "Wrong table charged")
    assert clean(guest.get("/api/v1/bill"))["bill"] is None
    bill_id = billing.issue(alpha, visit_id)
    tenders = {"tenders": [{"method": "UPI_OFFLINE", "amount_paise": 20000, "reference": "UPI 4417"}],
               "tip": {"amount_paise": 5000, "staff_user_id": str(cashier_id)}}
    paid = post(cashier, f"/api/v1/staff/bills/{bill_id}/payments", tenders, HTTP_IDEMPOTENCY_KEY="guest-copy-pay-1")
    assert paid.status_code == 201, paid.content
    assert post(manager, f"/api/v1/staff/payments/{paid.json()['bill']['payments'][0]['id']}/reverse", {"reason": "Keyed twice"},
                HTTP_IDEMPOTENCY_KEY="guest-copy-reverse-1").status_code == 201
    bill = clean(guest.get("/api/v1/bill"))["bill"]
    assert (bill["status"], bill["paid_paise"], bill["due_paise"], bill["sequence_in_visit"]) == (
        "ISSUED", 0, billing.DISCOUNTED["total_paise"], 2)
    assert len(bill["payments"]) == 2 and bill["adjustments"][0]["kind"] == "BILL_DISCOUNT"
    # The printed copy names the cashier by first name, as the design allows, and nothing else about staff.
    printed = text_of(guest.get("/api/v1/bill/pdf?template=A4"))
    assert "Billed by alpha" in printed and "Tester" not in printed and "Friend of the owner" not in printed

    billing.pay(alpha, bill_id)
    refunds = {"reason": "Charged twice by mistake", "refunds": [{"method": "CASH", "amount_paise": billing.DISCOUNTED["total_paise"]}]}
    assert post(manager, f"/api/v1/staff/bills/{bill_id}/credit-note", refunds, HTTP_IDEMPOTENCY_KEY="guest-copy-credit").status_code == 201
    after = clean(guest.get("/api/v1/bill"))
    assert after["visit_status"] == "CLOSED" and set(after["bill"]["credit_note"]) == {"id", "credit_note_number", "issued_at", "total_paise"}
    assert "Charged twice" not in text_of(guest.get("/api/v1/bill/pdf"))


def test_after_the_table_closes_a_guest_reads_the_bill_until_the_access_expires_and_does_nothing_else(alpha):
    from tests.factory import sibling_outlet
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    guest = guest_at(alpha)
    csrf = guest.get("/api/v1/csrf").json()["csrf_token"]
    elsewhere = sibling_outlet(alpha)
    other_outlet = guest_at(elsewhere, elsewhere.qr_raw)       # the same restaurant's other outlet
    billing.pay(alpha, bill_id)
    # Signed out of everything but reading this visit's bill.
    assert guest.get("/api/v1/bill").json()["bill"]["status"] == "PAID"
    assert guest.get("/api/v1/bill/pdf").status_code == 200
    for path in ("/api/v1/table", "/api/v1/orders/" + order["id"]):
        assert guest.get(path).status_code == 401, path
    assert post(guest, "/api/v1/service-requests", {"kind": "WAITER"}, csrf).status_code == 401
    assert guest.post("/api/v1/bill").status_code == 405 and guest.post("/api/v1/bill/pdf").status_code == 405
    body = other_outlet.get("/api/v1/bill").json()
    assert (body["visit_status"], body["estimate"], body["bill"]) == (None, None, None)
    assert other_outlet.get("/api/v1/bill/pdf").status_code == 404
    # The access itself runs out twelve hours after the scan: then nothing.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM browser_access WHERE table_id = %s AND revoked_at IS NULL", [alpha.table_id])["n"] == 0
    assert execute("""UPDATE browser_access SET created_at = now() - interval '12 hours 1 second',
                             expires_at = now() - interval '1 second' WHERE table_id = %s""", [alpha.table_id]) >= 1
    for path in ("/api/v1/bill", "/api/v1/bill/pdf"):
        gone = guest.get(path)
        assert (gone.status_code, gone.json()["code"]) == (401, "ACCESS_EXPIRED"), path


def test_a_link_opens_its_own_bill_and_nothing_else(alpha):
    billing.enable_billing(alpha)
    _, second_qr = make_table(alpha, "T2")
    _, first_bill = billing.billed_visit(alpha)
    _, second_bill = billing.billed_visit(alpha, qr_raw=second_qr, key="second-table")
    _, cashier = member(alpha, "CASHIER", "kiran")
    urls = [link_for(cashier, first_bill).json()["url"] for _ in range(2)] + [link_for(cashier, second_bill).json()["url"]]
    tokens = [url.rsplit("/", 1)[1] for url in urls]
    assert len(set(tokens)) == 3 and all(len(token) == 43 for token in tokens)        # 32 random bytes each: 256 bits
    set_ctx(alpha.tenant_id, alpha.owner_id)
    numbers = {row["id"]: row["invoice_number"] for row in
               (one("SELECT id, invoice_number FROM bill WHERE id = %s", [bill]) for bill in (first_bill, second_bill))}
    stored = {bytes(one("SELECT token_hash FROM bill_share_link WHERE token_hash = sha256(%s::bytea)", [token.encode()])["token_hash"])
              for token in tokens}
    assert len(stored) == 3 and not any(token.encode() in value for value in stored for token in tokens)
    anyone = Client()
    first, second = text_of(anyone.get(path_of(urls[0]))), text_of(anyone.get(path_of(urls[2])))
    assert numbers[first_bill] in first and numbers[second_bill] not in first and numbers[second_bill] in second
    # A link is for reading one PDF: no other method, no ID in place of the token, no path below it.
    assert anyone.post(path_of(urls[0])).status_code == 405
    for guess in (str(first_bill), tokens[0][:-1], tokens[0] + "A", tokens[0].lower()):
        wrong = anyone.get(f"/api/v1/shared-bills/{guess}")
        assert (wrong.status_code, wrong.json()) == (404, {"code": "NOT_FOUND", "message": "Not found."}), guess
    assert anyone.get(path_of(urls[0]) + "/json").status_code == 404
    assert anyone.get(path_of(urls[0]), HTTP_ACCEPT="application/json")["Content-Type"] == "application/pdf"
    # Revoking the first bill's links leaves the other bill's link alone.
    assert cashier.delete(f"/api/v1/staff/bills/{first_bill}/share-links").json() == {"revoked": 2}
    assert [anyone.get(path_of(url)).status_code for url in urls] == [404, 404, 200]
    assert cashier.delete(f"/api/v1/staff/bills/{first_bill}/share-links").json() == {"revoked": 0}


def test_nothing_of_a_bill_or_a_share_token_reaches_the_log_from_the_new_routes(alpha, caplog):
    """Void, credit note, close-empty, the three PDF routes, the guest's bill and the share links,
    at INFO: no reason, amount, number, name or token in any record, message or attached field."""
    import re
    caplog.set_level(logging.INFO)
    billing.enable_billing(alpha)
    owner = member(alpha, "MANAGER", "meera")[1]
    order, first = billing.billed_visit(alpha)
    guest = guest_at(alpha)
    assert post(owner, f"/api/v1/staff/bills/{first}/void", {"reason": "Guest disputed the starter"}).status_code == 200
    bill_id = billing.issue(alpha, order["visit_id"])
    set_ctx(alpha.tenant_id, alpha.owner_id)
    number = one("SELECT invoice_number FROM bill WHERE id = %s", [bill_id])["invoice_number"]
    assert guest.get("/api/v1/bill").status_code == 200 and guest.get("/api/v1/bill/pdf").status_code == 200
    assert guest.get("/api/v1/bill/pdf?template=LETTER").status_code == 422
    assert owner.get(f"/api/v1/staff/bills/{bill_id}/pdf?template=A4").status_code == 200
    token = path_of(link_for(owner, bill_id).json()["url"]).rsplit("/", 1)[1]
    anyone = Client()
    assert anyone.get(f"/api/v1/shared-bills/{token}?template=A4").status_code == 200
    assert anyone.get(f"/api/v1/shared-bills/{token}?template=LETTER").status_code == 422      # an error line with the real path
    assert anyone.get(f"/api/v1/shared-bills/{token}x").status_code == 404
    assert owner.delete(f"/api/v1/staff/bills/{bill_id}/share-links").status_code == 200
    assert anyone.get(f"/api/v1/shared-bills/{token}").status_code == 404
    billing.pay(alpha, bill_id)
    credit = {"reason": "Kitchen sent the wrong dish", "refunds": [{"method": "OTHER", "amount_paise": TOTAL, "reference": "Voucher 7781"}]}
    assert post(owner, f"/api/v1/staff/bills/{bill_id}/credit-note", credit, HTTP_IDEMPOTENCY_KEY="log-credit-0001").status_code == 201
    assert post(owner, f"/api/v1/staff/visits/{order['visit_id']}/close-empty", {}).status_code == 200
    # Every record as the configured handlers write it: the JSON line carries every attached field.
    logged = "\n".join(formatter.format(record) for record in caplog.records
                       for formatter in (logs.JsonFormatter(), logs.TextFormatter("%(levelname)s %(name)s %(message)s")))
    # The lines are there: the access line (its route pattern is redacted too) and Django's own error line.
    assert '"route":"api/v1/shared-bills/[redacted]"' in logged
    assert "Unprocessable Content: /api/v1/shared-bills/[redacted]" in logged
    assert "<uuid:bill_id>/void" in logged and "<uuid:bill_id>/credit-note" in logged and "api/v1/bill/pdf" in logged
    logged = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{32}", "<id>", logged)
    for secret in (token, token[:20], "disputed", "wrong dish", "Voucher", "7781", number, str(TOTAL), billing.GSTIN,
                   "Smoke Foods", "12 MG Road", "Biryani", "LETTER"):
        assert secret not in logged, secret
