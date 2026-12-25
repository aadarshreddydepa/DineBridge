"""Issuing a bill: what is refused, what is written, and that it never changes afterwards."""
import copy
from datetime import datetime, timezone

import pytest
from django.test import Client
from django.utils import timezone as django_timezone

from api import staff
from api.billing import integrity, numbering, service
from api.db import all_rows, execute, one
from tests import billing
from tests.factory import event_types, make_table, member, post, scan_and_order, set_ctx, sibling_outlet, staff_client

TOTAL = billing.BASE["total_paise"]


def bill_url(visit_id):
    return f"/api/v1/staff/visits/{visit_id}/bill"


def issue(client, visit_id, total=TOTAL, **buyer):
    return post(client, bill_url(visit_id), {"expected_total_paise": total, **buyer})


def this_year():
    """The two-year label of today's financial year in the test outlet's time zone, e.g. '2627'."""
    fy = numbering.fy_start_year(django_timezone.now(), "Asia/Kolkata")
    return f"{fy % 100:02d}{(fy + 1) % 100:02d}"


def test_a_cashier_issues_the_bill_and_it_is_stored_complete(alpha):
    billing.enable_billing(alpha)
    order = billing.served_visit(alpha)
    visit_id = order["visit_id"]
    cashier_id, cashier = member(alpha, "CASHIER", "kiran")
    issued = issue(cashier, visit_id)
    assert issued.status_code == 201, issued.content
    bill = issued.json()["bill"]
    assert (bill["status"], bill["invoice_number"], bill["sequence_in_visit"], bill["replaces_invoice_number"]) == (
        "ISSUED", f"INV/{this_year()}/000001", 1, None)
    assert {name: bill[name] for name in integrity.MONEY} == billing.BASE
    assert (bill["paid_paise"], bill["due_paise"], bill["table_label"], bill["document_type"]) == (0, TOTAL, "T1", "TAX_INVOICE")
    assert bill["seller"] == {
        "registration_type": "REGULAR", "legal_name": "Smoke Foods Private Limited", "trade_name": "Smoke Kitchen",
        "gstin": billing.GSTIN, "fssai_number": billing.FSSAI, "state_code": "29", "state_name": "Karnataka",
        "address_line1": "12 MG Road", "address_line2": "", "city": "Bengaluru", "pincode": "560001", "phone": "",
        "email": "", "pan": "ABCDE1234F", "certificates": [], "bill_header": "", "bill_footer": "",
        "bill_words": {}, "logo_url": None}
    assert issued.json()["preview"] is None and issued.json()["blockers"] == []

    set_ctx(alpha.tenant_id, alpha.owner_id)
    stored = service.load_bill(bill["id"])
    row = stored["bill"]
    assert (row["issued_by_id"], row["issuer_key"], row["serial_no"], row["calc_version"], row["template_version"]) == (
        cashier_id, billing.GSTIN, 1, 1, 2)
    assert row["business_date"] == one("SELECT outlet_business_date(%s, now()) AS day", [alpha.outlet_id])["day"]
    assert (row["seller_snapshot"]["cashier_name"], row["seller_snapshot"]["timezone"],
            row["seller_snapshot"]["profile_version"]) == ("Kiran", "Asia/Kolkata", 1)
    assert integrity.problems(stored) == []                      # the hash and the recomputed figures agree
    assert billing.violations(bill["id"]) == set()
    billing.flush_constraints()                                  # and so does the commit-time check
    assert [(str(line["order_line_id"]), line["quantity"], line["net_paise"]) for line in stored["lines"]] == [
        (order["lines"][0]["id"], 2, 59800)]
    audit = one("SELECT actor_id, after_state FROM audit_event WHERE action = 'bill.issued'")
    assert audit == {"actor_id": cashier_id, "after_state": {
        "invoice_number": bill["invoice_number"], "total_paise": TOTAL, "sequence_in_visit": 1}}
    assert event_types(alpha)[-1] == "bill.issued"
    payload = one("SELECT payload FROM domain_event WHERE event_type = 'bill.issued'")["payload"]
    assert payload == {"bill_id": bill["id"], "visit_id": visit_id, "invoice_number": bill["invoice_number"],
                       "total_paise": TOTAL, "sequence_in_visit": 1}


