"""Payments recorded by staff, tips, and the table closing exactly when the bill is paid."""
import pytest
from django.db import transaction
from django.test import Client

from api import staff
from api.db import all_rows, execute, one
from tests import billing
from tests.factory import (event_types, make_table, member, post, scan, scan_and_order, set_ctx, sibling_outlet,
                           staff_client)

TOTAL = billing.BASE["total_paise"]   # 628.00


def pay(client, bill_id, tenders, key="pay-key-0001", **extra):
    return post(client, f"/api/v1/staff/bills/{bill_id}/payments", {"tenders": tenders, **extra},
                HTTP_IDEMPOTENCY_KEY=key)


def reverse(client, payment_id, key="reverse-key-0001", **body):
    return post(client, f"/api/v1/staff/payments/{payment_id}/reverse", body, HTTP_IDEMPOTENCY_KEY=key)


def tender(method, amount, reference=""):
    return {"method": method, "amount_paise": amount, "reference": reference}


def ready(r, **settings):
    """An outlet that bills from DineBridge with one issued bill of 628.00. Returns (order, bill_id)."""
    billing.enable_billing(r, **settings)
    return billing.billed_visit(r)


def test_a_split_payment_settles_the_bill_and_closes_the_table_once(alpha):
    order, bill_id = ready(alpha)
    watcher = Client()
    scan(watcher, alpha)   # a second phone at the table, signed out with the first when the visit closes
    _, cashier = member(alpha, "CASHIER", "kiran")
    paid = pay(cashier, bill_id, [tender("UPI_OFFLINE", 30000, "UPI 4417"), tender("CASH", 32800)])
    assert paid.status_code == 201, paid.content
    body = paid.json()
    assert (body["bill"]["status"], body["bill"]["paid_paise"], body["bill"]["due_paise"], body["visit_closed"]) == (
        "PAID", TOTAL, 0, True)
    assert [(entry["method"], entry["amount_paise"], entry["reference"]) for entry in body["bill"]["payments"]] == [
        ("UPI_OFFLINE", 30000, "UPI 4417"), ("CASH", 32800, "")]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [order["visit_id"]])["status"] == "CLOSED"
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert one("SELECT count(*) AS n FROM browser_access WHERE revoked_at IS NULL")["n"] == 0
    assert one("SELECT count(*) AS n FROM closure_record")["n"] == 0   # nobody typed a total: the total is the bill's
    assert event_types(alpha)[-3:] == ["payment.recorded", "bill.paid", "visit.closed"]
    payload = one("SELECT payload FROM domain_event WHERE event_type = 'payment.recorded'")["payload"]
    assert (payload["paid_paise"], payload["due_paise"], len(payload["payment_ids"])) == (TOTAL, 0, 2)
    assert {row["action"] for row in all_rows("SELECT action FROM audit_event")} >= {"payment.recorded", "visit.closed"}
    billing.flush_constraints()
    # A retry of the same request writes nothing and closes nothing a second time.
    again = pay(cashier, bill_id, [tender("UPI_OFFLINE", 30000, "UPI 4417"), tender("CASH", 32800)])
    assert again.status_code == 200 and again.json()["bill"]["paid_paise"] == TOTAL
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM payment")["n"] == 2
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert pay(cashier, bill_id, [tender("CASH", 100)], key="pay-key-0002").json()["code"] == "BILL_NOT_ISSUED"
    assert watcher.get("/api/v1/table").status_code == 401


def test_a_part_payment_leaves_the_bill_open_and_an_overpayment_is_refused(alpha):
    order, bill_id = ready(alpha)
    owner = staff_client(alpha.owner_email)
    part = pay(owner, bill_id, [tender("CARD_OFFLINE", 20000, "slip 0042")])
    assert part.status_code == 201
    assert (part.json()["bill"]["status"], part.json()["bill"]["due_paise"], part.json()["visit_closed"]) == (
        "ISSUED", TOTAL - 20000, False)
    over = pay(owner, bill_id, [tender("CASH", 40000), tender("UPI_OFFLINE", 2801)], key="pay-key-0002")
    assert (over.status_code, over.json()["code"], over.json()["details"]) == (409, "OVERPAYMENT", {"due_paise": 42800})
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM payment")["n"] == 1   # none of the refused request's tenders was kept
    rest = pay(owner, bill_id, [tender("CASH", 42800)], key="pay-key-0003")
    assert rest.status_code == 201 and rest.json()["bill"]["status"] == "PAID"


