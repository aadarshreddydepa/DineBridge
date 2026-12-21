BEGIN;

-- A guest's QR session and public menu requests set only app.tenant_id. That must not be
-- enough to read staff accounts (password hashes) or memberships, or to create either:
-- the tenant branch of every staff policy now also needs a signed-in staff member.
DROP POLICY staff_user_read ON staff_user;
CREATE POLICY staff_user_read ON staff_user FOR SELECT
  USING (id = app_staff() OR (app_staff() IS NOT NULL AND EXISTS (
    SELECT 1 FROM staff_membership m WHERE m.user_id = staff_user.id AND m.tenant_id = app_tenant())));
DROP POLICY staff_user_insert ON staff_user;
CREATE POLICY staff_user_insert ON staff_user FOR INSERT
  WITH CHECK (app_tenant() IS NOT NULL AND app_staff() IS NOT NULL);

DROP POLICY membership_read ON staff_membership;
CREATE POLICY membership_read ON staff_membership FOR SELECT
  USING ((tenant_id = app_tenant() AND app_staff() IS NOT NULL) OR user_id = app_staff());
DROP POLICY membership_insert ON staff_membership;
CREATE POLICY membership_insert ON staff_membership FOR INSERT
  WITH CHECK (tenant_id = app_tenant() AND app_staff() IS NOT NULL);
DROP POLICY membership_update ON staff_membership;
CREATE POLICY membership_update ON staff_membership FOR UPDATE
  USING (tenant_id = app_tenant() AND app_staff() IS NOT NULL)
  WITH CHECK (tenant_id = app_tenant() AND app_staff() IS NOT NULL);

-- Billing attestations are written once and read back; the API must not be able to alter them.
REVOKE UPDATE, DELETE ON closure_record FROM dinebridge_app;

INSERT INTO schema_migration(version) VALUES ('011_staff_account_policies');
COMMIT;