def test_issuing_twice_returns_the_same_bill_and_uses_one_number(alpha):
    billing.enable_billing(alpha)
    visit_id = billing.served_visit(alpha)["visit_id"]
    owner = staff_client(alpha.owner_email)
    first = issue(owner, visit_id)
    again = issue(owner, visit_id, total=1)   # even with a stale total: the bill exists, nothing is written
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["bill"]["id"] == first.json()["bill"]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM bill")["n"] == 1
    assert one("SELECT next_serial FROM invoice_series")["next_serial"] == 2
    assert event_types(alpha).count("bill.issued") == 1


def test_a_bill_is_refused_until_the_visit_is_ready_for_one(alpha):
    owner = staff_client(alpha.owner_email)
    order = scan_and_order(Client(), alpha)
    visit_id, line_id = order["visit_id"], order["lines"][0]["id"]

    def refused(code, status=409, **kwargs):
        response = issue(owner, visit_id, **kwargs)
        assert (response.status_code, response.json()["code"]) == (status, code), response.content
        return response.json()

    refused("INVALID_VISIT_STATE")                               # still ordering
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.start_checkout(visit_id, alpha.owner_id)
    refused("BILLING_MODE_EXTERNAL")                             # this outlet bills on its own system
    billing.enable_billing(alpha)
    assert refused("VISIT_NOT_READY")["details"] == {"outstanding_units": 2}
    set_ctx(alpha.tenant_id, alpha.owner_id)   # the request cleared the context
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(line_id, alpha.owner_id, state, 2, revision, "")
    changed = refused("BILL_CHANGED", total=TOTAL - 100)         # not the total the cashier confirmed
    assert changed["details"]["preview"]["total_paise"] == TOTAL
    assert issue(owner, visit_id, buyer_gstin="29ABCDE1234F1ZX").status_code == 400   # buyer GSTIN: bad check character
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM bill")["n"] == 0
    assert one("SELECT count(*) AS n FROM invoice_series")["n"] == 0   # no number was touched
    assert issue(owner, visit_id).status_code == 201


def test_only_the_till_issues_and_everyone_at_the_outlet_reads(alpha):
    billing.enable_billing(alpha)
    visit_id = billing.served_visit(alpha)["visit_id"]
    for role, name in (("WAITER", "ravi"), ("KITCHEN", "kavya")):
        _, client = member(alpha, role, name)
        assert issue(client, visit_id).status_code == 403, role
    _, elsewhere = member(sibling_outlet(alpha), "MANAGER", "asha")
    assert issue(elsewhere, visit_id).status_code == 403
    _, manager = member(alpha, "MANAGER", "meera")
    bill_id = issue(manager, visit_id).json()["bill"]["id"]
    _, waiter = member(alpha, "WAITER", "ramesh")
    detail = waiter.get(f"/api/v1/staff/bills/{bill_id}")
    assert detail.status_code == 200 and detail.json()["visit_closed"] is False and detail.json()["tips"] == []
    assert detail.json()["bill"]["void_reason"] is None
    assert elsewhere.get(f"/api/v1/staff/bills/{bill_id}").status_code == 403
    listing = f"/api/v1/staff/outlets/{alpha.outlet_id}/bills"
    assert waiter.get(listing).status_code == 403                # the day's list is for the till
    today = manager.get(listing).json()
    assert [(row["id"], row["status"], row["total_paise"], row["paid_paise"], row["due_paise"], row["table_label"])
            for row in today["bills"]] == [(bill_id, "ISSUED", TOTAL, 0, TOTAL, "T1")]
    assert manager.get(f"{listing}?status=PAID").json()["bills"] == []
    assert manager.get(f"{listing}?date=2020-01-01").json() == {
        "outlet_id": str(alpha.outlet_id), "business_date": "2020-01-01", "bills": []}
    assert manager.get(f"{listing}?status=NOPE").status_code == 400


