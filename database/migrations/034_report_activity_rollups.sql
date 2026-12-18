BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE report_activity_day (
    tenant_id uuid NOT NULL,
    outlet_id uuid NOT NULL,
    business_date date NOT NULL,
    timezone text NOT NULL,
    day_start time NOT NULL,
    computed_at timestamptz NOT NULL,
    dirty boolean NOT NULL DEFAULT false,
    PRIMARY KEY (outlet_id, business_date),
    FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id)
);

CREATE TABLE report_item_activity_day (
    tenant_id uuid NOT NULL,
    outlet_id uuid NOT NULL,
    business_date date NOT NULL,
    offering_id uuid NOT NULL,
    served_units bigint NOT NULL,
    cancelled_units bigint NOT NULL,
    PRIMARY KEY (outlet_id, business_date, offering_id),
    FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id),
    FOREIGN KEY (outlet_id, business_date) REFERENCES report_activity_day(outlet_id, business_date) ON DELETE CASCADE
);

CREATE TABLE report_order_hour_day (
    tenant_id uuid NOT NULL,
    outlet_id uuid NOT NULL,
    business_date date NOT NULL,
    hour smallint NOT NULL CHECK (hour BETWEEN 0 AND 23),
    orders bigint NOT NULL,
    ordered_units bigint NOT NULL,
    PRIMARY KEY (outlet_id, business_date, hour),
    FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id),
    FOREIGN KEY (outlet_id, business_date) REFERENCES report_activity_day(outlet_id, business_date) ON DELETE CASCADE
);