def test_what_a_payment_request_must_carry(alpha):
    order, bill_id = ready(alpha)
    owner = staff_client(alpha.owner_email)
    url = f"/api/v1/staff/bills/{bill_id}/payments"
    assert post(owner, url, {"tenders": [tender("CASH", 100)]}).json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    for tenders in ([], [tender("CASH", 0)], [tender("CASH", -5)], [tender("OTHER", 100)], [tender("CHEQUE", 100)],
                    [tender("CASH", 1)] * 11):
        assert pay(owner, bill_id, tenders).status_code == 400, tenders
    assert pay(owner, bill_id, [tender("OTHER", 100, "Sodexo voucher")]).status_code == 201
    for role, name in (("WAITER", "ravi"), ("KITCHEN", "kavya")):
        assert pay(member(alpha, role, name)[1], bill_id, [tender("CASH", 100)], key=f"{name}-key-1").status_code == 403
    # The same key cannot pay another bill.
    _, qr_raw = make_table(alpha, "T2")
    _, other_bill = billing.billed_visit(alpha, qr_raw=qr_raw, key="second-table")
    clash = pay(owner, other_bill, [tender("CASH", 100)])
    assert (clash.status_code, clash.json()["code"]) == (409, "IDEMPOTENCY_CONFLICT")


