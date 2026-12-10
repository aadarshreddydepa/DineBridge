BEGIN;
-- DDL on menu_item, tenant and outlet: give up rather than queue behind a long transaction.
SET LOCAL lock_timeout = '5s';

-- A GST rate with its HSN/SAC code. Tenant-level, so brand-level menu items can point at one.
-- code, rate_bp and hsn_sac never change: a rate change in law is a new category, which keeps
-- every bill_line.tax_category_id meaningful for good.
CREATE TABLE tax_category (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenant(id) ON DELETE RESTRICT,
  code text NOT NULL CHECK (code ~ '^[A-Z0-9_]{2,20}$'),
  name text NOT NULL CHECK (length(btrim(name)) > 0 AND length(name) <= 120),
  -- The total GST rate in basis points (500 = 5%). Even, so each half is a whole number.
  rate_bp integer NOT NULL CHECK (rate_bp BETWEEN 0 AND 4000 AND rate_bp % 2 = 0),
  hsn_sac text NOT NULL CHECK (hsn_sac ~ '^[0-9]{4,8}$'),
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, code)
);

CREATE FUNCTION tax_category_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'tax_category rows are never deleted';
  END IF;
  IF (NEW.id, NEW.tenant_id, NEW.code, NEW.rate_bp, NEW.hsn_sac, NEW.created_at)
     IS DISTINCT FROM (OLD.id, OLD.tenant_id, OLD.code, OLD.rate_bp, OLD.hsn_sac, OLD.created_at) THEN
    RAISE EXCEPTION 'tax_category: code, rate and HSN/SAC never change; create a new category';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tax_category_immutable BEFORE UPDATE OR DELETE ON tax_category
FOR EACH ROW EXECUTE FUNCTION tax_category_guard();

ALTER TABLE tax_category ENABLE ROW LEVEL SECURITY;
-- Reading needs only the tenant: the public config names the seller and the guest's estimate is
-- computed from all three tables. Writing needs a signed-in member of the tenant, so a guest's
-- request cannot write configuration even through a bug. No policy allows DELETE.
CREATE POLICY tenant_read ON tax_category FOR SELECT USING (tenant_id = app_tenant());
CREATE POLICY staff_insert ON tax_category FOR INSERT
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
CREATE POLICY staff_update ON tax_category FOR UPDATE
  USING (tenant_id = app_tenant() AND app_staff_in_tenant())
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
-- Migration 008 gives the API role full DML on every new table.
REVOKE UPDATE, DELETE ON tax_category FROM dinebridge_app;
GRANT UPDATE (name, active, updated_at) ON tax_category TO dinebridge_app;

-- Every tenant starts with the two restaurant-service rates. SECURITY DEFINER: the rows must be
-- written whoever creates the tenant and whatever context is set at that moment.
CREATE FUNCTION seed_tax_categories() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  INSERT INTO tax_category(tenant_id, code, name, rate_bp, hsn_sac) VALUES
    (NEW.id, 'GST5', 'Restaurant service 5%', 500, '996331'),
    (NEW.id, 'GST18', 'Restaurant service 18% (specified premises)', 1800, '996331');
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION seed_tax_categories() FROM PUBLIC;
CREATE TRIGGER tenant_seed_tax_categories AFTER INSERT ON tenant
FOR EACH ROW EXECUTE FUNCTION seed_tax_categories();

INSERT INTO tax_category(tenant_id, code, name, rate_bp, hsn_sac)
SELECT t.id, seed.code, seed.name, seed.rate_bp, '996331'
FROM tenant t CROSS JOIN (VALUES
  ('GST5', 'Restaurant service 5%', 500),
  ('GST18', 'Restaurant service 18% (specified premises)', 1800)) AS seed(code, name, rate_bp);

-- NULL: the outlet's default category, which is right for almost every dish.
ALTER TABLE menu_item
  ADD COLUMN tax_category_id uuid,
  ADD CONSTRAINT menu_item_tax_category_fkey FOREIGN KEY (tenant_id, tax_category_id)
    REFERENCES tax_category(tenant_id, id) ON DELETE RESTRICT;

