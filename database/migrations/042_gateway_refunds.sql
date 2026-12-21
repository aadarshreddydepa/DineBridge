BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE refund_request (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  bill_id uuid,
  kind text NOT NULL CHECK (kind IN ('CREDIT_NOTE', 'UNAPPLIED', 'TEST')),
  reason text NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 300),
  requested_by_id uuid REFERENCES staff_user(id),
  idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 8 AND 200),
  plan jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(plan) = 'array'),
  status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'NEEDS_ATTENTION', 'COMPLETED', 'CANCELLED')),
  credit_note_id uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  completed_at timestamptz,
  UNIQUE (tenant_id, outlet_id, id),
  UNIQUE (outlet_id, idempotency_key),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id),
  FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id),
  FOREIGN KEY (tenant_id, outlet_id, credit_note_id) REFERENCES credit_note(tenant_id, outlet_id, id),
  CHECK ((kind = 'CREDIT_NOTE') = (bill_id IS NOT NULL AND requested_by_id IS NOT NULL)),
  CHECK ((status = 'COMPLETED') = (completed_at IS NOT NULL)),
  CHECK ((kind = 'CREDIT_NOTE' AND status = 'COMPLETED') = (credit_note_id IS NOT NULL))
);
CREATE UNIQUE INDEX refund_request_active_credit_uq ON refund_request(bill_id)
  WHERE kind = 'CREDIT_NOTE' AND status IN ('OPEN', 'NEEDS_ATTENTION');

CREATE TABLE gateway_refund (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  refund_request_id uuid NOT NULL,
  attempt_id uuid NOT NULL,
  gateway_account_id uuid NOT NULL,
  automatic boolean NOT NULL DEFAULT false,
  provider_payment_id text NOT NULL CHECK (provider_payment_id ~ '^pay_[A-Za-z0-9_]+$' AND length(provider_payment_id) <= 80),
  amount_paise bigint NOT NULL CHECK (amount_paise > 0),
  provider_refund_id text CHECK (provider_refund_id ~ '^rfnd_[A-Za-z0-9_]+$' AND length(provider_refund_id) <= 80),
  status text NOT NULL DEFAULT 'REQUESTED' CHECK (status IN ('REQUESTED', 'ACCEPTED', 'PROCESSED', 'REJECTED', 'FAILED')),
  failure_code text CHECK (length(failure_code) <= 60),
  created_at timestamptz NOT NULL DEFAULT now(),
  accepted_at timestamptz,
  processed_at timestamptz,
  next_check_at timestamptz DEFAULT now(),
  lease_count integer NOT NULL DEFAULT 0 CHECK (lease_count >= 0),
  UNIQUE (tenant_id, outlet_id, id),
  UNIQUE (gateway_account_id, provider_refund_id),
  FOREIGN KEY (tenant_id, outlet_id, refund_request_id) REFERENCES refund_request(tenant_id, outlet_id, id),
  FOREIGN KEY (tenant_id, outlet_id, attempt_id) REFERENCES payment_attempt(tenant_id, outlet_id, id),
  FOREIGN KEY (tenant_id, outlet_id, gateway_account_id) REFERENCES gateway_account(tenant_id, outlet_id, id),
  CHECK ((status IN ('ACCEPTED', 'PROCESSED', 'FAILED')) = (provider_refund_id IS NOT NULL AND accepted_at IS NOT NULL)),
  CHECK ((status = 'PROCESSED') = (processed_at IS NOT NULL)),
  CHECK (status <> 'PROCESSED' OR next_check_at IS NULL)
);
CREATE UNIQUE INDEX gateway_refund_auto_payment_uq ON gateway_refund(gateway_account_id, provider_payment_id)
  WHERE automatic;
CREATE INDEX gateway_refund_request_idx ON gateway_refund(refund_request_id);
CREATE INDEX gateway_refund_attempt_idx ON gateway_refund(attempt_id);
CREATE INDEX gateway_refund_due_idx ON gateway_refund(next_check_at, id) WHERE next_check_at IS NOT NULL;

ALTER TABLE refund_request ENABLE ROW LEVEL SECURITY;
ALTER TABLE gateway_refund ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON refund_request USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON gateway_refund USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
REVOKE UPDATE, DELETE ON refund_request, gateway_refund FROM dinebridge_app;
GRANT UPDATE (status, plan, credit_note_id, completed_at) ON refund_request TO dinebridge_app;
GRANT UPDATE (provider_refund_id, status, failure_code, accepted_at, processed_at, next_check_at, lease_count)
  ON gateway_refund TO dinebridge_app;

CREATE FUNCTION due_gateway_refunds(batch_size integer)
RETURNS TABLE (tenant_id uuid, refund_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT r.tenant_id, r.id FROM gateway_refund r
  WHERE r.next_check_at <= now() OR (r.status = 'PROCESSED' AND EXISTS (
    SELECT 1 FROM refund_request q WHERE q.id = r.refund_request_id AND q.status = 'OPEN'
      AND NOT EXISTS (SELECT 1 FROM gateway_refund pending
                      WHERE pending.refund_request_id = q.id AND pending.status <> 'PROCESSED')
  ))
  ORDER BY r.next_check_at NULLS LAST, r.id
  LIMIT greatest(0, least(coalesce(batch_size, 0), 200))
$$;
REVOKE ALL ON FUNCTION due_gateway_refunds(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION due_gateway_refunds(integer) TO dinebridge_worker;

ALTER TABLE payment ADD COLUMN gateway_refund_id uuid UNIQUE;
ALTER TABLE payment ADD CONSTRAINT payment_gateway_refund_fk
  FOREIGN KEY (tenant_id, outlet_id, gateway_refund_id) REFERENCES gateway_refund(tenant_id, outlet_id, id);
ALTER TABLE payment ADD CONSTRAINT payment_gateway_refund_required
  CHECK ((amount_paise < 0 AND attempt_id IS NOT NULL) = (gateway_refund_id IS NOT NULL));

CREATE FUNCTION payment_gateway_refund_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.gateway_refund_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM gateway_refund g JOIN refund_request r ON r.id = g.refund_request_id
    JOIN payment origin ON origin.attempt_id = g.attempt_id AND origin.amount_paise > 0
    WHERE g.id = NEW.gateway_refund_id AND g.attempt_id = NEW.attempt_id
      AND g.status IN ('ACCEPTED', 'PROCESSED', 'FAILED')
      AND g.amount_paise = -NEW.amount_paise AND r.bill_id = NEW.bill_id
      AND origin.bill_id = NEW.bill_id AND origin.method = NEW.method
  ) THEN
    RAISE EXCEPTION 'an online refund tender must match the original payment and its gateway return'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER payment_gateway_refund_insert BEFORE INSERT ON payment
  FOR EACH ROW EXECUTE FUNCTION payment_gateway_refund_guard();

INSERT INTO schema_migration(version) VALUES ('042_gateway_refunds');
COMMIT;
