import csv
from datetime import timedelta
from io import StringIO

from django.test import Client

from api import staff
from api.billing import service as billing_service
from api.db import execute, one
from tests import billing
from tests.factory import login, make_staff, make_table, post, scan, scan_and_order, set_ctx


def open_reports(restaurant, settings, role="OWNER"):
    settings.REPORTS_ENABLED = True
    email = restaurant.owner_email
    if role != "OWNER":
        email = f"{role.lower()}-details@example.invalid"
        make_staff(restaurant, role, email)
    client = Client()
    login(client, email)
    return client, f"/api/v1/staff/outlets/{restaurant.outlet_id}/reports"


def get(client, root, report, from_to=""):
    response = client.get(f"{root}/{report}{from_to}")
    assert response.status_code == 200, response.content
    return response.json()


def test_timing_reports_use_effective_events_and_unit_weighting(alpha, settings):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    line = order["lines"][0]["id"]
    start = one("SELECT now() - interval '20 minutes' AS start")["start"]
    day = one("SELECT outlet_business_date(%s, %s) AS day", [alpha.outlet_id, start])["day"]
    execute("UPDATE orders SET placed_at = %s WHERE id = %s", [start, order["id"]])
    execute("UPDATE dining_visit SET confirmed_at = %s WHERE id = %s", [start, order["visit_id"]])
    actor = alpha.owner_id

    def progress(src, dst, time, amount=2, undo=None):
        return billing.insert("line_progress_event", {
            "tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "line_id": line,
            "from_state": src, "to_state": dst, "quantity": amount, "line_revision": time + 2,
            "actor_id": actor, "occurred_at": start + timedelta(seconds=time),
            "reverses_id": undo, "reason": "reopened step" if undo else None,
        })["id"]

    progress("QUEUED", "PREPARING", 30)
    progress("PREPARING", "READY", 210)
    undone = progress("READY", "SERVED", 260, amount=1)
    progress("SERVED", "READY", 280, amount=1, undo=undone)
    progress("READY", "SERVED", 330, amount=2)
    access = one("SELECT id FROM browser_access WHERE visit_id = %s", [order["visit_id"]])["id"]
    for ack_after in (40, 90, None):
        moment = start + timedelta(seconds=90)
        billing.insert("service_request", {
            "tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "visit_id": order["visit_id"],
            "browser_access_id": access, "kind": "WAITER", "status": "RESOLVED",
            "requested_at": moment, "resolved_at": moment + timedelta(seconds=150), "resolved_by_id": actor,
            "acknowledged_at": moment + timedelta(seconds=ack_after) if ack_after else None,
        })
    manager, root = open_reports(alpha, settings, "MANAGER")
    timezone_safe = f"?from={day}&to={day + timedelta(days=1)}"
    service = get(manager, root, "service", timezone_safe)
    timings = {row["kind"]: row for row in service["rows"] if not row["day"]}
    assert timings["KITCHEN_WAIT"]["average_seconds"] == 30
    assert timings["PREPARATION"]["average_seconds"] == 180
    assert timings["PASS_WAIT"]["samples"] == 2
    assert timings["PASS_WAIT"]["average_seconds"] == 120
    assert timings["ORDER_TO_TABLE"]["average_seconds"] == 330
    assert timings["CALL_RESPONSE"]["average_seconds"] == 65
    assert timings["CALL_RESPONSE"]["median"] is None
    assert service["totals"] == {"calls": 3, "answered": 2, "within_60_seconds": 1, "within_120_seconds": 2}
    assert {row["kind"] for row in service["rows"] if row["day"]} == {"PREPARATION", "PASS_WAIT"}

    team = get(manager, root, "staff", timezone_safe)
    assert len(team["rows"]) == 1
    assert team["rows"][0]["role"] == "owner"
    assert team["totals"]["prepared_units"] == team["totals"]["served_units"] == 2
    assert team["totals"]["answered_calls"] == 2
    assert team["totals"]["average_call_seconds"] == 65
    assert team["totals"]["average_pass_seconds"] == 120