def two_servers(r):
    """A visit whose two units were served by two people, in checkout with its bill issued.
    Returns (bill_id, first server's id, second server's id)."""
    billing.enable_billing(r)
    order = scan_and_order(Client(), r)
    line_id = order["lines"][0]["id"]
    waiter_id, _ = member(r, "WAITER", "ravi")
    set_ctx(r.tenant_id, r.owner_id)
    staff.progress_line(line_id, r.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(line_id, r.owner_id, "READY", 2, 2, "")
    staff.progress_line(line_id, waiter_id, "SERVED", 1, 3, "")
    staff.progress_line(line_id, r.owner_id, "SERVED", 1, 4, "")
    staff.start_checkout(order["visit_id"], r.owner_id)
    return billing.issue(r, order["visit_id"]), waiter_id, r.owner_id


def shares(bill_id):
    return [(row["staff_user_id"], row["amount_paise"], row["basis"]) for row in all_rows(
        """SELECT s.staff_user_id, s.amount_paise, s.basis FROM tip_share s JOIN tip t ON t.id = s.tip_id
           WHERE t.bill_id = %s ORDER BY t.recorded_at, t.id, s.amount_paise DESC""", [bill_id])]


def test_a_tip_is_shared_by_the_people_who_served_and_never_touches_the_bill(alpha):
    bill_id, waiter_id, owner_id = two_servers(alpha)
    owner = staff_client(alpha.owner_email)
    paid = pay(owner, bill_id, [tender("CASH", TOTAL)], tip={"amount_paise": 5001})
    assert paid.status_code == 201, paid.content
    body = paid.json()
    assert (body["bill"]["total_paise"], body["bill"]["paid_paise"]) == (TOTAL, TOTAL)   # the tip is not in either
    assert [(tip["amount_paise"], tip["method"], tip["reversed"]) for tip in body["tips"]] == [(5001, "CASH", False)]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    # One unit each: the odd paisa goes to whoever served first.
    assert shares(bill_id) == [(waiter_id, 2501, "SERVED_UNITS"), (owner_id, 2500, "SERVED_UNITS")]
    assert one("SELECT payment_id IS NOT NULL AS with_tender FROM tip")["with_tender"] is True
    assert "tip.recorded" in event_types(alpha)
    billing.flush_constraints()
    # Afterwards, the same day, for one named person.
    later = post(owner, f"/api/v1/staff/bills/{bill_id}/tips",
                 {"amount_paise": 2000, "method": "UPI_OFFLINE", "staff_user_id": str(waiter_id)},
                 HTTP_IDEMPOTENCY_KEY="tip-key-0001")
    assert later.status_code == 201 and len(later.json()["tips"]) == 2
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert len(shares(bill_id)) == 3 and (waiter_id, 2000, "MANUAL") in shares(bill_id)
    stranger = post(owner, f"/api/v1/staff/bills/{bill_id}/tips",
                    {"amount_paise": 2000, "method": "CASH", "staff_user_id": "6f1f4c0e-0000-4000-8000-000000000000"},
                    HTTP_IDEMPOTENCY_KEY="tip-key-0002")
    assert (stranger.status_code, stranger.json()["code"]) == (422, "INVALID_STAFF")
    assert one("SELECT count(*) AS n FROM closure_record")["n"] == 0


def test_tips_follow_the_outlets_setting_and_the_business_day(alpha):
    order, bill_id = ready(alpha)
    owner = staff_client(alpha.owner_email)
    tip_url = f"/api/v1/staff/bills/{bill_id}/tips"
    body = {"amount_paise": 1000, "method": "CASH"}
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet_billing_settings SET tip_enabled = false WHERE outlet_id = %s", [alpha.outlet_id])
    off = post(owner, tip_url, body, HTTP_IDEMPOTENCY_KEY="tip-key-0001")
    assert (off.status_code, off.json()["code"]) == (409, "TIPS_DISABLED")
    with_payment = pay(owner, bill_id, [tender("CASH", 100)], tip={"amount_paise": 1000})
    assert with_payment.json()["code"] == "TIPS_DISABLED"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM payment")["n"] == 0   # the tender of the refused request was not kept
    # The business day has moved on (the day now starts a second before midnight, so "today" is yesterday).
    execute("UPDATE outlet_billing_settings SET tip_enabled = true, day_start = '23:59:59' WHERE outlet_id = %s",
            [alpha.outlet_id])
    closed = post(owner, tip_url, body, HTTP_IDEMPOTENCY_KEY="tip-key-0002")
    assert (closed.status_code, closed.json()["code"]) == (409, "TIP_WINDOW_CLOSED")
    assert post(member(alpha, "WAITER", "ravi")[1], tip_url, body, HTTP_IDEMPOTENCY_KEY="tip-key-0003").status_code == 403


def test_a_wrong_tender_on_an_open_bill_is_reversed_by_a_manager(alpha):
    order, bill_id = ready(alpha)
    _, cashier = member(alpha, "CASHIER", "kiran")
    _, manager = member(alpha, "MANAGER", "meera")
    paid = pay(cashier, bill_id, [tender("CARD_OFFLINE", 20000, "slip 0042")], tip={"amount_paise": 1000})
    payment_id = paid.json()["bill"]["payments"][0]["id"]
    assert reverse(cashier, payment_id, reason="Wrong amount").status_code == 403
    assert reverse(manager, payment_id).json()["code"] == "REASON_REQUIRED"
    done = reverse(manager, payment_id, reason="Wrong amount keyed in")
    assert done.status_code == 201, done.content
    bill = done.json()["bill"]
    assert (bill["status"], bill["paid_paise"], bill["due_paise"]) == ("ISSUED", 0, TOTAL)
    # Inside one test every row has the same timestamp, so compare without relying on the order.
    assert sorted(((entry["amount_paise"], entry["reversed"], entry["reverses_payment_id"]) for entry in bill["payments"]),
                  reverse=True) == [(20000, True, None), (-20000, False, payment_id)]
    assert sorted(((tip["amount_paise"], tip["reversed"]) for tip in done.json()["tips"]), reverse=True) == [
        (1000, True), (-1000, False)]
    reversal_id = next(entry["id"] for entry in bill["payments"] if entry["amount_paise"] < 0)
    assert reverse(manager, payment_id, reason="Again", key="reverse-key-0002").json()["code"] == "ALREADY_REVERSED"
    assert reverse(manager, reversal_id, reason="Undo the undo", key="reverse-key-0003").json()["code"] == "ALREADY_REVERSED"
    assert reverse(manager, payment_id, reason="Wrong amount keyed in").status_code == 200   # the retry
    set_ctx(alpha.tenant_id, alpha.owner_id)
    audit = one("SELECT reason, before_state FROM audit_event WHERE action = 'payment.reversed'")
    assert audit == {"reason": "Wrong amount keyed in", "before_state": {"method": "CARD_OFFLINE", "amount_paise": 20000}}
    assert one("SELECT payload FROM domain_event WHERE event_type = 'payment.reversed'")["payload"]["due_paise"] == TOTAL
    billing.flush_constraints()


def test_on_a_paid_bill_a_tender_is_corrected_only_together_with_its_replacement(alpha):
    order, bill_id = ready(alpha)
    owner = staff_client(alpha.owner_email)
    paid = pay(owner, bill_id, [tender("CASH", TOTAL)], tip={"amount_paise": 3000})
    payment_id = paid.json()["bill"]["payments"][0]["id"]
    alone = reverse(owner, payment_id, reason="It was a card")
    assert (alone.status_code, alone.json()["code"]) == (409, "REPLACEMENT_REQUIRED")
    fixed = reverse(owner, payment_id, reason="It was a card", replacement={"method": "CARD_OFFLINE", "reference": "slip 77"})
    assert fixed.status_code == 201, fixed.content
    bill = fixed.json()["bill"]
    assert (bill["status"], bill["paid_paise"], fixed.json()["visit_closed"]) == ("PAID", TOTAL, True)
    assert sorted((entry["method"], entry["amount_paise"]) for entry in bill["payments"]) == [
        ("CARD_OFFLINE", TOTAL), ("CASH", -TOTAL), ("CASH", TOTAL)]
    # The tip moved with the tender: cancelled on the cash, recorded again on the card, same people.
    assert sorted((tip["method"], tip["amount_paise"]) for tip in fixed.json()["tips"]) == [
        ("CARD_OFFLINE", 3000), ("CASH", -3000), ("CASH", 3000)]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT coalesce(sum(amount_paise), 0)::bigint AS net FROM tip_share")["net"] == 3000
    billing.flush_constraints()


# --- exactly once ---------------------------------------------------------------------------------

def test_a_key_answers_for_one_request_only_the_same_again_or_a_refusal(alpha):
    """The same key with the same body is the same request: 200, and nothing is written again.
    The same key with anything else in the body is refused, so that a request that differs from
    the first attempt is never answered as if it had been recorded."""
    order, bill_id = ready(alpha)
    owner = staff_client(alpha.owner_email)
    waiter_id, _ = member(alpha, "WAITER", "ravi")
    card = tender("CARD_OFFLINE", 20000, "slip 0042")
    first = pay(owner, bill_id, [card], tip={"amount_paise": 1000, "staff_user_id": str(waiter_id)})
    assert first.status_code == 201, first.content
    payment_id = first.json()["bill"]["payments"][0]["id"]
    again = pay(owner, bill_id, [card], tip={"amount_paise": 1000, "staff_user_id": str(waiter_id)})
    assert again.status_code == 200
    assert [entry["id"] for entry in again.json()["bill"]["payments"]] == [payment_id]   # the same row
    for tenders, extra in (([tender("CARD_OFFLINE", 30000, "slip 0042")], {"tip": {"amount_paise": 1000, "staff_user_id": str(waiter_id)}}),
                           ([tender("UPI_OFFLINE", 20000, "slip 0042")], {"tip": {"amount_paise": 1000, "staff_user_id": str(waiter_id)}}),
                           ([tender("CARD_OFFLINE", 20000, "slip 0043")], {"tip": {"amount_paise": 1000, "staff_user_id": str(waiter_id)}}),
                           ([card, tender("CASH", 100)], {"tip": {"amount_paise": 1000, "staff_user_id": str(waiter_id)}}),
                           ([card], {}),                                                  # without the tip
                           ([card], {"tip": {"amount_paise": 2000, "staff_user_id": str(waiter_id)}}),
                           ([card], {"tip": {"amount_paise": 1000}})):                    # the tip for other people
        clash = pay(owner, bill_id, tenders, **extra)
        assert (clash.status_code, clash.json()["code"]) == (409, "IDEMPOTENCY_CONFLICT"), (tenders, extra)
    tip_url = f"/api/v1/staff/bills/{bill_id}/tips"
    tip = {"amount_paise": 500, "method": "CASH", "staff_user_id": str(waiter_id)}
    assert post(owner, tip_url, tip, HTTP_IDEMPOTENCY_KEY="tip-key-0001").status_code == 201
    assert post(owner, tip_url, tip, HTTP_IDEMPOTENCY_KEY="tip-key-0001").status_code == 200
    assert post(owner, tip_url, {**tip, "amount_paise": 600}, HTTP_IDEMPOTENCY_KEY="tip-key-0001").json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert post(owner, tip_url, tip, HTTP_IDEMPOTENCY_KEY="pay-key-0001").json()["code"] == "IDEMPOTENCY_CONFLICT"   # the payment's key
    assert reverse(owner, payment_id, reason="Wrong slip").status_code == 201
    assert reverse(owner, payment_id, reason="Wrong slip").status_code == 200
    assert reverse(owner, payment_id, reason="Another story").json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert reverse(owner, payment_id, key="pay-key-0001", reason="Wrong slip").json()["code"] == "IDEMPOTENCY_CONFLICT"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert [(row["amount_paise"], row["idempotency_key"]) for row in all_rows(
        "SELECT amount_paise, idempotency_key FROM payment ORDER BY amount_paise DESC")] == [
        (20000, "pay-key-0001"), (-20000, "reverse-key-0001")]
    # 1000 with the tender (reversed with it) and 500 on its own: three rows, and 500 stands.
    assert one("SELECT count(*) AS n, sum(amount_paise)::bigint AS net FROM tip") == {"n": 3, "net": 500}
    billing.flush_constraints()


def test_the_paying_request_is_all_or_nothing(alpha, monkeypatch):
    """PAID and CLOSED happen in the transaction of the payment that reaches the total. If closing
    the table fails, the money is not recorded either: no bill is ever paid with its table open."""
    from api.billing import service
    from api.billing.payments import PaymentService
    order, bill_id = ready(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)

    def state():
        return one("""SELECT (SELECT status FROM bill WHERE id = %s) AS bill,
                             (SELECT status FROM dining_visit WHERE id = %s) AS visit,
                             (SELECT count(*) FROM payment) AS payments, (SELECT count(*) FROM tip) AS tips,
                             (SELECT next_visit_number FROM dining_table WHERE id = %s) AS generation,
                             (SELECT count(*) FROM domain_event WHERE event_type LIKE 'payment.%%'
                                 OR event_type IN ('bill.paid', 'visit.closed')) AS events""",
                   [bill_id, order["visit_id"], alpha.table_id])

    before = state()
    assert (before["bill"], before["visit"], before["payments"]) == ("ISSUED", "CHECKOUT", 0)

    def fail(*args, **kwargs):
        raise OSError("the table could not be closed")

    monkeypatch.setattr(service, "close_visit", fail)
    with pytest.raises(OSError):
        PaymentService.record(bill_id, [tender("CASH", TOTAL)], {"amount_paise": 1000}, alpha.owner_id, "pay-key-0001")
    assert state() == before
    monkeypatch.undo()
    PaymentService.record(bill_id, [tender("CASH", TOTAL)], {"amount_paise": 1000}, alpha.owner_id, "pay-key-0001")
    after = state()
    assert (after["bill"], after["visit"], after["payments"], after["tips"], after["generation"]) == (
        "PAID", "CLOSED", 1, 1, before["generation"] + 1)
    billing.flush_constraints()


def test_the_designs_split_payment_of_bill_d_closes_the_table(alpha):
    """Section 6: bill D, 2,577.00. The guest pays 1,500.00 by UPI and hands over 1,100 in cash:
    the request carries the 1,077.00 applied to the bill; the 23.00 of change is nobody's row."""
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet_billing_settings SET default_tax_category_id = %s WHERE outlet_id = %s",
            [billing.category(alpha, "GST18"), alpha.outlet_id])
    table = billing.table_of(alpha, [("Tasting Plate", 2, 65000), ("Risotto", 1, 32500), ("Mocktail", 2, 18000)])
    owner = staff_client(alpha.owner_email)
    assert post(owner, f"/api/v1/staff/visits/{table['visit_id']}/adjustments", {"kind": "SERVICE_CHARGE"}).status_code == 201
    issued = post(owner, f"/api/v1/staff/visits/{table['visit_id']}/bill", {"expected_total_paise": 257700})
    assert issued.status_code == 201, issued.content
    bill_id = issued.json()["bill"]["id"]
    over = pay(owner, bill_id, [tender("UPI_OFFLINE", 150000, "UPI 8841"), tender("CASH", 110000)], key="pay-key-over")
    assert (over.status_code, over.json()["code"], over.json()["details"]) == (409, "OVERPAYMENT", {"due_paise": 257700})
    paid = pay(owner, bill_id, [tender("UPI_OFFLINE", 150000, "UPI 8841"), tender("CASH", 107700)], tip={"amount_paise": 2300})
    assert paid.status_code == 201, paid.content
    bill = paid.json()["bill"]
    assert (bill["status"], bill["paid_paise"], bill["due_paise"], paid.json()["visit_closed"]) == ("PAID", 257700, 0, True)
    # The tip of 23.00 is in no figure of the bill.
    assert (bill["taxable_paise"], bill["cgst_paise"], bill["sgst_paise"], bill["round_off_paise"], bill["total_paise"]) == (
        218350, 19652, 19652, 46, 257700)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT sum(amount_paise)::bigint AS paid FROM payment")["paid"] == 257700
    assert one("SELECT amount_paise FROM tip")["amount_paise"] == 2300
    assert one("SELECT status FROM dining_visit WHERE id = %s", [table["visit_id"]])["status"] == "CLOSED"
    billing.flush_constraints()


