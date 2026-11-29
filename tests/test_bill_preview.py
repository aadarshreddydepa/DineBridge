"""The estimate of an open visit and the adjustments that shape it."""
from django.test import Client

from api.db import all_rows, execute, one
from tests import billing
from tests.factory import event_types, make_table, member, post, scan_and_order, set_ctx, sibling_outlet, staff_client

MONEY = ("gross_paise", "line_discount_paise", "bill_discount_paise", "net_paise", "service_charge_paise",
         "taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise", "round_off_paise", "total_paise")


def bill_url(visit_id):
    return f"/api/v1/staff/visits/{visit_id}/bill"


def adjust(client, visit_id, **body):
    return post(client, f"/api/v1/staff/visits/{visit_id}/adjustments", body)


def money(figures):
    return {name: figures[name] for name in MONEY}


def test_an_open_visit_has_an_estimate_and_says_what_stops_the_bill(alpha):
    billing.enable_billing(alpha)
    order = scan_and_order(Client(), alpha)   # 2 x Biryani at 299.00, still queued
    owner = staff_client(alpha.owner_email)
    body = owner.get(bill_url(order["visit_id"])).json()
    assert (body["mode"], body["visit_status"], body["table_label"], body["bill"]) == ("DINEBRIDGE", "OPEN", "T1", None)
    assert body["blockers"] == ["VISIT_NOT_IN_CHECKOUT", "OUTSTANDING_UNITS"]
    preview = body["preview"]
    assert money(preview) == billing.BASE   # 598.00 + 14.95 + 14.95, rounded to 628.00
    assert (preview["document_type"], preview["prices_include_tax"], preview["uses_utgst"]) == ("TAX_INVOICE", False, False)
    assert preview["lines"] == [{
        "line_no": 1, "order_line_id": order["lines"][0]["id"], "item_name": "Biryani", "variant_name": "Regular",
        "modifiers_text": "", "hsn_sac": "996331", "tax_rate_bp": 500, "unit_price_paise": 29900, "quantity": 2,
        "complimentary_qty": 0, "gross_paise": 59800, "line_discount_paise": 0, "bill_discount_share_paise": 0,
        "net_paise": 59800}]
    assert preview["tax_groups"] == [{"rate_bp": 500, "hsn_sac": "996331", "base_paise": 59800,
                                      "service_charge_share_paise": 0, "taxable_paise": 59800, "cgst_paise": 1495,
                                      "sgst_paise": 1495, "utgst_paise": 0}]
    assert body["settings"] == {"service_charge_enabled": False, "service_charge_bp": 0, "tip_enabled": True,
                                "cashier_discount_limit_bp": 0, "default_bill_template": "THERMAL_80"}
    assert body["adjustments"] == body["payments"] == body["tips"] == body["previous_bills"] == body["served_by"] == []
    assert [entry["full_name"] for entry in body["staff"]] == ["alpha owner"]
    for role, name in (("CASHIER", "kiran"), ("WAITER", "ravi"), ("KITCHEN", "kavya")):   # everyone may look
        assert member(alpha, role, name)[1].get(bill_url(order["visit_id"])).status_code == 200, role
    _, elsewhere = member(sibling_outlet(alpha), "MANAGER", "asha")
    assert elsewhere.get(bill_url(order["visit_id"])).status_code == 403


def test_an_outlet_that_bills_elsewhere_has_no_estimate(alpha):
    order = billing.served_visit(alpha)   # no legal profile, EXTERNAL mode: exactly as before this phase
    body = staff_client(alpha.owner_email).get(bill_url(order["visit_id"])).json()
    assert (body["mode"], body["preview"]) == ("EXTERNAL", None)
    assert body["blockers"] == ["BILLING_MODE_EXTERNAL", "LEGAL_PROFILE_MISSING", "TAX_SETTINGS_MISSING"]
    billing.profile_row(alpha)   # the owner can preview a bill before switching the outlet on
    execute("UPDATE outlet_billing_settings SET default_tax_category_id = %s WHERE outlet_id = %s",
            [billing.category(alpha), alpha.outlet_id])
    body = staff_client(alpha.owner_email).get(bill_url(order["visit_id"])).json()
    assert body["blockers"] == ["BILLING_MODE_EXTERNAL"] and money(body["preview"]) == billing.BASE


