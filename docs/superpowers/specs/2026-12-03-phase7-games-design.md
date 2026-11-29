# Phase 7 design: table games

Date: 2026-12-03. Status: awaiting review. Sources checked 2026-11-29 (section 11). Revised on 2026-12-04 while the implementation plan was written; the last section lists the revisions.

## Context

Guests wait: for the first dishes, between courses, for the bill. The brief asks that "while the persons are sitting idle they can interact with some interesting games — family members can play among themselves and also play table v/s table as team 1 and team 2."

This is the one phase that adds nothing to the restaurant's operations. It is designed around that fact: games are a small, optional feature that a restaurant can switch on, that must be safe in a room with children and strangers, and that **cannot interfere with ordering**, by construction rather than by care.

What exists and is used:

| From | Used here | Change this phase asks of it |
|---|---|---|
| Phase 1 guest identity: a `browser_access` per scan, bound to a table and a visit generation (`expected_visit_number`), revoked when the visit closes | A player is a browser access. A table's players are the accesses of its current visit | None |
| Phase 3 "the guest's current visit" (`services.guest_visit`) and visit states | Games need a visit that is `OPEN` or `CHECKOUT`. `guest_visit` also returns a `PENDING` visit (`services.ACTIVE_VISIT`), so the games gate checks the status itself | None |
| Phase 2 guest stream (`GET /events/stream`, `api/streams.py`) | Left exactly as it is. It keeps telling the guest app about orders while a game is open | **None, deliberately** |
| Phase 2 `guest_route(stream=True)`, `StreamCap`, `Limit` | The game stream and its limits | New caps and limits |
| Phase 2 Redis | Live game state and the game signals | None in configuration; section 5 notes what its eviction policy means |
| Phase 3 Floor view | A Games panel for managers | One panel |
| `hypothesis` (development dependency) | Property tests of the game rules | Phase 4 adds it on its own branch; this phase adds the same package to the `dev` group, so the two branches join without a conflict of intent |
| `frontend/Caddyfile.aws` | The game stream is proxied like the other two streams | One more path in the two matchers |

One migration, `032_games`, assuming phase 6 takes 030–031. On this phase's branch the newest earlier migration is `020`; `db/migrate.py` applies files in name order and keeps no expectation of consecutive numbers, so the gap is harmless.

## Goals

1. A family at a table can start a game on their own phones in two taps and finish it in a few minutes.
2. Two tables in the same restaurant can play each other as teams, only when both choose to.
3. Nothing a guest can do in a game reaches another guest as free text, and nothing about another table's orders, bill or position is exposed.
4. The server decides every outcome. A modified client can do nothing a normal one cannot.
5. Ordering, order status, calling a waiter and paying work exactly as before while a game is open, when games fail, and when games are switched off.
6. A manager can switch games off, set quiet hours, and end any game.
7. It runs acceptably on a low-end Android phone on restaurant Wi-Fi and does not drain a battery.

## Out of scope

- Any stake, prize, discount, loyalty point or reward tied to a game. Games are free and worth nothing (section 11 says why this is a hard line).
- Play between outlets, between restaurants, or with anyone not at a table with an active visit.
- Free-text chat, voice, images, custom avatars, custom team names.
- Accounts, profiles, persistent nicknames, leaderboards that outlive a visit.
- Action, drawing, tapping-speed or real-time games; anything needing a game engine, canvas, WebGL or sound.
- A staff-run quiz night for the whole room. The versus mode is two tables.
- Games on staff screens.
- Player-written quiz questions, or questions fetched from an outside service.
- Languages other than English for quiz content in the first release.
- WebSockets (section 4).
- Per-guest moderation tools (report, mute a person). The controls are per table and per outlet.

## 1. Players, nicknames and teams

### A player

A player is one `browser_access` whose table has a visit in `OPEN` or `CHECKOUT`. There is no account and nothing to sign into.

- `PENDING` visits cannot play. A visit is `PENDING` until staff confirm that people are really at the table (phase 3); until then the person may be someone holding a photograph of the QR code, and must not be able to appear in another table's lobby.
- A guest who has scanned but whose table has no visit sees "Games open once your table has ordered."
- The server gives each access a **player ID**: 16 random URL-safe characters, kept in Redis for the life of the access. The `browser_access` ID is never sent to any client, as in every earlier phase.
- One access is one player in one match at a time. Two tabs of one phone are the same player.
- A table's room holds at most 12 players (the largest game takes 8); a thirteenth access is answered 409 `GAMES_BUSY`.

### Nicknames

- Every player starts with a generated nickname of two words from fixed lists ("Mango Tiger", "Spicy Panda"): 40 food words × 40 animal words, both lists reviewed. Nobody has to type anything to play.
- A player may replace it: 2–12 characters after Unicode NFKC normalisation; letters of any script, spaces, and at most two digits; no other characters; no leading or trailing space; unique at the table, compared after folding (a clash gets the next generated name instead). Leading, trailing and repeated spaces are removed before the rules are applied.
- **Rejected:** any name containing three or more digits (it could be part of a phone number), anything matching the blocklist after folding (lower case, accents stripped, repeated letters collapsed, common look-alike digits and symbols mapped to letters), and any name equal to a staff role word ("waiter", "manager", "staff", "admin", "DineBridge").
- The blocklist is a file in the repository (`api/games/content/blocklist.txt`): English profanity and slurs, plus common Hindi, Telugu, Tamil, Kannada and Malayalam profanity in Latin transliteration and native script. It is matched as substrings for the strongest terms and as whole words for the rest, to limit false refusals. A refused name gets one message, "Please pick a different name", with a **Suggest one** button; the reason is not given.
- A blocklist is not a guarantee. The backstops are that a nickname is short, is seen only by the table and, during a versus match, by one other table in the same room, and that a manager can see nicknames and remove a table from games (section 7).
- **Visibility.** A nickname is shown to the players of the same table, to the opposing table for the length of a versus match, and to managers in the Games panel. It is never shown in the lobby, never to other tables, never on kitchen or waiter screens.
- **Storage.** Redis only, with the lifetime of the access (12 hours at most). It is never written to PostgreSQL, a log line or an event.

### Teams

In a versus match a team is a table. Its name is generated, one of 24 fixed names ("Team Mango", "Team Chai", …), unique in the outlet at that moment. The **table's label is not shown to guests**: the other table sees "Team Chai · 3 players", not "Table 12". The room is small and people can look around, but the software does not point.

## 2. The games

Four games on three rule engines. All are turn-based or round-based, last two to four minutes, are played by tapping large targets, and need no reading beyond a quiz question.

| Game | Mode | Players | Length |
|---|---|---|---|
| **Pairs** | Within a table | 1–6 | 2–4 minutes |
| **Quick Quiz** | Within a table | 1–8 | about 2.5 minutes |
| **Quiz Duel** | Table against table | 1–8 a side | about 2 minutes |
| **Four in a Row** | Within a table, two sides | 2–6 | 2–5 minutes |

Common to all:

