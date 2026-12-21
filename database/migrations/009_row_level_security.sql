BEGIN;

-- Standard policy for every table that carries tenant_id.
-- Not FORCEd: the owner role stays exempt so migrations and management commands work.
DO $$ DECLARE t text; BEGIN
  FOR t IN
    SELECT c.table_name FROM information_schema.columns c
    JOIN information_schema.tables tb ON tb.table_schema = c.table_schema AND tb.table_name = c.table_name
    WHERE c.table_schema = 'public' AND c.column_name = 'tenant_id' AND tb.table_type = 'BASE TABLE'
      AND c.table_name <> 'staff_membership'
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())', t);
  END LOOP;
END $$;

ALTER TABLE tenant ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenant USING (id = app_tenant()) WITH CHECK (id = app_tenant());

-- Staff can always read their own memberships (needed before a tenant is chosen).
ALTER TABLE staff_membership ENABLE ROW LEVEL SECURITY;
CREATE POLICY membership_read ON staff_membership FOR SELECT
  USING (tenant_id = app_tenant() OR user_id = app_staff());
CREATE POLICY membership_insert ON staff_membership FOR INSERT WITH CHECK (tenant_id = app_tenant());
CREATE POLICY membership_update ON staff_membership FOR UPDATE
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

-- Accounts are global. A tenant sees its own members; only the account holder can change it.
ALTER TABLE staff_user ENABLE ROW LEVEL SECURITY;
CREATE POLICY staff_user_read ON staff_user FOR SELECT
  USING (id = app_staff() OR EXISTS (
    SELECT 1 FROM staff_membership m WHERE m.user_id = staff_user.id AND m.tenant_id = app_tenant()));
CREATE POLICY staff_user_insert ON staff_user FOR INSERT WITH CHECK (app_tenant() IS NOT NULL);
CREATE POLICY staff_user_update ON staff_user FOR UPDATE
  USING (id = app_staff()) WITH CHECK (id = app_staff());

ALTER TABLE staff_session ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_sessions ON staff_session USING (user_id = app_staff()) WITH CHECK (user_id = app_staff());

-- No policy: the app role reaches this table only through SECURITY DEFINER functions.
ALTER TABLE staff_credential_token ENABLE ROW LEVEL SECURITY;

ALTER TABLE outbox_entry ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON outbox_entry
  USING (EXISTS (SELECT 1 FROM domain_event e WHERE e.id = outbox_entry.event_id AND e.tenant_id = app_tenant()))
  WITH CHECK (EXISTS (SELECT 1 FROM domain_event e WHERE e.id = outbox_entry.event_id AND e.tenant_id = app_tenant()));

-- The API only ever inserts into the ledgers; it must not be able to rewrite history.
REVOKE UPDATE, DELETE ON audit_event, domain_event, line_progress_event FROM dinebridge_app;
-- Reachable only through SECURITY DEFINER functions, even if RLS is ever switched off.
REVOKE ALL ON staff_credential_token FROM dinebridge_app;

INSERT INTO schema_migration(version) VALUES ('009_row_level_security');
COMMIT;
