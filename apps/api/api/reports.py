"""Outlet sales and payment reports derived from posted billing facts."""
import csv
from datetime import date
from io import StringIO

from django.conf import settings
from django.db import OperationalError, transaction
from django.http import HttpResponse
from rest_framework.response import Response

from api import detailed_reports, group_reports, operating_reports, tax_report
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security import limits
from api.security.policy import MANAGERS, staff_route
from api.services import audit

SALES = """
WITH selected_bills AS MATERIALIZED (
    SELECT id, business_date, status, gross_paise, line_discount_paise, bill_discount_paise,
           net_paise, service_charge_paise, prices_include_tax, taxable_paise,
           cgst_paise + sgst_paise + utgst_paise AS tax_paise, round_off_paise, total_paise
    FROM bill WHERE outlet_id = %(outlet)s AND business_date BETWEEN %(start)s AND %(end)s AND status <> 'VOID'
), bill_totals AS (
    SELECT date_trunc(%(grain)s, b.business_date::timestamp)::date AS period,
           count(*) AS bills, sum(b.gross_paise) AS gross_paise,
           sum(adjustments.complimentary) AS complimentary_paise,
           sum(b.line_discount_paise - adjustments.complimentary) AS line_discount_paise,
           sum(b.bill_discount_paise) AS bill_discount_paise, sum(b.net_paise) AS net_paise,
           sum(b.service_charge_paise) AS service_charge_paise,
           sum(CASE WHEN b.prices_include_tax THEN b.tax_paise ELSE 0 END) AS tax_in_prices_paise,
           sum(b.taxable_paise) AS taxable_paise, sum(b.tax_paise) AS tax_paise,
           sum(b.round_off_paise) AS round_off_paise, sum(b.total_paise) AS billed_paise,
           sum(CASE WHEN b.status = 'ISSUED' THEN b.total_paise - (
               SELECT coalesce(sum(p.amount_paise), 0) FROM payment p WHERE p.bill_id = b.id
           ) ELSE 0 END) AS outstanding_paise
    FROM selected_bills b CROSS JOIN LATERAL (
        SELECT coalesce(sum(amount_paise), 0) AS complimentary
        FROM bill_adjustment WHERE bill_id = b.id AND kind = 'COMPLIMENTARY'
    ) adjustments
    GROUP BY 1
), credits AS (
    SELECT date_trunc(%(grain)s, business_date::timestamp)::date AS period,
           count(*) AS credit_notes, sum(total_paise) AS credited_paise,
           sum(taxable_paise) AS credited_taxable_paise,
           sum(cgst_paise + sgst_paise + utgst_paise) AS credited_tax_paise
    FROM credit_note WHERE outlet_id = %(outlet)s AND business_date BETWEEN %(start)s AND %(end)s GROUP BY 1
), collections AS (
    SELECT date_trunc(%(grain)s, business_date::timestamp)::date AS period,
           sum(amount_paise) AS collected_paise
    FROM payment WHERE outlet_id = %(outlet)s AND business_date BETWEEN %(start)s AND %(end)s GROUP BY 1
)
SELECT period, bills, gross_paise, complimentary_paise, line_discount_paise, bill_discount_paise,
       net_paise, service_charge_paise, tax_in_prices_paise, taxable_paise, tax_paise, round_off_paise,
       billed_paise, credit_notes, credited_paise, credited_taxable_paise, credited_tax_paise,
       coalesce(taxable_paise, 0) - coalesce(credited_taxable_paise, 0) AS net_sales_paise,
       collected_paise, outstanding_paise
FROM bill_totals FULL JOIN credits USING (period) FULL JOIN collections USING (period)
ORDER BY period
"""

PAYMENTS = """
WITH facts AS (
    SELECT method, CASE WHEN credit_note_id IS NOT NULL THEN 'REFUND'
                       WHEN reverses_payment_id IS NOT NULL THEN 'REVERSAL' ELSE 'PAYMENT' END AS kind,
           amount_paise
    FROM payment WHERE outlet_id = %(outlet)s AND business_date BETWEEN %(start)s AND %(end)s
    UNION ALL
    SELECT method, 'TIP', amount_paise
    FROM tip WHERE outlet_id = %(outlet)s AND business_date BETWEEN %(start)s AND %(end)s
)
SELECT method, kind, count(*) AS entries, sum(amount_paise) AS amount_paise
FROM facts GROUP BY method, kind ORDER BY method, kind
"""

