BEGIN;
-- DDL on a busy table: give up rather than queue behind a long transaction and stall ordering.
SET LOCAL lock_timeout = '5s';

-- Undo on an append-only ledger: nothing is updated or deleted. An undo is a new row that points
-- at the row it reverses, of the same line, and an event is reversed at most once.
ALTER TABLE line_progress_event ADD CONSTRAINT line_progress_event_line_id_id_key UNIQUE (line_id, id);
DROP INDEX line_progress_event_line_idx;  -- the constraint above indexes the same columns

ALTER TABLE line_progress_event
  ADD COLUMN reverses_id bigint,
  ADD CONSTRAINT line_progress_event_reverses_fkey FOREIGN KEY (line_id, reverses_id)
    REFERENCES line_progress_event(line_id, id) ON DELETE RESTRICT;
CREATE UNIQUE INDEX line_progress_event_reverses_uq ON line_progress_event(reverses_id)
  WHERE reverses_id IS NOT NULL;

ALTER TABLE line_progress_event DROP CONSTRAINT line_progress_event_from_state_check;
ALTER TABLE line_progress_event ADD CONSTRAINT line_progress_event_from_state_check
  CHECK (from_state IN ('QUEUED','PREPARING','READY','SERVED'));
ALTER TABLE line_progress_event DROP CONSTRAINT line_progress_event_to_state_check;
ALTER TABLE line_progress_event ADD CONSTRAINT line_progress_event_to_state_check
  CHECK (to_state IN ('QUEUED','PREPARING','READY','SERVED','CANCELLED'));

ALTER TABLE line_progress_event DROP CONSTRAINT line_progress_event_check;
ALTER TABLE line_progress_event ADD CONSTRAINT line_progress_event_check CHECK (
  (reverses_id IS NULL AND (
     (from_state = 'QUEUED' AND to_state IN ('PREPARING','CANCELLED')) OR
     (from_state = 'PREPARING' AND to_state IN ('READY','CANCELLED')) OR
     (from_state = 'READY' AND to_state IN ('SERVED','CANCELLED')))) OR
  (reverses_id IS NOT NULL AND (
     (from_state = 'PREPARING' AND to_state = 'QUEUED') OR
     (from_state = 'READY' AND to_state = 'PREPARING') OR
     (from_state = 'SERVED' AND to_state = 'READY'))));
ALTER TABLE line_progress_event ADD CONSTRAINT line_progress_event_undo_reason_check
  CHECK (reverses_id IS NULL OR length(btrim(coalesce(reason, ''))) > 0);

INSERT INTO schema_migration(version) VALUES ('019_line_progress_undo');
COMMIT;
