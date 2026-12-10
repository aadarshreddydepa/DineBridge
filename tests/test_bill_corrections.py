"""Corrections are new rows: void and reissue before payment, a credit note after. And while a
bill is in force, nothing else may change the order it was computed from."""
import pytest
from django.db import transaction
from django.test import Client

from api import lines, staff, visits
from api.billing import integrity, service
from api.db import all_rows, execute, one
from api.errors import DomainError
from tests import billing
from tests.factory import (event_types, make_table, member, order_body, patch, post, scan_and_order, set_ctx,
                           staff_client)

TOTAL = billing.BASE["total_paise"]
BILL = {"external_bill_ref": "POS-118", "external_total_paise": 62800, "payment_method_label": "Cash"}


def void(client, bill_id, reason="Wrong table"):
    return post(client, f"/api/v1/staff/bills/{bill_id}/void", {"reason": reason})


def credit(client, bill_id, refunds, reason="Guest was charged twice", key="credit-key-0001"):
    return post(client, f"/api/v1/staff/bills/{bill_id}/credit-note", {"reason": reason, "refunds": refunds},
                HTTP_IDEMPOTENCY_KEY=key)


def refused(response, code, status=409):
    assert (response.status_code, response.json()["code"]) == (status, code), response.content


def content(bill_id):
    """Everything of a bill that was written at issue: its row without the state columns, and its
    lines, tax groups and adjustments."""
    loaded = service.load_bill(bill_id)
    return ({column: value for column, value in loaded["bill"].items() if column not in integrity.STATE_COLUMNS},
            loaded["lines"], loaded["groups"], loaded["adjustments"])


