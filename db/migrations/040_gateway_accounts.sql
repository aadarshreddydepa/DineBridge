BEGIN;

-- Each verified credential generation has its own stable address. Replacing an account only
-- changes the outlet's pointer, so an old attempt can still reconcile a capture or refund.
CREATE TABLE gateway_account (
  id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  provider text NOT NULL DEFAULT 'razorpay' CHECK (provider = 'razorpay'),
  label text NOT NULL CHECK (length(btrim(label)) BETWEEN 1 AND 60),
  mode text NOT NULL CHECK (mode IN ('TEST','LIVE')),
  public_key_id text NOT NULL CHECK (public_key_id ~ '^rzp_(test|live)_[A-Za-z0-9]{1,52}$'),
  api_secret_cipher bytea NOT NULL CHECK (octet_length(api_secret_cipher) BETWEEN 31 AND 512),
  webhook_secret_cipher bytea NOT NULL CHECK (octet_length(webhook_secret_cipher) BETWEEN 31 AND 512),
  previous_webhook_secret_cipher bytea CHECK (octet_length(previous_webhook_secret_cipher) BETWEEN 31 AND 512),
  previous_webhook_secret_until timestamptz,
  hook_slug text NOT NULL UNIQUE CHECK (hook_slug ~ '^[A-Za-z0-9_-]{32}$'),
  verified_at timestamptz NOT NULL DEFAULT now(),
  first_webhook_at timestamptz,
  last_webhook_at timestamptz,
  created_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  UNIQUE (tenant_id, outlet_id, id),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT,
  CHECK ((mode = 'TEST' AND public_key_id LIKE 'rzp\_test\_%') OR
         (mode = 'LIVE' AND public_key_id LIKE 'rzp\_live\_%')),
  CHECK ((previous_webhook_secret_cipher IS NULL) = (previous_webhook_secret_until IS NULL)),
  CHECK ((first_webhook_at IS NULL) = (last_webhook_at IS NULL) AND last_webhook_at >= first_webhook_at)
);

CREATE TABLE outlet_payment_settings (
  outlet_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  gateway_account_id uuid,
  online_payments text NOT NULL DEFAULT 'OFF' CHECK (online_payments IN ('OFF','ON')),
  allow_part_payment boolean NOT NULL DEFAULT true,
  tip_presets_bp integer[] NOT NULL DEFAULT '{500,750,1000}'
    CHECK (cardinality(tip_presets_bp) BETWEEN 1 AND 4 AND array_ndims(tip_presets_bp) = 1
           AND array_position(tip_presets_bp, NULL) IS NULL
           AND 100 <= ALL(tip_presets_bp) AND 3000 >= ALL(tip_presets_bp)),
  tip_max_paise bigint NOT NULL DEFAULT 500000 CHECK (tip_max_paise BETWEEN 0 AND 2000000),
  version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
  updated_at timestamptz NOT NULL DEFAULT now(),
  updated_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, gateway_account_id)
    REFERENCES gateway_account(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  CHECK (online_payments = 'OFF' OR gateway_account_id IS NOT NULL)
);

CREATE FUNCTION app_owns_payment_outlet(p_outlet uuid) RETURNS boolean
LANGUAGE sql STABLE SET search_path = public, pg_temp AS $$
  SELECT EXISTS (
    SELECT 1 FROM staff_membership m
    WHERE m.tenant_id = app_tenant() AND m.user_id = app_staff() AND m.active AND m.role = 'OWNER'
      AND (m.outlet_id IS NULL OR m.outlet_id = p_outlet)
  )
