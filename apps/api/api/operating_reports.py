"""Operating reports from dated billing and service records."""
from collections import Counter
from datetime import timedelta

from api.db import all_rows

# Tight index bounds without depending on how a repeated or missing local clock time is
# resolved at a daylight-saving transition. The local date predicate makes the result exact.
BOUNDS = """
bounds AS MATERIALIZED (
    SELECT o.timezone AS tz, s.day_start,
           (%(start)s::date::timestamp AT TIME ZONE 'UTC') - interval '1 day' AS lower,
           (%(end)s::date::timestamp AT TIME ZONE 'UTC') + interval '3 days' AS upper
    FROM outlet o JOIN outlet_billing_settings s ON s.outlet_id = o.id WHERE o.id = %(outlet)s
)
"""

# Consecutive missing or stale days share one bounded direct scan. Ready days use the
# same aggregates from the snapshot. Both branches are read in this statement's snapshot.
_ACTIVITY_DAYS = """
, activity_ready AS MATERIALIZED (
    SELECT d.outlet_id, d.business_date FROM report_activity_day d CROSS JOIN bounds b
    WHERE d.outlet_id = %(outlet)s AND d.business_date BETWEEN %(start)s AND %(end)s
      AND d.business_date < ((now() AT TIME ZONE b.tz) - b.day_start)::date
      AND NOT d.dirty AND d.timezone = b.tz AND d.day_start = b.day_start {ready_filter}
), activity_missing AS (
    SELECT day, day - row_number() OVER (ORDER BY day)::int AS interval_key
    FROM (SELECT %(start)s::date + offset_day AS day
          FROM generate_series(0, %(end)s::date - %(start)s::date) offset_day) dates
    WHERE NOT EXISTS (SELECT 1 FROM activity_ready d WHERE d.business_date = dates.day)
), activity_ranges AS (
    SELECT min(day) AS start_date, max(day) AS end_date FROM activity_missing GROUP BY interval_key
)
"""

ACTIVITY_DAYS = _ACTIVITY_DAYS.format(ready_filter="")
PROGRESS_ACTIVITY_DAYS = _ACTIVITY_DAYS.format(ready_filter="AND d.progress_ready")

ITEMS = "WITH " + BOUNDS + ACTIVITY_DAYS + """
, billed AS (
    SELECT id AS bill_id, false AS credited FROM bill
    WHERE outlet_id = %(outlet)s AND business_date BETWEEN %(start)s AND %(end)s AND status <> 'VOID'
    UNION ALL
    SELECT bill_id, true FROM credit_note
    WHERE outlet_id = %(outlet)s AND business_date BETWEEN %(start)s AND %(end)s
), billed_items AS (
    SELECT l.offering_id,
           sum(bl.quantity) FILTER (WHERE NOT b.credited) AS billed_units,
           sum(bl.complimentary_qty) FILTER (WHERE NOT b.credited) AS complimentary_units,
           sum(bl.net_paise) FILTER (WHERE NOT b.credited) AS net_paise,
           sum(bl.quantity) FILTER (WHERE b.credited) AS credited_units,
           sum(bl.net_paise) FILTER (WHERE b.credited) AS credited_net_paise
    FROM billed b JOIN bill_line bl ON bl.bill_id = b.bill_id
    JOIN order_line l ON l.id = bl.order_line_id
    GROUP BY l.offering_id
), activity_facts AS (
    SELECT s.offering_id, s.served_units, s.cancelled_units
    FROM activity_ready d JOIN report_item_activity_day s USING (outlet_id, business_date)
    UNION ALL
    SELECT s.offering_id, s.served_units, s.cancelled_units
    FROM activity_ranges r CROSS JOIN LATERAL report_item_activity_rows(%(outlet)s, r.start_date, r.end_date) s
), service_items AS (
    SELECT offering_id, sum(served_units) AS served_units, sum(cancelled_units) AS cancelled_units
    FROM activity_facts GROUP BY offering_id
)
SELECT c.name AS category, i.name AS item_name, v.name AS variant_name, v.id AS variant_id, o.id AS offering_id,
       coalesce(b.billed_units, 0) AS billed_units, coalesce(b.complimentary_units, 0) AS complimentary_units,
       coalesce(b.net_paise, 0) AS net_paise, coalesce(b.credited_units, 0) AS credited_units,
       coalesce(b.credited_net_paise, 0) AS credited_net_paise,
       coalesce(s.served_units, 0) AS served_units, coalesce(s.cancelled_units, 0) AS cancelled_units
FROM outlet_offering o JOIN item_variant v ON v.id = o.variant_id
JOIN menu_item i ON i.id = v.item_id JOIN menu_category c ON c.id = i.category_id
LEFT JOIN billed_items b ON b.offering_id = o.id
LEFT JOIN service_items s ON s.offering_id = o.id
WHERE o.outlet_id = %(outlet)s AND (o.active OR b.offering_id IS NOT NULL OR s.offering_id IS NOT NULL)
ORDER BY billed_units DESC, net_paise DESC, c.name, i.name, v.name, o.id
"""

