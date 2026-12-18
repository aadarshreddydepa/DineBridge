"""Materialize operational item and order counts for closed outlet business dates."""
CANDIDATES = """
WITH coverage AS (
    SELECT o.id AS outlet_id, s.day_start, o.timezone,
           ((now() AT TIME ZONE o.timezone) - s.day_start)::date AS today,
           outlet_business_date(o.id, least(
               (SELECT placed_at FROM orders WHERE outlet_id = o.id ORDER BY placed_at LIMIT 1),
               (SELECT occurred_at FROM line_progress_event WHERE outlet_id = o.id ORDER BY occurred_at LIMIT 1)
           )) AS first_activity
    FROM outlet o JOIN outlet_billing_settings s ON s.outlet_id = o.id
    WHERE (%(outlet)s::uuid IS NULL AND o.active) OR o.id = %(outlet)s::uuid
), dates AS (
    SELECT c.*, c.first_activity + n AS business_date
    FROM coverage c
    CROSS JOIN LATERAL generate_series(
        greatest(0, %(from)s::date - c.first_activity),
        least(coalesce(%(to)s::date, c.today - 1), c.today - 1) - c.first_activity
    ) n
    UNION
    SELECT c.*, d.business_date
    FROM coverage c JOIN report_activity_day d USING (outlet_id)
    WHERE d.dirty AND d.business_date < c.today
      AND d.business_date >= coalesce(%(from)s::date, d.business_date)
      AND d.business_date <= coalesce(%(to)s::date, d.business_date)
)
SELECT r.outlet_id, r.business_date
FROM dates r LEFT JOIN report_activity_day s USING (outlet_id, business_date)
WHERE %(force)s OR s.business_date IS NULL OR s.dirty OR NOT s.progress_ready
   OR s.timezone <> r.timezone OR s.day_start <> r.day_start
ORDER BY s.dirty DESC NULLS LAST, r.business_date, r.outlet_id
LIMIT %(limit)s
"""


def candidates(conn, outlet, start, end, limit, force=False):
    return conn.execute(CANDIDATES, {"outlet": outlet, "from": start, "to": end, "limit": limit, "force": force}).fetchall()


def refresh_day(conn, outlet, day, *, force=False):
    """Replace one closed day's snapshots, returning False for a busy or already current day."""
    with conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '5s'")
        rule = conn.execute("SELECT pg_try_advisory_xact_lock_shared(report_activity_rule_key(%s)) AS locked", [outlet]).fetchone()
        if not rule["locked"]:
            return False
        day_lock = conn.execute("SELECT pg_try_advisory_xact_lock(report_activity_day_key(%s, %s)) AS locked", [outlet, day]).fetchone()
        if not day_lock["locked"]:
            return False
        row = conn.execute("""
            SELECT o.tenant_id, o.timezone, s.day_start
            FROM outlet o JOIN outlet_billing_settings s ON s.outlet_id = o.id
            LEFT JOIN report_activity_day d ON d.outlet_id = o.id AND d.business_date = %(day)s
            WHERE o.id = %(outlet)s AND %(day)s < ((clock_timestamp() AT TIME ZONE o.timezone) - s.day_start)::date
              AND (%(force)s OR d.business_date IS NULL OR d.dirty OR NOT d.progress_ready OR d.timezone <> o.timezone OR d.day_start <> s.day_start)
            """, {"outlet": outlet, "day": day, "force": force}).fetchone()
        if row is None:
            return False

        conn.execute("DELETE FROM report_activity_day WHERE outlet_id = %s AND business_date = %s", [outlet, day])
        conn.execute("""
            INSERT INTO report_activity_day(tenant_id, outlet_id, business_date, timezone, day_start, computed_at, progress_ready)
            VALUES (%s, %s, %s, %s, %s, clock_timestamp(), true)
            """, [row["tenant_id"], outlet, day, row["timezone"], row["day_start"]])
        conn.execute("""
            INSERT INTO report_item_activity_day
                (tenant_id, outlet_id, business_date, offering_id, served_units, cancelled_units)
            SELECT %s, %s, business_date, offering_id, served_units, cancelled_units
            FROM report_item_activity_rows(%s, %s, %s)
            """, [row["tenant_id"], outlet, outlet, day, day])
        conn.execute("""
            INSERT INTO report_order_hour_day(tenant_id, outlet_id, business_date, hour, orders, ordered_units)
            SELECT %s, %s, business_date, hour, orders, ordered_units
            FROM report_order_hour_rows(%s, %s, %s)
            """, [row["tenant_id"], outlet, outlet, day, day])
        conn.execute("""
            INSERT INTO report_progress_activity_day
                (tenant_id, outlet_id, business_date, actor_id, kind, bucket, samples,
                 maximum_seconds, averaged_samples, sum_seconds)
            SELECT %s, %s, p.* FROM report_progress_activity_rows(%s, %s, %s) p
            """, [row["tenant_id"], outlet, outlet, day, day])
    return True