# --- what payments never do -----------------------------------------------------------------------

def content(bill_id):
    """Everything of a bill that was written at issue: its row without the state columns, and its
    lines, tax groups and adjustments."""
    from api.billing import integrity, service
    loaded = service.load_bill(bill_id)
    return ({column: value for column, value in loaded["bill"].items() if column not in integrity.STATE_COLUMNS},
            loaded["lines"], loaded["groups"], loaded["adjustments"])


def test_payments_tips_and_reversals_leave_the_issued_bill_exactly_as_it_was(alpha):
    from api.billing import integrity, service
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000, cashier_discount_limit_bp=1000)
    order = billing.served_visit(alpha)
    owner = staff_client(alpha.owner_email)
    for body in ({"kind": "SERVICE_CHARGE"}, {"kind": "BILL_DISCOUNT", "method": "PERCENT", "value_bp": 1000, "reason": "Regular guest"}):
        assert post(owner, f"/api/v1/staff/visits/{order['visit_id']}/adjustments", body).status_code == 201
    bill_id = billing.issue(alpha, order["visit_id"])   # 622.00, as in the estimate test
    set_ctx(alpha.tenant_id, alpha.owner_id)
    issued = content(bill_id)
    assert issued[0]["total_paise"] == 62200 and len(issued[3]) == 2
    first = pay(owner, bill_id, [tender("CARD_OFFLINE", 20000, "slip 1")], tip={"amount_paise": 5000}).json()
    assert reverse(owner, first["bill"]["payments"][0]["id"], reason="Wrong amount").status_code == 201
    assert pay(owner, bill_id, [tender("CASH", 62200)], key="pay-key-0002", tip={"amount_paise": 7000}).json()["bill"]["status"] == "PAID"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    cash = one("SELECT id FROM payment WHERE method = 'CASH'")
    assert reverse(owner, cash["id"], key="reverse-key-0002", reason="It was UPI",
                   replacement={"method": "UPI_OFFLINE", "reference": "UPI 1"}).status_code == 201
    assert post(owner, f"/api/v1/staff/bills/{bill_id}/tips", {"amount_paise": 900, "method": "CASH"},
                HTTP_IDEMPOTENCY_KEY="tip-key-0001").status_code == 201
    # A paid bill takes no adjustment, no second issue and no further payment.
    refused = post(owner, f"/api/v1/staff/visits/{order['visit_id']}/adjustments", {"kind": "SERVICE_CHARGE"})
    assert refused.status_code == 409
    assert post(owner, f"/api/v1/staff/visits/{order['visit_id']}/bill", {"expected_total_paise": 62200}).status_code == 409
    assert pay(owner, bill_id, [tender("CASH", 100)], key="pay-key-0003").json()["code"] == "BILL_NOT_ISSUED"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert content(bill_id) == issued
    assert integrity.problems(service.load_bill(bill_id)) == []
    row = one("SELECT status, total_paise, taxable_paise, (SELECT count(*) FROM bill) AS bills FROM bill WHERE id = %s", [bill_id])
    assert row == {"status": "PAID", "total_paise": 62200, "taxable_paise": issued[0]["taxable_paise"], "bills": 1}
    # 5000 reversed with its tender, 7000 moved to the replacement, 900 on its own.
    assert one("SELECT sum(amount_paise)::bigint AS net FROM tip")["net"] == 7900
    assert one("SELECT sum(amount_paise)::bigint AS net FROM payment")["net"] == 62200
    billing.flush_constraints()


