BEGIN;

-- Inputs of the live ready-time estimate (api/eta.py). NULL means "use the default there".
ALTER TABLE outlet
  ADD COLUMN kitchen_parallelism integer CHECK (kitchen_parallelism BETWEEN 1 AND 20),
  ADD COLUMN avg_unit_minutes integer CHECK (avg_unit_minutes BETWEEN 1 AND 120);

COMMENT ON COLUMN outlet.kitchen_parallelism IS 'Units the kitchen prepares at the same time';
COMMENT ON COLUMN outlet.avg_unit_minutes IS 'Minutes one unit takes once started';

INSERT INTO schema_migration(version) VALUES ('014_kitchen_pace');
COMMIT;