def test_table_report_reconciles_credits_and_excludes_rejected_visits_from_turns(alpha, settings):
    billing.enable_billing(alpha)
    _, paid = billing.billed_visit(alpha)
    billing.pay(alpha, paid)
    _, credit_qr = make_table(alpha, "Credited")
    credited_visit = billing.served_visit(alpha, qr_raw=credit_qr, key="credited-order")
    billing.raw_settled_bill(alpha, credited_visit["visit_id"])
    rejected_id, _ = make_table(alpha, "Rejected")
    billing.insert("dining_visit", {"tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id,
                                  "table_id": rejected_id, "visit_number": 1, "status": "VOID", "confirmed_at": None,
                                  "closed_at": one("SELECT now() AS at")["at"]})
    owner, root = open_reports(alpha, settings)
    tables = get(owner, root, "tables")
    rows = {row["table_label"]: row for row in tables["rows"]}
    assert rows["Credited"]["sales_paise"] == 0 and rows["Credited"]["paid_visits"] == 1
    assert rows["Rejected"]["rejected_visits"] == 1 and rows["Rejected"]["visits"] == 0
    assert tables["totals"]["visits"] == 2
    assert tables["totals"]["sales_paise"] == get(owner, root, "sales")["totals"]["net_sales_paise"]
    assert tables["totals"]["average_bill_paise"] == 61850
    assert owner.get(f"{root}/tables?from=2026-01-01&to=2026-04-03").json()["code"] == "RANGE_TOO_LONG"
    response = owner.get(f"{root}/tables/export")
    assert response.status_code == 200
    assert response.content.decode("utf-8-sig").splitlines()[-1].startswith("Total,2,1,2,2.0,")


