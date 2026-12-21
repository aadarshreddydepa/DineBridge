BEGIN;

CREATE TABLE payment_attempt (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    outlet_id uuid NOT NULL,
    bill_id uuid NOT NULL,
    gateway_account_id uuid NOT NULL,
    browser_access_id uuid NOT NULL,
    amount_paise bigint NOT NULL CHECK (amount_paise BETWEEN 100 AND 10000000000),
    tip_paise bigint NOT NULL DEFAULT 0 CHECK (tip_paise BETWEEN 0 AND 2000000),
    currency text NOT NULL DEFAULT 'INR' CHECK (currency = 'INR'),
    status text NOT NULL DEFAULT 'CREATED' CHECK (status IN ('CREATED','PENDING','CAPTURED','UNAPPLIED','FAILED','EXPIRED')),
    provider_order_id text CHECK (provider_order_id ~ '^order_[A-Za-z0-9_]{1,74}$'),
    provider_payment_id text CHECK (provider_payment_id ~ '^pay_[A-Za-z0-9_]{1,76}$'),
    captured_paise bigint CHECK (captured_paise > 0),
    captured_method text CHECK (length(captured_method) <= 32),
    failure_code text CHECK (length(failure_code) <= 40),
    idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 8 AND 200),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT (now() + interval '12 minutes'),
    order_started_at timestamptz,
    captured_at timestamptz,
    next_check_at timestamptz,
    UNIQUE (tenant_id, outlet_id, id),
    UNIQUE (tenant_id, outlet_id, bill_id, id),
    UNIQUE (outlet_id, idempotency_key),
    UNIQUE (gateway_account_id, provider_order_id),
    UNIQUE (gateway_account_id, provider_payment_id),
    FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id),
    FOREIGN KEY (tenant_id, outlet_id, gateway_account_id) REFERENCES gateway_account(tenant_id, outlet_id, id),
    FOREIGN KEY (tenant_id, outlet_id, browser_access_id) REFERENCES browser_access(tenant_id, outlet_id, id),
    CHECK ((status IN ('CAPTURED','UNAPPLIED')) = (provider_payment_id IS NOT NULL)),
    CHECK ((provider_payment_id IS NULL) = (captured_paise IS NULL AND captured_method IS NULL AND captured_at IS NULL)),
    CHECK (provider_payment_id IS NULL OR (provider_order_id IS NOT NULL AND captured_at IS NOT NULL AND captured_paise IS NOT NULL AND captured_method IS NOT NULL))
);
CREATE INDEX payment_attempt_live_idx ON payment_attempt(bill_id, expires_at) WHERE status IN ('CREATED','PENDING');
CREATE INDEX payment_attempt_due_idx ON payment_attempt(next_check_at) WHERE next_check_at IS NOT NULL;
CREATE INDEX payment_attempt_outlet_created_idx ON payment_attempt(outlet_id, created_at DESC);
ALTER TABLE payment_attempt ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON payment_attempt USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
REVOKE UPDATE, DELETE ON payment_attempt FROM dinebridge_app;
GRANT UPDATE (status, provider_order_id, provider_payment_id, captured_paise, captured_method, failure_code,
              order_started_at, captured_at, next_check_at) ON payment_attempt TO dinebridge_app;

CREATE TABLE gateway_event (
    tenant_id uuid NOT NULL,
    outlet_id uuid NOT NULL,
    gateway_account_id uuid NOT NULL,
    body_sha256 bytea NOT NULL CHECK (octet_length(body_sha256) = 32),
    kind text NOT NULL CHECK (length(kind) <= 32),
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (gateway_account_id, body_sha256),
    FOREIGN KEY (tenant_id, outlet_id, gateway_account_id) REFERENCES gateway_account(tenant_id, outlet_id, id)
);
ALTER TABLE gateway_event ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON gateway_event USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
REVOKE UPDATE, DELETE ON gateway_event FROM dinebridge_app;
CREATE TRIGGER gateway_event_immutable BEFORE UPDATE OR DELETE ON gateway_event
    FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();

ALTER TABLE payment ADD COLUMN attempt_id uuid,
    ADD FOREIGN KEY (tenant_id, outlet_id, bill_id, attempt_id) REFERENCES payment_attempt(tenant_id, outlet_id, bill_id, id),
    ALTER COLUMN received_by_id DROP NOT NULL,
    DROP CONSTRAINT payment_method_check,
    ADD CONSTRAINT payment_method_check CHECK (method IN ('CASH','CARD_OFFLINE','UPI_OFFLINE','OTHER','CARD_ONLINE','UPI_ONLINE','OTHER_ONLINE')),
    ADD CONSTRAINT payment_online_attempt_check CHECK ((method IN ('CARD_ONLINE','UPI_ONLINE','OTHER_ONLINE')) = (attempt_id IS NOT NULL)),
    ADD CONSTRAINT payment_staff_or_gateway_check CHECK (received_by_id IS NOT NULL OR (amount_paise > 0 AND attempt_id IS NOT NULL));