- **Statuses.** `LOBBY` (players joining) → `PLAYING` ⇄ `PAUSED` → `ENDED`. Only the creator's table (and, in versus, the accepting table) can join. A match is created in `LOBBY` and anyone at the table may press Start once the minimum number of players has joined.
- **Sequence number.** Every stored state has `seq`, increased by one on every change. A move names the `seq` it was made against.
- **Server time only.** Deadlines are timestamps set by the server. Clients show a countdown from the server's deadline and the time offset measured at load; a client's clock decides nothing.
- **Timeouts without a ticker.** There is no background process per game. Every rule engine has `advance(state, now)`, a pure function that applies whatever time has caused (a turn timeout, the end of a reveal, a forfeit). It runs before every read and every move. When a client's countdown reaches zero it calls `POST …/tick`; the server ignores the client's opinion and runs `advance` with its own clock. A live game always has at least one connected client, so time always moves; a game with none is ended by its idle expiry.
- **Presence.** While a player's game stream is open, the server refreshes a 30-second presence key every 15 seconds. `advance` treats a player with no presence as away: skipped in turn order, not counted in a quiz round. A returning player is back the moment their stream reopens. (Presence keys arrive with Quick Quiz, the first game that needs them. Pairs alone uses its own rule, three timeouts in a row, and a player marked away is back at their next request.)
- **Reconnection.** The client keeps nothing authoritative. On load, or after any gap, it fetches the player's view and continues. A turn holder who returns inside their timer still has the turn.
- **Pause.** In a within-table game any player may pause (for the food arriving). A pause lasts at most 3 minutes and then resumes by itself; a match paused three times ends. Versus matches cannot be paused.
- **End.** A finished match shows the result for 60 seconds with **Play again** (a new match, same players) and **Done**.
- **Limits.** One live match per table. A match in `LOBBY` for 3 minutes, or with no change for 5 minutes, or older than 20 minutes, is ended (`EXPIRED`).

### Pairs

The memory game. Cards lie face down; turn two; keep the turn on a match.

| | |
|---|---|
| Board | 16 cards (8 pairs) for 1–3 players; 20 cards (10 pairs) for 4–6. Faces are food pictures drawn as emoji from a fixed list of 24 |
| State | `board` (the face of each card: **server only**), `matched[]`, `open[]` (0–2 cards face up this turn), `reveal_until`, `order[]` (player IDs), `turn`, `scores{}`, `deadline_at`, `misses{}`, `away[]`, `turns`, `over`, `outcome`, `seed` (hex text: a 128-bit integer does not survive JSON in Lua) |
| Move | `{"flip": cell}` |
| Legal when | Status `PLAYING`; the mover holds the turn; `cell` is on the board, not matched, not already open; fewer than two cards are open; no reveal is running |
| Effect | First card: face up. Second card, same face: both matched, +1 to the mover, the mover keeps the turn. Second card, different: both stay up until `reveal_until = now + 1.5 s`; then `advance` turns them down and passes the turn |
| Turn timer | 20 seconds, restarted by each flip. On timeout the open card is turned down and the turn passes. Three timeouts in a row mark the player away; when every player is away the match ends (`ABANDONED`) |
| Win | All cards matched. Highest score wins; equal scores share it. With one player the result is the number of turns taken |
| Hidden information | A player's view contains a card's face only if it is matched or currently open. The board itself never leaves the server |
| Shuffle | `random.Random(seed)` with a 128-bit seed from `secrets`; the seed stays in the state so a finished match can be replayed in a test |

### Quick Quiz

Everyone at the table answers the same question at the same time.

| | |
|---|---|
| Rounds | 7 questions, four options each. 15 seconds to answer, then 4 seconds showing the answer |
| Questions | `api/games/content/quiz_en.json`, at least 300 at release, each `{id, text, options[4], answer, category, level}`. Categories: food, India, world, animals, sport, science and nature. Written and reviewed for a family venue: nothing about politics, religion, alcohol, tobacco, violence, celebrities' private lives or anything a ten-year-old should not be asked. No question is fetched from outside or written by a guest |
| Selection | Seeded; a mix of levels; no question repeated for a table during its visit (a set of seen IDs in Redis) |
| State | `round`, `question_id`, `option_order` (a shuffle of the four options, the same for every player), `phase` (`QUESTION` or `REVEAL`), `deadline_at`, `answers{player: {choice, at}}`, `scores{}` |
| Move | `{"answer": option}` — once per round; it cannot be changed |
| Legal when | Phase `QUESTION`; before the deadline by the server's clock; the player has not answered this round; `option` is 0–3 |
| Scoring | Correct: 10 points, plus 5 if the server received it within 5 seconds of the question opening, or plus 2 within 10. Wrong or none: 0 |
| Round end | All present players have answered, or the deadline. `advance` then moves to `REVEAL`, and 4 seconds later to the next question |
| Win | Highest total after 7; equal totals share it |
| Hidden information | During `QUESTION` a view contains the question, the options, the player's own choice and **which** other players have answered — never what they chose and never the correct option. The answer index is not in the view until `REVEAL` |

### Quiz Duel (table against table)

The same engine, with two teams.

| | |
|---|---|
| Rounds | 5 questions, 15 seconds each, 4 seconds of reveal |
| A team's answer | The option chosen by most of its members who answered in time; on a tie, the tied option that was chosen first. People at a table talk; the rule rewards agreeing |
| Scoring | 1 point to each team whose answer is right. No speed bonus: two tables should not be racing their thumbs |
| Tie after 5 | Up to three sudden-death questions; still level is a draw |
| What each side sees | During `QUESTION`: its own members' choices as they are made, and for the other team only "2 of 3 have answered". At `REVEAL`: both teams' answers and the right one |
| Team size | Any, 1–8 a side; the majority rule makes the sizes matter little |
| Leaving | A team with no present player for 30 seconds forfeits; the other team is told "The other team had to go" |

### Four in a Row

Two sides drop discs into a 7 × 6 grid; four in a line wins.

| | |
|---|---|
| Sides | Two. With two players, one each. With more, the table splits into two sides and the members of a side take its turns in rotation |
| State | `grid[6][7]`, `side_to_move`, `rotation{side: [players], next}`, `deadline_at`, `misses{side}` |
| Move | `{"drop": column}` |
| Legal when | Status `PLAYING`; the mover is the player whose turn it is on the side to move; the column is 0–6 and not full |
| Turn timer | 20 seconds. On timeout the turn passes with no disc placed; three timeouts in a row by one side forfeit |
| Win | Four of a side's discs in a horizontal, vertical or diagonal line. A full grid with none is a draw |
| Display | The two sides' discs differ in shape as well as colour (a filled circle and a ring), so the game does not depend on colour vision |

### Fairness and cheating

The aim is a game that feels fair at a dinner table, not a tournament.

| Risk | Control |
|---|---|
| A modified client sends an illegal move, moves out of turn, answers twice or after the deadline | Every move is validated by the rule engine against the stored state and the server's clock; an illegal move is refused and changes nothing |
| A client reads hidden information | It is never sent: the Pairs board, quiz answers and the other team's choices are absent from the player's view until the rules reveal them |
| A client replays or races its own requests | A move carries `seq`; the store applies it only if `seq` still matches (compare-and-set). The loser of a race gets the current view |
| Guessing the shuffle | Seeds come from the operating system's random source and never leave the server during play |
| Looking up quiz answers | Possible, and accepted: 15 seconds, no stakes. The timer and the small speed bonus are the only pressure |
| One person on two phones | Each scan is a player. Accepted: in a family game a second phone is another seat |
| Flooding | Rate limits per access and per table (section 6) |
| A stranger joining | A match can be joined only by accesses of the tables it belongs to, each with a live, confirmed visit |