ORDER_ACTIVITY = """
, order_activity AS (
    SELECT d.business_date AS day, h.hour, h.orders, h.ordered_units
    FROM activity_ready d JOIN report_order_hour_day h USING (outlet_id, business_date)
    UNION ALL
    SELECT h.business_date, h.hour, h.orders, h.ordered_units
    FROM activity_ranges r CROSS JOIN LATERAL report_order_hour_rows(%(outlet)s, r.start_date, r.end_date) h
)
"""

HOURS = "WITH " + BOUNDS + ACTIVITY_DAYS + ORDER_ACTIVITY + """
, facts AS (
    SELECT day, hour, orders, ordered_units, 0 AS bills, 0 AS net_sales_paise FROM order_activity
    UNION ALL
    SELECT b.business_date, extract(hour FROM (b.issued_at AT TIME ZONE z.tz))::int,
           0, 0, 1, b.taxable_paise
    FROM bounds z CROSS JOIN bill b
    WHERE b.outlet_id = %(outlet)s AND b.business_date BETWEEN %(start)s AND %(end)s AND b.status <> 'VOID'
    UNION ALL
    SELECT c.business_date, extract(hour FROM (c.issued_at AT TIME ZONE z.tz))::int,
           0, 0, 0, -c.taxable_paise
    FROM bounds z CROSS JOIN credit_note c
    WHERE c.outlet_id = %(outlet)s AND c.business_date BETWEEN %(start)s AND %(end)s
)
SELECT extract(isodow FROM day)::int AS weekday, hour, sum(orders) AS orders, sum(ordered_units) AS ordered_units,
       sum(bills) AS bills, sum(net_sales_paise) AS net_sales_paise
FROM facts GROUP BY 1, 2 ORDER BY 1, 2
"""

ITEM_VALUES = ("billed_units", "complimentary_units", "net_paise", "credited_units", "credited_net_paise",
               "served_units", "cancelled_units")
HOUR_VALUES = ("orders", "ordered_units", "bills", "net_sales_paise")


def _items(parameters):
    raw = all_rows(ITEMS, parameters)
    rows = [{**row, **{field: int(row[field]) for field in ITEM_VALUES}} for row in raw]
    totals = {field: sum(row[field] for row in rows) for field in ITEM_VALUES}
    return {"rows": rows, "totals": totals}


def _hours(parameters):
    start, end = parameters["start"], parameters["end"]
    days = Counter((start + timedelta(days=offset)).isoweekday() for offset in range((end - start).days + 1))
    raw = {(row["weekday"], row["hour"]): row for row in all_rows(HOURS, parameters)}
    rows = [
        {"weekday": weekday, "hour": hour, "business_days": days[weekday],
         **{field: int(raw.get((weekday, hour), {}).get(field, 0)) for field in HOUR_VALUES}}
        for weekday in sorted(days) for hour in range(24)
    ]
    totals = {field: sum(row[field] for row in rows) for field in HOUR_VALUES}
    return {"rows": rows, "totals": totals}