-- Who the seller is, per outlet. Nothing is inherited at read time: a change to one outlet can
-- never alter the bills of another legal entity. Issued bills carry their own frozen copy.
CREATE TABLE outlet_legal_profile (
  outlet_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  registration_type text NOT NULL CHECK (registration_type IN ('REGULAR','COMPOSITION','UNREGISTERED')),
  legal_name text NOT NULL CHECK (length(btrim(legal_name)) > 0 AND length(legal_name) <= 200),
  trade_name text NOT NULL CHECK (length(btrim(trade_name)) > 0 AND length(trade_name) <= 200),
  gstin text,
  pan text CHECK (pan ~ '^[A-Z]{5}[0-9]{4}[A-Z]$'),
  fssai_number text NOT NULL CHECK (fssai_number ~ '^[0-9]{14}$'),
  address_line1 text NOT NULL CHECK (length(btrim(address_line1)) > 0 AND length(address_line1) <= 200),
  address_line2 text NOT NULL DEFAULT '' CHECK (length(address_line2) <= 200),
  city text NOT NULL CHECK (length(btrim(city)) > 0 AND length(city) <= 100),
  state_code char(2) NOT NULL REFERENCES gst_state(code) ON DELETE RESTRICT,
  pincode text NOT NULL CHECK (pincode ~ '^[1-9][0-9]{5}$'),
  phone text NOT NULL DEFAULT '' CHECK (length(phone) <= 40),
  email text NOT NULL DEFAULT '' CHECK (length(email) <= 254),
  certificates jsonb NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(certificates) = 'array' AND jsonb_array_length(certificates) <= 6),
  bill_header text NOT NULL DEFAULT '' CHECK (length(bill_header) <= 300),
  bill_footer text NOT NULL DEFAULT '' CHECK (length(bill_footer) <= 300),
  bill_logo_asset_id uuid,
  serves_alcohol boolean NOT NULL DEFAULT false,
  version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  updated_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  UNIQUE (tenant_id, outlet_id),
  CONSTRAINT outlet_legal_profile_gstin_registration_check
    CHECK ((gstin IS NULL) = (registration_type = 'UNREGISTERED')),
  CONSTRAINT outlet_legal_profile_gstin_valid_check CHECK (gstin IS NULL OR gstin_valid(gstin)),
  CONSTRAINT outlet_legal_profile_gstin_state_check CHECK (gstin IS NULL OR left(gstin, 2) = state_code::text),
  CONSTRAINT outlet_legal_profile_gstin_pan_check
    CHECK (gstin IS NULL OR pan IS NULL OR substr(gstin, 3, 10) = pan),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, bill_logo_asset_id) REFERENCES media_asset(tenant_id, id) ON DELETE RESTRICT
);
ALTER TABLE outlet_legal_profile ENABLE ROW LEVEL SECURITY;
-- Policies: as on tax_category above.
CREATE POLICY tenant_read ON outlet_legal_profile FOR SELECT USING (tenant_id = app_tenant());
CREATE POLICY staff_insert ON outlet_legal_profile FOR INSERT
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
CREATE POLICY staff_update ON outlet_legal_profile FOR UPDATE
  USING (tenant_id = app_tenant() AND app_staff_in_tenant())
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
REVOKE DELETE ON outlet_legal_profile FROM dinebridge_app;

