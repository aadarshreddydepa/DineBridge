BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE report_activity_day ADD COLUMN progress_ready boolean NOT NULL DEFAULT false;
CREATE TABLE report_progress_activity_day (
    tenant_id uuid NOT NULL,
    outlet_id uuid NOT NULL,
    business_date date NOT NULL,
    actor_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN (
        'KITCHEN_WAIT','PREPARATION','PASS_WAIT','ORDER_TO_TABLE','READY','SERVED','CANCELLED'
    )),
    bucket smallint NOT NULL CHECK (bucket BETWEEN -1 AND 8),
    samples bigint NOT NULL,
    maximum_seconds integer,
    averaged_samples bigint NOT NULL,
    sum_seconds bigint NOT NULL,
    PRIMARY KEY (outlet_id, business_date, actor_id, kind, bucket),
    FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id),
    FOREIGN KEY (outlet_id, business_date) REFERENCES report_activity_day(outlet_id, business_date) ON DELETE CASCADE
);
ALTER TABLE report_progress_activity_day ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON report_progress_activity_day USING (tenant_id = app_tenant());
REVOKE INSERT, UPDATE, DELETE ON report_progress_activity_day FROM dinebridge_app;

-- Weighted distribution and per-staff counts use one effective transition query, shared
-- by live reports and the closed-day job. Only aggregates survive the refresh.
CREATE FUNCTION report_progress_activity_rows(p_outlet uuid, p_start date, p_end date)
RETURNS TABLE (business_date date, actor_id uuid, kind text, bucket smallint, samples bigint,
               maximum_seconds integer, averaged_samples bigint, sum_seconds bigint)
LANGUAGE sql STABLE AS $$
WITH progress AS MATERIALIZED (
    SELECT e.id, e.line_id, e.from_state, e.to_state, e.quantity, e.actor_id, e.occurred_at,
           ((e.occurred_at AT TIME ZONE o.timezone) - s.day_start)::date AS day
    FROM outlet o JOIN outlet_billing_settings s ON s.outlet_id = o.id
    JOIN line_progress_event e ON e.outlet_id = o.id
    WHERE o.id = p_outlet
      AND e.occurred_at >= (p_start::timestamp AT TIME ZONE 'UTC') - interval '1 day'
      AND e.occurred_at < (p_end::timestamp AT TIME ZONE 'UTC') + interval '3 days'
      AND ((e.occurred_at AT TIME ZONE o.timezone) - s.day_start)::date BETWEEN p_start AND p_end
      AND e.reverses_id IS NULL
      AND NOT EXISTS (SELECT 1 FROM line_progress_event undone WHERE undone.reverses_id = e.id)
), timed AS (
    SELECT p.*, o.placed_at, v.confirmed_at, previous.occurred_at AS previous_at
    FROM progress p JOIN order_line l ON l.id = p.line_id
    JOIN orders o ON o.id = l.order_id JOIN dining_visit v ON v.id = o.visit_id
    LEFT JOIN LATERAL (
        SELECT e.occurred_at FROM line_progress_event e
        WHERE e.line_id = p.line_id AND e.id < p.id AND e.occurred_at <= p.occurred_at
          AND e.to_state = p.from_state AND e.reverses_id IS NULL
          AND NOT EXISTS (SELECT 1 FROM line_progress_event undone WHERE undone.reverses_id = e.id)
        ORDER BY e.id DESC LIMIT 1
    ) previous ON p.to_state IN ('READY', 'SERVED')
    WHERE p.to_state <> 'CANCELLED'
), durations AS (
    SELECT p.day, p.actor_id, measure.kind, p.quantity,
           extract(epoch FROM p.occurred_at - measure.since) AS seconds
    FROM timed p CROSS JOIN LATERAL (
        VALUES ('KITCHEN_WAIT', CASE WHEN p.to_state = 'PREPARING' THEN greatest(p.placed_at, p.confirmed_at) END),
               ('PREPARATION', CASE WHEN p.to_state = 'READY' THEN p.previous_at END),
               ('PASS_WAIT', CASE WHEN p.to_state = 'SERVED' THEN p.previous_at END),
               ('ORDER_TO_TABLE', CASE WHEN p.to_state = 'SERVED' THEN p.placed_at END)
    ) measure(kind, since) WHERE measure.since <= p.occurred_at
), buckets AS (
    SELECT day, actor_id, kind, quantity, seconds,
           width_bucket(seconds, ARRAY[120,300,600,900,1200,1800,2700,3600]::numeric[])::smallint AS bucket
    FROM durations
)
SELECT b.day, b.actor_id, b.kind, b.bucket, sum(b.quantity), max(trunc(b.seconds))::int,
       coalesce(sum(b.quantity) FILTER (WHERE b.seconds <= 14400), 0),
       coalesce(sum(trunc(b.seconds)::bigint * b.quantity) FILTER (WHERE b.seconds <= 14400), 0)::bigint