def test_a_manager_voids_an_unpaid_bill_and_the_reissue_takes_the_next_number(alpha):
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000)
    order, bill_id = billing.billed_visit(alpha)
    visit_id = order["visit_id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    issued = content(bill_id)
    _, cashier = member(alpha, "CASHIER", "kiran")
    manager_id, manager = member(alpha, "MANAGER", "meera")
    refused(void(cashier, bill_id), "FORBIDDEN", 403)
    refused(void(manager, bill_id, reason="  "), "REASON_REQUIRED", 422)
    billing.pay(alpha, bill_id, 10000)
    refused(void(manager, bill_id), "PAYMENTS_RECORDED")             # reverse the money first
    set_ctx(alpha.tenant_id, alpha.owner_id)
    payment_id = one("SELECT id FROM payment")["id"]
    assert post(manager, f"/api/v1/staff/payments/{payment_id}/reverse", {"reason": "Voiding the bill"},
                HTTP_IDEMPOTENCY_KEY="reverse-for-void").status_code == 201
    done = void(manager, bill_id, reason="Guest did not agree to the service charge")
    assert done.status_code == 200, done.content
    assert (done.json()["bill"]["status"], done.json()["bill"]["void_reason"]) == (
        "VOID", "Guest did not agree to the service charge")
    assert void(manager, bill_id).status_code == 200                 # voiding twice changes nothing
    assert void(manager, bill_id, reason="Another reason").json()["bill"]["void_reason"] == (
        "Guest did not agree to the service charge")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"] == "CHECKOUT"
    audit = one("SELECT actor_id, reason, after_state FROM audit_event WHERE action = 'bill.voided'")
    assert (audit["actor_id"], audit["reason"]) == (manager_id, "Guest did not agree to the service charge")
    assert event_types(alpha).count("bill.voided") == 1
    # The void bill is the bill that was issued, to the last column: only its state moved.
    assert content(bill_id) == issued and integrity.problems(service.load_bill(bill_id)) == []
    refused(post(manager, f"/api/v1/staff/bills/{bill_id}/payments", {"tenders": [{"method": "CASH", "amount_paise": 100}]},
                 HTTP_IDEMPOTENCY_KEY="pay-a-void-bill"), "BILL_NOT_ISSUED")
    refused(credit(manager, bill_id, [{"method": "CASH", "amount_paise": TOTAL}]), "BILL_NOT_PAID")

    # The estimate is back, with the visit's adjustments free again; the reissue points at the void bill.
    assert post(cashier, f"/api/v1/staff/visits/{visit_id}/adjustments", {"kind": "SERVICE_CHARGE"}).status_code == 201
    view = cashier.get(f"/api/v1/staff/visits/{visit_id}/bill").json()
    assert view["bill"] is None and view["preview"]["service_charge_paise"] == 5980
    assert [(row["id"], row["void_reason"]) for row in view["previous_bills"]] == [
        (str(bill_id), "Guest did not agree to the service charge")]
    reissued = post(cashier, f"/api/v1/staff/visits/{visit_id}/bill", {"expected_total_paise": view["preview"]["total_paise"]})
    assert reissued.status_code == 201, reissued.content
    bill = reissued.json()["bill"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    first = one("SELECT invoice_number, serial_no FROM bill WHERE id = %s", [bill_id])
    assert (bill["sequence_in_visit"], bill["replaces_invoice_number"]) == (2, first["invoice_number"])
    assert bill["invoice_number"].endswith("/000002") and first["invoice_number"].endswith("/000001")
    # A new row, a new number: the first bill is still there, void, with its own number and figures.
    assert [(row["serial_no"], row["status"]) for row in all_rows(
        "SELECT serial_no, status FROM bill WHERE visit_id = %s ORDER BY serial_no", [visit_id])] == [(1, "VOID"), (2, "ISSUED")]
    assert content(bill_id) == issued
    assert bill["total_paise"] == 69100 and bill["service_charge_paise"] == 5980   # 598.00 + 59.80, 5%: 690.70 -> 691.00
    billing.flush_constraints()


def test_while_a_bill_is_in_force_nothing_changes_the_order_or_the_visit(alpha):
    billing.enable_billing(alpha)
    guest = Client()
    order = scan_and_order(guest, alpha)
    visit_id, line_id = order["visit_id"], order["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(line_id, alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(visit_id, alpha.owner_id)
    bill_id = billing.issue(alpha, visit_id)
    owner = staff_client(alpha.owner_email)
    free_table, _ = make_table(alpha, "T2")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    issued = content(bill_id)

    # Phase 3's undo of the last "Served", within its two minutes: refused, by name.
    undo = post(owner, f"/api/v1/staff/lines/{line_id}/undo", {"expected_revision": 4})
    refused(undo, "BILL_ISSUED")
    assert undo.json()["details"] == {"bill_id": str(bill_id)}
    # The kitchen's and the floor's buttons: nothing is left for them to move, and the answer says why.
    progress = f"/api/v1/staff/lines/{line_id}/progress"
    refused(patch(owner, progress, {"to_state": "PREPARING", "quantity": 1, "expected_revision": 4}), "BILL_ISSUED")
    refused(patch(owner, progress, {"to_state": "SERVED", "quantity": 1, "expected_revision": 4}), "BILL_ISSUED")
    refused(patch(owner, progress, {"to_state": "CANCELLED", "from_state": "READY", "quantity": 1, "expected_revision": 4,
                                   "reason": "Changed their mind"}), "BILL_ISSUED")
    refused(post(owner, f"/api/v1/staff/orders/{order['id']}/progress", {"to_state": "PREPARING"}), "INVALID_PROGRESS")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    delivery = one("SELECT id, status FROM delivery_task WHERE visit_id = %s", [visit_id])
    assert delivery["status"] == "DONE"   # every plate was served before the bill: no task is open under a bill
    refused(post(owner, f"/api/v1/staff/deliveries/{delivery['id']}/served", {"lines": {line_id: 2}}), "TASK_CLOSED")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/cancel-checkout", {}), "BILL_ISSUED")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/complete-billing", BILL), "BILLING_MODE_DINEBRIDGE")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/close-empty", {}), "BILL_ISSUED")
    # These were already refused for any visit in checkout; they stay refused.
    refused(post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="late-order"), "VISIT_IN_CHECKOUT")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/void", {"reason": "Left"}), "INVALID_VISIT_STATE")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/move", {"to_table_id": str(free_table)}), "INVALID_VISIT_STATE")
    refused(post(owner, f"/api/v1/staff/tables/{alpha.table_id}/orders", order_body(alpha),
                 HTTP_IDEMPOTENCY_KEY="late-staff-order"), "VISIT_IN_CHECKOUT")
    # The primitive itself refuses, whoever calls it.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    line = one("SELECT * FROM order_line WHERE id = %s", [line_id])
    with pytest.raises(DomainError) as caught, transaction.atomic():
        lines.apply_move(line, alpha.owner_id, "SERVED", "READY", 1, "Undo", reverses_id=None)
    assert caught.value.code == "BILL_ISSUED"
    with pytest.raises(DomainError) as caught:
        visits.void_visit(visit_id, alpha.owner_id, "Left")
    assert caught.value.code == "INVALID_VISIT_STATE"
    assert one("SELECT served_qty, revision FROM order_line WHERE id = %s", [line_id]) == {"served_qty": 2, "revision": 4}
    assert one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"] == "CHECKOUT"
    # Starting checkout again and accepting the table again are no-ops, as they are without a bill.
    assert post(owner, f"/api/v1/staff/visits/{visit_id}/checkout", {}).status_code == 200
    assert post(owner, f"/api/v1/staff/visits/{visit_id}/accept", {}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert content(bill_id) == issued and integrity.problems(service.load_bill(bill_id)) == []
    assert one("SELECT served_qty, revision FROM order_line WHERE id = %s", [line_id]) == {"served_qty": 2, "revision": 4}
    billing.flush_constraints()

    # Void the bill and the table can go back to ordering, be corrected, and be billed again.
    assert void(owner, bill_id).status_code == 200
    assert post(owner, f"/api/v1/staff/lines/{line_id}/undo", {"expected_revision": 4}).status_code == 200
    assert post(owner, f"/api/v1/staff/visits/{visit_id}/cancel-checkout", {}).status_code == 200
    assert post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="one-more").status_code == 201