def test_complete_billing_is_for_outlets_that_bill_elsewhere(alpha, beta):
    """The external-bill flow closes the tables of an outlet in EXTERNAL mode exactly as before,
    and is refused for an outlet that bills from DineBridge: its tables close only by a paid bill."""
    external = {"external_bill_ref": "POS-1042", "external_total_paise": 62800, "payment_method_label": "Cash"}
    order = billing.served_visit(alpha)                 # no legal profile: EXTERNAL, as every outlet starts
    closed = post(staff_client(alpha.owner_email), f"/api/v1/staff/visits/{order['visit_id']}/complete-billing", external)
    assert closed.status_code == 201, closed.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [order["visit_id"]])["status"] == "CLOSED"
    assert one("SELECT count(*) AS n FROM closure_record")["n"] == 1 and one("SELECT count(*) AS n FROM bill")["n"] == 0
    billing.flush_constraints()
    billing.enable_billing(beta)
    theirs = billing.served_visit(beta)
    owner = staff_client(beta.owner_email)
    refused = post(owner, f"/api/v1/staff/visits/{theirs['visit_id']}/complete-billing", external)
    assert (refused.status_code, refused.json()["code"]) == (409, "BILLING_MODE_DINEBRIDGE")
    bill_id = billing.issue(beta, theirs["visit_id"])
    refused = post(owner, f"/api/v1/staff/visits/{theirs['visit_id']}/complete-billing", external)
    assert (refused.status_code, refused.json()["code"]) == (409, "BILLING_MODE_DINEBRIDGE")
    set_ctx(beta.tenant_id, beta.owner_id)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [theirs["visit_id"]])["status"] == "CHECKOUT"
    assert one("SELECT count(*) AS n FROM closure_record")["n"] == 0
    assert pay(owner, bill_id, [tender("CASH", TOTAL)]).json()["visit_closed"] is True