def test_guest_report_counts_repeat_orders_pairs_and_later_dishes_without_cancelled_units(alpha, settings):
    billing.enable_billing(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    offerings = {name: str(billing.dish(alpha, name, 10000)) for name in ("Curry", "Naan", "Lassi", "Kulfi")}

    def visit(label, *orders):
        """A paid visit. Each order is a list of (dish, quantity, cancelled units)."""
        _, qr = make_table(alpha, label)
        guest = Client()
        csrf = scan(guest, alpha, qr)
        for number, dishes in enumerate(orders):
            placed = post(guest, "/api/v1/orders", {"lines": [
                {"offering_id": offerings[name], "quantity": quantity, "expected_version": 1,
                 "expected_price_paise": 10000, "option_ids": [], "notes": ""} for name, quantity, _ in dishes
            ]}, csrf, HTTP_IDEMPOTENCY_KEY=f"{label}-order-{number}")
            assert placed.status_code == 201, placed.content
            set_ctx(alpha.tenant_id, alpha.owner_id)
            order = placed.json()
            for line in order["lines"]:
                name = one("SELECT item_name_snapshot AS name FROM order_line WHERE id = %s", [line["id"]])["name"]
                quantity, cancelled = next(dish[1:] for dish in dishes if dish[0] == name)
                revision = 1
                for state in ("CANCELLED", "PREPARING", "READY", "SERVED"):
                    units = cancelled if state == "CANCELLED" else quantity - cancelled
                    if units:
                        staff.progress_line(line["id"], alpha.owner_id, state, units, revision, "Changed mind",
                                            "QUEUED" if state == "CANCELLED" else None)
                        revision += 1
        staff.start_checkout(order["visit_id"], alpha.owner_id)
        billing.pay(alpha, billing.issue(alpha, order["visit_id"]))

    visit("Quiet", [("Curry", 1, 0)])
    visit("Again", [("Curry", 1, 0), ("Naan", 1, 0)], [("Lassi", 2, 0), ("Kulfi", 1, 1)])
    visit("Twice", [("Curry", 1, 0), ("Naan", 2, 1)], [("Lassi", 1, 0)], [("Kulfi", 3, 3)])
    owner, root = open_reports(alpha, settings)
    report = get(owner, root, "guests")
    totals = report["totals"]
    assert (totals["visits"], totals["reordered_visits"], totals["orders"], totals["bills"]) == (3, 2, 5, 3)
    assert totals["sales_paise"] == get(owner, root, "sales")["totals"]["net_sales_paise"]
    assert [(row["size"], row["visits"]) for row in report["orders_per_visit"]] == [(1, 1), (2, 2)]
    assert {(pair["first_item"], pair["second_item"]): pair["visits"] for pair in report["pairs"]} == {
        ("Curry", "Naan"): 2, ("Curry", "Lassi"): 2, ("Lassi", "Naan"): 2}
    assert report["later_items"] == [{"item_name": "Lassi", "units": 3}]
    assert owner.get(f"{root}/guests?from=2026-01-01&to=2026-04-03").json()["code"] == "RANGE_TOO_LONG"
    exported = owner.get(f"{root}/guests/export").content.decode("utf-8-sig").splitlines()
    assert exported[0] == "day,visits,reordered_visits,orders,bills,sales_paise"
    assert exported[-1].startswith("Total,3,2,5,3,")
    waiter, _ = open_reports(alpha, settings, "WAITER")
    assert waiter.get(f"{root}/guests").status_code == 403


def test_adjustments_show_frozen_discounts_void_and_credit_documents_and_cancelled_units(alpha, settings):
    billing.enable_billing(alpha)
    visit = billing.served_visit(alpha)
    credited = billing.raw_settled_bill(alpha, visit["visit_id"])
    _, void_qr = make_table(alpha, "Void")
    _, voided = billing.billed_visit(alpha, qr_raw=void_qr, key="voided-order")
    billing_service.void_bill(voided, alpha.owner_id, "Placed by mistake")
    _, cancelled_qr = make_table(alpha, "Cancelled")
    order = scan_and_order(Client(), alpha, qr_raw=cancelled_qr)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "CANCELLED", 1, 1, "=guest request", from_state="QUEUED")
    owner, root = open_reports(alpha, settings)
    report = get(owner, root, "adjustments")
    rows = {row["kind"]: row for row in report["rows"]}
    assert set(rows) == {"BILL_DISCOUNT", "BILL_CANCELLED", "CREDIT_NOTE", "ITEM_CANCELLED"}
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert rows["CREDIT_NOTE"]["document_number"] == one(
        "SELECT credit_note_number AS n FROM credit_note WHERE bill_id = %s", [credited])["n"]
    assert rows["BILL_CANCELLED"]["document_number"] == one(
        "SELECT invoice_number AS n FROM bill WHERE id = %s", [voided])["n"]
    assert rows["ITEM_CANCELLED"]["units"] == 1
    assert rows["BILL_DISCOUNT"]["amount_paise"] == 1800
    assert rows["BILL_CANCELLED"]["reason"] == "Placed by mistake"
    assert rows["BILL_DISCOUNT"]["granted_by"]
    response = owner.get(f"{root}/adjustments/export")
    assert response.status_code == 200
    exported = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
    cancelled_row = next(row for row in exported if row["kind"] == "ITEM_CANCELLED")
    assert cancelled_row["reason"] == "'=guest request"
    team = get(owner, root, "staff")["totals"]
    assert team["tip_shares"] == 1 and team["tips_paise"] == 5000
    assert team["discounts"] == team["voided_bills"] == team["cancelled_units"] == 1
    cashier, _ = open_reports(alpha, settings, "CASHIER")
    for name in ("service", "tables", "adjustments", "staff"):
        assert cashier.get(f"{root}/{name}").status_code == 403
        assert cashier.get(f"{root}/{name}/export").status_code == 403
