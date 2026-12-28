"""UPI paid straight into the restaurant's account: the guest says so, the till answers."""
from urllib.parse import parse_qs, urlsplit

import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api.billing import service
from api.db import all_rows, execute, one
from api.errors import DomainError
from tests import billing
from tests.factory import login, make_table, member, patch, post, scan, set_ctx

TOTAL = billing.BASE["total_paise"]
UPI = "smoke.kitchen@okhdfcbank"
PAID = "/api/v1/bill/upi-paid"


@pytest.fixture
def table(alpha):
    """An issued bill at an outlet that takes UPI, with a phone at the table: (guest, bill_id)."""
    billing.enable_billing(alpha, upi_id=UPI)
    _, bill_id = billing.billed_visit(alpha)
    return phone(alpha), bill_id


def phone(r, qr_raw=None):
    client = Client()
    scan(client, r, qr_raw)
    return client


def till(r, role="CASHIER", name="kiran"):
    return member(r, role, name)[1]


def claims(client, r):
    return client.get(f"/api/v1/staff/outlets/{r.outlet_id}/tasks").json()["upi_claims"]


def answer(client, bill_id, claim_id, received):
    return post(client, f"/api/v1/staff/bills/{bill_id}/upi-claim", {"claim_id": claim_id, "received": received})


def test_the_owner_sets_the_upi_id_and_a_wrong_one_is_refused(alpha):
    owner = Client()
    login(owner, alpha.owner_email)
    path = f"/api/v1/staff/outlets/{alpha.outlet_id}/billing-settings"
    version = owner.get(path).json()["settings"]["version"]
    for wrong in ("smoke.kitchen", "@okhdfcbank", "smoke kitchen@okhdfcbank", "a@b@c", "x&am=1@upi"):
        assert patch(owner, path, {"upi_id": wrong, "expected_version": version}).status_code == 400, wrong
    saved = patch(owner, path, {"upi_id": f" {UPI} ", "expected_version": version})
    assert saved.status_code == 200 and saved.json()["settings"]["upi_id"] == UPI, saved.content
    cleared = patch(owner, path, {"upi_id": "", "expected_version": saved.json()["settings"]["version"]})
    assert cleared.status_code == 200 and cleared.json()["settings"]["upi_id"] == ""
    assert patch(till(alpha, "MANAGER", "meera"), path, {"upi_id": UPI, "expected_version": 1}).status_code == 403


def test_the_guests_link_names_the_restaurant_the_bill_and_what_is_due(alpha, table):
    guest, bill_id = table
    bill = guest.get("/api/v1/bill").json()
    link = urlsplit(bill["upi"]["link"])
    assert (link.scheme, link.netloc) == ("upi", "pay")
    assert parse_qs(link.query) == {"pa": [UPI], "pn": ["Smoke Kitchen"], "am": ["628.00"], "cu": ["INR"],
                                    "tn": [f"Bill {bill['bill']['invoice_number'].replace('/', '-')}"]}
    assert "+" not in link.query     # UPI apps show a plus sign, not a space
    assert (bill["upi"]["amount_paise"], bill["upi"]["claim"]) == (TOTAL, None)
    billing.pay(alpha, bill_id, 12805)
    assert "am=499.95" in guest.get("/api/v1/bill").json()["upi"]["link"]


def test_nothing_is_offered_without_a_upi_id_or_an_issued_bill(alpha):
    billing.enable_billing(alpha, upi_id=UPI)
    order = billing.served_visit(alpha)
    guest = phone(alpha)
    assert "upi" not in guest.get("/api/v1/bill").json()
    assert post(guest, PAID, {}).json()["code"] == "BILL_NOT_ISSUED"
    billing.issue(alpha, order["visit_id"])
    assert "upi" in guest.get("/api/v1/bill").json()
    billing.enable_billing(alpha, upi_id="")
    assert "upi" not in guest.get("/api/v1/bill").json()
    assert post(guest, PAID, {}).json()["code"] == "UPI_OFF"


