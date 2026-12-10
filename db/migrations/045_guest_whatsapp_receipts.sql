BEGIN;

CREATE TABLE bill_whatsapp_receipt (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL,
    outlet_id uuid NOT NULL,
    bill_id uuid NOT NULL,
    access_id uuid,
    requested_by_id uuid REFERENCES staff_user(id),
    recipient_hash bytea CHECK (octet_length(recipient_hash) = 32),
    consent_version text NOT NULL CHECK (consent_version = 'v1'),
    status text NOT NULL DEFAULT 'SENDING'
        CHECK (status IN ('SENDING', 'SENT', 'DELIVERED', 'FAILED', 'UNCERTAIN', 'SUPPRESSED')),
    created_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    delivered_at timestamptz,
    document_sha256 bytea CHECK (octet_length(document_sha256) = 32),
    provider_message_hash bytea UNIQUE CHECK (octet_length(provider_message_hash) = 32),
    FOREIGN KEY (tenant_id, outlet_id, bill_id) REFERENCES bill(tenant_id, outlet_id, id),
    FOREIGN KEY (tenant_id, outlet_id, access_id) REFERENCES browser_access(tenant_id, outlet_id, id),
    UNIQUE (bill_id, recipient_hash),
    CHECK ((access_id IS NULL) <> (requested_by_id IS NULL)),
    CHECK ((status = 'SENDING') = (finished_at IS NULL)),
    CHECK ((status = 'DELIVERED') = (delivered_at IS NOT NULL)),
    CHECK (status NOT IN ('SENT', 'DELIVERED') OR (document_sha256 IS NOT NULL AND provider_message_hash IS NOT NULL))
);
CREATE INDEX bill_whatsapp_receipt_outlet_time_idx ON bill_whatsapp_receipt(outlet_id, created_at);
CREATE INDEX bill_whatsapp_receipt_recipient_time_idx ON bill_whatsapp_receipt(recipient_hash, created_at)
    WHERE recipient_hash IS NOT NULL;

ALTER TABLE bill_whatsapp_receipt ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON bill_whatsapp_receipt USING (tenant_id = app_tenant());
REVOKE INSERT, UPDATE, DELETE ON bill_whatsapp_receipt FROM dinebridge_app;