ALTER TABLE report_activity_day ENABLE ROW LEVEL SECURITY;
ALTER TABLE report_item_activity_day ENABLE ROW LEVEL SECURITY;
ALTER TABLE report_order_hour_day ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON report_activity_day USING (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON report_item_activity_day USING (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON report_order_hour_day USING (tenant_id = app_tenant());
REVOKE INSERT, UPDATE, DELETE ON report_activity_day, report_item_activity_day, report_order_hour_day FROM dinebridge_app;

-- Broad UTC index bounds and exact local-date filtering include both sides of a DST fold.
CREATE FUNCTION report_item_activity_rows(p_outlet uuid, p_start date, p_end date)
RETURNS TABLE (business_date date, offering_id uuid, served_units bigint, cancelled_units bigint)
LANGUAGE sql STABLE AS $$
    SELECT ((e.occurred_at AT TIME ZONE o.timezone) - s.day_start)::date, l.offering_id,
           coalesce(sum(e.quantity) FILTER (WHERE e.to_state = 'SERVED'), 0),
           coalesce(sum(e.quantity) FILTER (WHERE e.to_state = 'CANCELLED'), 0)
    FROM outlet o JOIN outlet_billing_settings s ON s.outlet_id = o.id
    JOIN line_progress_event e ON e.outlet_id = o.id
    JOIN order_line l ON l.id = e.line_id
    WHERE o.id = p_outlet
      AND e.occurred_at >= (p_start::timestamp AT TIME ZONE 'UTC') - interval '1 day'
      AND e.occurred_at < (p_end::timestamp AT TIME ZONE 'UTC') + interval '3 days'
      AND ((e.occurred_at AT TIME ZONE o.timezone) - s.day_start)::date BETWEEN p_start AND p_end
      AND e.to_state IN ('SERVED', 'CANCELLED') AND e.reverses_id IS NULL
      AND NOT EXISTS (SELECT 1 FROM line_progress_event r WHERE r.reverses_id = e.id)
    GROUP BY 1, 2
$$;

CREATE FUNCTION report_order_hour_rows(p_outlet uuid, p_start date, p_end date)
RETURNS TABLE (business_date date, hour smallint, orders bigint, ordered_units bigint)
LANGUAGE sql STABLE AS $$
    SELECT ((o.placed_at AT TIME ZONE a.timezone) - s.day_start)::date,
           extract(hour FROM o.placed_at AT TIME ZONE a.timezone)::smallint,
           count(*), coalesce(sum((SELECT sum(l.quantity) FROM order_line l WHERE l.order_id = o.id)), 0)::bigint
    FROM outlet a JOIN outlet_billing_settings s ON s.outlet_id = a.id
    JOIN orders o ON o.outlet_id = a.id JOIN dining_visit v ON v.id = o.visit_id
    WHERE a.id = p_outlet
      AND o.placed_at >= (p_start::timestamp AT TIME ZONE 'UTC') - interval '1 day'
      AND o.placed_at < (p_end::timestamp AT TIME ZONE 'UTC') + interval '3 days'
      AND ((o.placed_at AT TIME ZONE a.timezone) - s.day_start)::date BETWEEN p_start AND p_end
      AND v.status IN ('OPEN', 'CHECKOUT', 'CLOSED')
    GROUP BY 1, 2
$$;

-- A closed day is publishable only if no source transaction can commit a change behind its
-- refresh. Source writes share the day lock; the job tries for an exclusive day lock. A separate
-- rule lock makes date mapping and changes to timezone or cutover agree on both sides.
CREATE FUNCTION report_activity_rule_key(p_outlet uuid) RETURNS bigint
LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT hashtextextended('report-activity:rule:' || p_outlet::text, 0)
$$;

CREATE FUNCTION report_activity_day_key(p_outlet uuid, p_date date) RETURNS bigint
LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT hashtextextended('report-activity:day:' || p_outlet::text || ':' || (p_date - date '2000-01-01')::text, 0)
$$;

CREATE FUNCTION mark_report_activity_dirty(p_outlet uuid, p_at timestamptz) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE day date;
BEGIN
    PERFORM pg_advisory_xact_lock_shared(report_activity_rule_key(p_outlet));
    day := outlet_business_date(p_outlet, p_at);
    PERFORM pg_advisory_xact_lock_shared(report_activity_day_key(p_outlet, day));
    UPDATE report_activity_day SET dirty = true
    WHERE outlet_id = p_outlet AND business_date = day AND NOT dirty;
END $$;

CREATE FUNCTION report_activity_order_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        PERFORM mark_report_activity_dirty(OLD.outlet_id, OLD.placed_at);
    END IF;
    IF TG_OP <> 'DELETE' THEN
        PERFORM mark_report_activity_dirty(NEW.outlet_id, NEW.placed_at);
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER report_activity_order_change
AFTER INSERT OR UPDATE OF visit_id, placed_at, outlet_id OR DELETE ON orders
FOR EACH ROW EXECUTE FUNCTION report_activity_order_change();

CREATE FUNCTION report_activity_line_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        PERFORM mark_report_activity_dirty(outlet_id, placed_at) FROM orders WHERE id = OLD.order_id;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        PERFORM mark_report_activity_dirty(outlet_id, placed_at) FROM orders WHERE id = NEW.order_id;
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.offering_id IS DISTINCT FROM NEW.offering_id THEN
        PERFORM mark_report_activity_dirty(outlet_id, occurred_at)
        FROM line_progress_event WHERE line_id = NEW.id AND to_state IN ('SERVED', 'CANCELLED');
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER report_activity_line_change
AFTER INSERT OR UPDATE OF order_id, quantity, offering_id OR DELETE ON order_line
FOR EACH ROW EXECUTE FUNCTION report_activity_line_change();

CREATE FUNCTION report_activity_visit_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    PERFORM mark_report_activity_dirty(outlet_id, placed_at)
    FROM orders WHERE visit_id = NEW.id;
    RETURN NULL;
END $$;
CREATE TRIGGER report_activity_visit_change AFTER UPDATE OF status ON dining_visit
FOR EACH ROW WHEN (
    (OLD.status IN ('OPEN', 'CHECKOUT', 'CLOSED')) <> (NEW.status IN ('OPEN', 'CHECKOUT', 'CLOSED'))
) EXECUTE FUNCTION report_activity_visit_change();

CREATE FUNCTION report_activity_progress_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF NEW.reverses_id IS NOT NULL THEN
        PERFORM mark_report_activity_dirty(outlet_id, occurred_at) FROM line_progress_event
        WHERE id = NEW.reverses_id AND to_state IN ('SERVED', 'CANCELLED');
    ELSE
        PERFORM mark_report_activity_dirty(NEW.outlet_id, NEW.occurred_at);
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER report_activity_progress_change AFTER INSERT ON line_progress_event
FOR EACH ROW WHEN (NEW.to_state IN ('SERVED', 'CANCELLED') OR NEW.reverses_id IS NOT NULL)
EXECUTE FUNCTION report_activity_progress_change();

CREATE FUNCTION report_activity_rule_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE target_outlet uuid;
BEGIN
    IF TG_TABLE_NAME = 'outlet' THEN
        target_outlet := OLD.id;
    ELSE
        target_outlet := OLD.outlet_id;
    END IF;
    PERFORM pg_advisory_xact_lock(report_activity_rule_key(target_outlet));
    UPDATE report_activity_day SET dirty = true WHERE outlet_id = target_outlet AND NOT dirty;
    RETURN NEW;
END $$;
CREATE TRIGGER report_activity_timezone_change BEFORE UPDATE OF timezone ON outlet
FOR EACH ROW WHEN (OLD.timezone IS DISTINCT FROM NEW.timezone) EXECUTE FUNCTION report_activity_rule_change();
CREATE TRIGGER report_activity_day_start_change BEFORE UPDATE OF day_start ON outlet_billing_settings
FOR EACH ROW WHEN (OLD.day_start IS DISTINCT FROM NEW.day_start) EXECUTE FUNCTION report_activity_rule_change();

REVOKE EXECUTE ON FUNCTION mark_report_activity_dirty(uuid, timestamptz), report_activity_order_change(),
    report_activity_line_change(), report_activity_visit_change(), report_activity_progress_change(),
    report_activity_rule_change() FROM PUBLIC;

INSERT INTO schema_migration(version) VALUES ('034_report_activity_rollups');
COMMIT;