def test_the_rate_is_the_items_own_category_or_the_outlets_default_at_the_time_of_the_bill(alpha):
    billing.enable_billing(alpha)
    order = billing.served_visit(alpha)
    owner = staff_client(alpha.owner_email)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE menu_item SET tax_category_id = %s WHERE id = %s", [billing.category(alpha, "GST18"), alpha.item_id])
    preview = owner.get(bill_url(order["visit_id"])).json()["preview"]
    # 598.00 at 18%: 53.82 each half; 705.64 rounds to 706.00.
    assert (preview["lines"][0]["tax_rate_bp"], preview["cgst_paise"], preview["round_off_paise"],
            preview["total_paise"]) == (1800, 5382, 36, 70600)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE menu_item SET tax_category_id = NULL WHERE id = %s", [alpha.item_id])
    execute("UPDATE outlet_billing_settings SET prices_include_tax = true WHERE outlet_id = %s", [alpha.outlet_id])
    preview = owner.get(bill_url(order["visit_id"])).json()["preview"]
    # 598.00 including 5%: each half is 14.24, the taxable value 569.52, and the guest still pays 598.00.
    assert (preview["prices_include_tax"], preview["taxable_paise"], preview["cgst_paise"], preview["total_paise"]) == (
        True, 56952, 1424, 59800)


def test_a_composition_seller_and_a_union_territory_seller_are_billed_by_their_own_rules(alpha, beta):
    billing.enable_billing(alpha, "COMPOSITION", prices_include_tax=True)
    preview = staff_client(alpha.owner_email).get(bill_url(billing.served_visit(alpha)["visit_id"])).json()["preview"]
    assert (preview["document_type"], preview["prices_include_tax"], preview["cgst_paise"], preview["total_paise"]) == (
        "BILL_OF_SUPPLY", False, 0, 59800)
    assert [(group["rate_bp"], group["taxable_paise"]) for group in preview["tax_groups"]] == [(0, 59800)]
    billing.enable_billing(beta, profile={"gstin": "04AABCU9603R1ZV", "pan": "AABCU9603R", "state_code": "04",
                                         "city": "Chandigarh", "pincode": "160017"})
    preview = staff_client(beta.owner_email).get(bill_url(billing.served_visit(beta)["visit_id"])).json()["preview"]
    assert (preview["uses_utgst"], preview["cgst_paise"], preview["sgst_paise"], preview["utgst_paise"]) == (True, 1495, 0, 1495)


