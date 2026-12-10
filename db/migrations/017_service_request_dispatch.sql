BEGIN;

-- One active call per visit and kind. Until now it was one per phone, so a visit can hold several
-- open calls of one kind: keep the oldest. service_request is not a ledger; each removal is audited.
DO $$ DECLARE removed integer; BEGIN
  WITH ranked AS (
    SELECT id, row_number() OVER (PARTITION BY visit_id, kind ORDER BY requested_at, id) AS position
    FROM service_request WHERE status = 'OPEN'
  ), gone AS (
    DELETE FROM service_request sr USING ranked r
    WHERE sr.id = r.id AND r.position > 1
    RETURNING sr.id, sr.tenant_id, sr.outlet_id
  ), logged AS (
    INSERT INTO audit_event(tenant_id, outlet_id, action, entity_type, entity_id, reason)
    SELECT tenant_id, outlet_id, 'service_request.duplicate_removed', 'service_request', id,
           'migration 017: one active request per visit and kind'
    FROM gone RETURNING 1
  )
  SELECT count(*) INTO removed FROM logged;
  RAISE NOTICE 'service_request: removed % duplicate open request(s)', removed;
END $$;

ALTER TABLE service_request
  ADD COLUMN reasons text[] NOT NULL DEFAULT '{}'
    CONSTRAINT service_request_reasons_check CHECK (reasons <@ ARRAY['WATER','CUTLERY','OTHER']),
  ADD COLUMN note text NOT NULL DEFAULT ''
    CONSTRAINT service_request_note_check CHECK (length(note) <= 120),
  ADD COLUMN assigned_to_id uuid,
  ADD COLUMN assigned_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  ADD COLUMN assigned_at timestamptz,
  ADD COLUMN acknowledged_at timestamptz,
  -- The first word of the waiter's name, copied when they acknowledge: guests cannot read staff_user.
  ADD COLUMN acknowledged_name text
    CONSTRAINT service_request_acknowledged_name_check CHECK (length(acknowledged_name) BETWEEN 1 AND 40),
  ADD CONSTRAINT service_request_assignee_fkey FOREIGN KEY (tenant_id, outlet_id, assigned_to_id)
    REFERENCES floor_duty(tenant_id, outlet_id, user_id) ON DELETE RESTRICT,
  ADD CONSTRAINT service_request_assigned_check CHECK ((assigned_to_id IS NULL) = (assigned_at IS NULL));

ALTER TABLE service_request DROP CONSTRAINT service_request_status_check;
ALTER TABLE service_request ADD CONSTRAINT service_request_status_check
  CHECK (status IN ('OPEN','ACKNOWLEDGED','RESOLVED'));

-- Assignment is separate from acknowledgement: an OPEN call may have an assignee who has not reacted.
ALTER TABLE service_request DROP CONSTRAINT service_request_check;
ALTER TABLE service_request ADD CONSTRAINT service_request_check CHECK (
  (status = 'OPEN' AND acknowledged_at IS NULL AND acknowledged_name IS NULL
     AND resolved_at IS NULL AND resolved_by_id IS NULL) OR
  (status = 'ACKNOWLEDGED' AND assigned_to_id IS NOT NULL AND acknowledged_at IS NOT NULL
     AND acknowledged_name IS NOT NULL AND resolved_at IS NULL AND resolved_by_id IS NULL) OR
  (status = 'RESOLVED' AND resolved_at IS NOT NULL AND resolved_by_id IS NOT NULL));

DROP INDEX service_request_open_access_uq;
CREATE UNIQUE INDEX service_request_active_visit_uq ON service_request(visit_id, kind)
  WHERE status <> 'RESOLVED';
DROP INDEX service_request_open_outlet_idx;
CREATE INDEX service_request_open_outlet_idx ON service_request(outlet_id, requested_at)
  WHERE status <> 'RESOLVED';
CREATE INDEX service_request_assignee_idx ON service_request(assigned_to_id)
  WHERE status <> 'RESOLVED';

INSERT INTO schema_migration(version) VALUES ('017_service_request_dispatch');
COMMIT;