## 3. Starting and finding games

### Within a table

Games tab → pick a game → **Start**. A match is created in `LOBBY`; every other phone at the table that has the Games tab open sees "Mango Tiger started Pairs — Join". Phones that do not have Games open see nothing: a game never pushes itself onto someone who is reading the menu. Start is enabled when the game's minimum number of players has joined.

### Table against table

Offered only when the outlet has switched it on.

1. A table taps **Challenge another table**. It creates one open challenge: the game (Quiz Duel), the team's generated name and how many players it has. It lasts 3 minutes.
2. Other tables **that have the Games tab open** see it in their lobby: "Team Mango wants a Quiz Duel · 3 players" with **Accept** and **Not now**. "Not now" hides that team's challenges from this table for the rest of the visit.
3. Accept creates the match with both tables and removes the challenge, in one atomic step, so two tables cannot accept the same challenge.
4. A 30-second ready room: players on both sides tap **I'm in**. The match starts when each side has at least one player and either everyone present has joined or 20 seconds have passed. A side with nobody at 30 seconds cancels the match.

Rules that make this safe:

- **Same outlet only.** Lobby keys contain the outlet ID taken from the access; there is no request parameter for it.
- **Opt-in by both.** A table is never placed in a match, and never shown one, without a tap by someone at it.
- **No targeting.** A challenge is open to the room, not sent to a chosen table. A table cannot be picked out and pestered.
- **What a challenge reveals:** a generated team name and a head count. No table label, no nicknames, nothing about orders.
- **Limits.** One open challenge per table; three challenges per table per 10 minutes; a table in a match neither sees nor makes challenges.

## 4. Transport

### Decision: Server-Sent Events for signals, `POST` for moves

| | WebSockets (Django Channels) | SSE + `POST` (chosen) |
|---|---|---|
| Latency these games need | A move every 1–30 seconds. Anything under half a second is unnoticeable | Signal, then a fetch: two short round trips, 100–300 ms on restaurant Wi-Fi |
| New infrastructure | `channels`, `channels-redis`, a WebSocket library for uvicorn (none is installed today), and a protocol router wrapped around the ASGI application that serves every request in the product | None. A stream route and ordinary routes |
| Authentication and CSRF | Must be rebuilt for the socket handshake: cookie parsing, an `Origin` check in place of the CSRF token, a second place to enforce revocation | `guest_route` as it is: cookie, CSRF, revocation, rate limits |
| Validating every move | A message handler that must re-implement per-message limits and authorisation | Each move is an authenticated, rate-limited request. The requirement is met by the framework |
| Reverse proxy | Caddy proxies WebSockets without configuration | One more path in the two existing stream matchers |
| Reconnection | Written by hand | The browser's `EventSource` reconnects by itself; the hook exists (`useEventStream`) |
| Connections per playing phone | One more (a socket), beside the ordering stream | One more (a stream), beside the ordering stream; over HTTP/2 both share one connection to Caddy |
| Risk to ordering | A change to the ASGI entry point is a change to every request | None: nothing existing is modified |

WebSockets earn their cost for fast two-way traffic. Turn-based games on a restaurant table are not that, and the project's rule since phase 2 has been "events are signals; snapshots are the truth". The same rule is used here.

### Three things kept apart from ordering

1. **Game signals never enter `domain_event` or the outbox.** `append_event` takes the outlet's event mutex, which every order and every status change also takes; a card flip must not queue behind, or ahead of, a kitchen ticket. Game signals are published straight to Redis and are not durable.
2. **A separate stream route.** `GET /games/stream` is a new generator in `api/games/stream.py`, with its own view in `api/games/views.py` (it does not use `views._open_stream`). The ordering stream's code (`api/streams.py`) and route are not touched, so the guest's order updates keep arriving through the path that phases 2 and 3 tested.
3. **Separate caps.** Game streams count against their own limits (section 6), so a room full of players cannot use up the stream slots that order tracking needs.

### Protocol

**Signals** (`GET /api/v1/games/stream`, `text/event-stream`). The stream starts with `retry:` and one `hb` frame, sends `hb` every 15 seconds, and ends after 300 seconds so the browser reconnects and is authorised again, exactly like the existing streams. Frames carry no `id:`: there is nothing to replay, because a reconnecting client fetches the snapshot.

```
data: {"t":"table"}                                    the table's game summary changed: fetch GET /games
data: {"t":"match","m":"Qm3…","seq":18}                fetch the match view if seq is newer than the one held
data: {"t":"lobby"}                                    the outlet's open challenges changed: fetch GET /games/lobby
data: {"t":"react","m":"Qm3…","p":"a1B2…","e":"clap"}  a reaction; shown and forgotten
data: {"t":"end","m":"Qm3…","why":"STAFF_ENDED"}       the match is over
```

A signal never carries game state. State is returned only by requests that build the **player's view**, in one function per game (`view_for(state, player_id)`), which is the single place hidden information is removed.

Each stream subscribes to two Redis channels: its table's (`gt:{tenant}:{outlet}:{visit}`) and, when versus play is on, the outlet's lobby (`gl:{tenant}:{outlet}`). A versus match publishes to both tables' channels. Every 15 seconds the stream checks that the access is still valid, its visit still `OPEN` or `CHECKOUT` and games still on; if not it ends the table's live match (`VISIT_CLOSED` or `SWITCHED_OFF`), sends the `end` frame and ends itself.

**Requests.** All `guest_route`; all JSON.

| Method | Path | Body | Answer |
|---|---|---|---|
| GET | `/games` | | 200 also when games are off for this guest (`{enabled: false, reason}` and nothing else), so the screen can say why. When on: `{enabled, me: {player_id, nickname}, table: {team_name, players: [{player_id, nickname, present}]}, catalogue: [{game, min, max}], match: view or null, versus: {enabled, challenge: … or null}}` |
| PUT | `/games/me` | `{nickname}` or `{suggest: true}` | `{player_id, nickname}`; 422 `NICKNAME_REJECTED` |
| POST | `/games/matches` | `{game}` | 201 `view`; 409 `TABLE_IN_MATCH` |
| GET | `/games/matches/{match_id}` | | `view` |
| POST | `/games/matches/{match_id}/join`, `/leave`, `/start`, `/pause`, `/resume` | `{seq}` | `view` |
| POST | `/games/matches/{match_id}/moves` | `{seq, move}` | 200 `view`; 409 `STALE_SEQ` with the current view; 422 `ILLEGAL_MOVE` with the current view; 409 `MATCH_ENDED`. The view travels in the error body's `details.view` (`api/errors.py` puts extra data under `details`) |
| POST | `/games/matches/{match_id}/tick` | `{seq}` | `view` (runs `advance`; never an error for being early) |
| POST | `/games/matches/{match_id}/reactions` | `{emoji}` | 204 |
| GET | `/games/lobby` | | `{challenges: [{challenge_id, game, team_name, players, expires_at}]}` |
| POST | `/games/challenges` | `{game}` | 201 challenge |
| DELETE | `/games/challenges/mine` | | 204 |
| POST | `/games/challenges/{challenge_id}/accept` | | 201 `view`; 409 `CHALLENGE_GONE` |
| POST | `/games/challenges/{challenge_id}/hide` | | 204 |

