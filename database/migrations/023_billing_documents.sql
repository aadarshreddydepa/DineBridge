BEGIN;

-- ---------------------------------------------------------------------------------------------
-- Number series. One row per outlet, document kind, financial year, issuer and prefix. The row
-- is locked while a document is issued, so numbers are consecutive: the increment and the
-- document commit or roll back together.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE invoice_series (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  doc_kind text NOT NULL CHECK (doc_kind IN ('BILL','CREDIT_NOTE')),
  fy_start_year smallint NOT NULL CHECK (fy_start_year BETWEEN 2000 AND 2199),
  -- The seller's GSTIN, or the outlet ID for an unregistered seller.
  issuer_key text NOT NULL CHECK (length(issuer_key) BETWEEN 15 AND 36),
  prefix text NOT NULL CHECK (prefix ~ '^[A-Z0-9]{1,4}$'),
  -- 1000000: the series is used up (six digits); the owner chooses a new prefix.
  next_serial integer NOT NULL DEFAULT 1 CHECK (next_serial BETWEEN 1 AND 1000000),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, outlet_id, id),
  CONSTRAINT invoice_series_outlet_key UNIQUE (outlet_id, doc_kind, fy_start_year, issuer_key, prefix),
  -- Two outlets that share a GSTIN cannot use one prefix in a year, and a credit-note prefix
  -- cannot equal a bill prefix: a number is unique per issuer and year.
  CONSTRAINT invoice_series_issuer_prefix_key UNIQUE (tenant_id, issuer_key, fy_start_year, prefix),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT
);

CREATE FUNCTION invoice_series_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'invoice_series rows are never deleted';
  ELSIF TG_OP = 'INSERT' THEN
    IF NEW.next_serial <> 1 THEN
      RAISE EXCEPTION 'a number series starts at 1';
    END IF;
  ELSIF NEW.next_serial <> OLD.next_serial + 1
        OR (to_jsonb(NEW) - 'next_serial') IS DISTINCT FROM (to_jsonb(OLD) - 'next_serial') THEN
    RAISE EXCEPTION 'invoice_series: next_serial moves by exactly one and nothing else changes';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER invoice_series_step BEFORE INSERT OR UPDATE OR DELETE ON invoice_series
FOR EACH ROW EXECUTE FUNCTION invoice_series_guard();

-- INV/2627/000001: prefix, the two-digit start and end years of the April-March year, six digits.
CREATE FUNCTION format_document_number(p_prefix text, p_fy_start_year integer, p_serial integer) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT p_prefix || '/' || lpad((p_fy_start_year % 100)::text, 2, '0')
         || lpad(((p_fy_start_year + 1) % 100)::text, 2, '0') || '/' || lpad(p_serial::text, 6, '0') $$;

-- On bill and credit_note: a document may only take the number just allocated from its series.
-- TG_ARGV: the series' doc_kind, and the name of the column that holds the formatted number.
CREATE FUNCTION document_number_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  series invoice_series%ROWTYPE;
BEGIN
  SELECT * INTO series FROM invoice_series WHERE id = NEW.series_id;
  IF NOT FOUND OR series.tenant_id <> NEW.tenant_id OR series.outlet_id <> NEW.outlet_id
     OR series.doc_kind <> TG_ARGV[0] OR series.fy_start_year <> NEW.fy_start_year
     OR series.issuer_key <> NEW.issuer_key THEN
    RAISE EXCEPTION '%: the document does not belong to series %', TG_TABLE_NAME, NEW.series_id;
  END IF;
  IF NEW.serial_no <> series.next_serial - 1 THEN
    RAISE EXCEPTION '%: serial % is not the one just allocated (%)', TG_TABLE_NAME, NEW.serial_no, series.next_serial - 1;
  END IF;
  IF (to_jsonb(NEW) ->> TG_ARGV[1])
     IS DISTINCT FROM format_document_number(series.prefix, series.fy_start_year, NEW.serial_no) THEN
    RAISE EXCEPTION '%: the number does not match its series and serial', TG_TABLE_NAME;
  END IF;
  RETURN NEW;
END $$;

