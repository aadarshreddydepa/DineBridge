BEGIN;

-- The delivery worker reads events of every tenant. It cannot use dinebridge_app (every policy
-- there needs a tenant) and must not use the owner (who can read and change everything).
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dinebridge_worker') THEN
    CREATE ROLE dinebridge_worker NOLOGIN;
  END IF;
END $$;

GRANT USAGE ON SCHEMA public TO dinebridge_worker;
GRANT SELECT ON domain_event TO dinebridge_worker;
GRANT SELECT ON outbox_entry TO dinebridge_worker;
GRANT UPDATE (attempts, next_attempt_at, processed_at, last_error) ON outbox_entry TO dinebridge_worker;

-- TO dinebridge_worker: these give the API role nothing. The existing tenant_isolation policies
-- still apply to the worker too, but with no tenant set they match no row; policies are OR-ed.
CREATE POLICY worker_read ON domain_event FOR SELECT TO dinebridge_worker USING (true);
CREATE POLICY worker_read ON outbox_entry FOR SELECT TO dinebridge_worker USING (true);
CREATE POLICY worker_deliver ON outbox_entry FOR UPDATE TO dinebridge_worker
  USING (true) WITH CHECK (true);

-- Wakes the worker when the inserting transaction commits. One notification per statement.
CREATE FUNCTION notify_outbox() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pg_notify('dinebridge_outbox', '');
  RETURN NULL;
END $$;
CREATE TRIGGER outbox_entry_notify AFTER INSERT ON outbox_entry
FOR EACH STATEMENT EXECUTE FUNCTION notify_outbox();

-- /readyz reports delivery lag. The API role cannot count other tenants' rows, so this
-- definer function returns two numbers and nothing else.
CREATE FUNCTION outbox_status() RETURNS TABLE(pending bigint, oldest_seconds double precision)
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT count(*),
         coalesce(extract(epoch FROM clock_timestamp() - min(e.created_at)), 0)::double precision
  FROM outbox_entry o JOIN domain_event e ON e.id = o.event_id
  WHERE o.processed_at IS NULL
$$;
REVOKE ALL ON FUNCTION outbox_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION outbox_status() TO dinebridge_app, dinebridge_worker;

-- Nothing ever delivered the rows written so far. Do not publish that history on first start.
UPDATE outbox_entry
   SET processed_at = now(),
       last_error = 'not delivered: created before the delivery worker existed'
 WHERE processed_at IS NULL;

INSERT INTO schema_migration(version) VALUES ('013_outbox_delivery');
COMMIT;
