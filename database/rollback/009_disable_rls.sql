-- Emergency switch: turns row-level security off on every table. Policies are kept,
-- so `ALTER TABLE <name> ENABLE ROW LEVEL SECURITY` restores protection table by table.
BEGIN;
DO $$ DECLARE t text; BEGIN
  FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relrowsecurity
  LOOP
    EXECUTE format('ALTER TABLE %I DISABLE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;
COMMIT;
