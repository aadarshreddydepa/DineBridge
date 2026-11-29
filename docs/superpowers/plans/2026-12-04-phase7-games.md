# Phase 7 Table Games Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Guests who are waiting can play a short game on their own phones: first among the people at one table (Pairs, Quick Quiz, Four in a Row), later table against table (Quiz Duel), only where the restaurant has switched games on, with nothing a guest types reaching another guest except a filtered nickname, and with no way for a game to slow, block or leak anything of ordering.

**Architecture:** Games are a separate small system beside ordering. Rules are pure functions in `api/games/engines/` (`new_game`, `apply`, `advance`, `view_for`); time is applied lazily by `advance(state, now)` before every read and move, so there is no ticker. A match is a JSON document in Redis written only by compare-and-set on its version (`seq`), with the signal published in the same Lua script; a table's room (its players and nicknames, its live match) is another such document, keyed by tenant, outlet and visit ID taken from `services.guest_visit`. Clients get signals over their own SSE route (`GET /api/v1/games/stream`, `api/games/stream.py`, its own stream caps) and fetch a per-player view that never contains hidden information; moves are ordinary rate-limited `POST`s. Nothing here writes `domain_event`, takes `outlet_event_mutex` or locks an ordering row; `api/streams.py`, `api/services.py` and `api/staff.py` are not modified. PostgreSQL holds only the outlet's switches (`outlet_games_settings`) and, later, one row per finished match (`game_match`).

**Tech Stack:** Django 5.2 + DRF (raw SQL through `api/db.py`), PostgreSQL 18 (row-level security), Redis (documents with Lua compare-and-set, pub/sub), pytest + pytest-django + hypothesis, React 19 + Vite + TypeScript (strict), Playwright 1.65 (Chromium).

**Spec:** `docs/superpowers/specs/2026-12-03-phase7-games-design.md` (revised on 2026-12-04 while this plan was written; its last section lists the revisions).

## Ground rules for this repository

- **Work on branch `phase7-games`** (created from the finished `phase3-service-flow`), in the worktree `DineBridge-p7`. Other phases are being built in sibling worktrees against the shared development database and Compose stack: this branch never applies a migration to the development database, never builds, starts or stops a Compose service, never starts Vite on port 5173 and never runs the Playwright specs. Steps that need those are listed under "Deferred" in Task 15 with their commands.
- **Every pytest run names this branch's own database:** `TEST_POSTGRES_DB=dinebridge_p7_test uv run pytest -q`. `tests/conftest.py` drops and rebuilds whatever database the settings name; without the variable that is `dinebridge_test`, which another branch may be using.
- **Commit after every task; the full suite is green before each commit.** Stage by explicit path. Never `git add -A` or `git add .`. Every commit message ends with the `Co-Authored-By` line the session gives. Do not push.
- **Run Python through uv:** `uv run pytest`, `uv run python db/migrate.py`. `.env` is a symlink to the main checkout's file: never print or copy its values.
- **SQL migrations own the schema.** This phase has one file, `db/migrations/032_games.sql`. Phase 4 uses 021–024 and phases 5 and 6 are planned for 025–031; `db/migrate.py` applies files in name order and tolerates gaps (`sorted(MIGRATIONS.glob(...))`, applied set read from `schema_migration`).
- **Every new table gets row-level security, a policy and explicit REVOKEs in the same migration**, is added to `TENANT_TABLES` in `tests/test_isolation.py` and seeded in `_seed_every_tenant_table` in the same task.
- **Tests need tenant context.** Direct SQL in a test is preceded by `set_ctx(tenant_id)` (or `set_ctx(tenant_id, staff_id)`), again after every client request.
- **Inside one test PostgreSQL's `now()` never moves**, and game time is never read from the wall clock in a test: every function of `api/games/` that needs the time takes `now` as an argument or reads `api.games.clock.now()`, which tests replace with the `game_clock` fixture. Never `time.sleep` to let a deadline pass.
- **Redis in tests.** Game state goes through `GameStore`. By default tests use `MemoryStore` (in-process, no server, no new dependency); the same contract tests run against `RedisStore` when `TEST_REDIS_URL` is set. On this machine use the Compose Redis host port from `.env` and database 13: `TEST_REDIS_URL=redis://127.0.0.1:$REDIS_PORT/13` (14 and 15 belong to other branches; **never port 6379**).
- **Stream tests** open a stream with `HTTP_ACCEPT="text/event-stream"` (`sse()` in `tests/test_stream_routes.py`), close an unread one with `close(response)`, and drive generators with `asgiref.sync.async_to_sync`.
- **Every view uses `guest_route`, `staff_route` or `public_route`.** Game routes for guests are wrapped by `api/games/views.py::game_route`, which is `guest_route` plus the games gate.
- **No game code touches ordering.** `api/games/` never calls `append_event` or `emit` outside `staff_views.py`, never reads or locks `orders`, `order_line`, `service_request`, `delivery_task`, `closure_record`; `tests/test_games_isolation.py::test_the_games_package_uses_nothing_of_ordering` enforces the import graph.
- **Long JSX lines.** `frontend/src/App.tsx` has lines of several hundred characters. Every edit names a short string that occurs exactly once; never reformat the file.

## File structure

