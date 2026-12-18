BEGIN;

-- The reset-link rule must see every membership: a deactivated one can be reactivated, so it
-- still ties the account to its other restaurant or higher role. CREATE OR REPLACE keeps the
-- grants from 008 (EXECUTE for dinebridge_app only).
CREATE OR REPLACE FUNCTION staff_user_scope(p_user uuid) RETURNS TABLE(tenant_id uuid, role text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT m.tenant_id, m.role FROM staff_membership m WHERE m.user_id = p_user $$;

INSERT INTO schema_migration(version) VALUES ('010_staff_scope_all_memberships');
COMMIT;