CREATE TABLE whatsapp_receipt_suppression (
    recipient_hash bytea PRIMARY KEY CHECK (octet_length(recipient_hash) = 32),
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE whatsapp_receipt_suppression ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON whatsapp_receipt_suppression FROM dinebridge_app;

CREATE FUNCTION reserve_bill_whatsapp(p_access uuid, p_bill uuid, p_recipient bytea, p_consent text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    found_outlet uuid;
    found_tenant uuid;
    reservation uuid;
    actor uuid := public.app_staff();
BEGIN
    SELECT b.outlet_id, b.tenant_id INTO found_outlet, found_tenant
    FROM public.bill b
    JOIN public.dining_visit v ON (v.tenant_id, v.outlet_id, v.id) = (b.tenant_id, b.outlet_id, b.visit_id)
    WHERE b.id = p_bill AND b.tenant_id = public.app_tenant() AND b.status = 'PAID'
      AND b.paid_at > now() - interval '24 hours'
      AND CASE WHEN p_access IS NOT NULL THEN EXISTS (
          SELECT 1 FROM public.browser_access a
          WHERE (a.tenant_id, a.outlet_id, a.table_id, a.expected_visit_number)
              = (v.tenant_id, v.outlet_id, v.table_id, v.visit_number)
            AND a.id = p_access AND a.expires_at > now()
      ) ELSE EXISTS (
          SELECT 1 FROM public.staff_membership m
          WHERE m.user_id = actor AND m.tenant_id = b.tenant_id
            AND (m.outlet_id IS NULL OR m.outlet_id = b.outlet_id)
            AND m.active AND m.role IN ('OWNER', 'MANAGER', 'CASHIER')
      ) END;
    IF NOT FOUND OR p_recipient IS NULL OR octet_length(p_recipient) <> 32 OR p_consent IS DISTINCT FROM 'v1' THEN
        RETURN NULL;
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended(found_outlet::text, 2587));
    PERFORM pg_advisory_xact_lock(hashtextextended(encode(p_recipient, 'hex'), 2588));
    IF EXISTS (SELECT 1 FROM public.whatsapp_receipt_suppression WHERE recipient_hash = p_recipient)
       OR EXISTS (SELECT 1 FROM public.bill_whatsapp_receipt WHERE bill_id = p_bill AND recipient_hash = p_recipient)
       OR (SELECT count(*) FROM public.bill_whatsapp_receipt WHERE bill_id = p_bill) >= 2
       OR (SELECT count(*) FROM public.bill_whatsapp_receipt WHERE outlet_id = found_outlet
           AND created_at > now() - interval '24 hours') >= 300
       OR (SELECT count(*) FROM public.bill_whatsapp_receipt WHERE recipient_hash = p_recipient
           AND created_at > now() - interval '24 hours') >= 3 THEN
        RETURN NULL;
    END IF;

    INSERT INTO public.bill_whatsapp_receipt(tenant_id, outlet_id, bill_id, access_id, requested_by_id, recipient_hash, consent_version)
    VALUES (found_tenant, found_outlet, p_bill, p_access, CASE WHEN p_access IS NULL THEN actor END, p_recipient, p_consent)
    RETURNING id INTO reservation;
    RETURN reservation;
END;
$$;

CREATE FUNCTION prepare_bill_whatsapp(p_receipt uuid, p_access uuid, p_document bytea)
RETURNS boolean LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    WITH prepared AS (
        UPDATE public.bill_whatsapp_receipt
        SET document_sha256 = p_document
        WHERE id = p_receipt AND tenant_id = public.app_tenant()
          AND (access_id = p_access OR (p_access IS NULL AND requested_by_id = public.app_staff()))
          AND status = 'SENDING' AND document_sha256 IS NULL AND octet_length(p_document) = 32
        RETURNING id
    )
    SELECT EXISTS (SELECT 1 FROM prepared);
$$;

CREATE FUNCTION finish_bill_whatsapp(p_receipt uuid, p_access uuid, p_status text, p_provider bytea)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    UPDATE public.bill_whatsapp_receipt
    SET status = p_status, finished_at = now(), provider_message_hash = p_provider
    WHERE id = p_receipt AND tenant_id = public.app_tenant() AND status = 'SENDING'
      AND (access_id = p_access OR (p_access IS NULL AND requested_by_id = public.app_staff()))
      AND p_status IN ('SENT', 'FAILED', 'UNCERTAIN');
$$;

-- Only a verified provider callback calls this. The random receipt context can match callbacks
-- that arrive before the send response. A known provider ID is never reassigned to another row.
CREATE FUNCTION notify_bill_whatsapp(p_receipt uuid, p_provider bytea, p_status text)
RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    UPDATE public.bill_whatsapp_receipt
    SET status = p_status, provider_message_hash = p_provider, finished_at = coalesce(finished_at, now()),
        delivered_at = CASE WHEN p_status = 'DELIVERED' THEN now() ELSE delivered_at END
    WHERE document_sha256 IS NOT NULL AND octet_length(p_provider) = 32
      AND (provider_message_hash = p_provider OR (id = p_receipt AND provider_message_hash IS NULL
          AND NOT EXISTS (SELECT 1 FROM public.bill_whatsapp_receipt WHERE provider_message_hash = p_provider)))
      AND ((p_status = 'DELIVERED' AND status IN ('SENDING', 'UNCERTAIN', 'SENT', 'FAILED'))
        OR (p_status = 'SENT' AND status IN ('SENDING', 'UNCERTAIN'))
        OR (p_status = 'FAILED' AND status IN ('SENDING', 'UNCERTAIN', 'SENT')));
$$;

CREATE FUNCTION suppress_bill_whatsapp(p_recipient bytea)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF p_recipient IS NULL OR octet_length(p_recipient) <> 32 THEN
        RETURN;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(encode(p_recipient, 'hex'), 2588));
    INSERT INTO public.whatsapp_receipt_suppression(recipient_hash) VALUES (p_recipient) ON CONFLICT DO NOTHING;
    UPDATE public.bill_whatsapp_receipt
    SET recipient_hash = NULL,
        status = CASE WHEN status = 'SENDING' THEN 'SUPPRESSED' ELSE status END,
        finished_at = coalesce(finished_at, now())
    WHERE recipient_hash = p_recipient;
END;
$$;

REVOKE ALL ON FUNCTION reserve_bill_whatsapp(uuid, uuid, bytea, text),
    prepare_bill_whatsapp(uuid, uuid, bytea), finish_bill_whatsapp(uuid, uuid, text, bytea),
    notify_bill_whatsapp(uuid, bytea, text), suppress_bill_whatsapp(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION reserve_bill_whatsapp(uuid, uuid, bytea, text),
    prepare_bill_whatsapp(uuid, uuid, bytea), finish_bill_whatsapp(uuid, uuid, text, bytea),
    notify_bill_whatsapp(uuid, bytea, text), suppress_bill_whatsapp(bytea) TO dinebridge_app;

INSERT INTO schema_migration(version) VALUES ('045_guest_whatsapp_receipts');
COMMIT;
