"""Detailed outlet reports from immutable bills and effective service events."""

from itertools import groupby

from api.db import all_rows
from api.operating_reports import BOUNDS, PROGRESS_ACTIVITY_DAYS, csv_text


def _local_day(value):
    return f"(({value} AT TIME ZONE z.tz) - z.day_start)::date"


def _in_range(value):
    return f"""{value} >= z.lower AND {value} < z.upper
               AND {_local_day(value)} BETWEEN %(start)s AND %(end)s"""


def _effective(alias):
    return f"""{alias}.reverses_id IS NULL AND NOT EXISTS
               (SELECT 1 FROM line_progress_event undone WHERE undone.reverses_id = {alias}.id)"""


PROGRESS = f"""
progress AS MATERIALIZED (
    SELECT e.*, {_local_day('e.occurred_at')} AS day
    FROM bounds z CROSS JOIN line_progress_event e
    WHERE e.outlet_id = %(outlet)s AND {_in_range('e.occurred_at')} AND {_effective('e')}
)
"""

PROGRESS_ACTIVITY = f"""
WITH {BOUNDS}{PROGRESS_ACTIVITY_DAYS},
progress_activity AS (
    SELECT d.business_date AS day, a.actor_id, a.kind, a.bucket, a.samples,
           a.maximum_seconds, a.averaged_samples, a.sum_seconds
    FROM activity_ready d JOIN report_progress_activity_day a USING (outlet_id, business_date)
    UNION ALL
    SELECT a.business_date, a.actor_id, a.kind, a.bucket, a.samples,
           a.maximum_seconds, a.averaged_samples, a.sum_seconds
    FROM activity_ranges r CROSS JOIN LATERAL report_progress_activity_rows(%(outlet)s, r.start_date, r.end_date) a
)
"""

# Combine pre-aggregated progress with live call and visit observations before computing percentiles.
SERVICE = PROGRESS_ACTIVITY + f""",
calls AS MATERIALIZED (
    SELECT {_local_day('r.requested_at')} AS day,
           extract(epoch FROM r.acknowledged_at - r.requested_at) AS answered_seconds,
           extract(epoch FROM r.resolved_at - r.requested_at) AS resolved_seconds
    FROM bounds z CROSS JOIN service_request r
    WHERE r.outlet_id = %(outlet)s AND r.kind = 'WAITER' AND {_in_range('r.requested_at')}
), durations(day, kind, units, seconds) AS (
    SELECT day, 'CALL_RESPONSE', 1, answered_seconds FROM calls WHERE answered_seconds IS NOT NULL
    UNION ALL
    SELECT day, 'CALL_RESOLUTION', 1, resolved_seconds FROM calls WHERE resolved_seconds IS NOT NULL
    UNION ALL
    SELECT {_local_day('v.confirmed_at')}, 'TABLE_ACCEPTANCE', 1,
           extract(epoch FROM v.confirmed_at - v.started_at)
    FROM bounds z CROSS JOIN dining_visit v
    WHERE v.outlet_id = %(outlet)s AND v.confirmed_at > v.started_at
      AND v.confirmed_by_id IS NOT NULL AND {_in_range('v.confirmed_at')}
    UNION ALL
    SELECT {_local_day('v.closed_at')}, 'VISIT_DURATION', 1,
           extract(epoch FROM v.closed_at - coalesce(v.confirmed_at, v.started_at))
    FROM bounds z CROSS JOIN dining_visit v
    WHERE v.outlet_id = %(outlet)s AND v.status = 'CLOSED' AND {_in_range('v.closed_at')}
), samples AS (
    SELECT day, kind, width_bucket(seconds, ARRAY[120,300,600,900,1200,1800,2700,3600]::numeric[]) AS bucket,
           units AS samples, trunc(seconds)::int AS maximum_seconds,
           CASE WHEN seconds <= 14400 THEN units ELSE 0 END AS averaged_samples,
           CASE WHEN seconds <= 14400 THEN trunc(seconds)::bigint * units ELSE 0 END AS sum_seconds
    FROM durations WHERE seconds >= 0
    UNION ALL
    SELECT day, kind, bucket, samples, maximum_seconds, averaged_samples, sum_seconds
    FROM progress_activity WHERE bucket >= 0
), distribution AS (
    SELECT day, kind, bucket, sum(samples)::bigint AS samples, max(maximum_seconds) AS maximum_seconds,
           sum(averaged_samples)::bigint AS averaged_samples, sum(sum_seconds)::bigint AS sum_seconds
    FROM samples GROUP BY GROUPING SETS ((kind, bucket), (kind, day, bucket))
    HAVING grouping(day) = 1 OR kind IN ('PREPARATION','PASS_WAIT')
)
SELECT 'DURATION' AS section, day, kind, bucket, samples, maximum_seconds, averaged_samples, sum_seconds,
       NULL::bigint AS calls, NULL::bigint AS answered,
       NULL::bigint AS within_60_seconds, NULL::bigint AS within_120_seconds
FROM distribution
UNION ALL
SELECT 'CALLS', NULL, NULL, NULL, NULL, NULL, NULL, NULL, count(*), count(answered_seconds),
       count(*) FILTER (WHERE answered_seconds BETWEEN 0 AND 60),
       count(*) FILTER (WHERE answered_seconds BETWEEN 0 AND 120)
FROM calls
ORDER BY section, day NULLS FIRST, kind, bucket
"""