$$;
REVOKE ALL ON FUNCTION app_owns_payment_outlet(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_owns_payment_outlet(uuid) TO dinebridge_app;

ALTER TABLE gateway_account ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_read ON gateway_account FOR SELECT USING (tenant_id = app_tenant());
CREATE POLICY owner_create ON gateway_account FOR INSERT
  WITH CHECK (tenant_id = app_tenant() AND app_owns_payment_outlet(outlet_id) AND created_by_id = app_staff());
CREATE POLICY owner_rotate ON gateway_account FOR UPDATE
  USING (tenant_id = app_tenant() AND app_owns_payment_outlet(outlet_id))
  WITH CHECK (tenant_id = app_tenant() AND app_owns_payment_outlet(outlet_id));
REVOKE UPDATE, DELETE ON gateway_account FROM dinebridge_app;
GRANT UPDATE (webhook_secret_cipher, previous_webhook_secret_cipher, previous_webhook_secret_until)
  ON gateway_account TO dinebridge_app;

ALTER TABLE outlet_payment_settings ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_read ON outlet_payment_settings FOR SELECT USING (tenant_id = app_tenant());
CREATE POLICY owner_settings ON outlet_payment_settings FOR UPDATE
  USING (tenant_id = app_tenant() AND app_owns_payment_outlet(outlet_id))
  WITH CHECK (tenant_id = app_tenant() AND app_owns_payment_outlet(outlet_id));
REVOKE INSERT, UPDATE, DELETE ON outlet_payment_settings FROM dinebridge_app;
GRANT UPDATE (gateway_account_id, online_payments, allow_part_payment, tip_presets_bp, tip_max_paise, version,
              updated_at, updated_by_id) ON outlet_payment_settings TO dinebridge_app;

CREATE FUNCTION create_outlet_payment_settings() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  INSERT INTO outlet_payment_settings(outlet_id, tenant_id) VALUES (NEW.id, NEW.tenant_id);
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION create_outlet_payment_settings() FROM PUBLIC;
CREATE TRIGGER outlet_payment_settings_insert AFTER INSERT ON outlet
  FOR EACH ROW EXECUTE FUNCTION create_outlet_payment_settings();

INSERT INTO outlet_payment_settings(outlet_id, tenant_id) SELECT id, tenant_id FROM outlet;

CREATE FUNCTION guard_online_payment_billing_mode() RETURNS trigger
LANGUAGE plpgsql SET search_path = public, pg_temp AS $$
BEGIN
  IF NEW.online_payments = 'ON' AND NOT EXISTS (
    SELECT 1 FROM outlet_billing_settings WHERE outlet_id = NEW.outlet_id AND billing_mode = 'DINEBRIDGE'
  ) THEN
    RAISE EXCEPTION 'online payments require DineBridge billing' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER outlet_payment_settings_check_mode BEFORE INSERT OR UPDATE ON outlet_payment_settings
  FOR EACH ROW EXECUTE FUNCTION guard_online_payment_billing_mode();

CREATE FUNCTION stop_online_payments_on_external_billing() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  UPDATE outlet_payment_settings SET online_payments = 'OFF', version = version + 1,
                                    updated_at = now(), updated_by_id = NEW.updated_by_id
   WHERE outlet_id = NEW.outlet_id AND tenant_id = NEW.tenant_id AND online_payments = 'ON';
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION stop_online_payments_on_external_billing() FROM PUBLIC;
CREATE TRIGGER outlet_billing_settings_disable_online AFTER UPDATE OF billing_mode ON outlet_billing_settings
  FOR EACH ROW WHEN (NEW.billing_mode = 'EXTERNAL' AND OLD.billing_mode IS DISTINCT FROM NEW.billing_mode)
  EXECUTE FUNCTION stop_online_payments_on_external_billing();

-- The slug is enough to scope a request before validating its signature. Only a tenant/outlet
-- reference leaves this resolver; it never reads credentials or changes state.
CREATE FUNCTION resolve_payment_hook(p_slug text)
RETURNS TABLE(tenant_id uuid, outlet_id uuid, gateway_account_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT a.tenant_id, a.outlet_id, a.id FROM gateway_account a WHERE a.hook_slug = p_slug
$$;

CREATE FUNCTION note_payment_hook(p_account uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE gateway_account SET first_webhook_at = coalesce(first_webhook_at, now()),
                             last_webhook_at = greatest(last_webhook_at, now())
   WHERE id = p_account AND tenant_id = app_tenant()
$$;
REVOKE ALL ON FUNCTION resolve_payment_hook(text), note_payment_hook(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION resolve_payment_hook(text), note_payment_hook(uuid) TO dinebridge_app;

INSERT INTO schema_migration(version) VALUES ('040_gateway_accounts');
COMMIT;
