BEGIN;
SET LOCAL lock_timeout = '5s';
-- Old orders retain the original lookup. New orders capture the immutable rate category.
ALTER TABLE order_line ADD COLUMN tax_category_id_snapshot uuid,
  ADD FOREIGN KEY (tenant_id, tax_category_id_snapshot) REFERENCES tax_category(tenant_id, id);
INSERT INTO schema_migration(version) VALUES ('048_order_line_tax');
COMMIT;