| File | Responsibility |
|---|---|
| `db/migrations/032_games.sql` | `outlet_games_settings` (row per outlet, trigger, policies, REVOKE); `game_match` (policy, guard trigger, REVOKEs, index) |
| `api/games/clock.py` | `now()`: the one place game code reads the time |
| `api/games/config.py` | Settings read through the cache, quiet hours, `state(outlet_id, at)`, `public(outlet_id)`, `gate(access)` → `Room` |
| `api/games/inputs.py` | `GamesSettingsInput` |
| `api/games/staff_views.py` | Staff routes: read and change the settings; later: live matches, end, block |
| `api/games/engines/pairs.py` | Pairs rules. Pure: no Django, no I/O |
| `api/games/engines/quiz.py`, `engines/four.py` | (later) Quick Quiz / Quiz Duel, Four in a Row |
| `api/games/players.py` | Generated nicknames, the nickname rules and filter, player IDs. Pure |
| `api/games/content/blocklist.txt`, `content/words.py` | The blocklist; the food, animal and team word lists |
| `api/games/content/quiz_en.json`, `content/quiz.py` | (later) the question bank and its selection |
| `api/games/match.py` | A match of any game: lobby, join, start, move, expiry, the view. Pure |
| `api/games/store.py` | `GameStore`, `MemoryStore`, `RedisStore`, `get_store()` |
| `api/games/service.py` | Rooms, players, matches, reactions, the outlet's live list: store I/O around `match.py` |
| `api/games/lobby.py` | (later) challenges, team names, accept |
| `api/games/history.py` | (later) the `game_match` insert |
| `api/games/stream.py` | The game stream generator and its frame allow-list |
| `api/games/views.py` | Guest routes |
| `api/security/limits.py` | (modify) `GAME_*` limits and stream caps, `GAMES_CONFIG` |
| `api/views.py` | (modify) `outlet_config` adds `games` |
| `dinebridge/settings.py`, `settings_test.py`, `urls.py`, `compose.yaml`, `compose.aws.yaml`, `frontend/Caddyfile.aws` | (modify) `GAMES_ENABLED`; routes; the stream path |
| `tests/conftest.py`, `tests/factory.py` | (modify) store reset, `game_clock`; `enable_games` |
| `tests/test_games_settings.py`, `test_games_pairs.py`, `test_games_players.py`, `test_games_match.py`, `test_games_store.py`, `test_games_service.py`, `test_games_routes.py`, `test_games_stream.py`, `test_games_isolation.py` | New suites |
| `tests/test_isolation.py`, `tests/test_route_isolation.py` | (modify) two tables; the route count |
| `frontend/src/games/api.ts`, `types.ts`, `useGameStream.ts`, `GamesTab.tsx`, `Pairs.tsx`, `games.css` | The lazily loaded games chunk |
| `frontend/src/App.tsx`, `types.ts` | (modify) the Play tab, the config refetch, the banner |
| `frontend/src/staff/GamesSetting.tsx`, `GamesPanel.tsx` | (later) staff screens |
| `frontend/e2e/specs/08-games-pairs.spec.ts`, `support/world.ts`, `api/management/commands/seed_e2e_tenant.py` | Browser tests of Pairs; `setGames` helper |
| `README.md`, `docs/api.md`, `docs/schema.md`, `docs/deployment.md`, `.claude/napkin.md` | (later) documentation |

Names used across tasks (do not rename):

- `config.Room(tenant_id, outlet_id, visit_id, access_id)`: who the caller is for games, always derived from the authenticated access. `room.key` is `g:room:{tenant}:{outlet}:{visit}`, `room.channel` is `gt:{tenant}:{outlet}:{visit}`.
- A **match** is the stored document (`match.py`); its **state** is the engine's part of it (`match["state"]`); a **view** is what one player may see. `seq` is the match's version `v`.
- Engine contract, the same for every game: `new_game(players, seed, now, **options) -> state`; `apply(state, player, move, now) -> state` (raises `IllegalMove`, never mutates its argument); `advance(state, now) -> state` (returns the same object when nothing is due); `drop(state, player, now) -> state`; `back(state, player, now) -> state`; `view_for(state, player) -> dict`; a state has `over: bool` and `outcome`.
- Statuses `LOBBY`, `PLAYING`, `PAUSED`, `ENDED`; end reasons `FINISHED`, `FORFEIT`, `ABANDONED`, `VISIT_CLOSED`, `STAFF_ENDED`, `SWITCHED_OFF`, `EXPIRED`.
- `GAMES_OFF` reasons: `DISABLED`, `QUIET_HOURS`, `PAUSED`, `NO_VISIT`, `TABLE_BLOCKED`.

Every task ends with `TEST_POSTGRES_DB=dinebridge_p7_test uv run pytest -q` green, and from Task 5 on with `cd frontend && npm run build` green too. The count asserted by `tests/test_route_isolation.py` goes 58 → 60 (Task 1) → 62 (Task 11).

## Tasks

| # | Task | Increment |
|---|---|---|
| 1 | Settings and switches | first |
| 2 | The Pairs engine | first |
| 3 | Players, the store and the game service | first |
| 4 | Guest routes and the game stream | first |
| 5 | Guest UI: the Play tab and Pairs | first |
| 6 | Browser tests of Pairs (written, not run) | first |
| 7 | Presence, pause and resume, play again | second |
| 8 | Quick Quiz and the question bank | second |
| 9 | Lobby, challenges, teams and Quiz Duel | second |
| 10 | Four in a Row | second |
| 11 | Staff controls: live matches, end, block; match history | second |
| 12 | Staff screens: Games settings with quiet hours, the Games panel | second |
| 13 | Browser tests: two tables, staff, accessibility; run the whole suite | second |
| 14 | Chunk budget, Caddy, documentation | second |
| 15 | Final verification and the deferred steps | second |