def test_who_may_add_which_adjustment(alpha):
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000, cashier_discount_limit_bp=500)
    order = billing.served_visit(alpha)
    visit_id, line_id = order["visit_id"], order["lines"][0]["id"]
    _, manager = member(alpha, "MANAGER", "meera")
    cashier_id, cashier = member(alpha, "CASHIER", "kiran")
    _, waiter = member(alpha, "WAITER", "ravi")
    reason = {"reason": "Regular guest"}
    assert adjust(waiter, visit_id, kind="SERVICE_CHARGE").status_code == 403           # not at the till
    # A cashier: the service charge, and a percentage discount up to the outlet's limit.
    for body in ({"kind": "BILL_DISCOUNT", "method": "PERCENT", "value_bp": 501, **reason},
                 {"kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 100, **reason},
                 {"kind": "LINE_DISCOUNT", "order_line_id": line_id, "method": "PERCENT", "value_bp": 100, **reason},
                 {"kind": "COMPLIMENTARY", "order_line_id": line_id, "units": 1, **reason}):
        refused = adjust(cashier, visit_id, **body)
        assert (refused.status_code, refused.json()["code"]) == (403, "FORBIDDEN"), body
    assert adjust(cashier, visit_id, kind="BILL_DISCOUNT", method="PERCENT", value_bp=500).json()["code"] == "REASON_REQUIRED"
    assert adjust(cashier, visit_id, kind="BILL_DISCOUNT", method="PERCENT", value_bp=500, **reason).status_code == 201
    charged = adjust(cashier, visit_id, kind="SERVICE_CHARGE")
    assert charged.status_code == 201, charged.content
    assert {(entry["kind"], entry["value_bp"], entry["created_by_id"], entry["created_by_name"])
            for entry in charged.json()["adjustments"]} == {
        ("BILL_DISCOUNT", 500, str(cashier_id), "Kiran Tester"), ("SERVICE_CHARGE", 1000, str(cashier_id), "Kiran Tester")}
    again = adjust(manager, visit_id, kind="SERVICE_CHARGE")
    assert (again.status_code, again.json()["code"]) == (409, "ADJUSTMENT_EXISTS")
    # A manager: everything, each once per target.
    assert adjust(manager, visit_id, kind="COMPLIMENTARY", order_line_id=line_id, units=3, **reason).json()["code"] == "INVALID_UNITS"
    assert adjust(manager, visit_id, kind="COMPLIMENTARY", order_line_id=line_id, units=1, **reason).status_code == 201
    assert adjust(manager, visit_id, kind="LINE_DISCOUNT", order_line_id=line_id, method="FIXED", value_paise=900,
                  **reason).status_code == 201
    assert adjust(manager, visit_id, kind="LINE_DISCOUNT", method="FIXED", value_paise=900, **reason).status_code == 400
    assert adjust(manager, visit_id, kind="BILL_DISCOUNT", method="PERCENT", **reason).status_code == 400
    set_ctx(alpha.tenant_id, alpha.owner_id)
    audits = all_rows("SELECT actor_id, reason, after_state FROM audit_event WHERE action = 'visit.adjustment_added'")
    assert len(audits) == 4 and {row["after_state"]["kind"] for row in audits} == {
        "BILL_DISCOUNT", "SERVICE_CHARGE", "COMPLIMENTARY", "LINE_DISCOUNT"}
    assert event_types(alpha).count("visit.adjustments_changed") == 4


def test_adjustments_change_the_estimate_exactly_as_the_arithmetic_says(alpha):
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000)
    visit_id = billing.served_visit(alpha)["visit_id"]
    owner = staff_client(alpha.owner_email)
    discounted = adjust(owner, visit_id, kind="BILL_DISCOUNT", method="PERCENT", value_bp=1000, reason="Regular guest")
    # 10% off 598.00 is 59.80; 538.20 at 2.5% is 13.455, which rounds up to 13.46 for each half.
    assert money(discounted.json()["preview"]) == {
        "gross_paise": 59800, "line_discount_paise": 0, "bill_discount_paise": 5980, "net_paise": 53820,
        "service_charge_paise": 0, "taxable_paise": 53820, "cgst_paise": 1346, "sgst_paise": 1346, "utgst_paise": 0,
        "round_off_paise": -12, "total_paise": 56500}
    charged = adjust(owner, visit_id, kind="SERVICE_CHARGE").json()["preview"]
    # The voluntary service charge is 10% of the net and is taxed with the food: 592.02 at 2.5% is 14.80.
    assert (charged["service_charge_paise"], charged["taxable_paise"], charged["cgst_paise"], charged["round_off_paise"],
            charged["total_paise"]) == (5382, 59202, 1480, 38, 62200)
    assert [(entry["kind"], entry["amount_paise"]) for entry in charged["adjustments"]] == [
        ("BILL_DISCOUNT", 5980), ("SERVICE_CHARGE", 5382)]


def test_an_adjustment_is_removed_by_a_manager_or_by_whoever_added_it(alpha):
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000)
    visit_id = billing.served_visit(alpha)["visit_id"]
    _, kiran = member(alpha, "CASHIER", "kiran")
    _, kamal = member(alpha, "CASHIER", "kamal")
    _, manager = member(alpha, "MANAGER", "meera")
    added = adjust(kiran, visit_id, kind="SERVICE_CHARGE").json()["adjustments"][0]["id"]
    url = f"/api/v1/staff/adjustments/{added}"
    assert kamal.delete(url).status_code == 403                       # another cashier
    removed = kiran.delete(url)
    assert removed.status_code == 200 and removed.json()["adjustments"] == []
    assert money(removed.json()["preview"]) == billing.BASE
    assert kiran.delete(url).status_code == 200                       # removing twice changes nothing
    again = adjust(kiran, visit_id, kind="SERVICE_CHARGE").json()["adjustments"][0]["id"]
    assert manager.delete(f"/api/v1/staff/adjustments/{again}").status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'visit.adjustment_removed'")["n"] == 2
    assert one("SELECT count(*) AS n FROM visit_adjustment WHERE removed_at IS NULL")["n"] == 0


