BEGIN;

-- GST state codes: the first two digits of a GSTIN, and which territories charge UTGST instead of
-- SGST (the union territories without a legislature). Reference data, the same for every tenant.
-- Not seeded: the retired codes 25 (Daman and Diu, merged into 26) and 28 (Andhra Pradesh before
-- its division), and the non-territorial codes 97 and 99. A restaurant cannot be registered there.
CREATE TABLE gst_state (
  code char(2) PRIMARY KEY CHECK (code ~ '^[0-9]{2}$'),
  name text NOT NULL UNIQUE CHECK (length(btrim(name)) > 0),
  uses_utgst boolean NOT NULL
);
INSERT INTO gst_state(code, name, uses_utgst) VALUES
  ('01', 'Jammu and Kashmir', false),
  ('02', 'Himachal Pradesh', false),
  ('03', 'Punjab', false),
  ('04', 'Chandigarh', true),
  ('05', 'Uttarakhand', false),
  ('06', 'Haryana', false),
  ('07', 'Delhi', false),
  ('08', 'Rajasthan', false),
  ('09', 'Uttar Pradesh', false),
  ('10', 'Bihar', false),
  ('11', 'Sikkim', false),
  ('12', 'Arunachal Pradesh', false),
  ('13', 'Nagaland', false),
  ('14', 'Manipur', false),
  ('15', 'Mizoram', false),
  ('16', 'Tripura', false),
  ('17', 'Meghalaya', false),
  ('18', 'Assam', false),
  ('19', 'West Bengal', false),
  ('20', 'Jharkhand', false),
  ('21', 'Odisha', false),
  ('22', 'Chhattisgarh', false),
  ('23', 'Madhya Pradesh', false),
  ('24', 'Gujarat', false),
  ('26', 'Dadra and Nagar Haveli and Daman and Diu', true),
  ('27', 'Maharashtra', false),
  ('29', 'Karnataka', false),
  ('30', 'Goa', false),
  ('31', 'Lakshadweep', true),
  ('32', 'Kerala', false),
  ('33', 'Tamil Nadu', false),
  ('34', 'Puducherry', false),
  ('35', 'Andaman and Nicobar Islands', true),
  ('36', 'Telangana', false),
  ('37', 'Andhra Pradesh', false),
  ('38', 'Ladakh', true);

-- No tenant_id: everyone may read it, nobody but a migration may change it. Migration 008 gives
-- the API role full DML on every new table.
ALTER TABLE gst_state ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_all ON gst_state FOR SELECT USING (true);
REVOKE INSERT, UPDATE, DELETE ON gst_state FROM dinebridge_app;

-- The 15th character of a GSTIN: "Luhn mod 36" over the first 14. Not in the Act or the Rules;
-- it is the check every public validator uses (27AAPFU0939F1ZV is the published sample).
-- api/billing/gstin.py computes the same thing for form errors.
CREATE FUNCTION gstin_check_char(p text) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  alphabet constant text := '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ';
  total integer := 0;
  product integer;
BEGIN
  FOR i IN 1..14 LOOP
    product := (strpos(alphabet, substr(p, i, 1)) - 1) * (CASE WHEN i % 2 = 0 THEN 2 ELSE 1 END);
    total := total + product / 36 + product % 36;
  END LOOP;
  RETURN substr(alphabet, ((36 - total % 36) % 36) + 1, 1);
END $$;

-- A seller's GSTIN: state code, PAN, entity character, Z, check character.
CREATE FUNCTION gstin_valid(p text) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
  SELECT p ~ '^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$' AND right(p, 1) = gstin_check_char(p) $$;

INSERT INTO schema_migration(version) VALUES ('021_billing_reference');
COMMIT;