-- How an outlet bills. One row per outlet, always: created with the outlet (below).
CREATE TABLE outlet_billing_settings (
  outlet_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  -- EXTERNAL: the restaurant's own POS issues the bill and staff attest to it (closure_record).
  -- DINEBRIDGE: this system issues the bill.
  billing_mode text NOT NULL DEFAULT 'EXTERNAL' CHECK (billing_mode IN ('EXTERNAL','DINEBRIDGE')),
  prices_include_tax boolean NOT NULL DEFAULT false,
  default_tax_category_id uuid,
  round_to_rupee boolean NOT NULL DEFAULT true,
  service_charge_enabled boolean NOT NULL DEFAULT false,
  service_charge_bp integer NOT NULL DEFAULT 0 CHECK (service_charge_bp BETWEEN 0 AND 2000),
  tip_enabled boolean NOT NULL DEFAULT true,
  cashier_discount_limit_bp integer NOT NULL DEFAULT 0 CHECK (cashier_discount_limit_bp BETWEEN 0 AND 10000),
  invoice_prefix text NOT NULL DEFAULT 'INV' CHECK (invoice_prefix ~ '^[A-Z0-9]{1,4}$'),
  credit_note_prefix text NOT NULL DEFAULT 'CRN' CHECK (credit_note_prefix ~ '^[A-Z0-9]{1,4}$'),
  einvoice_applicable boolean NOT NULL DEFAULT false,
  default_bill_template text NOT NULL DEFAULT 'THERMAL_80' CHECK (default_bill_template IN ('A4','THERMAL_80')),
  share_link_days integer NOT NULL DEFAULT 30 CHECK (share_link_days BETWEEN 1 AND 90),
  -- When the business day starts: a bill at 01:30 belongs to the day before if this is 04:00.
  day_start time NOT NULL DEFAULT '00:00',
  version bigint NOT NULL DEFAULT 1 CHECK (version > 0),
  updated_at timestamptz NOT NULL DEFAULT now(),
  updated_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  UNIQUE (tenant_id, outlet_id),
  CONSTRAINT outlet_billing_settings_default_category_check
    CHECK (billing_mode = 'EXTERNAL' OR default_tax_category_id IS NOT NULL),
  CONSTRAINT outlet_billing_settings_service_charge_check
    CHECK (NOT service_charge_enabled OR service_charge_bp > 0),
  CONSTRAINT outlet_billing_settings_prefix_check CHECK (credit_note_prefix <> invoice_prefix),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, default_tax_category_id) REFERENCES tax_category(tenant_id, id) ON DELETE RESTRICT
);

-- DineBridge may issue bills only for an outlet that has said who the seller is.
CREATE FUNCTION outlet_billing_settings_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.billing_mode = 'DINEBRIDGE'
     AND NOT EXISTS (SELECT 1 FROM outlet_legal_profile p WHERE p.outlet_id = NEW.outlet_id) THEN
    RAISE EXCEPTION 'outlet % has no legal profile: billing_mode cannot be DINEBRIDGE', NEW.outlet_id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER outlet_billing_settings_mode BEFORE INSERT OR UPDATE ON outlet_billing_settings
FOR EACH ROW EXECUTE FUNCTION outlet_billing_settings_guard();

ALTER TABLE outlet_billing_settings ENABLE ROW LEVEL SECURITY;
-- Policies: as on tax_category above.
CREATE POLICY tenant_read ON outlet_billing_settings FOR SELECT USING (tenant_id = app_tenant());
CREATE POLICY staff_insert ON outlet_billing_settings FOR INSERT
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
CREATE POLICY staff_update ON outlet_billing_settings FOR UPDATE
  USING (tenant_id = app_tenant() AND app_staff_in_tenant())
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
REVOKE DELETE ON outlet_billing_settings FROM dinebridge_app;

-- Like outlet_event_mutex: every outlet has its row from the moment it exists.
CREATE FUNCTION create_outlet_billing_settings() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  INSERT INTO outlet_billing_settings(outlet_id, tenant_id) VALUES (NEW.id, NEW.tenant_id);
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION create_outlet_billing_settings() FROM PUBLIC;
CREATE TRIGGER outlet_billing_settings_insert AFTER INSERT ON outlet
FOR EACH ROW EXECUTE FUNCTION create_outlet_billing_settings();

-- Existing outlets keep working exactly as today: EXTERNAL.
INSERT INTO outlet_billing_settings(outlet_id, tenant_id) SELECT id, tenant_id FROM outlet;

-- The outlet's business date for a moment in time: the local date, moved back by day_start.
-- Stored on every bill, payment, tip and credit note so that day reports are range scans.
CREATE FUNCTION outlet_business_date(p_outlet uuid, p_at timestamptz) RETURNS date
LANGUAGE sql STABLE AS $$
  SELECT ((p_at AT TIME ZONE o.timezone) - s.day_start)::date
  FROM outlet o JOIN outlet_billing_settings s ON s.outlet_id = o.id
  WHERE o.id = p_outlet $$;

COMMENT ON COLUMN menu_item.tax_category_id IS 'NULL: the outlet default (outlet_billing_settings.default_tax_category_id). An explicit category applies at every outlet of the brand';
COMMENT ON COLUMN outlet_billing_settings.billing_mode IS 'EXTERNAL: the restaurant''s POS bills, staff attest (closure_record). DINEBRIDGE: this system issues the bill';

INSERT INTO schema_migration(version) VALUES ('022_billing_config');
COMMIT;