A `view` always has `{match_id, game, mode, status, seq, server_now, deadline_at, players, you, result?}` plus the game's own fields. Times are seconds since the epoch as numbers. `you` is `{player_id, joined}`: a player of the table who has not joined the match may read its view, which holds nothing hidden.

`match_id` and `challenge_id` are 128-bit random values. They are not relied on for secrecy: every request checks that the caller's table and visit generation are among the match's.

## 5. State and storage

### Live state: Redis

| Key | Holds | Expiry |
|---|---|---|
| `g:room:{tenant}:{outlet}:{visit}` | The table's room: its players (access ID → player ID and nickname), team name, live match ID, hidden teams, blocked flag | 12 hours, refreshed on use |
| `g:match:{match_id}` | The whole match state as JSON, including hidden parts | 30 minutes, refreshed on every change |
| `g:present:{match_id}:{player_id}` | Presence | 30 seconds |
| `g:lobby:{tenant}:{outlet}` | Open challenges | Each challenge 3 minutes |
| `g:live:{tenant}:{outlet}` | IDs of live matches, for the staff panel and the per-outlet cap | Pruned on write |
| `g:seen:{tenant}:{outlet}:{visit}` | Quiz questions already asked | 12 hours |

Every key is a JSON document with a version field `v`; a match's `seq` is its `v`.

- **Atomic moves.** A move is applied by one Lua script: read the match, compare `seq`, write the new state, publish the signal. The same compare-and-set is the only way any key is written, so the store has four operations: get, compare-and-set (with an optional signal), delete, publish. The script is given the new state computed by Python from the state it read, so the rules stay in Python and the swap is atomic; on a mismatch the request reloads and, for a `tick`, simply returns the newer view.
- **Size.** A match is under 4 KB; a player under 200 bytes; the store refuses any document over 16 KB. Forty matches and three hundred players in an outlet are a quarter of a megabyte.
- **Eviction and restarts.** Redis runs without persistence and with `allkeys-lru` at 128 MB. A restart ends every live game; under memory pressure a game could be evicted. Both are acceptable for a casual game and are handled as one case: a request for a match that is not there answers 409 `MATCH_ENDED` and the screen says "That game has ended — start another?". No game data is important enough to change the Redis configuration that rate limits and event delivery rely on.
- **Redis unavailable.** Every games route answers 503 `GAMES_UNAVAILABLE`, the tab shows "Games are taking a break", and nothing else in the guest app is affected: ordering does not depend on Redis for correctness (phase 2).
- The store is an interface, `GameStore`, with `RedisStore` and an in-process `MemoryStore` for tests and single-process development.

### Configuration and history: PostgreSQL

**`outlet_games_settings`** — one row per outlet, created by a trigger on `outlet` insert and by the migration for existing outlets.

| Column | Type, default, constraints |
|---|---|
| `outlet_id` | `uuid PRIMARY KEY`; with `tenant_id`, FK `outlet(tenant_id, id)`, `ON DELETE RESTRICT` |
| `enabled` | `boolean NOT NULL DEFAULT false` |
| `versus_enabled` | `boolean NOT NULL DEFAULT false`; `CHECK (NOT versus_enabled OR enabled)` |
| `games` | `text[] NOT NULL DEFAULT '{PAIRS,QUICK_QUIZ,QUIZ_DUEL,FOUR_IN_A_ROW}'`, a subset of those four |
| `quiet_hours` | `jsonb NOT NULL DEFAULT '[]'`: at most 6 entries `{days: [1–7], from: "HH:MM", to: "HH:MM"}` in the outlet's time zone (`outlet.timezone`); day 1 is Monday; `from` is included and `to` is not; a window whose `to` is not after its `from` runs past midnight and belongs to the day it starts on; validated by the serializer, and the column has a CHECK that it is an array |
| `paused_until` | `timestamptz` — "pause games for an hour" |
| `version`, `updated_at`, `updated_by_id` | `version integer NOT NULL DEFAULT 1` (raised by every update; a `PATCH` may send `expected_version`), `updated_at timestamptz NOT NULL DEFAULT now()`, `updated_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT` (NULL until someone changes the row). No earlier settings table has all three; these are the definitions |

**`game_match`** — one row per finished match, for the owner's question "does anyone use this" and as the record of staff interventions. Insert-only.

`id`, `tenant_id`, `outlet_id`, `game`, `mode CHECK IN ('TABLE','VERSUS')`, `table_id`, `visit_id`, `opponent_table_id`, `opponent_visit_id` (composite foreign keys to `dining_table` and `dining_visit` in the existing style), `players smallint`, `opponent_players smallint`, `started_at`, `ended_at`, `end_reason CHECK IN ('FINISHED','FORFEIT','ABANDONED','VISIT_CLOSED','STAFF_ENDED','SWITCHED_OFF','EXPIRED')`, `ended_by_id` (staff, when `STAFF_ENDED`), `outcome CHECK IN ('A','B','DRAW','NONE')`.

It holds **no nickname, no score per player and no move**. It is written once, when a match ends, by a plain insert in its own short transaction outside any ordering transaction, with no `domain_event`; if the insert fails it is logged and dropped. The insert's foreign-key checks take a `FOR KEY SHARE` lock on the visit's and the table's rows for the length of that one statement: it can wait behind an ordering transaction that holds the table row `FOR UPDATE`, and it can make one wait for a moment. It is the only lock games ever take on an ordering table, once per match and never during play. Index `game_match_outlet_time_idx ON game_match(outlet_id, started_at)`.

Both tables have `ENABLE ROW LEVEL SECURITY` in the migration. `game_match` has the `tenant_isolation` policy. `outlet_games_settings` is read by guests and written by staff, so its policies are split the way `floor_duty`'s are: `tenant_read` (`SELECT`) and `tenant_insert` (`INSERT`, for the outlet trigger, which runs as whoever inserts the outlet) need only the tenant; `staff_update` (`UPDATE`) needs the tenant and `app_staff_in_tenant()`, so a guest's context can never change a switch. Privileges for `dinebridge_app`: `outlet_games_settings` — `SELECT`, `INSERT`, `UPDATE`, no `DELETE`; `game_match` — `SELECT`, `INSERT` only (`UPDATE` and `DELETE` revoked), with `reject_ledger_mutation()` on update and delete.

**Exception to the house rule, stated plainly:** game moves and results are not business state. They write no `audit_event` and no `domain_event` and take no row lock on any ordering table. Staff actions on games (settings, ending a match, blocking a table) are business state and follow the rule: `audit_event` plus `append_event`, in one transaction.

