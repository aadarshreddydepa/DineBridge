BEGIN;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dinebridge_app') THEN
    CREATE ROLE dinebridge_app NOLOGIN;
  END IF;
END $$;

GRANT USAGE ON SCHEMA public TO dinebridge_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO dinebridge_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO dinebridge_app;
REVOKE ALL ON schema_migration FROM dinebridge_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO dinebridge_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO dinebridge_app;

CREATE FUNCTION app_tenant() RETURNS uuid LANGUAGE sql STABLE
  AS $$ SELECT nullif(current_setting('app.tenant_id', true), '')::uuid $$;
CREATE FUNCTION app_staff() RETURNS uuid LANGUAGE sql STABLE
  AS $$ SELECT nullif(current_setting('app.staff_id', true), '')::uuid $$;

-- Resolvers run as the owner so they can look across tenants before a context exists.
CREATE FUNCTION resolve_entity(p_kind text, p_id uuid)
RETURNS TABLE(tenant_id uuid, outlet_id uuid, brand_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  CASE p_kind
    WHEN 'outlet' THEN RETURN QUERY SELECT e.tenant_id, e.id, e.brand_id FROM outlet e WHERE e.id = p_id;
    WHEN 'brand' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.id FROM brand e WHERE e.id = p_id;
    WHEN 'category' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM menu_category e WHERE e.id = p_id;
    WHEN 'item' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM menu_item e WHERE e.id = p_id;
    WHEN 'variant' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM item_variant e WHERE e.id = p_id;
    WHEN 'group' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM modifier_group e WHERE e.id = p_id;
    WHEN 'table' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM dining_table e WHERE e.id = p_id;
    WHEN 'visit' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM dining_visit e WHERE e.id = p_id;
    WHEN 'order' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM orders e WHERE e.id = p_id;
    WHEN 'line' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM order_line e WHERE e.id = p_id;
    WHEN 'request' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM service_request e WHERE e.id = p_id;
    WHEN 'membership' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM staff_membership e WHERE e.id = p_id;
    ELSE RAISE EXCEPTION 'unknown entity kind %', p_kind;
  END CASE;
END $$;

CREATE FUNCTION resolve_table_qr(p_hash bytea) RETURNS TABLE(tenant_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT t.tenant_id FROM dining_table t WHERE t.qr_token_hash = p_hash $$;

CREATE FUNCTION resolve_browser_access(p_hash bytea) RETURNS TABLE(tenant_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT a.tenant_id FROM browser_access a WHERE a.token_hash = p_hash $$;

CREATE FUNCTION resolve_staff_login(p_email text)
RETURNS TABLE(id uuid, email text, full_name text, password text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT u.id, u.email, u.full_name, u.password FROM staff_user u
        WHERE lower(u.email) = lower(p_email) AND u.is_active $$;

-- Also refreshes last_seen_at at most once every five minutes.
CREATE FUNCTION resolve_staff_session(p_hash bytea)
RETURNS TABLE(session_id uuid, user_id uuid, email text, full_name text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  UPDATE staff_session s SET last_seen_at = now()
   WHERE s.token_hash = p_hash AND s.revoked_at IS NULL AND s.expires_at > now()
     AND s.last_seen_at < now() - interval '5 minutes';
  RETURN QUERY
    SELECT s.id, u.id, u.email, u.full_name
    FROM staff_session s JOIN staff_user u ON u.id = s.user_id
    WHERE s.token_hash = p_hash AND s.revoked_at IS NULL AND s.expires_at > now() AND u.is_active;
END $$;

CREATE FUNCTION revoke_staff_sessions(p_user uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ UPDATE staff_session SET revoked_at = now() WHERE user_id = p_user AND revoked_at IS NULL $$;

CREATE FUNCTION find_staff_user(p_email text) RETURNS TABLE(user_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT u.id FROM staff_user u WHERE lower(u.email) = lower(p_email) $$;

CREATE FUNCTION staff_user_scope(p_user uuid) RETURNS TABLE(tenant_id uuid, role text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT m.tenant_id, m.role FROM staff_membership m WHERE m.user_id = p_user AND m.active $$;

-- Issuing a new link invalidates the person's earlier unused links.
CREATE FUNCTION create_credential_token(p_user uuid, p_purpose text, p_hash bytea,
                                        p_ttl_seconds integer, p_created_by uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE staff_credential_token SET used_at = now() WHERE user_id = p_user AND used_at IS NULL;
  INSERT INTO staff_credential_token(user_id, purpose, token_hash, expires_at, created_by_id)
  VALUES (p_user, p_purpose, p_hash, now() + make_interval(secs => p_ttl_seconds), p_created_by);
$$;

CREATE FUNCTION consume_credential_token(p_hash bytea) RETURNS TABLE(user_id uuid)
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE staff_credential_token t SET used_at = now()
   WHERE t.token_hash = p_hash AND t.used_at IS NULL AND t.expires_at > now()
  RETURNING t.user_id;
$$;

REVOKE ALL ON FUNCTION
  resolve_entity(text, uuid), resolve_table_qr(bytea), resolve_browser_access(bytea),
  resolve_staff_login(text), resolve_staff_session(bytea), revoke_staff_sessions(uuid),
  find_staff_user(text), staff_user_scope(uuid),
  create_credential_token(uuid, text, bytea, integer, uuid), consume_credential_token(bytea)
FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
  resolve_entity(text, uuid), resolve_table_qr(bytea), resolve_browser_access(bytea),
  resolve_staff_login(text), resolve_staff_session(bytea), revoke_staff_sessions(uuid),
  find_staff_user(text), staff_user_scope(uuid),
  create_credential_token(uuid, text, bytea, integer, uuid), consume_credential_token(bytea)
TO dinebridge_app;

INSERT INTO schema_migration(version) VALUES ('008_app_role_and_functions');
COMMIT;