# --- who may reach the money ----------------------------------------------------------------------

def test_a_manager_of_another_outlet_is_refused_on_every_billing_route(alpha):
    """The route sweep proves this for another tenant. This is the other outlet of the same tenant."""
    order, bill_id = ready(alpha, service_charge_enabled=True, service_charge_bp=1000)
    owner = staff_client(alpha.owner_email)
    payment_id = pay(owner, bill_id, [tender("CASH", 10000)]).json()["bill"]["payments"][0]["id"]
    _, qr_raw = make_table(alpha, "T2")   # a second table, still ordering, with an adjustment to aim at
    open_visit = scan_and_order(Client(), alpha, key="second-table", qr_raw=qr_raw)["visit_id"]
    adjustment_id = post(owner, f"/api/v1/staff/visits/{open_visit}/adjustments",
                         {"kind": "SERVICE_CHARGE"}).json()["adjustments"][0]["id"]
    _, elsewhere = member(sibling_outlet(alpha), "MANAGER", "asha")
    outlet, visit, bill = f"/api/v1/staff/outlets/{alpha.outlet_id}", f"/api/v1/staff/visits/{order['visit_id']}", f"/api/v1/staff/bills/{bill_id}"
    routes = [("get", f"{outlet}/legal-profile"), ("put", f"{outlet}/legal-profile"),
              ("post", f"{outlet}/legal-profile/preview"),
              ("get", f"{outlet}/billing-settings"), ("patch", f"{outlet}/billing-settings"),
              ("post", f"{outlet}/tax-categories"), ("patch", f"/api/v1/staff/tax-categories/{billing.category(alpha)}"),
              ("get", f"{visit}/bill"), ("post", f"{visit}/bill"), ("post", f"{visit}/adjustments"),
              ("delete", f"/api/v1/staff/adjustments/{adjustment_id}"),
              ("get", f"{outlet}/bills"), ("get", bill), ("post", f"{bill}/payments"), ("post", f"{bill}/tips"),
              ("post", f"/api/v1/staff/payments/{payment_id}/reverse")]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    before = one("""SELECT (SELECT count(*) FROM payment) AS payments, (SELECT count(*) FROM tip) AS tips,
                           (SELECT count(*) FROM audit_event) AS audits, (SELECT count(*) FROM domain_event) AS events""")
    assert len(routes) == 16   # every route and method combination of the billing tasks so far
    for method, path in routes:
        response = (elsewhere.get(path) if method == "get" else
                    getattr(elsewhere, method)(path, data="{}", content_type="application/json", HTTP_IDEMPOTENCY_KEY="elsewhere-key"))
        assert (response.status_code, response.json()["code"]) == (403, "FORBIDDEN"), (method, path)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("""SELECT (SELECT count(*) FROM payment) AS payments, (SELECT count(*) FROM tip) AS tips,
                         (SELECT count(*) FROM audit_event) AS audits, (SELECT count(*) FROM domain_event) AS events""") == before


