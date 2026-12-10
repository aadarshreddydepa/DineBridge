BEGIN;

CREATE TABLE bill_email_receipt (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    outlet_id uuid NOT NULL,
    bill_id uuid NOT NULL,
    access_id uuid NOT NULL,
    recipient_hash bytea CHECK (octet_length(recipient_hash) = 32),
    consent_version text NOT NULL CHECK (consent_version = 'v1'),
    status text NOT NULL DEFAULT 'SENDING' CHECK (status IN ('SENDING', 'SENT', 'FAILED', 'UNCERTAIN')),
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    document_sha256 bytea CHECK (octet_length(document_sha256) = 32),
    FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id),
    FOREIGN KEY (tenant_id, outlet_id, access_id) REFERENCES browser_access(tenant_id, outlet_id, id),
    UNIQUE (bill_id, recipient_hash),
    CHECK ((status = 'SENDING') = (finished_at IS NULL)),
    CHECK (status <> 'SENT' OR document_sha256 IS NOT NULL)
);

CREATE INDEX bill_email_receipt_outlet_time_idx ON bill_email_receipt(outlet_id, created_at);
CREATE INDEX bill_email_receipt_recipient_time_idx ON bill_email_receipt(recipient_hash, created_at)
    WHERE recipient_hash IS NOT NULL;

ALTER TABLE bill_email_receipt ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON bill_email_receipt USING (tenant_id = app_tenant());
REVOKE INSERT, UPDATE, DELETE ON bill_email_receipt FROM dinebridge_app;

-- A guest cannot lock a bill row. The owner function independently verifies the tenant, access
-- generation and payment, then serializes the per-outlet and platform-wide quotas.
CREATE FUNCTION reserve_bill_email(p_access uuid, p_bill uuid, p_recipient bytea, p_consent text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    found_outlet uuid;
    found_tenant uuid;
    reservation uuid;
BEGIN
    SELECT b.outlet_id, b.tenant_id INTO found_outlet, found_tenant
    FROM bill b
    JOIN dining_visit v ON (v.tenant_id, v.outlet_id, v.id) = (b.tenant_id, b.outlet_id, b.visit_id)
    JOIN browser_access a ON (a.tenant_id, a.outlet_id, a.table_id, a.expected_visit_number)
                           = (v.tenant_id, v.outlet_id, v.table_id, v.visit_number)
    WHERE a.id = p_access AND b.id = p_bill AND a.expires_at > now()
      AND b.tenant_id = public.app_tenant() AND b.status = 'PAID'
      AND b.paid_at > now() - interval '24 hours';
    IF NOT FOUND OR p_recipient IS NULL OR octet_length(p_recipient) <> 32 OR p_consent IS DISTINCT FROM 'v1' THEN
        RETURN NULL;
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended(found_outlet::text, 2577));
    PERFORM pg_advisory_xact_lock(hashtextextended(encode(p_recipient, 'hex'), 2578));
    IF EXISTS (SELECT 1 FROM bill_email_receipt WHERE bill_id = p_bill AND recipient_hash = p_recipient)
       OR (SELECT count(*) FROM bill_email_receipt WHERE bill_id = p_bill) >= 2
       OR (SELECT count(*) FROM bill_email_receipt WHERE outlet_id = found_outlet
           AND created_at > now() - interval '24 hours') >= 300
       OR (SELECT count(*) FROM bill_email_receipt WHERE recipient_hash = p_recipient
           AND created_at > now() - interval '24 hours') >= 5 THEN
        RETURN NULL;
    END IF;

    INSERT INTO bill_email_receipt(tenant_id, outlet_id, bill_id, access_id, recipient_hash, consent_version)
    VALUES (found_tenant, found_outlet, p_bill, p_access, p_recipient, p_consent)
    RETURNING id INTO reservation;
    RETURN reservation;
END;
$$;

CREATE FUNCTION finish_bill_email(p_receipt uuid, p_access uuid, p_result text, p_digest bytea)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    UPDATE bill_email_receipt
    SET status = p_result, finished_at = now(), document_sha256 = p_digest
    WHERE id = p_receipt AND tenant_id = public.app_tenant() AND access_id = p_access AND status = 'SENDING'
      AND p_result IN ('SENT', 'FAILED', 'UNCERTAIN');
$$;

REVOKE ALL ON FUNCTION reserve_bill_email(uuid, uuid, bytea, text),
    finish_bill_email(uuid, uuid, text, bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION reserve_bill_email(uuid, uuid, bytea, text),
    finish_bill_email(uuid, uuid, text, bytea) TO dinebridge_app;

INSERT INTO schema_migration(version) VALUES ('033_guest_email_receipts');
COMMIT;
