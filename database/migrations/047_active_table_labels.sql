BEGIN;
SET LOCAL lock_timeout = '5s';
-- Keep historical visits attached to their original table and QR identity.
CREATE UNIQUE INDEX dining_table_active_label_idx ON dining_table (outlet_id, label) WHERE active;
ALTER TABLE dining_table DROP CONSTRAINT dining_table_outlet_id_label_key;
INSERT INTO schema_migration(version) VALUES ('047_active_table_labels');
COMMIT;