TABLES = f"""
WITH {BOUNDS},
visits AS (
    SELECT v.table_id, count(*) FILTER (WHERE v.status = 'CLOSED') AS visits,
           count(*) FILTER (WHERE v.status = 'VOID' AND v.confirmed_at IS NULL) AS rejected_visits,
           sum(extract(epoch FROM v.closed_at - coalesce(v.confirmed_at, v.started_at))) FILTER
              (WHERE v.status = 'CLOSED') AS duration_sum,
           count(*) FILTER (WHERE v.status = 'CLOSED' AND EXISTS (
               SELECT 1 FROM bill b WHERE b.visit_id = v.id AND b.status = 'PAID')) AS paid_visits
    FROM bounds z CROSS JOIN dining_visit v
    WHERE v.outlet_id = %(outlet)s AND v.status IN ('CLOSED','VOID') AND {_in_range('v.closed_at')}
    GROUP BY v.table_id
), ledger AS (
    SELECT v.table_id, b.taxable_paise AS sales_paise, b.total_paise AS billed_paise, 1 AS bills
    FROM bill b JOIN dining_visit v ON v.id = b.visit_id
    WHERE b.outlet_id = %(outlet)s AND b.status <> 'VOID' AND b.business_date BETWEEN %(start)s AND %(end)s
    UNION ALL
    SELECT v.table_id, -c.taxable_paise, 0, 0
    FROM credit_note c JOIN bill b ON b.id = c.bill_id JOIN dining_visit v ON v.id = b.visit_id
    WHERE c.outlet_id = %(outlet)s AND c.business_date BETWEEN %(start)s AND %(end)s
), sales AS (
    SELECT table_id, sum(sales_paise) AS sales_paise, sum(billed_paise) AS billed_paise, sum(bills) AS bills
    FROM ledger GROUP BY table_id
)
SELECT t.id AS table_id, t.label AS table_label, coalesce(v.visits, 0) AS visits,
       coalesce(v.rejected_visits, 0) AS rejected_visits, coalesce(v.paid_visits, 0) AS paid_visits,
       coalesce(v.duration_sum, 0)::bigint AS duration_sum, coalesce(s.sales_paise, 0)::bigint AS sales_paise,
       coalesce(s.billed_paise, 0)::bigint AS billed_paise, coalesce(s.bills, 0)::bigint AS bills
FROM dining_table t LEFT JOIN visits v ON v.table_id = t.id LEFT JOIN sales s ON s.table_id = t.id
WHERE t.outlet_id = %(outlet)s AND (t.active OR v.table_id IS NOT NULL OR s.table_id IS NOT NULL)
ORDER BY t.label, t.id
"""

ADJUSTMENTS = f"""
WITH {BOUNDS}, {PROGRESS}, entries AS (
    SELECT a.kind, b.business_date AS day, b.invoice_number AS document_number, l.item_name,
           l.variant_name, a.reason, a.granted_by_id AS actor_id, a.units, a.amount_paise
    FROM bill b JOIN bill_adjustment a ON a.bill_id = b.id LEFT JOIN bill_line l ON l.id = a.bill_line_id
    WHERE b.outlet_id = %(outlet)s AND b.status <> 'VOID' AND a.kind <> 'SERVICE_CHARGE'
      AND b.business_date BETWEEN %(start)s AND %(end)s
    UNION ALL
    SELECT 'BILL_CANCELLED', {_local_day('b.voided_at')}, b.invoice_number, NULL, NULL,
           b.void_reason, b.voided_by_id, NULL, b.total_paise
    FROM bounds z CROSS JOIN bill b
    WHERE b.outlet_id = %(outlet)s AND b.status = 'VOID' AND {_in_range('b.voided_at')}
    UNION ALL
    SELECT 'CREDIT_NOTE', c.business_date, c.credit_note_number, NULL, NULL, c.reason,
           c.issued_by_id, NULL, c.total_paise
    FROM credit_note c WHERE c.outlet_id = %(outlet)s AND c.business_date BETWEEN %(start)s AND %(end)s
    UNION ALL
    SELECT 'ITEM_CANCELLED', p.day, NULL, l.item_name_snapshot, l.variant_name_snapshot, p.reason,
           p.actor_id, p.quantity, NULL
    FROM progress p JOIN order_line l ON l.id = p.line_id WHERE p.to_state = 'CANCELLED'
)
SELECT e.kind, e.day, e.document_number, e.item_name, e.variant_name, e.reason, u.full_name AS granted_by,
       count(*) AS entries, sum(e.units) AS units, sum(e.amount_paise)::bigint AS amount_paise
FROM entries e LEFT JOIN staff_user u ON u.id = e.actor_id
GROUP BY e.kind, e.day, e.document_number, e.item_name, e.variant_name, e.reason, e.actor_id, u.full_name
ORDER BY e.day DESC, e.kind, e.document_number, e.item_name, e.variant_name, e.reason, e.actor_id
"""

