import csv
from io import StringIO

from django.test import Client

from api.db import one
from tests import billing
from tests.factory import login, make_staff, make_table, set_ctx


def test_sales_and_collections_use_the_bill_and_payment_ledgers(alpha, settings):
    settings.REPORTS_ENABLED = True
    billing.enable_billing(alpha)
    _, bill_id = billing.billed_visit(alpha)
    bill = one("SELECT gross_paise, taxable_paise, total_paise FROM bill WHERE id = %s", [bill_id])
    billing.pay(alpha, bill_id, 10000)
    _, another_qr = make_table(alpha, "Separate")
    visit = billing.served_visit(alpha, qr_raw=another_qr, key="credit-report-order")
    billing.raw_settled_bill(alpha, visit["visit_id"])

    manager = Client()
    make_staff(alpha, "MANAGER", "reports@alpha.invalid")
    login(manager, "reports@alpha.invalid")
    root = f"/api/v1/staff/outlets/{alpha.outlet_id}/reports"
    result = manager.get(f"{root}/sales")
    assert result.status_code == 200, result.content
    totals = result.json()["totals"]
    assert totals["bills"] == 2
    overview = manager.get(f"{root}/overview").json()["totals"]
    assert overview["issued_taxable_paise"] == totals["taxable_paise"]
    assert overview["credited_taxable_paise"] == totals["credited_taxable_paise"] > 0
    assert overview["issued_taxable_paise"] - overview["credited_taxable_paise"] == totals["net_sales_paise"]
    assert totals["gross_paise"] == bill["gross_paise"] + billing.DISCOUNTED["gross_paise"]
    assert totals["net_sales_paise"] == bill["taxable_paise"]
    assert totals["outstanding_paise"] == bill["total_paise"] - 10000
    assert totals["collected_paise"] == 10000

    response = manager.get(f"{root}/payments")
    assert response.status_code == 200, response.content
    assert response.json()["totals"] == {"collected_paise": 10000, "tips_paise": 5000}
    export = manager.get(f"{root}/payments/export")
    assert export.status_code == 200
    assert export["Cache-Control"] == "private, no-store"
    entries = list(csv.DictReader(StringIO(export.content.decode("utf-8-sig"))))
    refund = next(row for row in entries if row["kind"] == "REFUND")
    assert int(refund["amount_paise"]) == -billing.DISCOUNTED["total_paise"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) n FROM audit_event WHERE action = 'report.exported'")["n"] == 1


def test_report_ranges_and_roles(alpha, settings):
    settings.REPORTS_ENABLED = True
    owner = Client()
    login(owner, alpha.owner_email)
    root = f"/api/v1/staff/outlets/{alpha.outlet_id}/reports"
    assert owner.get(f"{root}/sales?from=2026-01-01&to=2027-12-01").json()["code"] == "RANGE_TOO_LONG"
    assert owner.get(f"{root}/sales?from=2026-02-30").json()["code"] == "RANGE_INVALID"
    assert owner.get(f"{root}/sales?grain=year").json()["code"] == "RANGE_INVALID"
    assert owner.get(f"{root}/sales?from=2026-02-01&to=2026-01-01").json()["code"] == "RANGE_INVALID"
    assert owner.get(f"{root}/sales?grain=week").json()["rows"] == []
    assert owner.get(f"{root}/made-up").status_code == 404
    make_staff(alpha, "CASHIER", "cashier-reports@alpha.invalid")
    cashier = Client()
    login(cashier, "cashier-reports@alpha.invalid")
    assert cashier.get(f"{root}/sales").status_code == 403
    assert cashier.get(f"{root}/payments/export").status_code == 403
    settings.REPORTS_ENABLED = False
    assert owner.get(f"{root}/sales").status_code == 404