def test_the_external_bill_flow_is_untouched_for_an_outlet_that_has_not_switched(alpha):
    order = billing.served_visit(alpha)   # no legal profile: EXTERNAL
    owner = staff_client(alpha.owner_email)
    closed = post(owner, f"/api/v1/staff/visits/{order['visit_id']}/complete-billing", BILL)
    assert closed.status_code == 201, closed.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [order["visit_id"]])["status"] == "CLOSED"
    assert one("SELECT external_bill_ref FROM closure_record")["external_bill_ref"] == "POS-118"
    assert one("SELECT count(*) AS n FROM bill")["n"] == 0
    billing.flush_constraints()   # a closure_record closes a visit with billable units


def test_a_table_with_nothing_to_bill_is_closed_without_a_bill(alpha):
    billing.enable_billing(alpha)
    order = scan_and_order(Client(), alpha)
    visit_id = order["visit_id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.start_checkout(visit_id, alpha.owner_id)
    _, cashier = member(alpha, "CASHIER", "kiran")
    _, manager = member(alpha, "MANAGER", "meera")
    url = f"/api/v1/staff/visits/{visit_id}/close-empty"
    refused(post(cashier, url, {}), "FORBIDDEN", 403)
    refused(post(manager, url, {}), "VISIT_HAS_ORDERS")              # two units are still to be made
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "CANCELLED", 2, 1, "Guests left", "QUEUED")
    view = manager.get(f"/api/v1/staff/visits/{visit_id}/bill").json()
    assert view["preview"] is None and view["blockers"] == ["NO_BILLABLE_UNITS"]
    refused(post(manager, f"/api/v1/staff/visits/{visit_id}/bill", {"expected_total_paise": 0}), "NO_BILLABLE_UNITS")
    done = post(manager, url, {})
    assert (done.status_code, done.json()) == (200, {"visit_id": visit_id, "status": "CLOSED"})
    assert post(manager, url, {}).status_code == 200                 # closing twice changes nothing
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'visit.closed_empty'")["n"] == 1
    assert one("SELECT count(*) AS n FROM bill")["n"] + one("SELECT count(*) AS n FROM closure_record")["n"] == 0
    assert event_types(alpha)[-1] == "visit.closed"
    billing.flush_constraints()


