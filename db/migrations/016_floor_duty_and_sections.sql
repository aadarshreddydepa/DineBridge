BEGIN;

-- Who is on the floor. One row per person per outlet, created the first time they go on duty and
-- never deleted (tasks and tables reference it). on_duty_until NULL or in the past: off duty.
CREATE TABLE floor_duty (
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  user_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  on_duty_until timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (outlet_id, user_id),
  UNIQUE (tenant_id, outlet_id, user_id),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT
);

-- Reading needs only the tenant: a guest's call is routed inside the guest's own transaction, and
-- the table holds user IDs and a timestamp, no names. Writing needs a signed-in member of the tenant.
ALTER TABLE floor_duty ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_read ON floor_duty FOR SELECT USING (tenant_id = app_tenant());
CREATE POLICY staff_insert ON floor_duty FOR INSERT
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
CREATE POLICY staff_update ON floor_duty FOR UPDATE
  USING (tenant_id = app_tenant() AND app_staff_in_tenant())
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
-- Migration 008 grants the API role full DML on every new table. Rows here are never deleted.
REVOKE DELETE ON floor_duty FROM dinebridge_app;

-- A table's section: the one waiter new calls and ready food at this table are routed to.
ALTER TABLE dining_table
  ADD COLUMN waiter_id uuid,
  ADD CONSTRAINT dining_table_waiter_fkey FOREIGN KEY (tenant_id, outlet_id, waiter_id)
    REFERENCES floor_duty(tenant_id, outlet_id, user_id) ON DELETE RESTRICT;
CREATE INDEX dining_table_waiter_idx ON dining_table(waiter_id) WHERE waiter_id IS NOT NULL;

INSERT INTO schema_migration(version) VALUES ('016_floor_duty_and_sections');
COMMIT;
