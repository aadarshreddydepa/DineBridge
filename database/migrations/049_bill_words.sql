BEGIN;
SET LOCAL lock_timeout = '5s';
-- What an outlet calls four words on its bills, for example {"total": "Grand total"}. A word that is
-- absent keeps its usual name. Each bill freezes its own copy in seller_snapshot.
ALTER TABLE outlet_legal_profile ADD COLUMN bill_words jsonb NOT NULL DEFAULT '{}'::jsonb
  CHECK (jsonb_typeof(bill_words) = 'object' AND bill_words - ARRAY['table','subtotal','total','paid'] = '{}'::jsonb);
INSERT INTO schema_migration(version) VALUES ('049_bill_words');
COMMIT;
