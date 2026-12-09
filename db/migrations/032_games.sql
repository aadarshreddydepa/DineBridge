BEGIN;

-- Table games (phase 7). Live game state is in Redis; PostgreSQL holds the outlet's switches and
-- one row per finished match. Nothing existing is altered.

-- One row per outlet, created with the outlet. Everything is off until a manager switches it on.
CREATE TABLE outlet_games_settings (
  outlet_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  enabled boolean NOT NULL DEFAULT false,
  versus_enabled boolean NOT NULL DEFAULT false,
  games text[] NOT NULL DEFAULT '{PAIRS,QUICK_QUIZ,QUIZ_DUEL,FOUR_IN_A_ROW}'
    CHECK (games <@ ARRAY['PAIRS','QUICK_QUIZ','QUIZ_DUEL','FOUR_IN_A_ROW']::text[]),
  -- [{"days": [1..7], "from": "HH:MM", "to": "HH:MM"}], at most six, in the outlet's time zone.
  -- The API validates the entries (api/games/inputs.py).
  quiet_hours jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(quiet_hours) = 'array'),
  paused_until timestamptz,
  version integer NOT NULL DEFAULT 1,
  updated_at timestamptz NOT NULL DEFAULT now(),
  updated_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  CONSTRAINT outlet_games_settings_versus_needs_games CHECK (NOT versus_enabled OR enabled),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT
);

INSERT INTO outlet_games_settings(outlet_id, tenant_id) SELECT id, tenant_id FROM outlet;

-- Runs as whoever inserts the outlet, like create_outlet_event_mutex.
CREATE FUNCTION create_outlet_games_settings() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO outlet_games_settings(outlet_id, tenant_id) VALUES (NEW.id, NEW.tenant_id);
  RETURN NEW;
END $$;
CREATE TRIGGER outlet_games_settings_insert AFTER INSERT ON outlet
FOR EACH ROW EXECUTE FUNCTION create_outlet_games_settings();

-- Guests read the switches under a tenant-only context; only a signed-in member of the tenant may
-- change them (the pattern of floor_duty, migration 016).
ALTER TABLE outlet_games_settings ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_read ON outlet_games_settings FOR SELECT USING (tenant_id = app_tenant());
CREATE POLICY tenant_insert ON outlet_games_settings FOR INSERT WITH CHECK (tenant_id = app_tenant());
CREATE POLICY staff_update ON outlet_games_settings FOR UPDATE
  USING (tenant_id = app_tenant() AND app_staff_in_tenant())
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
-- Migration 008 grants the API role full DML on every new table. A settings row is never deleted.
REVOKE DELETE ON outlet_games_settings FROM dinebridge_app;

-- One row per finished match: counts and times only. No nickname, no score per player, no move.
CREATE TABLE game_match (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  game text NOT NULL CHECK (game IN ('PAIRS','QUICK_QUIZ','QUIZ_DUEL','FOUR_IN_A_ROW')),
  mode text NOT NULL CHECK (mode IN ('TABLE','VERSUS')),
  table_id uuid NOT NULL,
  visit_id uuid NOT NULL,
  opponent_table_id uuid,
  opponent_visit_id uuid,
  players smallint NOT NULL CHECK (players >= 0),
  opponent_players smallint CHECK (opponent_players >= 0),
  started_at timestamptz NOT NULL,
  ended_at timestamptz NOT NULL,
  end_reason text NOT NULL CHECK (end_reason IN
    ('FINISHED','FORFEIT','ABANDONED','VISIT_CLOSED','STAFF_ENDED','SWITCHED_OFF','EXPIRED')),
  ended_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  outcome text NOT NULL CHECK (outcome IN ('A','B','DRAW','NONE')),
  CHECK (ended_at >= started_at),
  CHECK ((mode = 'VERSUS') = (opponent_table_id IS NOT NULL AND opponent_visit_id IS NOT NULL)),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, table_id) REFERENCES dining_table(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, visit_id) REFERENCES dining_visit(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, opponent_table_id)
    REFERENCES dining_table(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  FOREIGN KEY (tenant_id, outlet_id, opponent_visit_id)
    REFERENCES dining_visit(tenant_id, outlet_id, id) ON DELETE RESTRICT
);
CREATE INDEX game_match_outlet_time_idx ON game_match(outlet_id, started_at);

ALTER TABLE game_match ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON game_match USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
REVOKE UPDATE, DELETE ON game_match FROM dinebridge_app;
CREATE TRIGGER game_match_no_update BEFORE UPDATE ON game_match
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
CREATE TRIGGER game_match_no_delete BEFORE DELETE ON game_match
FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();

INSERT INTO schema_migration(version) VALUES ('032_games');
COMMIT;