def test_a_claim_is_not_money_until_the_till_has_seen_it(alpha, table):
    guest, bill_id = table
    said = post(guest, PAID, {})
    assert said.status_code == 202, said.content
    assert post(phone(alpha), PAID, {}).status_code == 202      # a second phone at the table: the same claim
    here = guest.get("/api/v1/bill").json()
    assert (here["upi"]["claim"], here["bill"]["status"], here["bill"]["paid_paise"]) == ("CHECKING", "ISSUED", 0)

    cashier = till(alpha)
    waiting, = claims(cashier, alpha)
    assert (waiting["table_label"], waiting["amount_paise"], waiting["invoice_number"]) == (
        "T1", TOTAL, here["bill"]["invoice_number"])
    paid = answer(cashier, bill_id, waiting["id"], True)
    assert paid.status_code == 200 and paid.json()["bill"]["status"] == "PAID", paid.content
    assert answer(cashier, bill_id, waiting["id"], True).status_code == 200      # a second tap pays nothing twice
    assert answer(cashier, bill_id, waiting["id"], False).json()["code"] == "ALREADY_ANSWERED"
    assert claims(cashier, alpha) == []
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert all_rows("SELECT method, amount_paise FROM payment WHERE bill_id = %s", [bill_id]) == [
        {"method": "UPI_OFFLINE", "amount_paise": TOTAL}]
    assert one("SELECT status FROM dining_visit")["status"] == "CLOSED"
    after = guest.get("/api/v1/bill").json()
    assert after["bill"]["status"] == "PAID" and "upi" not in after


def test_money_that_did_not_arrive_leaves_the_bill_open_and_the_guest_can_say_it_again(alpha, table):
    guest, bill_id = table
    cashier = till(alpha)
    post(guest, PAID, {})
    refused = answer(cashier, bill_id, claims(cashier, alpha)[0]["id"], False)
    assert refused.status_code == 200 and refused.json()["bill"]["status"] == "ISSUED"
    assert guest.get("/api/v1/bill").json()["upi"]["claim"] == "NOT_FOUND"
    assert post(guest, PAID, {}).status_code == 202
    assert guest.get("/api/v1/bill").json()["upi"]["claim"] == "CHECKING"
    assert len(claims(cashier, alpha)) == 1
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert [row["event_type"] for row in all_rows(
        "SELECT event_type FROM domain_event WHERE event_type LIKE 'payment.upi%%' ORDER BY id")] == [
        "payment.upi_claimed", "payment.upi_not_received", "payment.upi_claimed"]


def test_only_the_till_sees_and_answers_a_claim(alpha, beta, table):
    guest, bill_id = table
    post(guest, PAID, {})
    claim_id = claims(till(alpha), alpha)[0]["id"]
    for role in ("WAITER", "KITCHEN"):
        staff = till(alpha, role, role.lower())
        assert claims(staff, alpha) == []
        assert answer(staff, bill_id, claim_id, True).status_code == 403, role
    assert answer(till(beta, "CASHIER", "omar"), bill_id, claim_id, True).status_code == 403
    assert answer(guest, bill_id, claim_id, True).status_code == 401
    # Not even through a bug: the database lets a guest's request claim, never answer.
    set_ctx(alpha.tenant_id)
    assert execute("UPDATE upi_claim SET received = true, answered_at = now(), answered_by_id = %s", [alpha.owner_id]) == 0
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("DELETE FROM upi_claim")


def test_a_claim_belongs_to_its_own_bill(alpha, table):
    guest, bill_id = table
    _, qr_raw = make_table(alpha, "T2")
    _, other_bill = billing.billed_visit(alpha, qr_raw=qr_raw, key="second-table")
    post(guest, PAID, {})
    cashier = till(alpha)
    claim_id = claims(cashier, alpha)[0]["id"]
    assert answer(cashier, other_bill, claim_id, True).json()["code"] == "UPI_CLAIM_NOT_FOUND"
    assert phone(alpha, qr_raw).get("/api/v1/bill").json()["upi"]["claim"] is None


def test_a_bill_paid_another_way_or_already_claimed(alpha, table):
    guest, bill_id = table
    post(guest, PAID, {})
    cashier = till(alpha)
    claim_id = claims(cashier, alpha)[0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DomainError) as refused:
        service.void_bill(bill_id, alpha.owner_id, "Wrong table charged")
    assert refused.value.code == "PAYMENT_IN_PROGRESS"
    # Part of it is handed over in cash meanwhile: the claimed amount no longer fits, and nothing is recorded.
    billing.pay(alpha, bill_id, 10000)
    assert answer(cashier, bill_id, claim_id, True).json()["code"] == "OVERPAYMENT"
    assert len(claims(cashier, alpha)) == 1
    billing.pay(alpha, bill_id)      # the rest in cash too: there is nothing left to answer
    assert claims(cashier, alpha) == []


def test_saying_it_too_often_is_limited_per_table(alpha, table, frozen_limit_clock):
    guest, _ = table
    assert [post(client, PAID, {}).status_code for client in [guest, phone(alpha)] * 3] == [202] * 5 + [429]
