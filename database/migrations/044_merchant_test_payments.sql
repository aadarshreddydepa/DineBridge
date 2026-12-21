BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE payment_attempt
  ALTER COLUMN bill_id DROP NOT NULL,
  ALTER COLUMN browser_access_id DROP NOT NULL,
  ADD COLUMN purpose text NOT NULL DEFAULT 'BILL',
  ADD COLUMN started_by_id uuid REFERENCES staff_user(id),
  ADD COLUMN browser_verified_at timestamptz,
  ADD COLUMN webhook_received_at timestamptz,
  ADD CONSTRAINT payment_attempt_purpose_check CHECK (
    (purpose = 'BILL' AND bill_id IS NOT NULL AND browser_access_id IS NOT NULL
      AND started_by_id IS NULL AND browser_verified_at IS NULL AND webhook_received_at IS NULL)
    OR (purpose = 'TEST' AND bill_id IS NULL AND browser_access_id IS NULL
      AND started_by_id IS NOT NULL AND amount_paise = 100 AND tip_paise = 0)
  );

GRANT UPDATE (browser_verified_at, webhook_received_at) ON payment_attempt TO dinebridge_app;
CREATE INDEX payment_attempt_merchant_test_idx ON payment_attempt(gateway_account_id, created_at DESC, id)
  WHERE purpose = 'TEST';

INSERT INTO schema_migration(version) VALUES ('044_merchant_test_payments');
COMMIT;
