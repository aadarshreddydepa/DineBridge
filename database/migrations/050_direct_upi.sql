BEGIN;
SET LOCAL lock_timeout = '5s';

-- Where guests pay their bill by UPI, straight into the restaurant's own bank account.
-- Empty: the outlet does not offer it.
ALTER TABLE outlet_billing_settings ADD COLUMN upi_id text NOT NULL DEFAULT ''
  CONSTRAINT outlet_billing_settings_upi_id_check
  CHECK (upi_id = '' OR upi_id ~ '^[A-Za-z0-9._-]{2,64}@[A-Za-z][A-Za-z0-9.-]{1,63}$');

-- A guest's word that they have paid a bill by UPI. It is not money: the till looks in its bank app
-- and answers, and only the answer "received" records a payment.
CREATE TABLE upi_claim (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid NOT NULL,
  browser_access_id uuid NOT NULL,
  amount_paise bigint NOT NULL CHECK (amount_paise > 0),
  claimed_at timestamptz NOT NULL DEFAULT now(),
  -- NULL until someone at the till answers.
  received boolean,
  answered_at timestamptz,
  answered_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  CONSTRAINT upi_claim_answer_check
    CHECK ((received IS NULL) = (answered_at IS NULL) AND (received IS NULL) = (answered_by_id IS NULL)),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, browser_access_id)
    REFERENCES browser_access(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX upi_claim_open_uq ON upi_claim(bill_id) WHERE received IS NULL;
CREATE INDEX upi_claim_bill_idx ON upi_claim(bill_id, claimed_at);
CREATE INDEX upi_claim_open_outlet_idx ON upi_claim(outlet_id, claimed_at) WHERE received IS NULL;

ALTER TABLE upi_claim ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_read ON upi_claim FOR SELECT USING (tenant_id = app_tenant());
CREATE POLICY guest_insert ON upi_claim FOR INSERT WITH CHECK (tenant_id = app_tenant() AND received IS NULL);
-- A guest can say they paid, never that the money arrived.
CREATE POLICY staff_answer ON upi_claim FOR UPDATE
  USING (tenant_id = app_tenant() AND app_staff_in_tenant())
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
REVOKE UPDATE, DELETE ON upi_claim FROM dinebridge_app;
GRANT UPDATE (received, answered_at, answered_by_id) ON upi_claim TO dinebridge_app;

INSERT INTO schema_migration(version) VALUES ('050_direct_upi');
COMMIT;