def test_adjustments_belong_to_one_visit_and_to_a_service_charge_the_outlet_has_switched_on(alpha):
    billing.enable_billing(alpha)
    visit_id = billing.served_visit(alpha)["visit_id"]
    other_table, other_qr = make_table(alpha, "T2")
    other_line = scan_and_order(Client(), alpha, key="other-table", qr_raw=other_qr)["lines"][0]["id"]
    owner = staff_client(alpha.owner_email)
    off = adjust(owner, visit_id, kind="SERVICE_CHARGE")
    assert (off.status_code, off.json()["code"]) == (409, "SERVICE_CHARGE_DISABLED")
    foreign = adjust(owner, visit_id, kind="COMPLIMENTARY", order_line_id=other_line, units=1, reason="Wrong table")
    assert (foreign.status_code, foreign.json()["code"]) == (422, "INVALID_LINE")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM visit_adjustment")["n"] == 0


def test_a_stored_bill_replaces_the_estimate_and_freezes_the_adjustments(alpha):
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000)
    visit_id = billing.served_visit(alpha)["visit_id"]
    bill_id = billing.raw_bill(alpha, visit_id, discount=True)
    billing.raw_payment(alpha, bill_id, 10000)
    owner = staff_client(alpha.owner_email)
    body = owner.get(bill_url(visit_id)).json()
    assert body["preview"] is None and body["blockers"] == [] and body["buyer_details_required"] is False
    bill = body["bill"]
    assert (bill["id"], bill["status"], bill["invoice_number"]) == (str(bill_id), "ISSUED", "INV/2627/000001")
    assert money(bill) == billing.DISCOUNTED and (bill["paid_paise"], bill["due_paise"]) == (10000, 50900)
    assert bill["adjustments"] == [{"kind": "BILL_DISCOUNT", "method": "FIXED", "value_bp": None, "value_paise": 1800,
                                    "units": None, "order_line_id": None, "amount_paise": 1800}]
    assert [(entry["method"], entry["amount_paise"], entry["reversed"]) for entry in body["payments"]] == [
        ("CASH", 10000, False)]
    assert (bill["seller"]["gstin"], bill["seller"]["legal_name"]) == (billing.GSTIN, "Smoke Foods Private Limited")
    frozen = adjust(owner, visit_id, kind="SERVICE_CHARGE")
    assert (frozen.status_code, frozen.json()["code"]) == (409, "BILL_ISSUED")
    applied = body["adjustments"][0]["id"]
    assert owner.delete(f"/api/v1/staff/adjustments/{applied}").json()["code"] == "BILL_ISSUED"


def test_reading_the_estimate_writes_nothing_and_a_guest_cannot_reach_it(alpha):
    billing.enable_billing(alpha, service_charge_enabled=True, service_charge_bp=1000)
    guest = Client()
    visit_id = scan_and_order(guest, alpha)["visit_id"]
    owner = staff_client(alpha.owner_email)

    def written():
        set_ctx(alpha.tenant_id, alpha.owner_id)
        return one("""SELECT (SELECT count(*) FROM audit_event) AS audits, (SELECT count(*) FROM domain_event) AS events,
                             (SELECT count(*) FROM bill) AS bills, (SELECT count(*) FROM invoice_series) AS series,
                             (SELECT count(*) FROM visit_adjustment) AS adjustments,
                             (SELECT sum(revision) FROM dining_visit) AS visit_revisions,
                             (SELECT sum(version) FROM outlet_billing_settings) AS settings_versions""")

    before = written()
    for _ in range(3):
        assert owner.get(bill_url(visit_id)).json()["preview"]["total_paise"] == billing.BASE["total_paise"]
    assert written() == before
    # The cookie of the guest at this very table opens no staff route, to read or to write.
    assert guest.get(bill_url(visit_id)).status_code == 401
    refused = adjust(guest, visit_id, kind="SERVICE_CHARGE")
    assert (refused.status_code, refused.json()["code"]) == (401, "AUTH_REQUIRED")
    assert written() == before
