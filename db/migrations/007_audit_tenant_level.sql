BEGIN;

-- Team changes are tenant-level. The composite FK uses MATCH SIMPLE, so a NULL outlet_id is not checked.
ALTER TABLE audit_event ALTER COLUMN outlet_id DROP NOT NULL;
CREATE INDEX audit_event_tenant_time_idx ON audit_event(tenant_id, occurred_at DESC) WHERE outlet_id IS NULL;

INSERT INTO schema_migration(version) VALUES ('007_audit_tenant_level');
COMMIT;