CREATE UNIQUE INDEX payment_attempt_credit_uq ON payment(attempt_id) WHERE amount_paise > 0 AND attempt_id IS NOT NULL;

ALTER TABLE tip ALTER COLUMN recorded_by_id DROP NOT NULL,
    DROP CONSTRAINT tip_method_check,
    ADD CONSTRAINT tip_method_check CHECK (method IN ('CASH','CARD_OFFLINE','UPI_OFFLINE','OTHER','CARD_ONLINE','UPI_ONLINE','OTHER_ONLINE')),
    ADD CONSTRAINT tip_staff_or_gateway_check CHECK (recorded_by_id IS NOT NULL OR
        (amount_paise > 0 AND payment_id IS NOT NULL AND method IN ('CARD_ONLINE','UPI_ONLINE','OTHER_ONLINE')));

ALTER TABLE service_request ADD COLUMN resolved_by_payment boolean NOT NULL DEFAULT false,
    DROP CONSTRAINT service_request_check,
    ADD CONSTRAINT service_request_check CHECK (
        (status = 'OPEN' AND acknowledged_at IS NULL AND acknowledged_name IS NULL
          AND resolved_at IS NULL AND resolved_by_id IS NULL AND NOT resolved_by_payment) OR
        (status = 'ACKNOWLEDGED' AND assigned_to_id IS NOT NULL AND acknowledged_at IS NOT NULL
          AND acknowledged_name IS NOT NULL AND resolved_at IS NULL AND resolved_by_id IS NULL AND NOT resolved_by_payment) OR
        (status = 'RESOLVED' AND resolved_at IS NOT NULL AND (resolved_by_payment = (resolved_by_id IS NULL))));

-- Only the bill transaction verified by the payment service sets this transaction-local scope.
CREATE FUNCTION app_online_bill() RETURNS uuid LANGUAGE sql STABLE AS $$
    SELECT nullif(current_setting('app.online_bill_id', true), '')::uuid
$$;
CREATE POLICY gateway_bill_update ON bill FOR UPDATE USING (tenant_id = app_tenant() AND id = app_online_bill())
    WITH CHECK (tenant_id = app_tenant() AND id = app_online_bill() AND status IN ('ISSUED','PAID'));
CREATE POLICY gateway_payment_insert ON payment FOR INSERT WITH CHECK (
    tenant_id = app_tenant() AND bill_id = app_online_bill() AND amount_paise > 0 AND attempt_id IS NOT NULL AND received_by_id IS NULL);
CREATE POLICY gateway_tip_read ON tip FOR SELECT USING (tenant_id = app_tenant() AND bill_id = app_online_bill());
CREATE POLICY gateway_tip_insert ON tip FOR INSERT WITH CHECK (
    tenant_id = app_tenant() AND bill_id = app_online_bill() AND amount_paise > 0 AND recorded_by_id IS NULL
    AND EXISTS (SELECT 1 FROM payment p WHERE p.id = payment_id AND p.bill_id = app_online_bill() AND p.attempt_id IS NOT NULL));
CREATE POLICY gateway_tip_share_read ON tip_share FOR SELECT USING (
    tenant_id = app_tenant() AND EXISTS (SELECT 1 FROM tip t WHERE t.id = tip_id AND t.bill_id = app_online_bill()));
CREATE POLICY gateway_tip_share_insert ON tip_share FOR INSERT WITH CHECK (
    tenant_id = app_tenant() AND amount_paise > 0 AND basis = 'SERVED_UNITS'
    AND EXISTS (SELECT 1 FROM tip t WHERE t.id = tip_id AND t.bill_id = app_online_bill() AND t.recorded_by_id IS NULL));

CREATE FUNCTION due_payment_attempts(p_limit int)
RETURNS TABLE (tenant_id uuid, attempt_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    SELECT a.tenant_id, a.id FROM payment_attempt a WHERE next_check_at <= now()
    ORDER BY next_check_at, id LIMIT greatest(0, least(p_limit, 200))
$$;
REVOKE ALL ON FUNCTION due_payment_attempts(int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION due_payment_attempts(int) TO dinebridge_worker;

INSERT INTO schema_migration(version) VALUES ('041_online_payment_attempts');
COMMIT;