STAFF = PROGRESS_ACTIVITY + f""",
facts AS (
    SELECT actor_id, kind, samples AS weight, NULL::bigint AS amount_paise, NULL::numeric AS seconds
    FROM progress_activity WHERE bucket = -1
    UNION ALL
    SELECT coalesce(r.assigned_to_id, r.resolved_by_id), 'CALL', 1, NULL,
           extract(epoch FROM r.acknowledged_at - r.requested_at)
    FROM bounds z CROSS JOIN service_request r WHERE r.outlet_id = %(outlet)s AND r.kind = 'WAITER'
      AND {_in_range('r.acknowledged_at')}
    UNION ALL
    SELECT a.granted_by_id, 'DISCOUNT', 1, a.amount_paise, NULL
    FROM bill b JOIN bill_adjustment a ON a.bill_id = b.id
    WHERE b.outlet_id = %(outlet)s AND b.status <> 'VOID' AND a.kind <> 'SERVICE_CHARGE'
      AND b.business_date BETWEEN %(start)s AND %(end)s
    UNION ALL
    SELECT b.voided_by_id, 'VOID', 1, NULL, NULL
    FROM bounds z CROSS JOIN bill b
    WHERE b.outlet_id = %(outlet)s AND b.status = 'VOID' AND {_in_range('b.voided_at')}
    UNION ALL
    SELECT s.staff_user_id, 'TIP', sign(s.amount_paise)::int, s.amount_paise, NULL
    FROM tip_share s JOIN tip t ON t.id = s.tip_id
    WHERE t.outlet_id = %(outlet)s AND t.business_date BETWEEN %(start)s AND %(end)s
), stats AS (
    SELECT actor_id,
           coalesce(sum(weight) FILTER (WHERE kind = 'READY'), 0)::bigint AS prepared_units,
           coalesce(sum(weight) FILTER (WHERE kind = 'SERVED'), 0)::bigint AS served_units,
           coalesce(sum(weight) FILTER (WHERE kind = 'CANCELLED'), 0)::bigint AS cancelled_units,
           coalesce(sum(weight) FILTER (WHERE kind = 'CALL'), 0)::bigint AS answered_calls,
           coalesce(sum(weight) FILTER (WHERE kind = 'DISCOUNT'), 0)::bigint AS discounts,
           coalesce(sum(amount_paise) FILTER (WHERE kind = 'DISCOUNT'), 0)::bigint AS discounts_paise,
           coalesce(sum(weight) FILTER (WHERE kind = 'VOID'), 0)::bigint AS voided_bills,
           coalesce(sum(weight) FILTER (WHERE kind = 'TIP'), 0)::bigint AS tip_shares,
           coalesce(sum(amount_paise) FILTER (WHERE kind = 'TIP'), 0)::bigint AS tips_paise,
           coalesce(sum(weight) FILTER (WHERE kind = 'CALL' AND seconds BETWEEN 0 AND 14400), 0)::bigint AS call_n,
           coalesce(sum(weight * seconds) FILTER (WHERE kind = 'CALL' AND seconds BETWEEN 0 AND 14400), 0)::bigint AS call_sum
    FROM facts WHERE actor_id IS NOT NULL GROUP BY actor_id
), pass AS (
    SELECT actor_id, sum(averaged_samples)::bigint AS pass_n, sum(sum_seconds)::bigint AS pass_sum
    FROM progress_activity WHERE kind = 'PASS_WAIT' GROUP BY actor_id
)
SELECT s.*, coalesce(p.pass_n, 0) AS pass_n, coalesce(p.pass_sum, 0) AS pass_sum, coalesce(u.full_name, 'Former staff') AS staff_name, roles.role
FROM stats s LEFT JOIN pass p ON p.actor_id = s.actor_id LEFT JOIN staff_user u ON u.id = s.actor_id
LEFT JOIN LATERAL (
    SELECT string_agg(DISTINCT lower(m.role), ', ' ORDER BY lower(m.role)) AS role
    FROM staff_membership m JOIN outlet o ON o.id = %(outlet)s
    WHERE m.user_id = s.actor_id AND m.tenant_id = o.tenant_id AND (m.outlet_id IS NULL OR m.outlet_id = o.id)
) roles ON true
ORDER BY staff_name, s.actor_id
"""