OVERVIEW = "WITH " + BOUNDS + ACTIVITY_DAYS + ORDER_ACTIVITY + """
, report_bills AS MATERIALIZED (
    SELECT id, business_date AS day, status, taxable_paise, total_paise
    FROM bill WHERE outlet_id = %(outlet)s AND status <> 'VOID'
      AND business_date BETWEEN %(start)s AND %(end)s
), facts AS (
    SELECT b.day, 1 AS bills, 0 AS credit_notes, b.taxable_paise AS net_sales_paise,
           b.total_paise AS billed_paise, 0 AS collected_paise, 0 AS tips_paise, 0 AS orders, 0 AS ordered_units,
           CASE WHEN b.status = 'ISSUED' THEN b.total_paise -
               (SELECT coalesce(sum(amount_paise), 0) FROM payment p WHERE p.bill_id = b.id) ELSE 0 END AS outstanding_paise
    FROM report_bills b
    UNION ALL
    SELECT business_date, 0, 1, -taxable_paise, 0, 0, 0, 0, 0, 0
    FROM credit_note WHERE outlet_id = %(outlet)s AND business_date BETWEEN %(start)s AND %(end)s
    UNION ALL
    SELECT business_date, 0, 0, 0, 0, amount_paise, 0, 0, 0, 0
    FROM payment WHERE outlet_id = %(outlet)s AND business_date BETWEEN %(start)s AND %(end)s
    UNION ALL
    SELECT business_date, 0, 0, 0, 0, 0, amount_paise, 0, 0, 0
    FROM tip WHERE outlet_id = %(outlet)s AND business_date BETWEEN %(start)s AND %(end)s
    UNION ALL
    SELECT day, 0, 0, 0, 0, 0, 0, orders, ordered_units, 0 FROM order_activity
)
SELECT day, coalesce(sum(net_sales_paise) FILTER (WHERE bills = 1), 0) AS issued_taxable_paise,
       -coalesce(sum(net_sales_paise) FILTER (WHERE credit_notes = 1), 0) AS credited_taxable_paise,
       sum(bills) AS bills, sum(credit_notes) AS credit_notes,
       sum(net_sales_paise) AS net_sales_paise, sum(billed_paise) AS billed_paise,
       sum(collected_paise) AS collected_paise, sum(tips_paise) AS tips_paise,
       sum(orders) AS orders, sum(ordered_units) AS ordered_units, sum(outstanding_paise) AS outstanding_paise
FROM facts GROUP BY day ORDER BY day
"""

OVERVIEW_FIELDS = ("issued_taxable_paise", "credited_taxable_paise", "bills", "credit_notes", "net_sales_paise", "billed_paise", "collected_paise", "tips_paise",
                   "orders", "ordered_units", "outstanding_paise")


def _overview(parameters):
    start, end = parameters["start"], parameters["end"]
    days = (end - start).days + 1
    # date.min is valid input. Near it there may be only part of a comparison period.
    comparison_start = start.fromordinal(max(1, start.toordinal() - days))
    raw = all_rows(OVERVIEW, {**parameters, "start": comparison_start})
    current, previous = [], []
    for row in raw:
        target = current if row["day"] >= start else previous
        target.append({"day": row["day"], **{field: int(row[field]) for field in OVERVIEW_FIELDS}})
    totals = {field: sum(row[field] for row in current) for field in OVERVIEW_FIELDS}
    comparison = {field: sum(row[field] for row in previous) for field in OVERVIEW_FIELDS} if previous else None
    return {"rows": current, "totals": totals, "comparison": comparison,
            "previous": [{"day": row["day"], "net_sales_paise": row["net_sales_paise"]} for row in previous]}


_OUTLET_TOTALS = ", ".join(f"coalesce(sum(day_stats.{field}), 0) AS {field}" for field in OVERVIEW_FIELDS)
TENANT_OVERVIEW = f"""
SELECT scope_outlet.id AS outlet_id, scope_outlet.name AS outlet_name, totals.*
FROM outlet scope_outlet CROSS JOIN LATERAL (
    SELECT {_OUTLET_TOTALS}
    FROM ({OVERVIEW.replace("%(outlet)s", "scope_outlet.id")}) day_stats
) totals
WHERE scope_outlet.tenant_id = %(tenant)s
ORDER BY scope_outlet.name, scope_outlet.id
"""


def tenant_overview(tenant_id, start, end):
    rows = all_rows(TENANT_OVERVIEW, {"tenant": tenant_id, "start": start, "end": end})
    outlets = [{**row, **{field: int(row[field]) for field in OVERVIEW_FIELDS}} for row in rows]
    return {"outlets": outlets, "totals": {field: sum(row[field] for row in outlets) for field in OVERVIEW_FIELDS}}


HEADERS = {
    "items": ("category", "item_name", "variant_name", *ITEM_VALUES),
    "hours": ("weekday", "hour", "business_days", *HOUR_VALUES),
    "overview": ("day", *OVERVIEW_FIELDS),
}
READERS = {"items": _items, "hours": _hours, "overview": _overview}



def csv_text(value):
    if isinstance(value, str) and value and value.lstrip().startswith(("=", "+", "-", "@", "\uFF1D", "\uFF0B", "\uFF0D", "\uFF20")):
        return "'" + value
    if isinstance(value, str) and value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def write_csv(writer, report, result):
    fields = HEADERS[report]
    writer.writerow(fields)
    writer.writerows([csv_text(row[field]) for field in fields] for row in result["rows"])
    writer.writerow(["Total", *[result["totals"].get(field, "") for field in fields[1:]]])