def test_a_paid_bill_is_corrected_by_a_full_credit_note_with_its_refunds(alpha):
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    issued = content(bill_id)
    _, cashier = member(alpha, "CASHIER", "kiran")
    manager_id, manager = member(alpha, "MANAGER", "meera")
    refund = [{"method": "CASH", "amount_paise": TOTAL}]
    refused(credit(manager, bill_id, refund), "BILL_NOT_PAID")       # an unpaid bill is voided instead
    billing.pay(alpha, bill_id)
    refused(void(manager, bill_id), "BILL_NOT_ISSUED")               # and a paid one is never voided
    refused(credit(cashier, bill_id, refund), "FORBIDDEN", 403)
    refused(credit(manager, bill_id, refund, reason=""), "REASON_REQUIRED", 422)
    refused(credit(manager, bill_id, [{"method": "CASH", "amount_paise": TOTAL - 1}]), "REFUND_MISMATCH", 422)
    assert post(manager, f"/api/v1/staff/bills/{bill_id}/credit-note", {"reason": "x", "refunds": refund}).json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    done = credit(manager, bill_id, [{"method": "CASH", "amount_paise": 30000},
                                     {"method": "UPI_OFFLINE", "amount_paise": TOTAL - 30000, "reference": "UPI 9911"}])
    assert done.status_code == 201, done.content
    bill = done.json()["bill"]
    note = bill["credit_note"]
    assert (bill["status"], bill["paid_paise"], bill["due_paise"], done.json()["visit_closed"]) == ("PAID", 0, 0, True)
    assert note["credit_note_number"].startswith("CRN/") and note["credit_note_number"].endswith("/000001")
    assert (note["total_paise"], note["reason"]) == (TOTAL, "Guest was charged twice")
    assert sorted(entry["amount_paise"] for entry in bill["payments"]) == [-(TOTAL - 30000), -30000, TOTAL]
    split = [{"method": "CASH", "amount_paise": 30000},
             {"method": "UPI_OFFLINE", "amount_paise": TOTAL - 30000, "reference": "UPI 9911"}]
    assert credit(manager, bill_id, split).status_code == 200        # the retry writes nothing
    refused(credit(manager, bill_id, refund), "IDEMPOTENCY_CONFLICT")   # the same key with other refunds is no retry
    refused(credit(manager, bill_id, refund, key="credit-key-0002"), "ALREADY_CREDITED")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    stored = one("SELECT issued_by_id, issuer_key, taxable_paise, cgst_paise, total_paise FROM credit_note")
    assert stored == {"issued_by_id": manager_id, "issuer_key": billing.GSTIN, "taxable_paise": 59800,
                      "cgst_paise": 1495, "total_paise": TOTAL}
    assert [(row["doc_kind"], row["prefix"], row["next_serial"]) for row in all_rows(
        "SELECT doc_kind, prefix, next_serial FROM invoice_series ORDER BY doc_kind")] == [
        ("BILL", "INV", 2), ("CREDIT_NOTE", "CRN", 2)]
    assert one("SELECT count(*) AS n FROM payment WHERE credit_note_id IS NOT NULL AND amount_paise < 0")["n"] == 2
    assert event_types(alpha)[-1] == "credit_note.issued"
    assert one("SELECT reason FROM audit_event WHERE action = 'credit_note.issued'")["reason"] == "Guest was charged twice"
    assert billing.violations(bill_id) == set()
    # The credited bill is the bill that was issued and paid: nothing of it was edited.
    assert content(bill_id) == issued and integrity.problems(service.load_bill(bill_id)) == []
    assert one("SELECT status FROM dining_visit WHERE id = %s", [order["visit_id"]])["status"] == "CLOSED"
    # Nothing more can be done to it: no second note, no reversal, no payment, no void.
    refund_id = one("SELECT id FROM payment WHERE credit_note_id IS NOT NULL LIMIT 1")["id"]
    refused(post(manager, f"/api/v1/staff/payments/{refund_id}/reverse", {"reason": "Undo the refund"},
                 HTTP_IDEMPOTENCY_KEY="reverse-a-refund"), "ALREADY_REVERSED")
    refused(void(manager, bill_id), "BILL_NOT_ISSUED")
    billing.flush_constraints()


def test_voiding_a_bill_reverses_the_tips_still_standing_on_it(alpha):
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    owner = staff_client(alpha.owner_email)
    tip = post(owner, f"/api/v1/staff/bills/{bill_id}/tips", {"amount_paise": 5000, "method": "CASH"},
               HTTP_IDEMPOTENCY_KEY="tip-key-0001")
    assert tip.status_code == 201, tip.content
    done = void(owner, bill_id)
    assert done.status_code == 200, done.content
    assert sorted((row["amount_paise"], row["reversed"]) for row in done.json()["tips"]) == [(-5000, False), (5000, True)]
    assert void(owner, bill_id).status_code == 200                   # again: no second reversal
    set_ctx(alpha.tenant_id, alpha.owner_id)
    rows = all_rows("""SELECT t.amount_paise, t.reverses_tip_id IS NOT NULL AS reversal,
                              (SELECT sum(s.amount_paise)::bigint FROM tip_share s WHERE s.tip_id = t.id) AS shared
                       FROM tip t WHERE t.bill_id = %s ORDER BY t.amount_paise DESC""", [bill_id])
    assert rows == [{"amount_paise": 5000, "reversal": False, "shared": 5000},
                    {"amount_paise": -5000, "reversal": True, "shared": -5000}]
    # A void bill takes no tip.
    refused(post(owner, f"/api/v1/staff/bills/{bill_id}/tips", {"amount_paise": 100, "method": "CASH"},
                 HTTP_IDEMPOTENCY_KEY="tip-key-0002"), "BILL_NOT_ISSUED")
    billing.flush_constraints()