def test_tax_report_uses_frozen_bill_groups_and_keeps_cancelled_numbers(alpha, settings):
    from api.billing import service

    settings.REPORTS_ENABLED = True
    billing.enable_billing(alpha)
    _, sale_id = billing.billed_visit(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    sale = one("SELECT * FROM bill WHERE id = %s", [sale_id])
    _, second_qr = make_table(alpha, "Tax-credit table")
    visit = billing.served_visit(alpha, qr_raw=second_qr, key="tax-credit-order")
    billing.raw_settled_bill(alpha, visit["visit_id"])
    _, third_qr = make_table(alpha, "Cancelled table")
    _, void_id = billing.billed_visit(alpha, qr_raw=third_qr, key="tax-void-order")
    service.void_bill(void_id, alpha.owner_id, "Cancelled before payment")
    void_number = one("SELECT invoice_number FROM bill WHERE id = %s", [void_id])["invoice_number"]

    owner = Client()
    login(owner, alpha.owner_email)
    root = f"/api/v1/staff/outlets/{alpha.outlet_id}/reports/tax"
    response = owner.get(root)
    assert response.status_code == 200, response.content
    report = response.json()
    issued, credited = report["tax_totals"]["BILL"], report["tax_totals"]["CREDIT_NOTE"]
    assert issued["cgst_paise"] == sale["cgst_paise"] + billing.DISCOUNTED["cgst_paise"]
    assert credited["cgst_paise"] == billing.DISCOUNTED["cgst_paise"]
    assert report["totals"]["billed_paise"] == sale["total_paise"]
    assert report["totals"]["cgst_paise"] == report["totals"]["sgst_paise"] == sale["cgst_paise"]
    assert [row["rate_bp"] for row in report["rows"]] == [500, 500]
    invoices = [row for row in report["documents"] if row["document_type"] == "TAX_INVOICE"]
    assert any(row["first_number"] == sale["invoice_number"] and row["last_number"] == void_number for row in invoices)
    assert (sum(row["issued"] for row in invoices), sum(row["cancelled"] for row in invoices)) == (2, 1)
    exported = owner.get(f"{root}/export")
    assert exported.status_code == 200
    assert exported.content.startswith(b"\xef\xbb\xbfkind,registration_type,rate_bp,hsn_sac")
    assert void_number.encode() in exported.content


def test_items_reconcile_with_sales_and_escape_spreadsheet_text(alpha, settings):
    from api.db import execute

    settings.REPORTS_ENABLED = True
    billing.enable_billing(alpha)
    billing.billed_visit(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE menu_item SET name = '=SUM(1,2)' WHERE id = %s", [alpha.item_id])
    owner = Client()
    login(owner, alpha.owner_email)
    root = f"/api/v1/staff/outlets/{alpha.outlet_id}/reports"
    result = owner.get(f"{root}/items")
    assert result.status_code == 200, result.content
    items = result.json()
    assert items["totals"]["net_paise"] == owner.get(f"{root}/sales").json()["totals"]["net_paise"]
    assert items["totals"]["billed_units"] == items["totals"]["served_units"] == 2
    response = owner.get(f"{root}/items/export")
    assert response.status_code == 200 and b"'=SUM(1,2)" in response.content


def test_rush_hours_reconciles_orders_units_bills_and_sales(alpha, settings):
    settings.REPORTS_ENABLED = True
    billing.enable_billing(alpha)
    billing.billed_visit(alpha)
    owner = Client()
    login(owner, alpha.owner_email)
    root = f"/api/v1/staff/outlets/{alpha.outlet_id}/reports"
    result = owner.get(f"{root}/hours")
    assert result.status_code == 200, result.content
    hours = result.json()
    assert len(hours["rows"]) == 24
    assert all(row["business_days"] == 1 for row in hours["rows"])
    assert hours["totals"] == {"orders": 1, "ordered_units": 2, "bills": 1,
                              "net_sales_paise": owner.get(f"{root}/sales").json()["totals"]["net_sales_paise"]}
    assert owner.get(f"{root}/hours/export").status_code == 200


def test_overview_matches_paid_ledger_and_order_totals(alpha, settings):
    settings.REPORTS_ENABLED = True
    billing.enable_billing(alpha)
    _, bill_id = billing.billed_visit(alpha)
    billing.pay(alpha, bill_id)
    owner = Client()
    login(owner, alpha.owner_email)
    root = f"/api/v1/staff/outlets/{alpha.outlet_id}/reports"
    response = owner.get(f"{root}/overview")
    assert response.status_code == 200, response.content
    report = response.json()
    assert report["comparison"] is None and len(report["rows"]) == 1
    assert report["totals"]["issued_taxable_paise"] == report["totals"]["net_sales_paise"] > 0
    assert report["totals"]["credited_taxable_paise"] == 0
    assert report["totals"]["orders"] == 1 and report["totals"]["ordered_units"] == 2
    sales = owner.get(f"{root}/sales").json()["totals"]
    for field in ("net_sales_paise", "bills", "billed_paise", "collected_paise", "outstanding_paise"):
        assert report["totals"][field] == sales[field]


def test_group_reports_are_owner_only_and_reconcile_across_sibling_outlets(alpha, beta, settings):
    from dataclasses import replace

    from api.db import execute
    from tests.factory import make_outlet_row

    settings.REPORTS_ENABLED = True
    billing.enable_billing(alpha)
    _, first = billing.billed_visit(alpha)
    billing.pay(alpha, first)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    day = one("SELECT outlet_business_date(%s, now()) AS day", [alpha.outlet_id])["day"]
    billing.insert("tip", {
        "tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "bill_id": first,
        "amount_paise": 750, "method": "CASH", "recorded_by_id": alpha.owner_id,
        "business_date": day, "idempotency_key": "group-tips-report",
    })
    sibling_id = make_outlet_row(alpha.tenant_id, alpha.brand_id, "sibling")
    offering = one("""INSERT INTO outlet_offering(tenant_id, brand_id, outlet_id, variant_id, price_paise)
                      VALUES (%s, %s, %s, %s, 29900) RETURNING id""",
                   [alpha.tenant_id, alpha.brand_id, sibling_id, alpha.variant_id])["id"]
    sibling = replace(alpha, outlet_id=sibling_id, offering_id=offering)
    _, qr = make_table(sibling, "Sibling table")
    billing.enable_billing(sibling, invoice_prefix="SIB")
    billing.billed_visit(sibling, qr_raw=qr)
    billing.enable_billing(beta)
    billing.billed_visit(beta)

    owner = Client()
    login(owner, alpha.owner_email)
    root = f"/api/v1/staff/tenants/{alpha.tenant_id}/reports"
    response = owner.get(f"{root}/overview")
    assert response.status_code == 200, response.content
    report = response.json()
    assert {row["outlet_id"] for row in report["outlets"]} == {str(alpha.outlet_id), str(sibling_id)}
    assert report["totals"]["bills"] == 2
    assert report["totals"]["net_sales_paise"] == 2 * billing.BASE["taxable_paise"]
    assert report["totals"]["collected_paise"] == report["totals"]["outstanding_paise"] == billing.BASE["total_paise"]
    assert owner.get(f"{root}/overview/export").status_code == 200
    group_reports = {}
    for name in ("sales", "items", "payments", "tax"):
        response = owner.get(f"{root}/{name}")
        assert response.status_code == 200, response.content
        grouped = group_reports[name] = response.json()
        assert {row["outlet_id"] for row in grouped["outlets"]} == {str(alpha.outlet_id), str(sibling_id)}
        exported = owner.get(f"{root}/{name}/export")
        assert exported.status_code == 200, exported.content
        assert exported["Content-Disposition"].startswith(f'attachment; filename="all-outlets_{name}_')
        assert owner.get(f"/api/v1/staff/tenants/{beta.tenant_id}/reports/{name}").status_code == 403
    assert group_reports["sales"]["totals"]["billed_paise"] == report["totals"]["billed_paise"]
    assert group_reports["sales"]["rows"][0]["bills"] == 2
    assert len(group_reports["items"]["rows"]) == 1
    assert group_reports["items"]["rows"][0]["billed_units"] == 4
    assert group_reports["items"]["rows"][0]["variant_id"] == str(alpha.variant_id)
    assert group_reports["payments"]["totals"] == {"collected_paise": billing.BASE["total_paise"], "tips_paise": 750}
    assert group_reports["tax"]["totals"]["tax_paise"] == 2 * (billing.BASE["cgst_paise"] + billing.BASE["sgst_paise"])
    assert sorted(row["issued"] for row in group_reports["tax"]["documents"]) == [1, 1]
    assert all(row["outlet_name"] for row in group_reports["tax"]["documents"])
    assert owner.get(f"{root}/staff").status_code == 404

    user_id, _ = make_staff(alpha, "MANAGER", "outlet-only@alpha.invalid")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE staff_membership SET role = 'OWNER' WHERE user_id = %s", [user_id])
    outlet_owner = Client()
    login(outlet_owner, "outlet-only@alpha.invalid")
    for name in ("overview", "sales", "items", "payments", "tax"):
        assert outlet_owner.get(f"{root}/{name}").status_code == 403