DURATION_BUCKETS = ("Under 2 min", "2–5 min", "5–10 min", "10–15 min", "15–20 min",
                    "20–30 min", "30–45 min", "45–60 min", "60 min or more")


def _average(value, count):
    return round(value / count) if count else None


def _duration(parts):
    first = parts[0]
    count = sum(p["samples"] for p in parts)
    count_averaged = sum(p["averaged_samples"] or 0 for p in parts)
    total = sum(int(p["sum_seconds"] or 0) for p in parts)
    values = {"day": first["day"], "kind": first["kind"], "samples": count, "averaged_samples": count_averaged,
              "average_seconds": _average(total, count_averaged),
              "maximum_seconds": max(p["maximum_seconds"] for p in parts), "median": None, "p90": None}
    if count >= 20:
        remaining = [("median", (count + 1) // 2), ("p90", (count * 9 + 9) // 10)]
        seen = 0
        for part in parts:
            seen += part["samples"]
            while remaining and seen >= remaining[0][1]:
                key, _ = remaining.pop(0)
                values[key] = DURATION_BUCKETS[part["bucket"]]
    return values


def _service(parameters):
    calls, *parts = all_rows(SERVICE, parameters)
    rows = [_duration(list(samples)) for _, samples in groupby(parts, lambda row: (row["day"], row["kind"]))]
    totals = {field: calls[field] for field in ("calls", "answered", "within_60_seconds", "within_120_seconds")}
    return {"rows": rows, "totals": totals}


TABLE_ADDITIVE = ("visits", "rejected_visits", "paid_visits", "duration_sum", "sales_paise", "billed_paise", "bills")


def _tables(parameters):
    days = (parameters["end"] - parameters["start"]).days + 1

    def metrics(row):
        return {**row, "average_visit_seconds": _average(row["duration_sum"], row["visits"]),
                "turns_per_day": round(row["paid_visits"] / days, 2),
                "average_bill_paise": _average(row["billed_paise"], row["bills"])}

    rows = all_rows(TABLES, parameters)
    totals = {field: sum(row[field] for row in rows) for field in TABLE_ADDITIVE}
    return {"rows": [metrics(row) for row in rows], "totals": metrics(totals)}


def _adjustments(parameters):
    rows = all_rows(ADJUSTMENTS, parameters)
    totals = {}
    for row in rows:
        summary = totals.setdefault(row["kind"], {"entries": 0, "units": 0, "amount_paise": 0})
        for field in summary:
            summary[field] += row[field] or 0
    return {"rows": rows, "totals": {}, "adjustment_totals": totals}


STAFF_ADDITIVE = ("prepared_units", "served_units", "cancelled_units", "answered_calls", "discounts",
                  "discounts_paise", "voided_bills", "tip_shares", "tips_paise", "pass_n", "pass_sum", "call_n", "call_sum")


def _staff(parameters):
    def metrics(row):
        return {**{key: value for key, value in row.items() if key not in {"pass_n", "pass_sum", "call_n", "call_sum"}},
                "average_pass_seconds": _average(row["pass_sum"], row["pass_n"]),
                "average_call_seconds": _average(row["call_sum"], row["call_n"])}

    rows = all_rows(STAFF, parameters)
    totals = {field: sum(row[field] for row in rows) for field in STAFF_ADDITIVE}
    return {"rows": [metrics(row) for row in rows], "totals": metrics(totals)}


# What a table did in one visit. Nobody is identified, so guests are never linked between visits.
GUESTS = f"""
WITH {BOUNDS}, kept AS MATERIALIZED (
    SELECT v.id AS visit_id, {_local_day('v.closed_at')} AS day, i.id AS item_id, i.name AS item_name,
           l.quantity - l.cancelled_qty AS units,
           dense_rank() OVER (PARTITION BY v.id ORDER BY o.placed_at, length(o.display_ref), o.display_ref) AS round
    FROM bounds z CROSS JOIN dining_visit v
    JOIN orders o ON o.visit_id = v.id
    JOIN order_line l ON l.order_id = o.id AND l.quantity > l.cancelled_qty
    JOIN outlet_offering f ON f.id = l.offering_id
    JOIN item_variant p ON p.id = f.variant_id JOIN menu_item i ON i.id = p.item_id
    WHERE v.outlet_id = %(outlet)s AND v.status = 'CLOSED' AND {_in_range('v.closed_at')}
), visits AS (
    SELECT visit_id, day, max(round) AS orders FROM kept GROUP BY visit_id, day
), days AS (
    SELECT v.day, least(v.orders, 4) AS size, count(*) AS visits, sum(v.orders) AS orders,
           count(b.id) AS bills, coalesce(sum(b.taxable_paise), 0)::bigint AS sales_paise
    FROM visits v LEFT JOIN bill b ON b.visit_id = v.visit_id AND b.status <> 'VOID'
    GROUP BY 1, 2
), dishes AS (
    SELECT DISTINCT visit_id, item_id, item_name FROM kept
), pairs AS (
    SELECT least(one.item_name, two.item_name) AS first_item, greatest(one.item_name, two.item_name) AS second_item,
           count(*) AS visits
    FROM dishes one JOIN dishes two ON two.visit_id = one.visit_id AND two.item_id > one.item_id
    GROUP BY one.item_id, two.item_id, 1, 2 HAVING count(*) > 1
    ORDER BY visits DESC, 1, 2 LIMIT 8
), later AS (
    SELECT item_name, sum(units) AS units FROM kept WHERE round > 1
    GROUP BY item_id, item_name ORDER BY units DESC, item_name LIMIT 8
)
SELECT (SELECT coalesce(json_agg(days ORDER BY day, size), '[]') FROM days) AS days,
       (SELECT coalesce(json_agg(pairs), '[]') FROM pairs) AS pairs,
       (SELECT coalesce(json_agg(later), '[]') FROM later) AS later_items
"""
GUEST_FIELDS = ("visits", "reordered_visits", "orders", "bills", "sales_paise")


def _guests(parameters):
    found = all_rows(GUESTS, parameters)[0]
    days, sizes = {}, {size: dict.fromkeys(GUEST_FIELDS, 0) for size in range(1, 5)}
    for part in found["days"]:
        part["reordered_visits"] = part["visits"] if part["size"] > 1 else 0
        day = days.setdefault(part["day"], {"day": part["day"], **dict.fromkeys(GUEST_FIELDS, 0)})
        for field in GUEST_FIELDS:
            day[field] += part[field]
            sizes[part["size"]][field] += part[field]
    rows = list(days.values())
    return {"rows": rows, "totals": {field: sum(row[field] for row in rows) for field in GUEST_FIELDS},
            "orders_per_visit": [{"size": size, **values} for size, values in sizes.items() if values["visits"]],
            "pairs": found["pairs"], "later_items": found["later_items"]}


READERS = {"guests": _guests, "service": _service, "tables": _tables, "adjustments": _adjustments, "staff": _staff}
HEADERS = {
    "guests": ("day", *GUEST_FIELDS),
    "service": ("day", "kind", "samples", "averaged_samples", "average_seconds", "median", "p90", "maximum_seconds"),
    "tables": ("table_label", "visits", "rejected_visits", "paid_visits", "turns_per_day", "average_visit_seconds",
               "sales_paise", "bills", "average_bill_paise"),
    "adjustments": ("kind", "day", "document_number", "item_name", "variant_name", "reason", "granted_by", "entries",
                    "units", "amount_paise"),
    "staff": ("staff_name", "role", "prepared_units", "served_units", "average_pass_seconds", "answered_calls",
              "average_call_seconds", "cancelled_units", "discounts", "discounts_paise", "voided_bills", "tip_shares",
              "tips_paise"),
}


def write_csv(writer, report, result):
    fields = HEADERS[report]
    writer.writerow(fields)
    writer.writerows([csv_text(row[field]) for field in fields] for row in result["rows"])
    if report in {"guests", "tables", "staff"}:
        writer.writerow(["Total", *[result["totals"].get(field, "") for field in fields[1:]]])
    elif report == "service":
        writer.writerow([])
        writer.writerow(result["totals"])
        writer.writerow(result["totals"].values())
    else:
        writer.writerow([])
        writer.writerow(("kind", "entries", "units", "amount_paise"))
        writer.writerows((kind, summary["entries"], summary["units"], summary["amount_paise"])
                         for kind, summary in result["adjustment_totals"].items())
