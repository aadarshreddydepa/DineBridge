"""Tax from frozen bill groups, with credits dated by the credit note."""
from api.db import one
from api.operating_reports import csv_text

MONEY_FIELDS = ("taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise", "tax_paise")
TOTAL_FIELDS = MONEY_FIELDS + ("round_off_paise", "billed_paise")
GROUP_FIELDS = ("kind", "registration_type", "rate_bp", "hsn_sac") + MONEY_FIELDS
DOCUMENT_FIELDS = ("document_type", "first_number", "last_number", "issued", "cancelled")

QUERY = """
WITH issued AS MATERIALIZED (
    SELECT id, status, document_type, seller_registration_type, series_id, serial_no,
           taxable_paise, cgst_paise, sgst_paise, utgst_paise, round_off_paise, total_paise
    FROM bill WHERE outlet_id = %(outlet)s AND business_date BETWEEN %(start)s AND %(end)s
), credit AS MATERIALIZED (
    SELECT c.bill_id, c.series_id, c.serial_no, b.seller_registration_type, c.taxable_paise,
           c.cgst_paise, c.sgst_paise, c.utgst_paise, c.round_off_paise, c.total_paise
    FROM credit_note c JOIN bill b ON b.id = c.bill_id
    WHERE c.outlet_id = %(outlet)s AND c.business_date BETWEEN %(start)s AND %(end)s
), taxable_docs AS (
    SELECT id AS bill_id, 'BILL' AS kind, seller_registration_type AS registration_type,
           taxable_paise, cgst_paise, sgst_paise, utgst_paise, round_off_paise, total_paise
    FROM issued WHERE status <> 'VOID'
    UNION ALL
    SELECT bill_id, 'CREDIT_NOTE', seller_registration_type,
           taxable_paise, cgst_paise, sgst_paise, utgst_paise, round_off_paise, total_paise
    FROM credit
), group_facts AS (
    SELECT d.kind, d.registration_type, g.rate_bp, g.hsn_sac,
           g.taxable_paise, g.cgst_paise, g.sgst_paise, g.utgst_paise
    FROM taxable_docs d JOIN bill_tax_group g ON g.bill_id = d.bill_id
    WHERE d.registration_type = 'REGULAR'
    UNION ALL
    SELECT kind, registration_type, NULL, NULL, taxable_paise, cgst_paise, sgst_paise, utgst_paise
    FROM taxable_docs WHERE registration_type <> 'REGULAR'
), breakdown AS (
    SELECT kind, registration_type, rate_bp, hsn_sac,
           sum(taxable_paise) AS taxable_paise, sum(cgst_paise) AS cgst_paise,
           sum(sgst_paise) AS sgst_paise, sum(utgst_paise) AS utgst_paise,
           sum(cgst_paise + sgst_paise + utgst_paise) AS tax_paise
    FROM group_facts GROUP BY kind, registration_type, rate_bp, hsn_sac
), totals AS (
    SELECT kind, sum(taxable_paise) AS taxable_paise, sum(cgst_paise) AS cgst_paise,
           sum(sgst_paise) AS sgst_paise, sum(utgst_paise) AS utgst_paise,
           sum(cgst_paise + sgst_paise + utgst_paise) AS tax_paise,
           sum(round_off_paise) AS round_off_paise, sum(total_paise) AS billed_paise
    FROM taxable_docs GROUP BY kind
), numbers AS (
    SELECT series_id, document_type, serial_no, status = 'VOID' AS cancelled FROM issued
    UNION ALL
    SELECT series_id, 'CREDIT_NOTE', serial_no, false FROM credit
), number_ranges AS (
    SELECT series_id, document_type, min(serial_no) AS first, max(serial_no) AS last,
           count(*) FILTER (WHERE NOT cancelled) AS issued, count(*) FILTER (WHERE cancelled) AS cancelled
    FROM numbers GROUP BY series_id, document_type
), documents AS (
    SELECT r.document_type,
           format_document_number(s.prefix, s.fy_start_year, r.first) AS first_number,
           format_document_number(s.prefix, s.fy_start_year, r.last) AS last_number,
           r.issued, r.cancelled
    FROM number_ranges r JOIN invoice_series s ON s.id = r.series_id
)
SELECT coalesce((SELECT jsonb_agg(b ORDER BY kind, registration_type, rate_bp, hsn_sac)
                 FROM breakdown b), '[]'::jsonb) AS rows,
       coalesce((SELECT jsonb_agg(d ORDER BY document_type, first_number, last_number)
                 FROM documents d), '[]'::jsonb) AS documents,
       coalesce((SELECT jsonb_object_agg(kind, to_jsonb(t) - 'kind') FROM totals t), '{}'::jsonb) AS tax_totals
"""


def read(parameters):
    return with_totals(one(QUERY, parameters))


def with_totals(report):
    totals = report["tax_totals"]
    bills = totals.setdefault("BILL", dict.fromkeys(TOTAL_FIELDS, 0))
    credits = totals.setdefault("CREDIT_NOTE", dict.fromkeys(TOTAL_FIELDS, 0))
    report["totals"] = {field: bills[field] - credits[field] for field in TOTAL_FIELDS}
    return report


def write_csv(writer, result):
    writer.writerow(GROUP_FIELDS)
    writer.writerows([row[field] for field in GROUP_FIELDS] for row in result["rows"])
    writer.writerow([])
    writer.writerow(("totals", *TOTAL_FIELDS))
    for key in ("BILL", "CREDIT_NOTE"):
        writer.writerow((key, *(result["tax_totals"][key][field] for field in TOTAL_FIELDS)))
    writer.writerow(("NET", *(result["totals"][field] for field in TOTAL_FIELDS)))
    writer.writerow([])
    fields = ("outlet_name", *DOCUMENT_FIELDS) if "outlets" in result else DOCUMENT_FIELDS
    writer.writerow(fields)
    writer.writerows([csv_text(row[field]) for field in fields] for row in result["documents"])