---

### Task 1: Settings and switches

**Commit:** `feat(games): outlet switches, quiet hours and the deployment kill switch`

**Files:** create `db/migrations/032_games.sql`, `api/games/__init__.py`, `clock.py`, `config.py`, `inputs.py`, `staff_views.py`, `tests/test_games_settings.py`; modify `api/security/limits.py`, `api/views.py`, `dinebridge/settings.py`, `settings_test.py`, `urls.py`, `compose.yaml`, `compose.aws.yaml`, `tests/factory.py`, `tests/test_isolation.py`, `tests/test_route_isolation.py`.

- [ ] **Migration 032.** `outlet_games_settings` and `game_match` exactly as the spec's section 5 (as revised). A row per existing outlet, everything off; `AFTER INSERT ON outlet` trigger `create_outlet_games_settings()` (invoker rights, like `create_outlet_event_mutex`). Policies: settings `tenant_read`, `tenant_insert`, `staff_update`; `game_match` `tenant_isolation`. `REVOKE DELETE ON outlet_games_settings`, `REVOKE UPDATE, DELETE ON game_match`, `reject_ledger_mutation()` triggers on `game_match`. CHECKs: `NOT versus_enabled OR enabled`; `games <@ ARRAY['PAIRS','QUICK_QUIZ','QUIZ_DUEL','FOUR_IN_A_ROW']`; `jsonb_typeof(quiet_hours) = 'array'`.
- [ ] **`settings.GAMES_ENABLED`** from the environment, default off; `settings_test.py` sets it on (tests of "off" use the `settings` fixture); both Compose files pass `GAMES_ENABLED: ${GAMES_ENABLED:-0}` to the API's environment.
- [ ] **`config.py`.** `load(outlet_id)` reads the row joined to `outlet.timezone` through the Django cache (`games:settings:{outlet}`, 30 s), `forget(outlet_id)` clears it. `state(outlet_id, at) -> (enabled, reason)` in the order deployment → `enabled` → `paused_until` → quiet hours. `public(outlet_id) -> {"enabled", "versus"}`. `in_quiet_hours(windows, local)` is pure. `gate(access)` arrives in Task 3.
- [ ] **Routes.** `GET /api/v1/staff/outlets/<outlet_id>/games` (`staff_route`, entity `outlet`, `MANAGERS`): `{outlet_id, settings, available: {enabled, reason}}`. `PATCH /api/v1/staff/outlets/<outlet_id>/games/settings` (`MANAGERS`, limit `GAMES_CONFIG` 30 an hour per user): any of `enabled`, `versus_enabled`, `games`, `quiet_hours`, `pause_minutes` (0, 30, 60), `expected_version`; one transaction: update, `audit('games_settings.updated', before, after)`, `append_event('outlet.games_settings_updated')`; then `config.forget`. Both answer 404 `NOT_FOUND` when the deployment switch is off (after authorization). `GET /outlets/<outlet_id>/config` gains `games`.
- [ ] **Tests** (`tests/test_games_settings.py`): a new outlet and an existing one have games off; the public config says off by default, on after a manager's PATCH, off again in quiet hours, when paused, and with the deployment switch off; versus cannot be on without games (422) and switching games off switches versus off; quiet-hours validation (seven cases) and the pure window function including the wrap past midnight and the outlet's time zone; a waiter, another outlet's manager and another tenant's owner are refused and nothing changes; `expected_version` conflict; the audit row and the event; a guest's context cannot update the row (RLS) and nobody can delete it; `game_match` is insert-only. `tests/test_isolation.py`: both tables in `TENANT_TABLES` and seeded. `tests/test_route_isolation.py`: 60.

### Task 2: The Pairs engine

**Commit:** `feat(games): Pairs rules as pure functions, with property tests`

**Files:** create `api/games/engines/__init__.py`, `engines/pairs.py`, `tests/test_games_pairs.py`; modify `pyproject.toml`, `uv.lock` (`uv add --dev hypothesis`).

- [ ] `pairs.py` per the engine contract. `FACES` (24 food emoji); 8 pairs for 1–3 players, 10 for 4–6; `random.Random(int(seed, 16))`; `TURN_SECONDS = 20`, `REVEAL_SECONDS = 1.5`, `MAX_MISSES = 3`. Deadlines chain from the previous deadline, not from `now`, so a late `advance` applies every timeout that has passed.
- [ ] **Example tests:** a whole two-player game from a fixed seed; a match keeps the turn; a miss shows both cards until the reveal ends and then passes the turn; a timeout turns the open card down; three timeouts mark a player away and they are skipped; everyone away ends the match; `back` returns a player; `drop` in and out of turn; a solo result counts turns; equal scores share the win.
- [ ] **Property tests (hypothesis)** over generated players, seeds and sequences of flips (legal and not), time steps, drops: no view ever shows the face of a card that is neither matched nor one of the at most two open cards, and the seed and board never appear in a serialised view; scores sum to the number of matched pairs, matched cards are even and each matched once; an illegal move raises and leaves the state equal to a deep copy taken before; `advance` is idempotent for a fixed `now` and never moves a deadline backwards; the same seed and moves give the same states; advancing far enough always ends a game, and an exhaustive player finishes within a bound.