SALES_FIELDS = (
    "bills", "gross_paise", "complimentary_paise", "line_discount_paise", "bill_discount_paise",
    "net_paise", "service_charge_paise", "tax_in_prices_paise", "taxable_paise", "tax_paise",
    "round_off_paise", "billed_paise", "credit_notes", "credited_paise", "credited_taxable_paise",
    "credited_tax_paise", "net_sales_paise", "collected_paise", "outstanding_paise",
)
QUERIES = {"sales": SALES, "payments": PAYMENTS}
REPORTS = frozenset((*QUERIES, *operating_reports.READERS, *detailed_reports.READERS, "tax"))
REPORT_LIMIT = limits.Limit("report", 60, 60)
TENANT_LIMIT = limits.Limit("report_tenant", 20, 60)
EXPORT_LIMIT = limits.Limit("report_export", 20, 3600)


def _day(value):
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError
    return day


def _date_range(request, today):
    try:
        start = _day(request.query_params["from"]) if "from" in request.query_params else today
        end = _day(request.query_params["to"]) if "to" in request.query_params else today
        grain = request.query_params.get("grain", "day")
        if end < start or grain not in {"day", "week", "month"}:
            raise ValueError
    except ValueError as exc:
        raise DomainError("RANGE_INVALID", "Choose a valid report range and grouping.", 422) from exc
    return {"from": start, "to": end, "today": today, "grain": grain}


def _limit_range(dates, days=400):
    if (dates["to"] - dates["from"]).days >= days:
        raise DomainError("RANGE_TOO_LONG", f"Choose a range of up to {days} days.", 422)


def _report(request, outlet_id, report):
    today = one("SELECT outlet_business_date(%s, now()) AS day", [outlet_id])["day"]
    dates = _date_range(request, today)
    _limit_range(dates, 92 if report in {"tables", "guests"} else 400)
    start, end, grain = dates["from"], dates["to"], dates["grain"]
    parameters = {"outlet": outlet_id, "start": start, "end": end, "grain": grain}
    try:
        with transaction.atomic():
            execute("SET LOCAL statement_timeout = '3s'")
            if report == "tax":
                return {**dates, **tax_report.read(parameters)}
            if report in operating_reports.READERS:
                return {**dates, **operating_reports.READERS[report](parameters)}
            if report in detailed_reports.READERS:
                return {**dates, **detailed_reports.READERS[report](parameters)}
            raw = all_rows(QUERIES[report], parameters)
    except OperationalError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != "57014":
            raise
        raise DomainError("REPORT_TIMEOUT", "This report took too long. Try a shorter date range.", 503) from exc

    if report == "sales":
        rows = [{"period": row["period"], **{field: int(row[field] or 0) for field in SALES_FIELDS}} for row in raw]
        totals = {field: sum(row[field] for row in rows) for field in SALES_FIELDS}
    else:
        rows = [{**row, "amount_paise": int(row["amount_paise"])} for row in raw]
        totals = {
            "collected_paise": sum(row["amount_paise"] for row in rows if row["kind"] != "TIP"),
            "tips_paise": sum(row["amount_paise"] for row in rows if row["kind"] == "TIP"),
        }
    return {**dates, "rows": rows, "totals": totals}


def _check(report):
    if not settings.REPORTS_ENABLED or report not in REPORTS:
        raise DomainError("NOT_FOUND", "Report not found.", 404)


@staff_route(["GET"], entity="outlet", roles=MANAGERS)
def outlet_report(request, principal, target, outlet_id, report):
    _check(report)
    REPORT_LIMIT.hit(principal.id)
    response = Response(_report(request, outlet_id, report))
    response["Cache-Control"] = "private, no-store"
    return response


