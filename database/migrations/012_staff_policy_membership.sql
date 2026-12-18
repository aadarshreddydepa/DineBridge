BEGIN;

-- Migration 011 accepted any non-null app.staff_id next to a tenant. The staff member must now
-- be an active member of that tenant. SECURITY DEFINER because a policy on staff_membership
-- that queried staff_membership itself would recurse without end.
CREATE FUNCTION app_staff_in_tenant() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT EXISTS (SELECT 1 FROM staff_membership m
                       WHERE m.user_id = app_staff() AND m.tenant_id = app_tenant() AND m.active) $$;

-- A password that has just been set must not be replaceable by a link issued before it.
CREATE FUNCTION void_credential_tokens(p_user uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ UPDATE staff_credential_token SET used_at = now() WHERE user_id = p_user AND used_at IS NULL $$;

REVOKE ALL ON FUNCTION app_staff_in_tenant(), void_credential_tokens(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_staff_in_tenant(), void_credential_tokens(uuid) TO dinebridge_app;

-- Reading a tenant's accounts (password hashes) and memberships, and changing memberships,
-- need membership. Own-row branches are unchanged.
DROP POLICY staff_user_read ON staff_user;
CREATE POLICY staff_user_read ON staff_user FOR SELECT
  USING (id = app_staff() OR (app_staff_in_tenant() AND EXISTS (
    SELECT 1 FROM staff_membership m WHERE m.user_id = staff_user.id AND m.tenant_id = app_tenant())));

DROP POLICY membership_read ON staff_membership;
CREATE POLICY membership_read ON staff_membership FOR SELECT
  USING ((tenant_id = app_tenant() AND app_staff_in_tenant()) OR user_id = app_staff());
DROP POLICY membership_update ON staff_membership;
CREATE POLICY membership_update ON staff_membership FOR UPDATE
  USING (tenant_id = app_tenant() AND app_staff_in_tenant())
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());

-- staff_user_insert and membership_insert stay as in 011 (a tenant and any staff id): a
-- tenant's first owner is inserted before any membership exists. Known residual: a context
-- holding a non-member staff id could still insert a membership for this tenant.

INSERT INTO schema_migration(version) VALUES ('012_staff_policy_membership');
COMMIT;