### Task 3: Players, the store and the game service

**Commit:** `feat(games): rooms per visit, nicknames, compare-and-set store and the match service`

**Files:** create `api/games/players.py`, `content/__init__.py`, `content/words.py`, `content/blocklist.txt`, `match.py`, `store.py`, `service.py`, `tests/test_games_players.py`, `test_games_match.py`, `test_games_store.py`, `test_games_service.py`; modify `api/games/config.py` (`Room`, `gate`), `tests/conftest.py`, `tests/factory.py`.

- [ ] **`players.py`.** `new_player_id()` (16 URL-safe characters); `generate(taken)`; `clean(raw) -> str` raising `Rejected`; `fold(text)`: NFKC, case-fold, accents stripped, look-alike digits and the common Cyrillic and Greek homoglyphs mapped to Latin, everything but letters dropped. The blocklist file marks substring terms with `*`; other terms match a whole word, or a word that is the term with letters repeated.
- [ ] **`match.py`.** `new(match_id, game, room_ref, creator, now)`, `join`, `leave`, `start(match, player, now, seed)`, `move`, `settle(match, now)` (expiry: 3 minutes in `LOBBY`, 5 without a change, 20 in all; then the engine's `advance`), `end(match, reason, now)`, `view(match, player, nicknames, now)`. All return a new match or the same object; none bumps `v` (the service does, once per stored change).
- [ ] **`store.py`.** `get(key)`, `cas(key, expected_v, doc, ttl, signal=None) -> bool` (`expected_v=None`: only if absent; `doc["v"]` is the new version), `delete(key)`, `publish(channel, message)`, `subscribe(channel)` (async `get(timeout)`, `close()`), `StoreUnavailable`, 16 KB limit. `RedisStore` uses one Lua script for `cas`. `get_store()` picks `RedisStore` when `settings.REDIS_URL` is set.
- [ ] **`service.py`.** `summary(room)`, `set_nickname`, `suggest_nickname`, `create(room, game)`, `read`, `join`, `leave`, `start`, `move(room, match_id, seq, move)`, `tick`, `react`, `close_room(room, reason)`. Limits: 12 players a room, 40 live matches an outlet, one live match a room. Every write is a compare-and-set, retried on the room and live documents and never on a match (a lost race is `STALE_SEQ`).
- [ ] **`config.gate(access)`**: the deployment switch (404), then `services.guest_visit(access)`: no visit or a `PENDING` one is `GAMES_OFF`/`NO_VISIT`; then the outlet's state: off ends the room's live match (`SWITCHED_OFF`) and raises `GAMES_OFF` with the reason.
- [ ] **Tests.** Players: the rules, folding and evasion (case, spacing, repeated letters, digits for letters, full-width and Cyrillic look-alikes), every blocklist entry refused plain and disguised, a list of ordinary Indian names accepted, role words, generated names pass the filter and are unique. Match: lifecycle, expiry, view shape, a 6-player match under 4 KB. Store contract on `MemoryStore` and (with `TEST_REDIS_URL`) `RedisStore`: 50 threads, one winner per version; create-if-absent; expiry; size limit; signal delivered with the write. Service: two threads making the same move, exactly one applied; room caps; nickname uniqueness; the visit binding (another visit's room is another room); switch-off ends the match.

### Task 4: Guest routes and the game stream

**Commit:** `feat(games): guest routes and a separate game stream with its own caps`

**Files:** create `api/games/views.py`, `stream.py`, `tests/test_games_routes.py`, `test_games_stream.py`, `test_games_isolation.py`; modify `api/security/limits.py`, `dinebridge/urls.py`, `frontend/Caddyfile.aws`.

- [ ] **Routes** (all `guest_route` through `game_route`): `GET /games`; `PUT /games/me` (`GAME_NICK`); `POST /games/matches` (`GAME_CREATE`); `GET /games/matches/<match_id>`; `POST …/join`, `/leave`, `/start`, `/moves`, `/tick` (`GAME_MOVE`); `POST …/reactions` (`GAME_REACT` and `GAME_REACT_GAP`); `GET /games/stream` (`stream=True`; caps `GAME_STREAMS` 2 per access, `GAME_ADDRESS_STREAMS` 150 per address, `GAME_OUTLET_STREAMS` 120 per outlet → 429 `GAMES_BUSY`). `StoreUnavailable` becomes 503 `GAMES_UNAVAILABLE`.
- [ ] **Stream.** `retry:` and `hb` at once, `hb` every 15 s, ends after 300 s, no `id:`. Forwards only well-formed signals, rebuilt field by field from an allow-list (`t`, `m`, `seq`, `p`, `e`, `why`). Every 15 s `check()` (access valid, gate passes); on failure the room's match is ended, an `end` frame is sent and the stream ends.
- [ ] **Tests.** Each route's happy path; off at the deployment (404), the outlet (409 `GAMES_OFF`/`DISABLED`), paused, quiet hours; versus off by default and absent from the catalogue; a `PENDING` visit and a table with no visit (`NO_VISIT`); another table's phone gets 403 on every match route and never sees the match in `GET /games`; a previous visit's phone gets 401; another tenant's; stale `seq` 409 with the view; an illegal move 422; a move after the end 409; malformed bodies 400; rate limits; the PostgreSQL query count of a move; no `domain_event`, `audit_event` or outbox row from a whole game; the stream under each `Accept`, its opening frames, a full game's frames scanned for every face, the seed, access IDs and nicknames; the caps apart from the ordering stream's; the stream ends the match when the visit closes and when games are switched off; the import graph.

### Task 5: Guest UI: the Play tab and Pairs

**Commit:** `feat(guest): Play tab with Pairs, beside ordering`

**Files:** create `frontend/src/games/api.ts`, `types.ts`, `useGameStream.ts`, `GamesTab.tsx`, `Pairs.tsx`, `games.css`; modify `frontend/src/App.tsx`, `frontend/src/types.ts`.

- [ ] `Config` gains `games?: {enabled: boolean; versus: boolean}`; `activeTab` gains `'games'`; a fourth navigation button "Play" only when `config.games?.enabled` and the phone has access; `React.lazy(() => import('./games/GamesTab'))` inside an error boundary ("Games are not available right now"); the config is refetched with the menu on `menu.changed`.
- [ ] `useGameStream(path, onSignal)`: `useEventStream`'s reconnect, backoff and 45-second watchdog, closing when the page is hidden; no event IDs.
- [ ] `GamesTab`: the order strip (from the table snapshot; tap goes to "Our table"); nickname with **Change** and **Suggest one** (the only text input, `maxLength` 12); who is at the table; **Start Pairs** / **Join**; the notice line. `Pairs`: the board as a grid of `<button type="button">` with text labels, the turn and a one-second countdown from the server's deadline and clock offset, scores, five reactions, **Leave**, the result. One tick per deadline; no polling while the stream is live.
- [ ] The banner over the game when the table snapshot shows newly ready or served units or an answered call.
- [ ] Check: `cd frontend && npm ci && npm run build`. A layout check on a 390 × 844 viewport against mocked `/api/v1/**` may be made with `vite preview` on port 4187; it is not a test against the real API.

### Task 6: Browser tests of Pairs

**Commit:** `test(e2e): Pairs for two phones at one table (not yet run)`

**Files:** create `frontend/e2e/specs/08-games-pairs.spec.ts`; modify `frontend/e2e/support/world.ts` (`setGames`), `frontend/e2e/README.md`.

- [ ] Cases: games off → no Play entry; on → two phones at one table join and play to the end (faces are read from the screen as cards are turned, so the test plays with a memory like a person's), a flip out of turn is refused on screen; a phone at another table sees no match and is refused the match by its ID (`allowOn`); tap targets on the board.
- [ ] `npx tsc --noEmit -p frontend/e2e` and `npx playwright test --list`. **Not run** on this branch (Deferred, Task 15). The API container needs `GAMES_ENABLED=1`.

---

## Second increment

The tasks below are written to be executed without re-deriving the design. All paths have the `/api/v1` prefix.

### Task 7: Presence, pause and resume, play again

**Commit:** `feat(games): presence, pause and play again`

**Files:** modify `api/games/store.py`, `service.py`, `match.py`, `stream.py`, `views.py`, `engines/pairs.py`, `dinebridge/urls.py`, `frontend/src/games/*`; tests in `test_games_match.py`, `test_games_service.py`, `test_games_routes.py`, `test_games_stream.py`.

- [ ] **Presence.** Store gains `touch(key, ttl)` (a value-less key with an expiry) and `alive(keys) -> set`. Key `g:present:{match_id}:{player_id}`, 30 s. The stream's 15-second beat touches it for the room's live match; opening a stream touches it at once. `service._present(match)` reads all players' keys in one call and passes `present: set[str]` to `match.settle(match, now, present)`, which calls `engine.advance(state, now, present)`. Engines treat `present=None` as "everyone" (the pure tests keep working). Pairs: when a turn passes, players not in `present` are skipped; a player whose key reappears is `back`. `GET /games` adds `present` to each player.
- [ ] **Pause.** `POST /games/matches/<match_id>/pause` and `/resume`, body `{seq}`, limit `GAME_MOVE`. Match fields `pauses` (count), `paused_at`, `paused_until`. `match.pause(match, player, now)`: only `PLAYING`, only mode `TABLE` (versus: 422 `ILLEGAL_MOVE`), only a joined player, `pauses < 3`; sets `PAUSED`, `paused_until = now + 180`. `match.resume(match, player, now)` and `settle` at `paused_until`: status `PLAYING` and `engine.shift(state, now - paused_at)` (adds the pause to `deadline_at`, `reveal_until`, and a quiz's `opened_at`). A third pause that runs out by itself ends the match `ABANDONED`. A move while `PAUSED` is 422 `ILLEGAL_MOVE`. View: `paused_until`, `pauses_left`.
- [ ] **Play again.** `POST /games/matches` body `{game, again: match_id}`: when the named match is the room's ended match, the new one starts in `LOBBY` with the same joined players already in it.
- [ ] **Frontend.** Pause and Resume buttons; the served banner offers **Pause** and **Keep playing**; the result offers **Play again** and **Done** and disappears after 60 seconds.
- [ ] **Tests.** Presence lapse skips a player and return restores them (store keys expired by the fake clock); pause shifts the deadline by exactly the paused time; auto-resume at three minutes; the fourth pause refused; third unanswered pause ends; pause refused in versus; play again carries the players and refuses a match of another room (403).

### Task 8: Quick Quiz and the question bank

**Commit:** `feat(games): Quick Quiz and the question bank`

**Files:** create `api/games/engines/quiz.py`, `content/quiz_en.json`, `content/quiz.py`, `tests/test_games_quiz.py`, `test_games_content.py`, `frontend/src/games/Quiz.tsx`; modify `match.py` (`ENGINES`, `CATALOGUE`), `service.py`, `GamesTab.tsx`.

- [ ] **Content.** `quiz_en.json`: at least 300 `{id, text, options[4], answer, category, level}`; categories `food`, `india`, `world`, `animals`, `sport`, `science`; levels 1–3; question ≤ 120 characters, option ≤ 40. `content/quiz.py::pick(seen: set[str], seed: str, count: int) -> list[question]`: seeded, a mix of levels (for 7: three of level 1, three of 2, one of 3), never an ID in `seen`; when the unseen pool is too small the set is reset. `service.start` reads and updates `g:seen:{tenant}:{outlet}:{visit}` (`{v, ids: []}`, 12 hours).
- [ ] **Engine.**

```python
QUESTION_SECONDS, REVEAL_SECONDS = 15, 4

def new_game(players, seed, now, *, questions, teams=None, sudden=()) -> dict
def apply(state, player, move, now) -> dict        # move: {"answer": 0..3}
def advance(state, now, present=None) -> dict
def drop(state, player, now) -> dict
def back(state, player, now) -> dict
def shift(state, seconds) -> dict
def view_for(state, player) -> dict
```

State: `{"kind": "QUIZ" | "DUEL", "questions": [{id, text, options, answer}], "sudden": [...], "round": 0, "option_order": [[2,0,3,1], ...]` (one permutation per question, from the seed), `"phase": "QUESTION" | "REVEAL", "opened_at", "deadline_at", "answers": {player: {"choice": shown_index, "at": seconds}}, "scores": {player: int}, "order": [players], "teams": None | {"A": [...], "B": [...]}, "team_scores": None | {"A": 0, "B": 0}, "last": None | {"correct": shown_index, "choices": {...}}, "over": False, "outcome": None, "seed": hex}`.
Legal: phase `QUESTION`, `now < deadline_at`, the player is in `order` and has no answer this round, `answer` is an `int` (not `bool`) in 0–3. Scoring (QUIZ): correct 10, plus 5 when `at - opened_at <= 5`, plus 2 when `<= 10`. Round end: every present player has answered, or the deadline → `REVEAL` for 4 s (deadline chained from the event time) → next question, or `over` with `outcome = {"winners": [...], "scores": {...}}`.
View in `QUESTION`: `{round, rounds, phase, question: {text, options}` (options in shown order)`, your_choice, answered: [player_id], deadline_at}`: never `answer`, never another player's choice, never `questions`. In `REVEAL` it adds `correct` (shown index) and `choices: {player_id: shown_index}`.
- [ ] **Tests.** Examples: early, late, missing and repeated answers; the speed bonus edges at exactly 5 and 10 seconds; all-answered ends the round early. Properties: an answer never changes; scores never fall and are at most 15 per round; views before `REVEAL` contain no answer index and no other player's choice (serialised views searched for the correct option's position and for other players' choices by construction of distinct sentinel questions); the game ends after exactly `rounds` rounds whatever the players do. Content: four distinct options, one answer, category and level valid, no duplicate IDs or texts, lengths, every string passes `players.fold` against the blocklist; `pick` never repeats within a visit and is deterministic for a seed.
- [ ] `match.CATALOGUE` gains `QUICK_QUIZ` (1–8 players); the outlet's `games` setting filters the catalogue in `GET /games` and in `service.create` (422 `ILLEGAL_MOVE` for a game not offered).

### Task 9: Lobby, challenges, teams and Quiz Duel

**Commit:** `feat(games): table against table: lobby, challenges and Quiz Duel`

**Files:** create `api/games/lobby.py`, `tests/test_games_lobby.py`, `test_games_duel.py`, `frontend/src/games/Lobby.tsx`, `Duel.tsx`; modify `engines/quiz.py` (the `DUEL` kind), `match.py`, `service.py`, `stream.py`, `views.py`, `api/security/limits.py`, `dinebridge/urls.py`.

- [ ] **Routes** (guest; all also require `settings.versus_enabled`, else 409 `GAMES_OFF`/`DISABLED`):

| Method | Path | Body | Limit | Answer |
|---|---|---|---|---|
| GET | `/games/lobby` | | guest default | `{challenges: [{challenge_id, game, team_name, players, expires_at}]}`: never the caller's own, never one of a team the caller's room has hidden, nothing while the room is in a match |
| POST | `/games/challenges` | `{game: "QUIZ_DUEL"}` | `GAME_CHALLENGE` (3 per 10 minutes, keyed on the visit ID) | 201 the challenge; 409 `TABLE_IN_MATCH`; an open challenge of this room is returned again with 200 |
| DELETE | `/games/challenges/mine` | | `GAME_CHALLENGE` | 204 |
| POST | `/games/challenges/<challenge_id>/accept` | | `GAME_MOVE` | 201 `view`; 409 `CHALLENGE_GONE`; 409 `TABLE_IN_MATCH` |
| POST | `/games/challenges/<challenge_id>/hide` | | `GAME_MOVE` | 204 |

- [ ] **Storage.** `g:lobby:{tenant}:{outlet}`: `{v, challenges: {challenge_id: {game, room: visit_id, team_name, players, expires_at}}}`; expired entries are dropped on every write and filtered on every read. Channel `gl:{tenant}:{outlet}` carries `{"t":"lobby"}`. The room document gains `team_name` (one of the 24 in `content/words.py::TEAMS`, chosen when the room first challenges or accepts, not used by another open challenge or live versus match of the outlet), `hidden: [team_name]`, `challenges_made`.
- [ ] **Accept is one compare-and-set on the lobby document** that removes the challenge: the winner then creates the match (`mode: "VERSUS"`, `rooms: [challenger_visit, accepter_visit]`, `teams: {"A": [], "B": []}`, status `LOBBY`, `ready_until = now + 30`) and sets `match_id` on both rooms (compare-and-set with retry; if the challenger's room has meanwhile entered a match, the new match is ended `ABANDONED` and the accepter gets `CHALLENGE_GONE`). A versus match signals both rooms' channels: `store.cas(..., signals=[(channel, message), ...])`.
- [ ] **Ready room.** `join` is "I'm in" and puts the player in their room's team. `match.settle`: at `created_at + 20` or as soon as every present player of both rooms has joined, with at least one a side → start; at `ready_until` a side with nobody → `ENDED`/`ABANDONED` (shown as "The other table did not join"). Versus matches are not paused. The membership check for every match route becomes `room.visit_id in match["rooms"]`.
- [ ] **Duel engine** (`quiz.new_game(..., teams=..., sudden=three more questions)`): 5 questions. A team's answer is the option chosen by most of its members who answered in time; on a tie the tied option whose first vote came earliest. 1 point to each team that is right; no speed bonus. Level after 5: up to three sudden-death questions; still level → `outcome = {"winner": None}` (a draw). A team with no present player for 30 seconds forfeits (`FORFEIT`, the other team is told "The other team had to go"). View in `QUESTION`: `your_team`, `team_choices: {player_id: shown_index}` for the caller's team only, `other: {answered, size}`; in `REVEAL`: both teams' answers and the right one. Players of the other team appear as nicknames; the view never has a table label or visit ID.
- [ ] **Stream.** Subscribes to the lobby channel too when versus is on for the outlet (`store.subscribe` takes several channels).
- [ ] **Tests.** Two rooms accepting one challenge from threads: one 201, one `CHALLENGE_GONE`, one match; a challenge shows a team name and a head count and no table label, nickname or ID of the room; lobbies are per outlet and per tenant; `hide` hides for the rest of the visit; one open challenge a room; three per 10 minutes; a room in a match neither sees nor makes challenges; versus off refuses all five routes and the stream does not subscribe to the lobby; majority, the tie broken by the first vote, sudden death, the draw, the forfeit; the other team's choices are absent from every view before `REVEAL` (property test with sentinel choices); a `PENDING` visit sees no lobby.

### Task 10: Four in a Row

**Commit:** `feat(games): Four in a Row`

**Files:** create `api/games/engines/four.py`, `tests/test_games_four.py`, `frontend/src/games/Four.tsx`; modify `match.py`.

- [ ] Engine contract as before. State: `{"grid": 6 rows × 7 columns of None | "A" | "B", "side_to_move": "A", "rotation": {"A": {"players": [...], "next": 0}, "B": {...}}, "deadline_at", "misses": {"A": 0, "B": 0}, "over", "outcome", "seed"}`. Sides are dealt alternately from the join order shuffled by the seed. Move `{"drop": column}`; legal when the mover is `rotation[side_to_move].players[next]`, the column is an `int` in 0–6 and not full. Turn timer 20 s: on timeout the turn passes with no disc; three in a row by one side forfeit. Win: four in a line in any of the four directions; a full grid is a draw. 2–6 players.
- [ ] View: the whole grid (nothing is hidden), `your_side`, `to_move: player_id`. The screen draws a filled circle and a ring.
- [ ] Tests: wins in each direction, the draw, the forfeit, rotation within a side; properties: gravity in every column, disc counts differ by at most the recorded timeouts plus one, an illegal drop changes nothing, the game ends within 42 discs plus bounded timeouts.

### Task 11: Staff controls and match history

**Commit:** `feat(games): staff can see, end and block; finished matches are recorded`

**Files:** create `api/games/history.py`, `tests/test_games_staff.py`; modify `staff_views.py`, `service.py`, `config.py`, `dinebridge/urls.py`, `tests/test_route_isolation.py` (62; `_beta_ids` gains `"match_id"`).

| Method | Path | Decorator | Roles | Answer |
|---|---|---|---|---|
| GET | `/staff/outlets/<outlet_id>/games` | staff, outlet | `OWNER`, `MANAGER`: settings, `live: [{match_id, game, mode, tables: [label], players: [nickname], started_at}]`, `counts_30d: {game: n}`; `WAITER`: `{live_count}` only | the route's roles widen to those three; the body depends on the role |
| POST | `/staff/outlets/<outlet_id>/games/matches/<str:match_id>/end` | staff, outlet, `MANAGERS` | | 200; the match must be in `g:live:{tenant}:{that outlet}`, else 404 `MATCH_NOT_FOUND` |
| POST | `/staff/tables/<table_id>/games/block` | staff, table, `MANAGERS` | | 200 `{table_id, blocked: true}` |

- [ ] End: `service.end_by_staff` (`STAFF_ENDED`), then one transaction with `audit('games.match_ended')` and `append_event('games.match_ended_by_staff', {match_id, table_id})`. Block: the active visit of the table → the room document gains `blocked: true`, its match is ended, `audit('games.table_blocked')`, `append_event('games.table_blocked', {table_id})`; `config.gate` raises `GAMES_OFF`/`TABLE_BLOCKED` for that room until the visit ends. Table labels are read from PostgreSQL by the staff route only; they are never stored in Redis.
- [ ] **History.** `history.record(match)`: one `INSERT INTO game_match` outside any transaction (`players`, `started_at`, `ended_at`, `end_reason`, `outcome`), called by the service after the compare-and-set that ends a match, never for a match that did not start; failures are logged and dropped. It needs `table_id`: the match keeps `table_id` beside `visit_id` from Task 11 on (`Room` gains it from the access). No nickname, score or move.
- [ ] Tests: each row of the spec's role table; another outlet's manager cannot list or end; the three events and audit rows, and that no other games request writes either; a blocked table's phones get `TABLE_BLOCKED` until a new visit; `game_match` rows hold counts and times only (column list asserted); an insert that fails does not fail the request.

### Task 12: Staff screens

**Commit:** `feat(staff): Games settings with quiet hours, and the Games panel`

**Files:** create `frontend/src/staff/GamesSetting.tsx`, `GamesPanel.tsx`; modify `StaffApp.tsx`, `staff/FloorView.tsx`, `staff/types.ts`, `floor.css`.

- [ ] Settings → Games (owner, manager; hidden when the route answers 404): the two switches (versus disabled until games are on), the four games as checkboxes, quiet hours as up to six rows (seven day toggles Mon–Sun, two `<input type="time">`), **Pause games** 30 / 60 minutes and **Resume now**; saves with `expected_version` and shows a conflict as "Someone else changed these settings — reloaded".
- [ ] Floor view → Games panel: live matches with table labels, nicknames and running time, **End**, and **Remove from games** on a table (with a confirmation); waiters see the count. Refreshes on the staff stream's `outlet.games_settings_updated`, `games.*` events and every 30 seconds while open.
- [ ] `npm run build`; tap targets ≥ 44 px.

### Task 13: Browser tests for the second increment, and the first run of all of them

**Commit:** `test(e2e): Quick Quiz, table against table, staff controls, accessibility`

- [ ] `09-games-versus.spec.ts`: table A challenges, B accepts, both play a Quiz Duel to the end and see the same result; table C with the tab closed sees nothing; B's "Not now" hides the challenge; a manager ends a match and both tables see the message; the manager switches games off and the tab disappears on both phones while "Our table" keeps working.
- [ ] `08-games-pairs.spec.ts` gains: reload mid-game resumes; the kitchen marks food ready in a staff page and both players see the banner; pause and resume.
- [ ] `10-games-a11y.spec.ts`: Pairs to the end with the keyboard only; `prefers-reduced-motion`; no sideways scroll at 360 × 640 and at 200% text.
- [ ] Run everything (the commands of "Deferred"), fix what the first real run shows, record the result.

### Task 14: Chunk budget, Caddy, documentation

**Commit:** `docs: table games routes, schema, switches and rollout`

- [ ] A build check (`frontend/scripts/check-games-chunk.mjs`, run by `npm run build`): the games chunk is under 40 kB gzipped and the entry chunk's import graph does not contain `games/`.
- [ ] `frontend/Caddyfile.aws`: `/api/v1/games/stream` in `@not_stream` and `@stream` (done in Task 4; verify with `caddy validate` where Caddy is installed).
- [ ] `docs/api.md` (routes, signals, error codes), `docs/schema.md` (two tables), `docs/deployment.md` (`GAMES_ENABLED`, the rollout steps of the spec, what to watch), `README.md`, `.claude/napkin.md` (the games rules that recur: the test database variable is gone after the branches are joined; game time comes from `clock.now()`; no game code in an ordering transaction).

### Task 15: Final verification and the deferred steps

- [ ] `uv run pytest -q` twice; with `TEST_REDIS_URL` once; `npm run build`; the Playwright suite; the spec's "Done when" list, item by item, with the test or observation that shows it.

**Deferred from the first increment** (not run on this branch because the development database, the Compose stack and port 5173 are shared with other work):

```sh
# 1. Apply migration 032 to a development database (after phases 4-6 are joined, or on a private one)
docker compose run --rm ops python db/migrate.py
# 2. Rebuild and start the API with games allowed at the deployment level
GAMES_ENABLED=1 docker compose up -d --build api worker
# 3. The frontend dev server
cd frontend && npm ci && npm run dev
# 4. The browser tests of Pairs
cd frontend/e2e && npm ci && npx playwright install chromium && npx playwright test specs/08-games-pairs.spec.ts
# 5. The whole API suite against a real Redis (database 13 on this machine; never port 6379)
TEST_POSTGRES_DB=dinebridge_p7_test TEST_REDIS_URL=redis://127.0.0.1:$REDIS_PORT/13 uv run pytest -q
```
