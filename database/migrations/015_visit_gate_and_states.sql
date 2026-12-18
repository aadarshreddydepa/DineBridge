BEGIN;

-- How a table's visit may start (api/services.py::place_order). Existing outlets keep today's
-- behaviour; an outlet created from now on holds a table's first order until staff accept it.
ALTER TABLE outlet
  ADD COLUMN visit_gate text NOT NULL DEFAULT 'NONE'
  CONSTRAINT outlet_visit_gate_check CHECK (visit_gate IN ('NONE','ACCEPT_FIRST_ORDER','STAFF_OPENS'));
ALTER TABLE outlet ALTER COLUMN visit_gate SET DEFAULT 'ACCEPT_FIRST_ORDER';

-- The default keeps code that inserts a visit without naming the column valid during the deploy.
-- New code writes NULL for a PENDING visit.
ALTER TABLE dining_visit
  ADD COLUMN confirmed_at timestamptz DEFAULT now(),
  ADD COLUMN confirmed_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT;
UPDATE dining_visit SET confirmed_at = started_at;

ALTER TABLE dining_visit DROP CONSTRAINT dining_visit_status_check;
ALTER TABLE dining_visit ADD CONSTRAINT dining_visit_status_check
  CHECK (status IN ('PENDING','OPEN','CHECKOUT','CLOSED','VOID'));

-- PENDING: started by a guest, not yet confirmed by staff; its orders are held.
-- VOID: rejected or released without a bill.
ALTER TABLE dining_visit DROP CONSTRAINT dining_visit_check;
ALTER TABLE dining_visit ADD CONSTRAINT dining_visit_check CHECK (
  (status = 'PENDING' AND confirmed_at IS NULL AND checkout_at IS NULL AND closed_at IS NULL) OR
  (status = 'OPEN' AND confirmed_at IS NOT NULL AND checkout_at IS NULL AND closed_at IS NULL) OR
  (status = 'CHECKOUT' AND confirmed_at IS NOT NULL AND checkout_at IS NOT NULL AND closed_at IS NULL) OR
  (status = 'CLOSED' AND confirmed_at IS NOT NULL AND checkout_at IS NOT NULL AND closed_at IS NOT NULL) OR
  (status = 'VOID' AND checkout_at IS NULL AND closed_at IS NOT NULL));
ALTER TABLE dining_visit ADD CONSTRAINT dining_visit_confirmed_check
  CHECK (confirmed_by_id IS NULL OR confirmed_at IS NOT NULL);

-- A table is occupied while its visit is pending, open or in checkout.
DROP INDEX dining_visit_active_table_uq;
CREATE UNIQUE INDEX dining_visit_active_table_uq ON dining_visit(table_id)
  WHERE status IN ('PENDING','OPEN','CHECKOUT');

COMMENT ON COLUMN outlet.visit_gate IS 'NONE: first order opens the visit. ACCEPT_FIRST_ORDER: it waits for staff. STAFF_OPENS: staff open the table first';
COMMENT ON COLUMN dining_visit.confirmed_at IS 'When staff confirmed the guests are at the table; NULL while PENDING';

INSERT INTO schema_migration(version) VALUES ('015_visit_gate_and_states');
COMMIT;