def _write_csv(writer, report, result):
    if report == "sales":
        writer.writerow(("period", *SALES_FIELDS))
        writer.writerows([row["period"], *(row[field] for field in SALES_FIELDS)] for row in result["rows"])
        writer.writerow(("Total", *(result["totals"][field] for field in SALES_FIELDS)))
    elif report == "tax":
        tax_report.write_csv(writer, result)
    elif report in operating_reports.READERS:
        operating_reports.write_csv(writer, report, result)
    elif report in detailed_reports.READERS:
        detailed_reports.write_csv(writer, report, result)
    else:
        writer.writerow(("method", "kind", "entries", "amount_paise"))
        writer.writerows((row["method"], row["kind"], row["entries"], row["amount_paise"]) for row in result["rows"])
        writer.writerow(("Total", "COLLECTED", "", result["totals"]["collected_paise"]))
        writer.writerow(("Total", "TIP", "", result["totals"]["tips_paise"]))


def _csv_response(buffer, filename):
    response = HttpResponse("\ufeff" + buffer.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
    response["Cache-Control"] = "private, no-store"
    return response


@staff_route(["GET"], entity="outlet", roles=MANAGERS)
def outlet_export(request, principal, target, outlet_id, report):
    _check(report)
    EXPORT_LIMIT.hit(principal.id)
    result = _report(request, outlet_id, report)
    buffer = StringIO(newline="")
    _write_csv(csv.writer(buffer), report, result)
    start, end = result["from"], result["to"]
    audit(target.tenant_id, outlet_id, principal.id, "report.exported", "outlet", outlet_id,
          after={"report": report, "from": start.isoformat(), "to": end.isoformat(), "grain": result["grain"]})
    return _csv_response(buffer, f"{report}_{start}_{end}")


GROUP_READERS = {
    "overview": lambda params: operating_reports.tenant_overview(params["tenant"], params["start"], params["end"]),
    "sales": lambda params: group_reports.sales(SALES, SALES_FIELDS, params),
    "items": group_reports.items,
    "payments": lambda params: group_reports.payments(PAYMENTS, params),
    "tax": group_reports.tax,
}


def _group_report(request, tenant_id, report):
    today = one("""SELECT coalesce(max(outlet_business_date(id, now())), now()::date) AS day
                   FROM outlet WHERE tenant_id = %s AND active""", [tenant_id])["day"]
    dates = _date_range(request, today)
    _limit_range(dates)
    parameters = {"tenant": tenant_id, "start": dates["from"], "end": dates["to"], "grain": dates["grain"]}
    try:
        with transaction.atomic():
            execute("SET LOCAL statement_timeout = '3s'")
            result = GROUP_READERS[report](parameters)
    except OperationalError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != "57014":
            raise
        raise DomainError("REPORT_TIMEOUT", "This report took too long. Try a shorter date range.", 503) from exc
    return {**dates, **result}


def _check_group(report):
    if report not in GROUP_READERS:
        raise DomainError("NOT_FOUND", "Report not found.", 404)
    _check(report)


@staff_route(["GET"], entity="tenant", scope="tenant", roles={"OWNER"})
def tenant_report(request, principal, target, tenant_id, report):
    _check_group(report)
    TENANT_LIMIT.hit(principal.id)
    response = Response(_group_report(request, tenant_id, report))
    response["Cache-Control"] = "private, no-store"
    return response


@staff_route(["GET"], entity="tenant", scope="tenant", roles={"OWNER"})
def tenant_report_export(request, principal, target, tenant_id, report):
    _check_group(report)
    EXPORT_LIMIT.hit(principal.id)
    result = _group_report(request, tenant_id, report)
    buffer = StringIO(newline="")
    writer = csv.writer(buffer)
    if report != "overview":
        _write_csv(writer, report, result)
        writer.writerow([])
    fields = tuple(result["totals"])
    writer.writerow(("outlet", *fields))
    writer.writerows((operating_reports.csv_text(row["outlet_name"]), *(row[field] for field in fields))
                     for row in result["outlets"])
    writer.writerow(("Total", *(result["totals"][field] for field in fields)))
    start, end = result["from"], result["to"]
    audit(target.tenant_id, None, principal.id, "report.exported", "tenant", tenant_id,
          after={"report": report, "from": start.isoformat(), "to": end.isoformat(), "grain": result["grain"]})
    prefix = "all-outlets" if report == "overview" else f"all-outlets_{report}"
    return _csv_response(buffer, f"{prefix}_{start}_{end}")