def test_numbers_run_on_across_tables_and_start_again_on_the_first_of_april(alpha, monkeypatch):
    billing.enable_billing(alpha)
    owner = staff_client(alpha.owner_email)
    numbers = []
    moments = (datetime(2027, 3, 31, 18, 29, tzinfo=timezone.utc),     # 23:59 on 31 March in Kolkata
               datetime(2027, 3, 31, 18, 29, 30, tzinfo=timezone.utc),
               datetime(2027, 3, 31, 18, 31, tzinfo=timezone.utc),     # 00:01 on 1 April
               datetime(2027, 3, 31, 18, 32, tzinfo=timezone.utc))
    for index, moment in enumerate(moments):
        _, qr_raw = make_table(alpha, f"N{index}")
        visit_id = billing.served_visit(alpha, qr_raw=qr_raw, key=f"numbered-{index}")["visit_id"]
        monkeypatch.setattr(service, "clock", lambda moment=moment: moment)
        numbers.append(issue(owner, visit_id).json()["bill"]["invoice_number"])
    assert numbers == ["INV/2627/000001", "INV/2627/000002", "INV/2728/000001", "INV/2728/000002"]
    assert all(len(number) <= 16 for number in numbers)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert [(row["fy_start_year"], row["next_serial"]) for row in all_rows(
        "SELECT fy_start_year, next_serial FROM invoice_series ORDER BY fy_start_year")] == [(2026, 3), (2027, 3)]
    # The business date follows the outlet's clock too: the last bill before midnight belongs to 31 March.
    assert [str(row["business_date"]) for row in all_rows("SELECT business_date FROM bill ORDER BY issued_at")] == [
        "2027-03-31", "2027-03-31", "2027-04-01", "2027-04-01"]