-- ---------------------------------------------------------------------------------------------
-- Adjustments of an open visit: discounts, complimentary units, the voluntary service charge.
-- The preview applies them; issuing a bill copies them into bill_adjustment with their amounts.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE visit_adjustment (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  visit_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('BILL_DISCOUNT','LINE_DISCOUNT','COMPLIMENTARY','SERVICE_CHARGE')),
  order_line_id uuid,
  method text CHECK (method IN ('PERCENT','FIXED')),
  value_bp integer CHECK (value_bp BETWEEN 1 AND 10000),
  value_paise bigint CHECK (value_paise >= 1),
  units integer CHECK (units >= 1),
  reason text NOT NULL DEFAULT '' CHECK (length(reason) <= 200),
  created_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  removed_at timestamptz,
  removed_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  UNIQUE (tenant_id, outlet_id, id),
  CONSTRAINT visit_adjustment_target_check
    CHECK ((kind IN ('LINE_DISCOUNT','COMPLIMENTARY')) = (order_line_id IS NOT NULL)),
  CONSTRAINT visit_adjustment_shape_check CHECK (
    (kind IN ('BILL_DISCOUNT','LINE_DISCOUNT') AND units IS NULL AND method IS NOT NULL
       AND (method = 'PERCENT') = (value_bp IS NOT NULL) AND (method = 'FIXED') = (value_paise IS NOT NULL)) OR
    (kind = 'COMPLIMENTARY' AND units IS NOT NULL AND method IS NULL AND value_bp IS NULL AND value_paise IS NULL) OR
    (kind = 'SERVICE_CHARGE' AND units IS NULL AND method IS NOT NULL AND method = 'PERCENT'
       AND value_bp IS NOT NULL AND value_bp BETWEEN 1 AND 2000 AND value_paise IS NULL)),
  CONSTRAINT visit_adjustment_reason_required_check
    CHECK (kind = 'SERVICE_CHARGE' OR length(btrim(reason)) >= 3),
  CONSTRAINT visit_adjustment_removed_check CHECK ((removed_at IS NULL) = (removed_by_id IS NULL)),
  FOREIGN KEY (tenant_id, outlet_id, visit_id) REFERENCES dining_visit(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, order_line_id) REFERENCES order_line(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
-- At most one active adjustment of each kind per target.
CREATE UNIQUE INDEX visit_adjustment_bill_kind_uq ON visit_adjustment(visit_id, kind)
  WHERE removed_at IS NULL AND order_line_id IS NULL;
CREATE UNIQUE INDEX visit_adjustment_line_kind_uq ON visit_adjustment(order_line_id, kind)
  WHERE removed_at IS NULL AND order_line_id IS NOT NULL;
CREATE INDEX visit_adjustment_visit_idx ON visit_adjustment(visit_id);

-- ---------------------------------------------------------------------------------------------
-- The bill. Written once, complete, in one transaction; afterwards only its state moves:
-- ISSUED -> PAID, or ISSUED -> VOID. A correction is a new row, never an edit.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE bill (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  visit_id uuid NOT NULL,
  sequence_in_visit integer NOT NULL CHECK (sequence_in_visit >= 1),  -- 1; 2 for a reissue
  replaces_bill_id uuid,                                              -- the void bill this one replaces
  table_label text NOT NULL,
  -- Document
  document_type text NOT NULL CHECK (document_type IN ('TAX_INVOICE','BILL_OF_SUPPLY','BILL')),
  series_id uuid NOT NULL,
  serial_no integer NOT NULL CHECK (serial_no BETWEEN 1 AND 999999),
  invoice_number text NOT NULL CHECK (invoice_number ~ '^[A-Z0-9/-]{1,16}$'),
  fy_start_year smallint NOT NULL,
  issuer_key text NOT NULL,
  issued_at timestamptz NOT NULL,
  issued_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  business_date date NOT NULL,
  -- Seller, frozen at issue
  seller_registration_type text NOT NULL CHECK (seller_registration_type IN ('REGULAR','COMPOSITION','UNREGISTERED')),
  seller_legal_name text NOT NULL,
  seller_trade_name text NOT NULL,
  seller_gstin text,
  seller_fssai_number text NOT NULL,
  seller_state_code char(2) NOT NULL REFERENCES gst_state(code) ON DELETE RESTRICT,
  uses_utgst boolean NOT NULL,
  seller_snapshot jsonb NOT NULL CHECK (jsonb_typeof(seller_snapshot) = 'object'),
  -- Buyer, optional
  buyer_name text CHECK (length(buyer_name) BETWEEN 1 AND 200),
  buyer_gstin text,
  buyer_address text CHECK (length(buyer_address) BETWEEN 1 AND 500),
  -- Settings, frozen at issue
  prices_include_tax boolean NOT NULL,
  round_to_rupee boolean NOT NULL,
  calc_version smallint NOT NULL CHECK (calc_version >= 1),
  template_version smallint NOT NULL CHECK (template_version >= 1),
  -- Money, in paise
  gross_paise bigint NOT NULL CHECK (gross_paise >= 0),
  line_discount_paise bigint NOT NULL CHECK (line_discount_paise >= 0),
  bill_discount_paise bigint NOT NULL CHECK (bill_discount_paise >= 0),
  net_paise bigint NOT NULL CHECK (net_paise >= 0),
  service_charge_paise bigint NOT NULL CHECK (service_charge_paise >= 0),
  taxable_paise bigint NOT NULL CHECK (taxable_paise >= 0),
  cgst_paise bigint NOT NULL CHECK (cgst_paise >= 0),
  sgst_paise bigint NOT NULL CHECK (sgst_paise >= 0),
  utgst_paise bigint NOT NULL CHECK (utgst_paise >= 0),
  round_off_paise bigint NOT NULL,
  total_paise bigint NOT NULL CHECK (total_paise >= 0),
  -- Proof
  content_hash bytea NOT NULL CHECK (octet_length(content_hash) = 32),
  created_txid xid8 NOT NULL DEFAULT pg_current_xact_id(),
  -- State: the only columns that ever change
  status text NOT NULL DEFAULT 'ISSUED' CHECK (status IN ('ISSUED','PAID','VOID')),
  paid_at timestamptz,
  voided_at timestamptz,
  voided_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  void_reason text CHECK (length(void_reason) <= 300),
  CONSTRAINT bill_net_check CHECK (net_paise = gross_paise - line_discount_paise - bill_discount_paise),
  CONSTRAINT bill_taxable_check CHECK (
    CASE WHEN prices_include_tax
         THEN taxable_paise + cgst_paise + sgst_paise + utgst_paise = net_paise + service_charge_paise
         ELSE taxable_paise = net_paise + service_charge_paise END),
  CONSTRAINT bill_total_check
    CHECK (total_paise = taxable_paise + cgst_paise + sgst_paise + utgst_paise + round_off_paise),
  CONSTRAINT bill_round_off_range_check CHECK (round_off_paise BETWEEN -49 AND 50),
  CONSTRAINT bill_round_off_check
    CHECK (CASE WHEN round_to_rupee THEN total_paise % 100 = 0 ELSE round_off_paise = 0 END),
  CONSTRAINT bill_halves_check CHECK (cgst_paise = sgst_paise + utgst_paise),
  CONSTRAINT bill_utgst_check CHECK (CASE WHEN uses_utgst THEN sgst_paise = 0 ELSE utgst_paise = 0 END),
  -- A composition dealer and an unregistered seller must not show or collect tax.
  CONSTRAINT bill_no_tax_check
    CHECK (seller_registration_type = 'REGULAR' OR (cgst_paise = 0 AND NOT prices_include_tax)),
  CONSTRAINT bill_document_matches_seller_check CHECK ((seller_registration_type, document_type) IN
    (('REGULAR','TAX_INVOICE'), ('COMPOSITION','BILL_OF_SUPPLY'), ('UNREGISTERED','BILL'))),
  CONSTRAINT bill_seller_gstin_check CHECK ((seller_gstin IS NULL) = (seller_registration_type = 'UNREGISTERED')),
  CONSTRAINT bill_issuer_key_check CHECK (issuer_key = coalesce(seller_gstin, outlet_id::text)),
  CONSTRAINT bill_buyer_gstin_check CHECK (buyer_gstin IS NULL OR
    (buyer_gstin ~ '^[0-9]{2}[0-9A-Z]{13}$' AND right(buyer_gstin, 1) = gstin_check_char(buyer_gstin))),
  CONSTRAINT bill_replaces_check CHECK ((replaces_bill_id IS NULL) = (sequence_in_visit = 1)),
  CONSTRAINT bill_state_check CHECK (
    (status = 'ISSUED' AND paid_at IS NULL AND voided_at IS NULL AND voided_by_id IS NULL AND void_reason IS NULL) OR
    (status = 'PAID' AND paid_at IS NOT NULL AND voided_at IS NULL AND voided_by_id IS NULL AND void_reason IS NULL) OR
    (status = 'VOID' AND paid_at IS NULL AND voided_at IS NOT NULL AND voided_by_id IS NOT NULL
       AND void_reason IS NOT NULL AND length(btrim(void_reason)) > 0)),
  UNIQUE (tenant_id, outlet_id, id),
  UNIQUE (series_id, serial_no),
  UNIQUE (tenant_id, issuer_key, fy_start_year, invoice_number),
  UNIQUE (visit_id, sequence_in_visit),
  FOREIGN KEY (tenant_id, outlet_id, visit_id) REFERENCES dining_visit(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, series_id) REFERENCES invoice_series(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, replaces_bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
-- One bill per visit that is not void. Split bills later add a part number to this index.
CREATE UNIQUE INDEX bill_active_visit_uq ON bill(visit_id) WHERE status <> 'VOID';
-- Day sales and total tax from the index alone (phase 6).
CREATE INDEX bill_outlet_date_idx ON bill(outlet_id, business_date)
  INCLUDE (status, total_paise, taxable_paise, cgst_paise, sgst_paise, utgst_paise);

CREATE FUNCTION bill_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  replaced bill%ROWTYPE;
BEGIN
  IF NEW.status <> 'ISSUED' THEN
    RAISE EXCEPTION 'a bill is inserted as ISSUED';
  END IF;
  IF NEW.created_txid <> pg_current_xact_id() THEN
    RAISE EXCEPTION 'bill.created_txid must be the inserting transaction';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM dining_visit dv WHERE dv.id = NEW.visit_id AND dv.status = 'CHECKOUT') THEN
    RAISE EXCEPTION 'a bill is issued for a visit in checkout';
  END IF;
  IF NEW.replaces_bill_id IS NOT NULL THEN
    SELECT * INTO replaced FROM bill WHERE id = NEW.replaces_bill_id;
    IF NOT FOUND OR replaced.visit_id <> NEW.visit_id OR replaced.status <> 'VOID'
       OR replaced.sequence_in_visit <> NEW.sequence_in_visit - 1 THEN
      RAISE EXCEPTION 'a reissued bill replaces the void bill issued just before it for the same visit';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER bill_insert BEFORE INSERT ON bill
FOR EACH ROW EXECUTE FUNCTION bill_insert_guard();
CREATE TRIGGER bill_number BEFORE INSERT ON bill
FOR EACH ROW EXECUTE FUNCTION document_number_guard('BILL', 'invoice_number');

-- Fires for every role, the owner included: correcting billing data by hand takes a migration
-- that disables this trigger by name, which is visible in review.
CREATE FUNCTION bill_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  state constant text[] := ARRAY['status','paid_at','voided_at','voided_by_id','void_reason'];
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'bill is append-only';
  END IF;
  IF (to_jsonb(NEW) - state) IS DISTINCT FROM (to_jsonb(OLD) - state) THEN
    RAISE EXCEPTION 'an issued bill cannot be edited: void it and issue a new one';
  END IF;
  IF OLD.status <> 'ISSUED' OR NEW.status NOT IN ('PAID','VOID') THEN
    RAISE EXCEPTION 'bill state moves only from ISSUED to PAID or VOID (was %, asked %)', OLD.status, NEW.status;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER bill_state BEFORE UPDATE OR DELETE ON bill
FOR EACH ROW EXECUTE FUNCTION bill_guard();

-- One row per order line with billable units. Amounts are in listed-price terms; taxable value
-- and tax are authoritative per rate group (bill_tax_group), not per line.
CREATE TABLE bill_line (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL,
  line_no integer NOT NULL CHECK (line_no >= 1),
  order_line_id uuid NOT NULL,
  item_name text NOT NULL,
  variant_name text NOT NULL,
  modifiers_text text NOT NULL DEFAULT '',
  tax_category_id uuid NOT NULL,
  hsn_sac text NOT NULL CHECK (hsn_sac ~ '^[0-9]{4,8}$'),
  tax_rate_bp integer NOT NULL CHECK (tax_rate_bp BETWEEN 0 AND 4000 AND tax_rate_bp % 2 = 0),
  unit_price_paise bigint NOT NULL CHECK (unit_price_paise >= 0),
  quantity integer NOT NULL,
  complimentary_qty integer NOT NULL DEFAULT 0,
  gross_paise bigint NOT NULL,
  line_discount_paise bigint NOT NULL CHECK (line_discount_paise >= 0),
  bill_discount_share_paise bigint NOT NULL CHECK (bill_discount_share_paise >= 0),
  net_paise bigint NOT NULL,
  CONSTRAINT bill_line_gross_check CHECK (gross_paise = unit_price_paise * quantity),
  CONSTRAINT bill_line_net_check
    CHECK (net_paise = gross_paise - line_discount_paise - bill_discount_share_paise AND net_paise >= 0),
  CONSTRAINT bill_line_quantity_check CHECK (quantity >= 1 AND complimentary_qty BETWEEN 0 AND quantity),
  UNIQUE (tenant_id, outlet_id, id),
  -- What bill_adjustment references: with the bill in the key, an adjustment cannot name a line
  -- of another bill.
  UNIQUE (tenant_id, outlet_id, bill_id, id),
  UNIQUE (bill_id, line_no),
  UNIQUE (bill_id, order_line_id),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, order_line_id) REFERENCES order_line(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, tax_category_id) REFERENCES tax_category(tenant_id, id) ON DELETE RESTRICT
);
CREATE INDEX bill_line_order_line_idx ON bill_line(order_line_id);

-- One row per distinct (rate, HSN/SAC) on the bill; at least one, with rate 0 for a seller that
-- is not REGULAR.
CREATE TABLE bill_tax_group (
  bill_id uuid NOT NULL,
  rate_bp integer NOT NULL CHECK (rate_bp BETWEEN 0 AND 4000 AND rate_bp % 2 = 0),
  hsn_sac text NOT NULL CHECK (hsn_sac ~ '^[0-9]{4,8}$'),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  base_paise bigint NOT NULL CHECK (base_paise >= 0),
  service_charge_share_paise bigint NOT NULL CHECK (service_charge_share_paise >= 0),
  taxable_paise bigint NOT NULL CHECK (taxable_paise >= 0),
  cgst_paise bigint NOT NULL CHECK (cgst_paise >= 0),
  sgst_paise bigint NOT NULL CHECK (sgst_paise >= 0),
  utgst_paise bigint NOT NULL CHECK (utgst_paise >= 0),
  PRIMARY KEY (bill_id, rate_bp, hsn_sac),
  CONSTRAINT bill_tax_group_halves_check CHECK (cgst_paise = sgst_paise + utgst_paise),
  CONSTRAINT bill_tax_group_one_state_tax_check CHECK (sgst_paise = 0 OR utgst_paise = 0),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT
);

-- What was applied to the bill, with the computed amounts.
CREATE TABLE bill_adjustment (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('BILL_DISCOUNT','LINE_DISCOUNT','COMPLIMENTARY','SERVICE_CHARGE')),
  bill_line_id uuid,
  method text CHECK (method IN ('PERCENT','FIXED')),
  value_bp integer,
  value_paise bigint,
  units integer,
  amount_paise bigint NOT NULL CHECK (amount_paise >= 0),
  reason text NOT NULL DEFAULT '',
  granted_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  granted_at timestamptz NOT NULL,
  visit_adjustment_id uuid NOT NULL,
  CONSTRAINT bill_adjustment_target_check
    CHECK ((kind IN ('LINE_DISCOUNT','COMPLIMENTARY')) = (bill_line_id IS NOT NULL)),
  UNIQUE (bill_id, visit_adjustment_id),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  -- Its own bill_id is part of the reference: the line belongs to this bill, not to another one
  -- of the outlet.
  FOREIGN KEY (tenant_id, outlet_id, bill_id, bill_line_id)
    REFERENCES bill_line(tenant_id, outlet_id, bill_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, visit_adjustment_id)
    REFERENCES visit_adjustment(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX bill_adjustment_bill_kind_idx ON bill_adjustment(bill_id, kind);

-- Nothing can be appended to a bill after the transaction that issued it.
CREATE FUNCTION bill_child_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM bill b WHERE b.id = NEW.bill_id AND b.created_txid = pg_current_xact_id()) THEN
    RAISE EXCEPTION '%: rows are written only in the transaction that issues the bill', TG_TABLE_NAME;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER bill_line_insert BEFORE INSERT ON bill_line
FOR EACH ROW EXECUTE FUNCTION bill_child_guard();
CREATE TRIGGER bill_tax_group_insert BEFORE INSERT ON bill_tax_group
FOR EACH ROW EXECUTE FUNCTION bill_child_guard();
CREATE TRIGGER bill_adjustment_insert BEFORE INSERT ON bill_adjustment
FOR EACH ROW EXECUTE FUNCTION bill_child_guard();

-- ---------------------------------------------------------------------------------------------
-- Credit note: after a bill is PAID the only correction is a full reversal, in its own series.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE credit_note (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL UNIQUE,
  series_id uuid NOT NULL,
  serial_no integer NOT NULL CHECK (serial_no BETWEEN 1 AND 999999),
  credit_note_number text NOT NULL CHECK (credit_note_number ~ '^[A-Z0-9/-]{1,16}$'),
  fy_start_year smallint NOT NULL,
  issuer_key text NOT NULL,
  issued_at timestamptz NOT NULL DEFAULT now(),
  business_date date NOT NULL,
  issued_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  reason text NOT NULL CHECK (length(btrim(reason)) > 0 AND length(reason) <= 300),
  taxable_paise bigint NOT NULL,
  cgst_paise bigint NOT NULL,
  sgst_paise bigint NOT NULL,
  utgst_paise bigint NOT NULL,
  round_off_paise bigint NOT NULL,
  total_paise bigint NOT NULL,
  UNIQUE (tenant_id, outlet_id, id),
  UNIQUE (series_id, serial_no),
  UNIQUE (tenant_id, issuer_key, fy_start_year, credit_note_number),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, series_id) REFERENCES invoice_series(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX credit_note_outlet_date_idx ON credit_note(outlet_id, business_date);

CREATE FUNCTION credit_note_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  noted bill%ROWTYPE;
BEGIN
  SELECT * INTO noted FROM bill WHERE id = NEW.bill_id;
  IF NOT FOUND OR noted.status <> 'PAID' THEN
    RAISE EXCEPTION 'a credit note needs a PAID bill';
  END IF;
  IF NEW.issuer_key <> noted.issuer_key
     OR (NEW.taxable_paise, NEW.cgst_paise, NEW.sgst_paise, NEW.utgst_paise, NEW.round_off_paise, NEW.total_paise)
        IS DISTINCT FROM
        (noted.taxable_paise, noted.cgst_paise, noted.sgst_paise, noted.utgst_paise, noted.round_off_paise, noted.total_paise) THEN
    RAISE EXCEPTION 'a credit note reverses its bill in full, amount for amount';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER credit_note_insert BEFORE INSERT ON credit_note
FOR EACH ROW EXECUTE FUNCTION credit_note_guard();
CREATE TRIGGER credit_note_number BEFORE INSERT ON credit_note
FOR EACH ROW EXECUTE FUNCTION document_number_guard('CREDIT_NOTE', 'credit_note_number');

-- ---------------------------------------------------------------------------------------------
-- Payments recorded by staff. Insert-only: a mistake is a negative row that points at the one
-- it cancels; a refund is a negative row under a credit note.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE payment (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL,
  method text NOT NULL CONSTRAINT payment_method_check CHECK (method IN ('CASH','CARD_OFFLINE','UPI_OFFLINE','OTHER')),
  amount_paise bigint NOT NULL CHECK (amount_paise <> 0),
  -- Card slip number, UPI reference, or for OTHER the name of the method.
  reference text NOT NULL DEFAULT '' CHECK (length(reference) <= 100),
  reverses_payment_id uuid UNIQUE,
  credit_note_id uuid,
  reason text CHECK (length(reason) <= 300),
  received_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  received_at timestamptz NOT NULL DEFAULT now(),
  business_date date NOT NULL,
  idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 8 AND 200),
  tender_no smallint NOT NULL CHECK (tender_no >= 1),
  CONSTRAINT payment_other_reference_check CHECK (method <> 'OTHER' OR length(btrim(reference)) > 0),
  -- "reason IS NOT NULL" is not redundant: a CHECK passes when its expression is NULL.
  CONSTRAINT payment_negative_reason_check
    CHECK (amount_paise > 0 OR (reason IS NOT NULL AND length(btrim(reason)) > 0)),
  CONSTRAINT payment_sign_check
    CHECK ((amount_paise > 0) = (reverses_payment_id IS NULL AND credit_note_id IS NULL)),
  CONSTRAINT payment_one_cause_check CHECK (reverses_payment_id IS NULL OR credit_note_id IS NULL),
  UNIQUE (tenant_id, outlet_id, id),
  UNIQUE (outlet_id, idempotency_key, tender_no),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, reverses_payment_id) REFERENCES payment(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, credit_note_id) REFERENCES credit_note(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX payment_bill_idx ON payment(bill_id);
-- Payment-method totals per day; reversals and refunds net out because they are negative rows.
CREATE INDEX payment_outlet_date_idx ON payment(outlet_id, business_date, method) INCLUDE (amount_paise);

CREATE FUNCTION payment_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  original payment%ROWTYPE;
BEGIN
  IF NEW.reverses_payment_id IS NOT NULL THEN
    SELECT * INTO original FROM payment WHERE id = NEW.reverses_payment_id;
    IF NOT FOUND OR original.bill_id <> NEW.bill_id OR original.method <> NEW.method
       OR original.amount_paise <> -NEW.amount_paise THEN
      RAISE EXCEPTION 'a reversal has the bill and method of its payment and exactly the negated amount';
    END IF;
  END IF;
  IF NEW.credit_note_id IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM credit_note c WHERE c.id = NEW.credit_note_id AND c.bill_id = NEW.bill_id) THEN
    RAISE EXCEPTION 'a refund belongs to the credit note of its own bill';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER payment_insert BEFORE INSERT ON payment
FOR EACH ROW EXECUTE FUNCTION payment_guard();

-- ---------------------------------------------------------------------------------------------
-- Tips: the guest's gift to the staff. Never part of a bill total, never taxed, never revenue;
-- kept in their own tables so that no revenue query can pick them up by accident.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE tip (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL,
  amount_paise bigint NOT NULL CHECK (amount_paise <> 0),
  method text NOT NULL CONSTRAINT tip_method_check CHECK (method IN ('CASH','CARD_OFFLINE','UPI_OFFLINE','OTHER')),
  payment_id uuid,               -- the tender it arrived with, if any
  reverses_tip_id uuid UNIQUE,   -- a reversal is a negative row
  recorded_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  recorded_at timestamptz NOT NULL DEFAULT now(),
  business_date date NOT NULL,
  -- The request's key; a tip moved by a payment correction carries that request's key and a suffix.
  idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 8 AND 220),
  CONSTRAINT tip_sign_check CHECK ((amount_paise > 0) = (reverses_tip_id IS NULL)),
  UNIQUE (tenant_id, outlet_id, id),
  UNIQUE (outlet_id, idempotency_key),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, payment_id) REFERENCES payment(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, reverses_tip_id) REFERENCES tip(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX tip_bill_idx ON tip(bill_id);
CREATE INDEX tip_outlet_date_idx ON tip(outlet_id, business_date);

CREATE TABLE tip_share (
  tip_id uuid NOT NULL,
  staff_user_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  amount_paise bigint NOT NULL CHECK (amount_paise <> 0),
  basis text NOT NULL CHECK (basis IN ('SERVED_UNITS','MANUAL')),
  PRIMARY KEY (tip_id, staff_user_id),
  FOREIGN KEY (tenant_id, outlet_id, tip_id) REFERENCES tip(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX tip_share_staff_idx ON tip_share(staff_user_id);

CREATE FUNCTION tip_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  original tip%ROWTYPE;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM bill b WHERE b.id = NEW.bill_id AND b.status IN ('ISSUED','PAID')) THEN
    RAISE EXCEPTION 'a tip is recorded against an ISSUED or PAID bill';
  END IF;
  IF NEW.payment_id IS NOT NULL
     AND NOT EXISTS (SELECT 1 FROM payment p WHERE p.id = NEW.payment_id AND p.bill_id = NEW.bill_id) THEN
    RAISE EXCEPTION 'a tip arrives with a payment of its own bill';
  END IF;
  IF NEW.reverses_tip_id IS NOT NULL THEN
    SELECT * INTO original FROM tip WHERE id = NEW.reverses_tip_id;
    IF NOT FOUND OR original.bill_id <> NEW.bill_id OR original.amount_paise <> -NEW.amount_paise THEN
      RAISE EXCEPTION 'a tip reversal has the bill of its tip and exactly the negated amount';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER tip_insert BEFORE INSERT ON tip
FOR EACH ROW EXECUTE FUNCTION tip_guard();

-- ---------------------------------------------------------------------------------------------
-- A link that opens one bill's PDF without signing in. Only the hash of the token is stored.
-- ---------------------------------------------------------------------------------------------
CREATE TABLE bill_share_link (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL,
  token_hash bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
  created_by_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  CHECK (expires_at > created_at),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX bill_share_link_bill_idx ON bill_share_link(bill_id);

-- Only the two removal columns change, once, and only while the visit has no bill in force.
CREATE FUNCTION visit_adjustment_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  removal constant text[] := ARRAY['removed_at','removed_by_id'];
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'visit_adjustment rows are never deleted';
  END IF;
  IF EXISTS (SELECT 1 FROM bill b WHERE b.visit_id = NEW.visit_id AND b.status IN ('ISSUED','PAID')) THEN
    RAISE EXCEPTION 'visit % has a bill: its adjustments are frozen', NEW.visit_id
      USING ERRCODE = 'check_violation';
  END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.removed_at IS NOT NULL THEN
      RAISE EXCEPTION 'an adjustment is inserted active';
    END IF;
    IF NEW.order_line_id IS NOT NULL AND NOT EXISTS (
         SELECT 1 FROM order_line ol JOIN orders o ON o.id = ol.order_id
         WHERE ol.id = NEW.order_line_id AND o.visit_id = NEW.visit_id) THEN
      RAISE EXCEPTION 'the order line does not belong to visit %', NEW.visit_id
        USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
  END IF;
  IF OLD.removed_at IS NOT NULL OR NEW.removed_at IS NULL
     OR (to_jsonb(NEW) - removal) IS DISTINCT FROM (to_jsonb(OLD) - removal) THEN
    RAISE EXCEPTION 'an adjustment can only be removed, once';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER visit_adjustment_change BEFORE INSERT OR UPDATE OR DELETE ON visit_adjustment
FOR EACH ROW EXECUTE FUNCTION visit_adjustment_guard();

-- A share link is revoked once and nothing else about it changes.
CREATE FUNCTION bill_share_link_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'bill_share_link rows are never deleted';
  END IF;
  IF OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL
     OR (to_jsonb(NEW) - 'revoked_at') IS DISTINCT FROM (to_jsonb(OLD) - 'revoked_at') THEN
    RAISE EXCEPTION 'a share link can only be revoked, once';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER bill_share_link_change BEFORE UPDATE OR DELETE ON bill_share_link
FOR EACH ROW EXECUTE FUNCTION bill_share_link_guard();

-- The ledgers of this phase: the existing append-only trigger, which fires for the owner too.
CREATE TRIGGER bill_line_append_only BEFORE UPDATE OR DELETE ON bill_line
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER bill_tax_group_append_only BEFORE UPDATE OR DELETE ON bill_tax_group
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER bill_adjustment_append_only BEFORE UPDATE OR DELETE ON bill_adjustment
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER credit_note_append_only BEFORE UPDATE OR DELETE ON credit_note
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER payment_append_only BEFORE UPDATE OR DELETE ON payment
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER tip_append_only BEFORE UPDATE OR DELETE ON tip
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER tip_share_append_only BEFORE UPDATE OR DELETE ON tip_share
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();

-- ---------------------------------------------------------------------------------------------
-- Row-level security. Reading a bill needs only the tenant (the guest at the table reads theirs);
-- writing anything needs a signed-in member of the tenant. Tips, number series and share links
-- are staff-only for reading too.
-- ---------------------------------------------------------------------------------------------
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['visit_adjustment','bill','bill_line','bill_tax_group','bill_adjustment',
                           'credit_note','payment'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_read ON %I FOR SELECT USING (tenant_id = app_tenant())', t);
    EXECUTE format('CREATE POLICY staff_insert ON %I FOR INSERT WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant())', t);
    EXECUTE format('CREATE POLICY staff_update ON %I FOR UPDATE USING (tenant_id = app_tenant() AND app_staff_in_tenant()) WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant())', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['invoice_series','tip','tip_share','bill_share_link'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY staff_only ON %I USING (tenant_id = app_tenant() AND app_staff_in_tenant()) WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant())', t);
  END LOOP;
END $$;

-- Privileges. Migration 008 gives the API role full DML on every new table: take back everything
-- the API must not be able to do, then grant the few columns that change.
REVOKE UPDATE, DELETE ON visit_adjustment, invoice_series, bill, bill_line, bill_tax_group, bill_adjustment,
  credit_note, payment, tip, tip_share, bill_share_link FROM dinebridge_app;
GRANT UPDATE (removed_at, removed_by_id) ON visit_adjustment TO dinebridge_app;
GRANT UPDATE (next_serial) ON invoice_series TO dinebridge_app;
GRANT UPDATE (status, paid_at, voided_at, voided_by_id, void_reason) ON bill TO dinebridge_app;
GRANT UPDATE (revoked_at) ON bill_share_link TO dinebridge_app;

INSERT INTO schema_migration(version) VALUES ('023_billing_documents');
COMMIT;