def test_a_context_without_a_staff_member_writes_nothing_through_the_billing_services(alpha):
    """Calls the services directly, as a guest route with a forgotten check would: the context has
    the tenant and nobody signed in. Row-level security refuses every write."""
    from api.billing import service
    from api.billing.payments import PaymentService
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000)
    order = billing.served_visit(alpha)
    _, qr_raw = make_table(alpha, "T2")
    _, bill_id = billing.billed_visit(alpha, qr_raw=qr_raw, key="second-table")

    def counts():
        set_ctx(alpha.tenant_id, alpha.owner_id)
        return one("""SELECT (SELECT count(*) FROM bill) AS bills, (SELECT count(*) FROM payment) AS payments,
                             (SELECT count(*) FROM tip) AS tips, (SELECT count(*) FROM visit_adjustment) AS adjustments,
                             (SELECT sum(next_serial) FROM invoice_series) AS serials,
                             (SELECT count(*) FROM bill WHERE status <> 'ISSUED') AS moved""")

    before = counts()
    attempts = (
        lambda: service.issue(order["visit_id"], alpha.owner_id, TOTAL),
        lambda: service.add_adjustment(order["visit_id"], alpha.owner_id, frozenset({"OWNER"}), {"kind": "SERVICE_CHARGE"}),
        lambda: PaymentService.record(bill_id, [tender("CASH", TOTAL)], None, alpha.owner_id, "guest-key-0001"),
        lambda: PaymentService.tip(bill_id, 1000, "CASH", alpha.owner_id, alpha.owner_id, "guest-key-0002"),
    )
    for attempt in attempts:
        set_ctx(alpha.tenant_id)   # a guest of this very restaurant
        with pytest.raises(Exception), transaction.atomic():
            attempt()
        assert counts() == before
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM bill")["n"] == 1      # reading the tenant's bills is all it can do
    assert execute("UPDATE bill SET status = 'PAID', paid_at = now() WHERE id = %s", [bill_id]) == 0