FROM buckets b GROUP BY 1, 2, 3, 4
UNION ALL
SELECT p.day, p.actor_id, p.to_state, -1::smallint, sum(p.quantity), NULL::int, 0::bigint, 0::bigint
FROM progress p WHERE p.to_state IN ('READY', 'SERVED', 'CANCELLED') GROUP BY 1, 2, 3
$$;

-- A reversed transition can also change which earlier tap an effective later event pairs with.
CREATE OR REPLACE FUNCTION report_activity_progress_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF NEW.reverses_id IS NULL THEN
        PERFORM mark_report_activity_dirty(NEW.outlet_id, NEW.occurred_at);
    ELSE
        PERFORM mark_report_activity_dirty(e.outlet_id, e.occurred_at)
        FROM public.line_progress_event e WHERE e.line_id = NEW.line_id AND e.id >= NEW.reverses_id
        ORDER BY e.id;
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER report_activity_progress_change ON line_progress_event;
CREATE TRIGGER report_activity_progress_change AFTER INSERT ON line_progress_event
FOR EACH ROW EXECUTE FUNCTION report_activity_progress_change();

CREATE OR REPLACE FUNCTION report_activity_order_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        PERFORM mark_report_activity_dirty(OLD.outlet_id, OLD.placed_at);
    END IF;
    IF TG_OP <> 'DELETE' THEN
        PERFORM mark_report_activity_dirty(NEW.outlet_id, NEW.placed_at);
    END IF;
    IF TG_OP = 'UPDATE' AND (OLD.placed_at, OLD.visit_id) IS DISTINCT FROM (NEW.placed_at, NEW.visit_id) THEN
        PERFORM mark_report_activity_dirty(e.outlet_id, e.occurred_at)
        FROM public.order_line l JOIN public.line_progress_event e ON e.line_id = l.id WHERE l.order_id = NEW.id
        ORDER BY e.id;
    END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION report_activity_line_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        PERFORM mark_report_activity_dirty(outlet_id, placed_at) FROM public.orders WHERE id = OLD.order_id;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        PERFORM mark_report_activity_dirty(outlet_id, placed_at) FROM public.orders WHERE id = NEW.order_id;
    END IF;
    IF TG_OP = 'UPDATE' AND (OLD.order_id, OLD.offering_id) IS DISTINCT FROM (NEW.order_id, NEW.offering_id) THEN
        PERFORM mark_report_activity_dirty(outlet_id, occurred_at)
        FROM public.line_progress_event WHERE line_id = NEW.id ORDER BY id;
    END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION report_activity_visit_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF (OLD.status IN ('OPEN', 'CHECKOUT', 'CLOSED')) <> (NEW.status IN ('OPEN', 'CHECKOUT', 'CLOSED')) THEN
        PERFORM mark_report_activity_dirty(outlet_id, placed_at) FROM public.orders
        WHERE visit_id = NEW.id ORDER BY placed_at, id;
    END IF;
    IF OLD.confirmed_at IS DISTINCT FROM NEW.confirmed_at THEN
        PERFORM mark_report_activity_dirty(e.outlet_id, e.occurred_at)
        FROM public.orders o JOIN public.order_line l ON l.order_id = o.id
        JOIN public.line_progress_event e ON e.line_id = l.id
        WHERE o.visit_id = NEW.id AND e.to_state = 'PREPARING' ORDER BY e.id;
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER report_activity_visit_change ON dining_visit;
CREATE TRIGGER report_activity_visit_change AFTER UPDATE OF status, confirmed_at ON dining_visit
FOR EACH ROW WHEN (OLD.status IS DISTINCT FROM NEW.status OR OLD.confirmed_at IS DISTINCT FROM NEW.confirmed_at)
EXECUTE FUNCTION report_activity_visit_change();

INSERT INTO schema_migration(version) VALUES ('039_report_progress_rollups');
COMMIT;
