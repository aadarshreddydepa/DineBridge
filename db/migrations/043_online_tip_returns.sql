BEGIN;

ALTER TABLE refund_request ADD COLUMN tip_id uuid,
  ADD FOREIGN KEY (tenant_id, outlet_id, tip_id) REFERENCES tip(tenant_id, outlet_id, id),
  DROP CONSTRAINT refund_request_kind_check,
  DROP CONSTRAINT refund_request_check,
  ADD CHECK (kind IN ('CREDIT_NOTE','UNAPPLIED','TEST','TIP')),
  ADD CHECK ((kind IN ('CREDIT_NOTE','TIP')) = (bill_id IS NOT NULL AND requested_by_id IS NOT NULL)),
  ADD CHECK ((kind = 'TIP') = (tip_id IS NOT NULL));
CREATE UNIQUE INDEX refund_request_online_tip_uq ON refund_request(tip_id) WHERE tip_id IS NOT NULL AND status <> 'CANCELLED';

INSERT INTO schema_migration(version) VALUES ('043_online_tip_returns');
COMMIT;
