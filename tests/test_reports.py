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