def test_nothing_of_a_bill_reaches_the_log(raw_outlet, caplog):
    """A whole evening at INFO, the production level: the profile, a bill with buyer details, a
    refused payment, a payment with a tip, a reversal. No GSTIN, name, address, amount, reference
    or reason is in any record: neither in its message nor in the fields attached to it."""
    import json
    import logging
    import re
    alpha = raw_outlet
    caplog.set_level(logging.INFO)
    owner = staff_client(alpha.owner_email)
    profile = {"registration_type": "REGULAR", "legal_name": "Smoke Foods Private Limited", "trade_name": "Smoke Kitchen",
               "gstin": billing.GSTIN, "fssai_number": billing.FSSAI, "address_line1": "12 MG Road", "city": "Bengaluru",
               "state_code": "29", "pincode": "560001"}
    assert owner.put(f"/api/v1/staff/outlets/{alpha.outlet_id}/legal-profile", data=json.dumps(profile),
                     content_type="application/json").status_code == 200
    assert owner.put(f"/api/v1/staff/outlets/{alpha.outlet_id}/legal-profile",
                     data=json.dumps({**profile, "gstin": "29ABCDE1234F1ZX", "expected_version": 1}),
                     content_type="application/json").status_code == 422
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet_billing_settings SET billing_mode = 'DINEBRIDGE', default_tax_category_id = %s WHERE outlet_id = %s",
            [billing.category(alpha), alpha.outlet_id])
    order = billing.served_visit(alpha)
    issued = post(owner, f"/api/v1/staff/visits/{order['visit_id']}/bill", {
        "expected_total_paise": TOTAL, "buyer_name": "Acme Traders", "buyer_gstin": "27AAPFU0939F1ZV",
        "buyer_address": "4 Residency Road"})
    assert issued.status_code == 201, issued.content
    bill_id = issued.json()["bill"]["id"]
    assert pay(owner, bill_id, [tender("CASH", TOTAL + 1)], key="pay-key-over").status_code == 409
    paid = pay(owner, bill_id, [tender("UPI_OFFLINE", 31337, "UPI 4417 7712")], tip={"amount_paise": 4242})
    assert paid.status_code == 201
    assert reverse(owner, paid.json()["bill"]["payments"][0]["id"], reason="Keyed for the wrong table").status_code == 201
    assert owner.get(f"/api/v1/staff/bills/{bill_id}").status_code == 200
    standard = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) - {"exc_text", "stack_info"}
    logged = "\n".join(json.dumps({**{key: value for key, value in record.__dict__.items() if key not in standard},
                                   "message": record.getMessage()}, default=str) for record in caplog.records)
    assert "<uuid:bill_id>/payments" in logged and "Conflict: /api/v1/staff/bills/" in logged   # the lines are there
    # IDs are allowed in a log line; take them out so that their digits cannot look like an amount.
    logged = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{32}", "<id>", logged)
    for secret in (billing.GSTIN, "29ABCDE1234F1ZX", "27AAPFU0939F1ZV", billing.FSSAI, "Smoke Foods", "12 MG Road",
                   "Acme Traders", "Residency Road", str(TOTAL), "31337", "4242", "UPI 4417", "wrong table",
                   issued.json()["bill"]["invoice_number"]):
        assert secret not in logged, secret