Settings are read from PostgreSQL through the Django cache with a 30-second lifetime, cleared on update, so a move does not add a settings query. A game request therefore runs three `SELECT`s: the two that authenticate the guest and `guest_visit` (the table's visit and its status), plus one settings read per outlet every 30 seconds. With the shared Redis cache a switch takes effect at the next request; in a single process without Redis (development) likewise.

## 6. Isolation, limits and safety

### Isolation

| Rule | How it is enforced |
|---|---|
| A guest reaches only their own table's games | The tenant, outlet and visit in every key come from the authenticated access (`services.guest_visit`), never from the request. The visit ID, not the table and generation: a party moved to another table (`visits.move_visit`) keeps its visit and its game. A request names only a `match_id` or `challenge_id`, and the handler checks the caller's room is one of the match's |
| A guest reaches only versus matches their table joined | The same check; the opposing table is in the match only because someone at it accepted |
| Another outlet or tenant cannot be reached | Outlet-scoped keys; lobby and challenge lookups are inside `g:lobby:{own outlet}` |
| A previous visit's guests cannot rejoin | Keys include the visit ID; the access of a closed or voided visit is revoked and gets 401 from `guest_route` |
| Games end when the visit closes | Closing a visit revokes its accesses (existing behaviour, unchanged). Every game request then fails with 401. The first game stream of the table to reach its 15-second check ends the match as `VISIT_CLOSED` (or forfeits it, in versus) and tells the other streams; with no stream open the match can no longer be reached by anyone and expires. **No code in the closing transaction knows about games** |
| Nothing about another table's orders is exposed | Game views are built only from game state. No game module uses the order, bill or table-snapshot functions; a test asserts the import graph: from `api.services` the games package uses `guest_visit` and, in the staff settings module only, `audit` and `append_event`. A view contains nicknames, a team name, scores and the board — and no table label, visit ID, order, amount or staff name |
| Staff reach only their outlet's games | `staff_route(entity="outlet")`; the match is looked up inside `g:live:{that outlet}` |

### Limits

| Scope | Key | Limit |
|---|---|---|
| `GAME_MOVE` (moves, ticks, join, start, pause) | access | 90 per minute |
| `GAME_CREATE` (matches) | access | 6 per 10 minutes |
| `GAME_CHALLENGE` | table and generation | 3 per 10 minutes |
| `GAME_REACT` | access | 20 per minute, and at most one per 2 seconds |
| `GAME_NICK` | access | 5 per 10 minutes |
| Game streams | access | 2 at once (`StreamCap`) |
| Game streams | client address | 150 at once, counted apart from the 150 ordering streams |
| Game streams | outlet | 120 at once; beyond it 429 `GAMES_BUSY` and the tab says "Games are busy — try again in a few minutes" |
| Live matches | outlet | 40 |
| Live matches | table | 1 |
| Players | table's room | 12 |

Game requests also count against the existing `GUEST_DEFAULT` (120 per minute per access). A player who exhausts it cannot place an order for the rest of that minute; the game client therefore sends at most one tick per deadline and never polls while its stream is open, which keeps a normal game under 20 requests a minute. The games client fetches the CSRF token once and reuses it: `api.ts::mutate` asks `/api/v1/csrf` before every write, and that public route is limited per client address, which a whole dining room shares.

### No chat

**There is no free text between guests at all** — not between tables, and not within a table (they are sitting together). The only things one guest's phone can put on another's are:

- a nickname, filtered and short (section 1);
- a **reaction**: one of five fixed pictures — clap 👏, laugh 😂, wow 😮, party 🎉, thumbs-up 👍 — sent as a code word, shown for two seconds beside the sender's name, rate-limited, and switchable off by each player ("Hide reactions"). None of the five can insult.

Requests carry enumerated values or small integers everywhere else; a move is a cell, a column or an option number. There is no field through which a sentence, a link, a phone number or an image can travel.

### Content safety for a family venue

- Quiz questions and every word list are in the repository and reviewed in a pull request like code; the test suite runs every string (questions, options, generated names, team names) through the nickname blocklist.
- Pictures are standard food emoji. No user-supplied image exists.
- Results are friendly: "Team Chai wins!", never a ranking of individuals in a versus match, and no "loser" wording.
- No advertising, no links out, no data collected about players.
- Children: the game asks for nothing — no name, age, contact or account — and keeps only an optional made-up nickname in memory for a few hours. *To confirm with counsel: that this is not processing of a child's personal data needing verifiable parental consent under the DPDP Act (section 11).*

## 7. Staff controls

Settings → **Games** (owner and manager):

- **Games at this outlet** on/off. Off by default for every outlet.
- **Table against table** on/off. Off by default even when games are on: a restaurant should choose to let tables interact.
- Which of the four games are offered.
- **Quiet hours**: up to six windows by weekday and time ("no games Friday–Sunday 19:30–22:30") for services where the restaurant wants tables to turn.
- **Pause games now** for 30 or 60 minutes.

Floor view → **Games** panel (owner and manager; waiters see the count only):

- Live matches: game, the tables by their **real labels**, the players' nicknames, how long it has run.
- **End** on any match (`STAFF_ENDED`; the players see "The restaurant has ended this game").
- **Remove from games** on a table: ends its match and blocks games for that table until its visit closes. This is the remedy for an offensive nickname or a rowdy table.

What switching off does: the next request of every client gets `GAMES_OFF`; `advance` ends every live match as `SWITCHED_OFF`; open challenges are deleted; the guest app's Games tab disappears at its next config fetch, which the `outlet.` event triggers at once (from this phase on the guest app refetches the public config, as well as the menu, on `menu.changed`).

**Kill switches**, outermost first: `GAMES_ENABLED` on the deployment (default `0`; when `0` the routes answer 404 `NOT_FOUND` to an authenticated caller — an unauthenticated one gets the decorator's 401 first — the public config says `games.enabled: false`, and the guest bundle never requests the games chunk); the outlet's `enabled`; `paused_until` and quiet hours; a table's block.

## 8. Routes, roles and events

All paths have the `/api/v1` prefix.

| Method | Path | Decorator | Entity | Roles | Limit |
|---|---|---|---|---|---|
| GET | `/games`, `/games/lobby`, `/games/matches/{match_id}` | guest | — | a player (section 1) | guest default |
| GET | `/games/stream` | guest, `stream=True` | — | a player | the three stream caps |
| PUT | `/games/me` | guest | — | a player | `GAME_NICK` |
| POST | `/games/matches` | guest | — | a player | `GAME_CREATE` |
| POST | `/games/matches/{match_id}/join`, `/leave`, `/start`, `/pause`, `/resume`, `/moves`, `/tick` | guest | — | a player of the match's table | `GAME_MOVE` |
| POST | `/games/matches/{match_id}/reactions` | guest | — | a player in the match | `GAME_REACT` |
| POST | `/games/challenges`; DELETE `/games/challenges/mine` | guest | — | a player; versus on | `GAME_CHALLENGE` |
| POST | `/games/challenges/{challenge_id}/accept`, `/hide` | guest | — | a player; versus on | `GAME_MOVE` |
| GET | `/staff/outlets/{outlet_id}/games` | staff | outlet | `OWNER`, `MANAGER` (settings, live matches, 30-day counts); `WAITER` (live count only) | staff default |
| PATCH | `/staff/outlets/{outlet_id}/games/settings` | staff | outlet | `OWNER`, `MANAGER` | `GAMES_CONFIG` 30/hour per user |
| POST | `/staff/outlets/{outlet_id}/games/matches/{match_id}/end` | staff | outlet | `OWNER`, `MANAGER` | staff default |
| POST | `/staff/tables/{table_id}/games/block` | staff | table | `OWNER`, `MANAGER` | staff default |
| GET | `/outlets/{outlet_id}/config` (existing) | public | — | — | adds `games: {enabled, versus}`: `enabled` means playable now (the deployment switch, the outlet's switch, no pause, outside quiet hours) |

- **No new `resolve_entity` kind.** Matches and challenges are not database entities; guest routes take no entity, and staff routes authorise on `outlet` or `table`, which exist.
- Every guest route first requires: `GAMES_ENABLED`, the outlet's settings allowing play now, an access with an `OPEN` or `CHECKOUT` visit, and a table that is not blocked. Otherwise 409 `GAMES_OFF` with `reason` in `DISABLED`, `QUIET_HOURS`, `PAUSED`, `NO_VISIT`, `TABLE_BLOCKED`.
- Error codes: `GAMES_OFF`, `GAMES_UNAVAILABLE` (503), `GAMES_BUSY` (409; 429 for the outlet's stream cap), `TABLE_IN_MATCH`, `MATCH_ENDED`, `MATCH_FULL` (409), `NOT_IN_MATCH` (403), `STALE_SEQ`, `ILLEGAL_MOVE` (422), `INVALID_REQUEST` (400, a malformed body), `NICKNAME_REJECTED` (422), `CHALLENGE_GONE`.

| Action | Owner, manager | Waiter | Kitchen, cashier | Guest |
|---|---|---|---|---|
| Switch games and versus on or off, quiet hours, pause | ✓ | — | — | — |
| See live matches with table labels and nicknames | ✓ | count only | — | — |
| End a match, remove a table from games | ✓ | — | — | — |
| Play, set a nickname, react | — | — | — | own table, confirmed visit |
| Challenge or accept another table | — | — | — | own table, when versus is on |

### Events

| Event type | Payload | Guest allow-list |
|---|---|---|
| `outlet.games_settings_updated` | `{outlet_id}` | Reaches guests as `menu.changed` through the existing `outlet.` prefix. The guest app refetched only the menu on that signal; from this phase it refetches the public config too, and so shows or hides the tab |
| `games.match_ended_by_staff` | `{match_id, table_id}` | No |
| `games.table_blocked` | `{table_id}` | No |

These three are the only `domain_event` rows this phase writes, all from staff actions. Audit actions: `games_settings.updated` (full before and after), `games.match_ended`, `games.table_blocked`.

## 9. Frontend

### Living beside ordering

- **A tab, never a takeover.** "Play" is a tab in the guest app's bottom navigation beside "Menu", "Our table" and "Basket" (`activeTab` gains `'games'`). It appears only when the public config says games are on.
- **Order status stays on screen.** While the Games tab is open, a strip at the top shows the table's order state from the same `/table` snapshot the rest of the app uses ("3 dishes being prepared · about 8 min", "Food is ready", "Bill requested"); tapping it goes to "Our table". The cart button and **Call waiter** stay in the header.
- **Food interrupts the game.** The guest app already refetches `/table` when the ordering stream signals `line.progress`. When that refetch shows units of the table newly `READY`, a banner slides over the game: "Your food is on its way". When units are newly `SERVED`: "Your food has arrived — pause the game?" with **Pause** and **Keep playing** (in a versus match: **Step away**, which marks the player absent). A waiter answering the table's call is announced the same way ("Ravi is on the way", from the snapshot's request). The same banner announces "Your bill is ready" on `bill.issued` once phase 4 is joined.
- **Failure is contained.** The games code is a separate lazily loaded chunk inside its own error boundary. If it fails to load or throws, the tab shows "Games are not available right now" and the rest of the app is untouched. With `GAMES_ENABLED=0` or games off at the outlet, the chunk is never requested.
- **When the visit closes**, the app's existing handling of a revoked access takes over; the game screen shows "Thanks for playing" for a moment first.

### Accessibility and low-end phones

- HTML and CSS only: a board is a grid of buttons. No canvas, no WebGL, no game library, no web fonts beyond the app's own, no audio.
- Every target is at least 44 × 44 px at 360 × 640; the Pairs board of 20 cards fits that width in a 4 × 5 grid of 72 px cards.
- Each card, cell and option is a `<button>` with a text label ("Card 7, face down", "Column 3, 2 discs"); the turn, the timer and results are announced through an `aria-live` region; the whole of every game can be played from a keyboard or a switch.
- Nothing is conveyed by colour alone: sides differ in shape, correct and wrong answers carry a tick and a cross, the timer is a number as well as a bar.
- `prefers-reduced-motion` removes card flips and floating reactions; state changes then appear at once.
- Text respects the system font size up to 200% without horizontal scrolling.
- One optional `navigator.vibrate(30)` when it becomes the player's turn, off by default, with a switch on the game screen.
- The games chunk budget is **40 kB gzipped** including the word lists it needs; quiz questions arrive one at a time from the server and are never bundled. CI asserts the budget and that the main guest chunk does not import the games module.

### Battery and data

- While a game stream is open the client does not poll. It makes a request only on a signal, on the player's own action, and once at each deadline.
- When the page is hidden for 30 seconds the game stream is closed and presence lapses; it reopens when the page is visible again. The ordering stream follows its own existing rules.
- Countdown animation is CSS (`transform` on one element), not a JavaScript timer loop; the number updates once a second.
- A Quick Quiz match is about 60 small requests and under 100 kB in total for one phone; a Pairs match less. The screen stays on only as long as the guest's own phone settings keep it on: no wake lock is requested.

### Staff

`frontend/src/staff/GamesPanel.tsx` in the Floor view and a Games block in Settings, both as section 7 describes.

## 10. Delivery in steps

Each step is releasable alone, behind the same switches.

| Step | Contents | Why this order |
|---|---|---|
| 1 | Migration; settings and kill switches; players and nicknames; `GameStore`; the stream; the protocol; **Pairs**; the Games tab with the status strip and food banner; staff settings and the Games panel; all isolation and limit tests | Pairs is turn-based with hidden state and one to six players: it exercises every part of the infrastructure, works with a single player, and needs no content to be written |
| 2 | **Quick Quiz** and the question bank | Adds simultaneous rounds and the content review process, still inside one table |
| 3 | The lobby, challenges, teams and **Quiz Duel** | The only step in which tables see each other; it reuses step 2's engine, so the new risk is the lobby alone |
| 4 | **Four in a Row** | A third engine with nothing new underneath; first to cut if time runs short |

A pilot outlet runs step 1 for two weeks before step 3 is switched on anywhere.

## Migration and rollout

| Migration | Content |
|---|---|
| `032_games` | `outlet_games_settings` with a row per existing outlet (everything off) and the outlet trigger; `game_match` with its guard trigger and index; policies and privileges |

Nothing existing is altered. `frontend/Caddyfile.aws` adds `/api/v1/games/stream` to the `@not_stream` and `@stream` matchers. Compose adds `GAMES_ENABLED` to `api`. Code lives in `api/games/` (`engines/pairs.py`, `engines/quiz.py`, `engines/four.py`, `match.py`, `store.py`, `players.py`, `service.py`, `config.py`, `lobby.py`, `stream.py`, `views.py`, `staff_views.py`, `content/`) and `frontend/src/games/` (the guest app's components live directly in `frontend/src/`; there is no `guest/` directory).

Rollout:

1. Deploy with `GAMES_ENABLED=0`. Nothing changes; the routes answer 404.
2. Set `GAMES_ENABLED=1`. Every outlet's `enabled` is still false, so nothing changes for guests; owners and managers see the Games settings.
3. The pilot outlet's manager switches games on, within-table only. The platform operator watches the game-stream count, Redis memory and the API's stream capacity (phase 2 budgeted 500 streams per container; a busy room adds at most 120) for the first weekend.
4. After two weeks, and step 3 of section 10, the pilot outlet may switch on table against table.
5. Fallback at any point: the outlet's switch, or `GAMES_ENABLED=0`. Neither needs a deploy of the frontend and neither can affect an order.

## Tests

| Suite | Checks |
|---|---|
| Rule engines: examples | For each game, hand-written sequences with known results: a full Pairs game from a fixed seed; a quiz round with early, late, missing and repeated answers; a Quiz Duel majority, a tie broken by first choice, sudden death and a draw; Four in a Row wins in each of the four directions, a full-grid draw and a forfeit |
| Rule engines: properties (hypothesis) | The engines are pure functions `(state, player, move, now) → state` and `advance(state, now) → state`, with no I/O. For generated sequences of legal and illegal moves, players and times: an illegal move never changes the state; `seq` rises by exactly one per accepted move; scores never fall and their sum is bounded by the rules; in Pairs every card is matched at most once and the number of matched cards is even; in Four in a Row the disc counts of the two sides differ by at most the timeouts recorded, and gravity holds in every column; a game always ends within a bounded number of moves; `advance` is idempotent for a fixed `now` and never moves a deadline backwards; the same seed and the same moves give the same game |
| Views | For every reachable generated state and every player: the view contains no unrevealed Pairs face, no quiz answer before `REVEAL`, no choice of another player or team before `REVEAL`, no `browser_access` ID, no table label, no seed. Serialised views are searched for the hidden values themselves |
| Nicknames | The length, script and digit rules; folding (look-alike characters, repeats, mixed case, accents); every blocklist entry is refused in plain and folded form; a list of ordinary names in six Indian languages is accepted (false-refusal guard); uniqueness at a table; every generated name, team name and quiz string passes the blocklist |
| Store | `MemoryStore` and `RedisStore` behave the same on one shared test list (the Redis ones run when `TEST_REDIS_URL` is set, as the stream tests do): compare-and-set under 50 concurrent movers accepts exactly one per `seq`; two tables accepting one challenge — one succeeds; expiry; a missing match is `MATCH_ENDED` |
| Protocol | Every route of section 8: the happy path, `STALE_SEQ` with the current view, `ILLEGAL_MOVE`, a move by a non-member, a move after the end, `tick` early and late; the stream opens with `retry` and `hb`, carries no `id:` and no state, ends when the access is revoked (driven with `async_to_sync`, opened with `HTTP_ACCEPT="text/event-stream"`, closed with the existing `close(response)` helper) |
| Isolation | A guest of table B, of the same table's previous visit, of another outlet and of another tenant each fail to read, join or move in table A's match and learn nothing but 403 or 409; a `PENDING` visit cannot play or see the lobby; a lobby lists only the caller's outlet; a challenge shows no table label or nickname; closing a visit ends its match within 30 seconds of clock time with no games code in the closing path; the game modules import nothing from the order, bill or table-snapshot modules; `outlet_games_settings` and `game_match` are covered by the existing schema, row and route isolation suites; staff of another outlet cannot list or end a match |
| Ordering is unaffected | With Redis stopped, order placement, the guest ordering stream (database fallback), calls and the bill work and the games routes answer 503. With 120 game streams open, an ordering stream still opens. No games request appends a `domain_event` or takes `outlet_event_mutex` (asserted by counting events and by a lock-wait test). This phase's change set does not touch `api/streams.py`, `api/services.py` or `api/staff.py` (asserted in review, and by the import test above) |
| Limits | Each row of the limits table; a normal scripted game stays under 20 requests a minute per player |
| Staff | Settings validation (quiet hours, versus requires games); switching off ends live matches and removes challenges; End and Remove from games; each row of the role table; audit rows and the three events |
| Content | Every quiz question has four distinct options, one answer, a category and a level; no duplicates; lengths fit the layout (question ≤ 120 characters, option ≤ 40) |
| Frontend build | The chunk budget and the import assertion |
| Playwright, two browser contexts at one table | Both join Pairs; turns alternate; a match is kept by the right player; the second context is refused a flip out of turn; reload mid-game resumes; the kitchen marks food ready in a third (staff) context and both players see the banner; pausing and resuming |
| Playwright, two tables | Table A challenges, table B accepts, both play a Quiz Duel to the end and see the same result; table C (games tab closed) sees nothing; table B's "Not now" hides the challenge; a manager ends a match and both tables see the message; the manager switches games off and the tab disappears on both phones while "Your table" keeps working |
| Playwright, accessibility | Pairs played to the end with the keyboard only; `prefers-reduced-motion` honoured; no horizontal scroll at 360 × 640 and at 200% text |

## Done when

- With games on, two phones at one table start and finish a game of Pairs; a third phone at another table cannot see or join it.
- With versus on, two tables play a Quiz Duel that neither was put into without a tap, see each other only as generated team names and nicknames, and see the same result.
- A request crafted by hand to flip a card out of turn, answer twice, answer after the deadline, or read a face-down card fails, and the game continues correctly.
- While a game is open the order status strip is visible, an order can be placed, a waiter can be called, and "Your food is on its way" appears over the game within the ordering stream's usual delay.
- With Redis stopped, or `GAMES_ENABLED=0`, or the games chunk blocked, a guest can still browse, order, track, call and pay, and sees at most "Games are not available right now".
- A manager switches games off and every live match ends within one deadline; quiet hours take effect at their minute.
- A manager can see nicknames, end a match and remove a table from games.
- No nickname, move or score exists in PostgreSQL, in a log line or in an event; `game_match` rows hold counts and times only.
- The property tests, the view tests and the isolation suite pass in CI; `api/streams.py` is unchanged by this phase.
- On a low-end Android phone (2 GB of memory, Chrome) on 4G, a Pairs game is smooth and the games chunk is under 40 kB gzipped.

## 11. Compliance notes and sources

Checked on **2026-11-29**. This section is not legal advice.

### Relied on

| Point | What the design relies on | Source |
|---|---|---|
| Games and money | The Promotion and Regulation of Online Gaming Act, 2025 received assent on 22 August 2025. It prohibits offering "online money games" — games played by paying fees or depositing money or other stakes in the expectation of winning — and treats "online social games", which involve no money or stakes, as permitted. DineBridge's games have no entry fee, no stake, no prize, no points with any value and no link to discounts; that is listed under "Out of scope" as a line not to be crossed without legal review | India Code text of the Act (indiacode.nic.in, Act 32 of 2025); PRS Legislative Research bill summary; AZB & Partners note of 22 August 2025 (all via search excerpts) |
| Transport | uvicorn is installed without a WebSocket library and no `channels` dependency exists; the Caddy configuration names stream paths explicitly; the guest stream is capped at 3 per access and 150 per client address | `requirements.txt`, `frontend/Caddyfile.aws`, `api/security/limits.py` in this repository |
| Redis behaviour | No persistence, `allkeys-lru`, 128 MB | `compose.yaml` |
| Personal data | The DPDP Act's substantive duties are reported to commence on 14 May 2027; processing a child's personal data needs verifiable parental consent | Phase 5, section 13 (law-firm summaries; the enacted text was not read directly) |

### To confirm

| # | Open fact | Default in this design |
|---|---|---|
| 1 | With counsel: the commencement date and rules of the Online Gaming Act (sources differ on whether the prohibitions were in force at once), and that free, prize-less games offered by a restaurant to seated guests are "online social games" needing no registration | Proceed with no stakes or rewards of any kind; never add a prize, discount or points without review |
| 2 | With counsel: that an optional, self-chosen, memory-only nickname with no account is not personal data of a child requiring parental consent, and whether the Games tab needs a one-line notice | No data is collected; the tab carries "Nicknames are shown to your table and disappear when you leave" |
| 3 | Quiz content: that the question bank is original or properly licensed | Questions are written for this product and reviewed in the repository; none copied from a quiz site |
| 4 | That a restaurant's own licences impose nothing on games at tables (some venues restrict "amusements") | The outlet switch is off by default; the owner decides |
| 5 | HTTP/2 between phones and Caddy in the production deployment, so that the ordering and game streams share one connection | Measured at rollout; with HTTP/1.1 a playing phone holds two connections, which browsers allow |

## Dependencies on earlier designs

| Design | Needed | Conflict |
|---|---|---|
| Phase 1–3 | `browser_access` bound to a table and visit generation, revoked at close; `services.guest_visit`; `guest_route(stream=True)`; `StreamCap`; `Limit` | None. Nothing is modified |
| Phase 2 | Redis reachable from the API; the guest stream's handling of `outlet.` events as `menu.changed` | None |
| Phase 3 | The Floor view to host the Games panel; the `/table` snapshot for the status strip and the food banner | None |
| Phase 4 | `bill.issued` on the guest allow-list for the "bill is ready" banner; `hypothesis` as a development dependency | None. Without phase 4 the banner is simply absent |
| Phase 5, 6 | Nothing. Games do not use the `jobs` service: all expiry is by Redis lifetimes and `advance` | None. A "games played" tile in phase 6's overview could read `game_match` later; it is not designed here |

## Open questions for the product owner

Work proceeds on the recommended default for each.

| # | Question | Recommended default |
|---|---|---|
| 1 | Should games be on or off when a restaurant first gets the feature | Off; each restaurant switches them on |
| 2 | Should table-against-table play be available from the first release | Built in step 3, off by default, switched on per outlet after a pilot of within-table games |
| 3 | Should tables be able to send each other any message | No free text at all; five fixed reactions only |
| 4 | Should the other team see a table's number | No: a generated team name and nicknames only |
| 5 | Which games, and in what order | Pairs first, then Quick Quiz, then Quiz Duel, then Four in a Row |
| 6 | Should winners get anything (a discount, a free dessert) | No. Any reward turns a pastime into a promotion with legal questions attached (section 11); a restaurant that wants to treat a table can use a complimentary item, by hand |
| 7 | Quiz languages | English first; Hindi and regional languages when the guest app itself gains them |
| 8 | Should a restaurant be able to add its own quiz questions (about its food, its city) | Not in this phase; content is reviewed centrally |
| 9 | Should games be blocked automatically at busy times | No automatic rule; the manager sets quiet hours or presses "Pause games" |
| 10 | May a guest play before staff have confirmed the table | No: games need a confirmed visit, so a photo of a QR code cannot be used to join a room's lobby |

## Revisions made while planning (2026-12-04)

Made while writing `docs/superpowers/plans/2026-12-04-phase7-games.md` against the finished phase 3 code. Each is applied in place above.

| # | Was | Is | Why |
|---|---|---|---|
| 1 | Room, channel and "seen" keys named `{outlet}:{table}:{generation}` | Keys name `{tenant}:{outlet}:{visit}`, the visit ID coming from `services.guest_visit(access)` | `visits.move_visit` gives a moved visit a new table and a new visit number (the accesses follow by cascade). Keys by table and generation would orphan a live game at every table move; the visit ID survives it and is just as unreachable for another table or an earlier visit |
| 2 | A separate `g:player:{access_id}` key | Players live inside the room document | Nickname uniqueness at a table becomes one compare-and-set on one document; nothing else read the player key |
| 3 | Games need "a visit" from `guest_visit` | The gate checks `status IN ('OPEN','CHECKOUT')` itself | `guest_visit` returns `PENDING` visits too (`services.ACTIVE_VISIT`) |
| 4 | Closing a visit: "presence lapses; `advance` ends the match" | The game stream's 15-second check ends the match and signals `end`; otherwise the match is unreachable and expires | Every access of a closed visit is revoked, so no request is left to run `advance` |
| 5 | `hypothesis` comes from phase 4 | This phase adds it to the `dev` group too | Phase 4 is on another branch |
| 6 | "A move does not add a settings query to the two that authenticate the guest" | Three `SELECT`s per game request: two for authentication, one for the visit | The visit's status has to be read on every request for the kill switch and the isolation rule; it is one indexed read |
| 7 | `outlet.games_settings_updated` "so the guest app refetches the public config" | The guest app is changed to refetch the config on `menu.changed` | `App.tsx::onStreamEvent` refetches only the menu |
| 8 | `GAMES_ENABLED=0`: "the routes answer 404" | 404 `NOT_FOUND` for an authenticated caller; 401 first for anyone else | `guest_route` and `staff_route` authenticate before the view runs, and the routes stay declared so the declaration test sees them |
| 9 | Both tables: the `tenant_isolation` policy | `outlet_games_settings` has `tenant_read`, `tenant_insert` and `staff_update` | Guests read the row under a tenant-only context and must never be able to change it (the pattern of `floor_duty`, migration 016) |
| 10 | `version`, `updated_at`, `updated_by_id` "as on other settings tables" | Defined in the table | No earlier settings table has the three |
| 11 | `game_match` "takes no row lock on any ordering table" | States the `FOR KEY SHARE` its foreign keys take for one statement | A composite foreign key to `dining_visit` and `dining_table` cannot be checked without it |
| 12 | Tab called "Games", beside "Your table"; code in `frontend/src/guest/games/` | Tab "Play" beside "Menu", "Our table", "Basket"; code in `frontend/src/games/` | The names and layout of the phase 3 guest app |
| 13 | Nothing about the CSRF fetch | The games client reuses one CSRF token | `api.ts::mutate` fetches `/api/v1/csrf` before each write; per-address `PUBLIC_DEFAULT` is shared by the dining room |
| 14 | `GET /games` refused with 409 when games are off | 200 `{enabled: false, reason}` | The spec gave the route both behaviours; the screen needs the reason ("Games open once your table has ordered") |
| 15 | Error codes | Adds `MATCH_FULL` and `INVALID_REQUEST`; `GAMES_BUSY` is 429 on the stream cap; error bodies carry the view under `details.view` | Cases the list did not name; the shape `api/errors.py` gives every error |
| 16 | Quiet hours: days and times only | Monday is 1, `from` inclusive, `to` exclusive, wrap past midnight defined | Needed to implement and test them |
| 17 | Pairs state | Adds `away`, `turns`, `over`, `outcome`; the seed is hex text; all players away ends the match | What the rules already implied; a 128-bit integer is not safe in JSON handled by Lua |
| 18 | No cap on a table's players | 12 per room | An access is minted per scan, so the room needs a bound |
| 19 | Banner on food and bill only | Also when a waiter answers the table's call | Asked for with the first increment; the snapshot already carries it |