def test_a_bill_of_nothing_is_paid_and_the_table_closed_at_issue(alpha):
    billing.enable_billing(alpha)
    guest = Client()
    order = scan_and_order(guest, alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    post(guest, "/api/v1/service-requests", {"kind": "BILL"})
    owner = staff_client(alpha.owner_email)
    post(owner, f"/api/v1/staff/visits/{order['visit_id']}/adjustments",
         {"kind": "COMPLIMENTARY", "order_line_id": order["lines"][0]["id"], "units": 2, "reason": "On the house"})
    issued = issue(owner, order["visit_id"], total=0)
    assert issued.status_code == 201, issued.content
    body = issued.json()
    assert (body["visit_status"], body["bill"]["status"], body["bill"]["total_paise"], body["bill"]["due_paise"]) == (
        "CLOSED", "PAID", 0, 0)
    assert body["bill"]["lines"][0]["complimentary_qty"] == 2 and body["bill"]["lines"][0]["net_paise"] == 0
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert one("SELECT count(*) AS n FROM browser_access WHERE revoked_at IS NULL")["n"] == 0
    assert one("SELECT count(*) AS n FROM service_request WHERE status <> 'RESOLVED'")["n"] == 0
    assert event_types(alpha)[-4:] == ["service_request.resolved", "bill.issued", "bill.paid", "visit.closed"]
    billing.flush_constraints()


def test_buyer_details_are_optional_until_the_law_asks_for_them(alpha):
    billing.enable_billing(alpha)
    owner = staff_client(alpha.owner_email)
    visit_id = billing.served_visit(alpha)["visit_id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE order_line SET base_unit_paise = 2500000")   # 2 x 25,000.00: a taxable value of exactly 50,000.00
    total = 5250000                                              # 50,000.00 + 2 x 1,250.00
    body = owner.get(bill_url(visit_id)).json()
    assert body["buyer_details_required"] is True and body["preview"]["total_paise"] == total
    needed = issue(owner, visit_id, total=total, buyer_name="Acme Traders")
    assert (needed.status_code, needed.json()["code"]) == (422, "BUYER_DETAILS_REQUIRED")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet_billing_settings SET einvoice_applicable = true WHERE outlet_id = %s", [alpha.outlet_id])
    buyer = {"buyer_name": "Acme Traders", "buyer_address": "4 Residency Road, Bengaluru", "buyer_gstin": "27aapfu0939f1zv"}
    einvoice = issue(owner, visit_id, total=total, **buyer)
    assert (einvoice.status_code, einvoice.json()["code"]) == (409, "EINVOICE_REQUIRED")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet_billing_settings SET einvoice_applicable = false WHERE outlet_id = %s", [alpha.outlet_id])
    issued = issue(owner, visit_id, total=total, **buyer)
    assert issued.status_code == 201, issued.content
    assert issued.json()["bill"]["buyer"] == {"name": "Acme Traders", "gstin": "27AAPFU0939F1ZV",
                                              "address": "4 Residency Road, Bengaluru"}


def test_an_unregistered_seller_issues_a_plain_bill_in_its_own_series(alpha):
    billing.enable_billing(alpha, "UNREGISTERED", prices_include_tax=True, round_to_rupee=False)
    visit_id = billing.served_visit(alpha)["visit_id"]
    issued = issue(staff_client(alpha.owner_email), visit_id, total=59800)
    assert issued.status_code == 201, issued.content
    bill = issued.json()["bill"]
    assert (bill["document_type"], bill["prices_include_tax"], bill["cgst_paise"], bill["round_off_paise"],
            bill["seller"]["gstin"], bill["seller"]["pan"]) == ("BILL", False, 0, 0, None, "ABCDE1234F")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT issuer_key FROM bill")["issuer_key"] == str(alpha.outlet_id)


def test_nothing_that_changes_later_changes_an_issued_bill(alpha):
    """The snapshot: the legal profile, a category's name, the dish's name and the settings all
    change after issue, and the bill reads exactly as it did."""
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    owner = staff_client(alpha.owner_email)
    before = owner.get(f"/api/v1/staff/bills/{bill_id}").json()
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("""UPDATE outlet_legal_profile SET legal_name = 'New Owner LLP', trade_name = 'New Name',
                      address_line1 = '1 Elsewhere', fssai_number = '99999999999999', bill_footer = 'Changed',
                      version = version + 1 WHERE outlet_id = %s""", [alpha.outlet_id])
    execute("UPDATE tax_category SET name = 'Renamed' WHERE tenant_id = %s", [alpha.tenant_id])
    execute("UPDATE menu_item SET name = 'Pulao', tax_category_id = %s WHERE id = %s",
            [billing.category(alpha, "GST18"), alpha.item_id])
    execute("""UPDATE outlet_billing_settings SET prices_include_tax = true, round_to_rupee = false,
                      invoice_prefix = 'NEW', default_tax_category_id = %s WHERE outlet_id = %s""",
            [billing.category(alpha, "GST18"), alpha.outlet_id])
    execute("UPDATE outlet SET timezone = 'Asia/Dubai' WHERE id = %s", [alpha.outlet_id])
    assert owner.get(f"/api/v1/staff/bills/{bill_id}").json() == before
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert integrity.problems(service.load_bill(bill_id)) == []
    assert service.load_bill(bill_id)["timezone"] == "Asia/Kolkata"


def test_the_content_hash_notices_any_difference_from_what_was_issued(alpha):
    billing.enable_billing(alpha)
    order, bill_id = billing.billed_visit(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    loaded = service.load_bill(bill_id)
    assert integrity.problems(loaded) == []
    mismatch = "content hash does not match the stored rows"
    for part, column, value in (("bill", "seller_gstin", "27AAPFU0939F1ZV"), ("bill", "invoice_number", "INV/2627/000009"),
                                ("bill", "seller_legal_name", "Someone Else LLP"), ("bill", "buyer_name", "A Buyer"),
                                ("bill", "issued_at", datetime(2020, 1, 1, tzinfo=timezone.utc)),
                                ("lines", "item_name", "Pulao"), ("lines", "hsn_sac", "9963"),
                                ("groups", "hsn_sac", "9963")):
        changed = copy.deepcopy(loaded)
        (changed[part] if part == "bill" else changed[part][0])[column] = value
        assert mismatch in integrity.problems(changed), (part, column)
    changed = copy.deepcopy(loaded)
    changed["bill"]["seller_snapshot"]["address_line1"] = "1 Elsewhere"
    assert integrity.problems(changed) == [mismatch]
    changed = copy.deepcopy(loaded)
    changed["bill"]["total_paise"] += 100          # a figure: the hash and the recomputation both object
    assert integrity.problems(changed) == [mismatch, "total_paise differs from the recomputed figure"]
    changed = copy.deepcopy(loaded)
    changed["bill"].update(status="PAID", paid_at=changed["bill"]["issued_at"])   # state is not content
    assert integrity.problems(changed) == []
    # A bill written by SQL alone carries no real hash, and is found out.
    _, qr_raw = make_table(alpha, "T2")
    raw = billing.raw_bill(alpha, billing.served_visit(alpha, qr_raw=qr_raw, key="raw-table")["visit_id"])
    assert integrity.problems(service.load_bill(raw)) == [mismatch]


def test_the_issue_limit_counts_writes_per_person(alpha, frozen_limit_clock):
    billing.enable_billing(alpha)
    visit_id = billing.served_visit(alpha)["visit_id"]
    owner = staff_client(alpha.owner_email)
    for _ in range(120):
        assert issue(owner, visit_id, total=1).status_code == 409   # BILL_CHANGED each time
    assert issue(owner, visit_id).status_code == 429
    assert owner.get(bill_url(visit_id)).status_code == 200      # reading is not limited by it


# --- the worked examples of the design, section 2, through the API ------------------------------
# Each: the outlet's setup, the dishes as (name, quantity, price in paise), the adjustments as the
# cashier adds them, the figures of the bill, and each line's (line discount, share of the bill
# discount, net) by dish. Every figure is the design's own, in paise.

EXAMPLES = {
    "A: exclusive prices, 5%, round-off up": dict(
        setup={},
        dishes=[("Paneer Tikka", 2, 28900), ("Dal Makhani", 1, 24900), ("Butter Naan", 3, 5500), ("Sweet Lassi", 1, 11900)],
        adjustments=[],
        figures={"gross_paise": 111100, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 111100,
                 "service_charge_paise": 0, "taxable_paise": 111100, "cgst_paise": 2778, "sgst_paise": 2778,
                 "utgst_paise": 0, "round_off_paise": 44, "total_paise": 116700},
        lines={"Paneer Tikka": (0, 0, 57800), "Dal Makhani": (0, 0, 24900), "Butter Naan": (0, 0, 16500),
               "Sweet Lassi": (0, 0, 11900)}),
    "B: inclusive prices, 5%": dict(
        setup={"prices_include_tax": True},
        dishes=[("Chicken Biryani", 1, 35000), ("Masala Dosa", 2, 18000), ("Filter Coffee", 1, 9900)],
        adjustments=[],
        figures={"gross_paise": 80900, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 80900,
                 "service_charge_paise": 0, "taxable_paise": 77048, "cgst_paise": 1926, "sgst_paise": 1926,
                 "utgst_paise": 0, "round_off_paise": 0, "total_paise": 80900},
        lines={"Chicken Biryani": (0, 0, 35000), "Masala Dosa": (0, 0, 36000), "Filter Coffee": (0, 0, 9900)}),
    "C: a complimentary unit, a line discount and a 10% bill discount": dict(
        setup={},
        dishes=[("Butter Chicken", 2, 42500), ("Veg Pulao", 1, 18500), ("Roti", 4, 6500), ("Gulab Jamun", 2, 14900)],
        adjustments=[{"kind": "LINE_DISCOUNT", "dish": "Veg Pulao", "method": "PERCENT", "value_bp": 1500},
                     {"kind": "COMPLIMENTARY", "dish": "Gulab Jamun", "units": 1},
                     {"kind": "BILL_DISCOUNT", "method": "PERCENT", "value_bp": 1000}],
        figures={"gross_paise": 159300, "line_discount_paise": 17675, "bill_discount_paise": 14163, "net_paise": 127462,
                 "service_charge_paise": 0, "taxable_paise": 127462, "cgst_paise": 3187, "sgst_paise": 3187,
                 "utgst_paise": 0, "round_off_paise": -36, "total_paise": 133800},
        lines={"Butter Chicken": (0, 8500, 76500), "Veg Pulao": (2775, 1573, 14152), "Roti": (0, 2600, 23400),
               "Gulab Jamun": (14900, 1490, 13410)}),
    "D: specified premises at 18%, a 10% service charge the guest agreed to": dict(
        setup={"default": "GST18", "service_charge_enabled": True, "service_charge_bp": 1000},
        dishes=[("Tasting Plate", 2, 65000), ("Risotto", 1, 32500), ("Mocktail", 2, 18000)],
        adjustments=[{"kind": "SERVICE_CHARGE"}],
        figures={"gross_paise": 198500, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 198500,
                 "service_charge_paise": 19850, "taxable_paise": 218350, "cgst_paise": 19652, "sgst_paise": 19652,
                 "utgst_paise": 0, "round_off_paise": 46, "total_paise": 257700},
        lines={"Tasting Plate": (0, 0, 130000), "Risotto": (0, 0, 32500), "Mocktail": (0, 0, 36000)}),
    "E: inclusive prices, 5%, a fixed discount of 100.00": dict(
        setup={"prices_include_tax": True},
        dishes=[("Thali", 2, 29900), ("Fresh Lime Soda", 3, 12000), ("Papad", 2, 4500)],
        adjustments=[{"kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 10000}],
        figures={"gross_paise": 104800, "line_discount_paise": 0, "bill_discount_paise": 10000, "net_paise": 94800,
                 "service_charge_paise": 0, "taxable_paise": 90286, "cgst_paise": 2257, "sgst_paise": 2257,
                 "utgst_paise": 0, "round_off_paise": 0, "total_paise": 94800},
        lines={"Thali": (0, 5706, 54094), "Fresh Lime Soda": (0, 3435, 32565), "Papad": (0, 859, 8141)}),
    "F: a composition dealer, round-off down": dict(
        setup={"registration_type": "COMPOSITION"},
        dishes=[("Meals", 1, 24950), ("Tea", 3, 8525)],
        adjustments=[],
        figures={"gross_paise": 50525, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 50525,
                 "service_charge_paise": 0, "taxable_paise": 50525, "cgst_paise": 0, "sgst_paise": 0,
                 "utgst_paise": 0, "round_off_paise": -25, "total_paise": 50500},
        lines={"Meals": (0, 0, 24950), "Tea": (0, 0, 25575)}),
}


def example_table(r, example):
    """Set the outlet up for one example, seat its table and add its adjustments as the owner.
    Returns (owner's client, visit ID)."""
    setup = dict(example["setup"])
    registration, default = setup.pop("registration_type", "REGULAR"), setup.pop("default", "GST5")
    billing.enable_billing(r, registration, **setup)
    set_ctx(r.tenant_id, r.owner_id)
    execute("UPDATE outlet_billing_settings SET default_tax_category_id = %s WHERE outlet_id = %s",
            [billing.category(r, default), r.outlet_id])
    table = billing.table_of(r, example["dishes"])
    owner = staff_client(r.owner_email)
    for adjustment in example["adjustments"]:
        body = {key: value for key, value in adjustment.items() if key != "dish"}
        if "dish" in adjustment:
            body["order_line_id"] = table[adjustment["dish"]]
        added = post(owner, f"/api/v1/staff/visits/{table['visit_id']}/adjustments", {"reason": "As the design says", **body})
        assert added.status_code == 201, added.content
    return owner, table["visit_id"]


def by_dish(document):
    return {line["item_name"]: (line["line_discount_paise"], line["bill_discount_share_paise"], line["net_paise"])
            for line in document["lines"]}


def applied(document):
    """The adjustments of an estimate or a bill; their order in the response is not part of the contract."""
    return sorted(document["adjustments"], key=lambda entry: (entry["kind"], str(entry["order_line_id"])))


@pytest.mark.parametrize("name", EXAMPLES)
def test_the_designs_worked_examples_come_out_to_the_paisa_as_estimate_and_as_bill(alpha, name):
    example = EXAMPLES[name]
    owner, visit_id = example_table(alpha, example)
    preview = owner.get(bill_url(visit_id)).json()["preview"]
    assert {key: preview[key] for key in integrity.MONEY} == example["figures"]
    assert by_dish(preview) == example["lines"]
    issued = issue(owner, visit_id, total=example["figures"]["total_paise"])
    assert issued.status_code == 201, issued.content
    bill = issued.json()["bill"]
    assert {key: bill[key] for key in integrity.MONEY} == example["figures"]   # the bill is the estimate, exactly
    assert by_dish(bill) == example["lines"]
    assert (bill["lines"], bill["tax_groups"]) == (preview["lines"], preview["tax_groups"])
    assert applied(bill) == applied(preview)
    assert all(type(bill[key]) is int for key in integrity.MONEY)             # whole paise, never a fraction
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert integrity.problems(service.load_bill(bill["id"])) == []
    billing.flush_constraints()                                               # C1 to C11 hold at commit


def test_example_d_prints_the_service_charge_in_its_tax_group_and_f_is_a_bill_of_supply(alpha, beta):
    owner, visit_id = example_table(alpha, EXAMPLES["D: specified premises at 18%, a 10% service charge the guest agreed to"])
    preview = owner.get(bill_url(visit_id)).json()["preview"]
    assert preview["tax_groups"] == [{"rate_bp": 1800, "hsn_sac": "996331", "base_paise": 218350,
                                      "service_charge_share_paise": 19850, "taxable_paise": 218350,
                                      "cgst_paise": 19652, "sgst_paise": 19652, "utgst_paise": 0}]
    owner, visit_id = example_table(beta, EXAMPLES["F: a composition dealer, round-off down"])
    preview = owner.get(bill_url(visit_id)).json()["preview"]
    assert (preview["document_type"], preview["prices_include_tax"]) == ("BILL_OF_SUPPLY", False)
    assert preview["tax_groups"] == [{"rate_bp": 0, "hsn_sac": "996331", "base_paise": 50525,
                                      "service_charge_share_paise": 0, "taxable_paise": 50525, "cgst_paise": 0,
                                      "sgst_paise": 0, "utgst_paise": 0}]


# --- numbers --------------------------------------------------------------------------------------

def test_an_issue_that_fails_after_its_number_was_taken_gives_the_number_back(alpha, monkeypatch):
    """The number is taken from the locked series row inside the issuing transaction. Whatever
    fails after that point takes the allocation down with it: the next bill gets the same number."""
    billing.enable_billing(alpha)
    first = billing.issue(alpha, billing.served_visit(alpha)["visit_id"])
    _, qr_raw = make_table(alpha, "T2")
    visit_id = billing.served_visit(alpha, qr_raw=qr_raw, key="second-table")["visit_id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    taken = []
    allocate = numbering.allocate

    def allocate_and_remember(*args):
        taken.append(allocate(*args))
        return taken[-1]

    monkeypatch.setattr(numbering, "allocate", allocate_and_remember)
    monkeypatch.setattr(integrity, "problems", lambda loaded: ["forced failure, after the number and every row"])
    with pytest.raises(RuntimeError, match="failed its own integrity check"):
        service.issue(visit_id, alpha.owner_id, TOTAL)
    assert [number for _, _, number in taken] == [f"INV/{this_year()}/000002"]   # it had been allocated
    assert one("SELECT next_serial FROM invoice_series")["next_serial"] == 2      # and is free again
    assert one("SELECT count(*) AS n FROM bill")["n"] == 1
    assert one("SELECT count(*) AS n FROM bill_line")["n"] == 1
    assert event_types(alpha).count("bill.issued") == 1
    # The same after a failure of the database's own check, which is the last thing an issue does.
    monkeypatch.setattr(integrity, "problems", lambda loaded: [])
    monkeypatch.setattr(service, "emit", lambda *args: (_ for _ in ()).throw(OSError("the event could not be written")))
    with pytest.raises(OSError):
        service.issue(visit_id, alpha.owner_id, TOTAL)
    assert one("SELECT next_serial FROM invoice_series")["next_serial"] == 2
    monkeypatch.undo()
    second = billing.issue(alpha, visit_id)
    assert [row["invoice_number"] for row in all_rows("SELECT invoice_number FROM bill ORDER BY serial_no")] == [
        f"INV/{this_year()}/000001", f"INV/{this_year()}/000002"]
    assert first != second
    billing.flush_constraints()


def test_two_outlets_with_one_gstin_never_issue_the_same_number(alpha):
    """The settings screen refuses a shared prefix when it is saved. If two outlets of one GSTIN
    get the same prefix anyway (here by SQL), the series key refuses the second outlet's issue."""
    second = sibling_outlet(alpha)
    billing.enable_billing(alpha)
    billing.enable_billing(second)                      # the same GSTIN and the same prefix, INV
    first = billing.issue(alpha, billing.served_visit(alpha)["visit_id"])
    visit_id = billing.served_visit(second, key="second-outlet")["visit_id"]
    owner = staff_client(alpha.owner_email)
    refused = issue(owner, visit_id)
    assert (refused.status_code, refused.json()["code"]) == (409, "PREFIX_IN_USE")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert [row["id"] for row in all_rows("SELECT id FROM bill")] == [first]
    assert one("SELECT count(*) AS n FROM invoice_series")["n"] == 1
    execute("UPDATE outlet_billing_settings SET invoice_prefix = 'IN2' WHERE outlet_id = %s", [second.outlet_id])
    issued = issue(owner, visit_id)
    assert issued.status_code == 201, issued.content
    assert issued.json()["bill"]["invoice_number"] == f"IN2/{this_year()}/000001"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(DISTINCT invoice_number) AS n FROM bill WHERE issuer_key = %s", [billing.GSTIN])["n"] == 2