def test_after_payment_the_visit_and_its_order_are_closed_to_every_phase_3_path(alpha):
    """The same paths with the bill PAID and the visit CLOSED: each answers 409 (or, for a guest
    whose phone was signed out, 401) and nothing of the bill or the order moves."""
    billing.enable_billing(alpha)
    guest = Client()
    order = scan_and_order(guest, alpha)
    visit_id, line_id = order["visit_id"], order["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(line_id, alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(visit_id, alpha.owner_id)
    bill_id = billing.issue(alpha, visit_id)
    billing.pay(alpha, bill_id)
    owner = staff_client(alpha.owner_email)
    free_table, _ = make_table(alpha, "T2")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    issued = content(bill_id)
    delivery = one("SELECT id FROM delivery_task WHERE visit_id = %s", [visit_id])["id"]
    line = "SELECT queued_qty, preparing_qty, ready_qty, served_qty, cancelled_qty, revision FROM order_line WHERE id = %s"
    before = (one(line, [line_id]), one("SELECT status, revision FROM dining_visit WHERE id = %s", [visit_id]),
              one("SELECT count(*) AS n FROM audit_event")["n"])

    progress = f"/api/v1/staff/lines/{line_id}/progress"
    refused(patch(owner, progress, {"to_state": "PREPARING", "quantity": 1, "expected_revision": 4}), "VISIT_CLOSED")
    refused(patch(owner, progress, {"to_state": "CANCELLED", "from_state": "READY", "quantity": 1, "expected_revision": 4,
                                   "reason": "Changed their mind"}), "VISIT_CLOSED")
    refused(post(owner, f"/api/v1/staff/orders/{order['id']}/progress", {"to_state": "PREPARING"}), "VISIT_CLOSED")
    refused(post(owner, f"/api/v1/staff/lines/{line_id}/undo", {"expected_revision": 4}), "VISIT_CLOSED")
    refused(post(owner, f"/api/v1/staff/deliveries/{delivery}/served", {"lines": {line_id: 2}}), "TASK_CLOSED")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/checkout", {}), "VISIT_CLOSED")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/cancel-checkout", {}), "INVALID_VISIT_STATE")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/complete-billing", BILL), "BILLING_MODE_DINEBRIDGE")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/void", {"reason": "Left"}), "VISIT_CLOSED")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/move", {"to_table_id": str(free_table)}), "VISIT_CLOSED")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/accept", {}), "VISIT_CLOSED")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/adjustments", {"kind": "SERVICE_CHARGE"}), "INVALID_VISIT_STATE")
    refused(post(owner, f"/api/v1/staff/visits/{visit_id}/bill", {"expected_total_paise": TOTAL}), "INVALID_VISIT_STATE")
    refused(void(owner, bill_id), "BILL_NOT_ISSUED")
    # The phone that ordered was signed out when the table closed.
    refused(post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="late-order"), "ACCESS_EXPIRED", 401)
    # Closing a closed visit "without a bill" says what is true and writes nothing.
    closed = post(owner, f"/api/v1/staff/visits/{visit_id}/close-empty", {})
    assert (closed.status_code, closed.json()["status"]) == (200, "CLOSED")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DomainError) as caught, transaction.atomic():
        lines.apply_move(one("SELECT * FROM order_line WHERE id = %s", [line_id]), alpha.owner_id, "SERVED", "READY", 1,
                         "Undo", reverses_id=None)
    assert caught.value.code == "BILL_ISSUED"
    assert before == (one(line, [line_id]), one("SELECT status, revision FROM dining_visit WHERE id = %s", [visit_id]),
                      one("SELECT count(*) AS n FROM audit_event")["n"])
    assert content(bill_id) == issued and integrity.problems(service.load_bill(bill_id)) == []

    # The table itself is free: an order entered by staff starts the next visit and leaves the paid one alone.
    again = post(owner, f"/api/v1/staff/tables/{alpha.table_id}/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="next-party")
    assert again.status_code == 201 and again.json()["visit_id"] != visit_id
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert content(bill_id) == issued and one(line, [line_id]) == before[0]
    assert one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"] == "CLOSED"
    billing.flush_constraints()


def test_an_outlet_back_on_its_own_system_cannot_close_a_visit_a_paid_bill_already_closed(alpha):
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    billing.pay(alpha, bill_id)
    owner = staff_client(alpha.owner_email)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet_billing_settings SET billing_mode = 'EXTERNAL' WHERE outlet_id = %s", [alpha.outlet_id])
    refused(post(owner, f"/api/v1/staff/visits/{order['visit_id']}/complete-billing", BILL), "VISIT_CLOSED")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM closure_record")["n"] == 0
