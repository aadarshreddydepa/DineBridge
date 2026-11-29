BEGIN;
-- DDL on a busy table: give up rather than queue behind a long transaction and stall ordering.
SET LOCAL lock_timeout = '5s';

-- Moving a visit to another table changes dining_visit.table_id and visit_number. browser_access
-- references both through two composite foreign keys; with ON UPDATE CASCADE the guests' accesses
-- follow the visit and they keep their cookie. The keys are found by what they reference, not by
-- name: one of the generated names is truncated.
DO $$ DECLARE fk record; found integer := 0; BEGIN
  FOR fk IN
    SELECT conname, pg_get_constraintdef(oid) AS definition FROM pg_constraint
    WHERE conrelid = 'browser_access'::regclass AND confrelid = 'dining_visit'::regclass AND contype = 'f'
  LOOP
    IF position('ON DELETE RESTRICT' IN fk.definition) = 0 OR position('ON UPDATE' IN fk.definition) > 0 THEN
      RAISE EXCEPTION 'unexpected definition of %: %', fk.conname, fk.definition;
    END IF;
    EXECUTE format('ALTER TABLE browser_access DROP CONSTRAINT %I', fk.conname);
    EXECUTE format('ALTER TABLE browser_access ADD CONSTRAINT %I %s', fk.conname,
                   replace(fk.definition, 'ON DELETE RESTRICT', 'ON UPDATE CASCADE ON DELETE RESTRICT'));
    found := found + 1;
  END LOOP;
  IF found <> 2 THEN
    RAISE EXCEPTION 'expected 2 foreign keys from browser_access to dining_visit, found %', found;
  END IF;
END $$;

INSERT INTO schema_migration(version) VALUES ('020_visit_move_cascades');
COMMIT;
