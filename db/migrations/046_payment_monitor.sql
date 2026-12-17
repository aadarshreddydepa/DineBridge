BEGIN;
SET LOCAL lock_timeout = '5s';

-- Only coarse levels leave the worker. No outlet identifiers or transaction amounts.
CREATE OR REPLACE FUNCTION payment_queue_health() RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH lag AS (
    SELECT now() - least(
      (SELECT min(next_check_at) FROM payment_attempt WHERE next_check_at IS NOT NULL),
      (SELECT min(next_check_at) FROM gateway_refund WHERE next_check_at IS NOT NULL)
    ) AS age
  )
  SELECT CASE WHEN age > interval '5 minutes' THEN 'fail'
              WHEN age > interval '90 seconds' OR EXISTS (
                SELECT 1 FROM refund_request WHERE status = 'NEEDS_ATTENTION'
                   OR (status = 'OPEN' AND created_at < now() - interval '1 day')
              ) THEN 'degraded'
              ELSE 'ok' END FROM lag
$$;
REVOKE ALL ON FUNCTION payment_queue_health() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION payment_queue_health() TO dinebridge_worker;
INSERT INTO schema_migration(version) VALUES ('046_payment_monitor');
COMMIT;
