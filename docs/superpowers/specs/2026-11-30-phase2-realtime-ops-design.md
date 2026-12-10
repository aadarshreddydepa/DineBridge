# Phase 2 design: real-time delivery and operations

Date: 2026-11-30. Status: awaiting review.

## Context

Phase 1 made the platform safe: row-level security, revocable staff sessions, rate limits and a test suite. The product still behaves like a demonstration in three ways. Staff screens poll every 10 seconds and guests every 15, so a new order can sit unseen for 10 seconds. `append_event` writes a `domain_event` and an `outbox_entry` in every state change, but nothing delivers them. Menu photos live on one Docker volume, there are no backups, logs are unstructured, and the API container holds the database owner's password.

This phase makes changes visible within about a second and makes one server safe to run a first real restaurant. It adds one guest-visible feature: an estimated ready time that follows the kitchen's load.

## Goals

1. Guests and staff see order, progress, service-request and menu changes within about one second, without polling.
2. If Redis, the worker or the stream fails, every screen falls back to polling. No order is ever lost or delayed by more than the old polling interval.
3. The estimated ready time reflects how many dishes are ahead in the kitchen.
4. Photos and the database survive the loss of the server; a restore is proven to work after every backup.
5. An operator can tell from one URL and from the logs whether the system is healthy.
6. The API container cannot act as the database owner.

## Out of scope

- WebSockets (phase 7, games), push notifications to phones.
- Waiter assignment and staff opening a table (phase 3), billing (phase 4).
- Machine-learned estimates. The estimate is one formula.
- Pruning old `outbox_entry` and `domain_event` rows (one small row per state change; revisit with analytics in phase 6).
- High availability. One server, one worker, restart on failure.

## 1. Outbox delivery worker

### What it does

A long-running process, `python manage.py run_outbox`, its own Compose service built from the same image. It claims pending `outbox_entry` rows in event order, publishes each event to Redis pub/sub, and marks the row processed.

Message, published to channel `outlet:{outlet_id}` as compact JSON:

```json
{"id":4812,"type":"order.placed","visit_id":"6a0c…","payload":{"order_id":"…","display_ref":"T4-12-1","table_id":"…"}}
```

`id` is `domain_event.id`, `visit_id` is a string or `null`, `payload` is the stored event payload unchanged.

### Database role

| Role | Used by | Rights |
|---|---|---|
| `dinebridge` (owner) | `ops` service: migrations, management commands, backups | Owns all objects; bypasses RLS |
| `dinebridge_app` | API | Unchanged from phase 1 |
| `dinebridge_worker` (new) | Outbox worker | `SELECT` on `domain_event`; `SELECT` on `outbox_entry` and `UPDATE` of its columns `attempts`, `next_attempt_at`, `processed_at`, `last_error`; `EXECUTE` on `outbox_status()`. Nothing else |

The worker must read events of every tenant, so it cannot run under `dinebridge_app`, whose policies need a tenant. It does not use the owner: a bug or a stolen worker credential would then expose every table. A dedicated role limits the damage to event payloads (IDs and display references) and delivery bookkeeping.

Migration 013 creates the role `NOLOGIN`, like `dinebridge_app`. `db/set_app_password.py` enables login when `WORKER_DB_PASSWORD` is set. Three policies are added, each `TO dinebridge_worker` so they give nothing to the API role:

```sql
CREATE POLICY worker_read ON domain_event FOR SELECT TO dinebridge_worker USING (true);
CREATE POLICY worker_read ON outbox_entry FOR SELECT TO dinebridge_worker USING (true);
CREATE POLICY worker_deliver ON outbox_entry FOR UPDATE TO dinebridge_worker USING (true) WITH CHECK (true);
```

Policies with direct grants were chosen over `SECURITY DEFINER` claim functions because the worker holds row locks across the Redis publish, which is plain SQL in one transaction; functions would have to split claiming from marking.

The worker opens its own psycopg connection from `WORKER_DB_USER` (default `dinebridge_worker`) and `WORKER_DB_PASSWORD`, or `WORKER_DATABASE_URL`. It never uses Django's `DATABASES`, and `manage.py` does not put `run_outbox` in owner mode.

### Claiming, ordering, retries

One batch is one transaction:

```sql
SELECT o.id, o.event_id, o.attempts, e.outlet_id, e.visit_id, e.event_type, e.payload
FROM outbox_entry o JOIN domain_event e ON e.id = o.event_id
WHERE o.processed_at IS NULL AND o.next_attempt_at <= now()
  AND NOT EXISTS (                       -- an earlier event of this outlet is waiting to be retried
    SELECT 1 FROM outbox_entry p JOIN domain_event pe ON pe.id = p.event_id
    WHERE pe.outlet_id = e.outlet_id AND p.processed_at IS NULL
      AND p.event_id < o.event_id AND p.next_attempt_at > now())
ORDER BY o.event_id LIMIT 100
FOR UPDATE OF o SKIP LOCKED
```

- Rows are published in `event_id` order. `append_event` holds `outlet_event_mutex` until commit, so event IDs are commit-ordered per outlet; publishing in ID order is therefore publishing in the order things happened at that outlet.
- A successful publish sets `processed_at = now()`, `attempts = attempts + 1`.
- A failed publish stops the batch (a publish fails because Redis is unreachable, not because of the message). The failed row gets `attempts + 1`, `last_error`, and `next_attempt_at = now() + min(30, 2^attempts)` seconds: 2, 4, 8, 16, 30, 30, … The `NOT EXISTS` clause holds back later events of the same outlet until it succeeds; other outlets continue. There is no dead-letter state: retries continue every 30 seconds and `/readyz` reports the lag.
- One worker is active per database. It takes a session advisory lock at start; a second instance stands by and takes over if the first dies. `SKIP LOCKED` stays in the query so a standby that wins the lock during a slow shutdown never blocks.

**Delivery is at-least-once.** If the worker dies after publishing and before commit, the batch is published again. **Order is preserved per outlet.** Consumers ignore any event whose `id` is not greater than the last one they handled.

Redis pub/sub does not store messages. A subscriber that is disconnected misses them. That is acceptable because events are signals (section 2) and every stream also reads the database.

### Waking up

Migration 013 adds a statement-level trigger on `outbox_entry` insert that calls `pg_notify('dinebridge_outbox', '')`. The notification is sent when the inserting transaction commits. The worker `LISTEN`s and wakes at once; it also polls every 5 seconds in case a notification is lost (connection reset, or a connection pooler that does not pass `LISTEN` through).

### First run on an existing database

Every `outbox_entry` written so far is pending, because nothing ever delivered them. Migration 013 marks them processed with `last_error = 'not delivered: created before the delivery worker existed'`, so the worker does not publish months of history on its first start.

### Failure behaviour

| Failure | Effect |
|---|---|
| Worker stopped | Events stay pending. Streams still deliver them from the database within 15 seconds (section 2). `/readyz` turns `degraded` at 10 s of lag and `fail` at 60 s |
| Redis down | Worker retries with backoff; nothing is lost. Streams poll the database every 3 seconds |
| Database connection lost | Worker reconnects after 2 seconds and re-`LISTEN`s |
| Worker killed mid-batch | The transaction rolls back; the batch is published again on restart |

## 2. Push streams (Server-Sent Events)

### Principle

**Events are signals.** A client that receives one refetches the snapshot endpoint it already uses (`/staff/outlets/{id}/tables`, `/queue`, `/orders`, …). The snapshot endpoints stay authoritative and unchanged. A missed or repeated event therefore costs one refetch and can never corrupt what a screen shows.

SSE was chosen over WebSockets: traffic is one-directional, it runs over ordinary HTTP through Caddy, and browsers reconnect by themselves.

### Routes

| Method | Route | Who | Delivers |
|---|---|---|---|
| GET | `/api/v1/staff/outlets/{outlet_id}/events/stream` | `staff_route(entity="outlet")`, any role | Every event of the outlet, with payload |
| GET | `/api/v1/events/stream` (new) | `guest_route` | Events of the guest's own visit and menu changes, type and event ID only |

The JSON replay route `GET /staff/outlets/{id}/events` is unchanged.

### Frame format

```
retry: 2000

id: 4812
data: {"id":4812,"type":"order.placed","visit_id":"6a0c…","payload":{…}}

: heartbeat
```

Frames carry `id:` and `data:` only. The old stream also sent `event: <type>`; it is dropped so one `onmessage` handler receives everything (no UI consumed the old stream). The staff `data` is the Redis message. The guest `data` is `{"id":4812,"type":"line.progress"}` and nothing else.

### Stream life cycle

1. The route decorator authenticates, authorizes and rate-limits as for any request. A stream slot is taken (see limits below).
2. Cursor: `Last-Event-ID` header or `?after=`. With no cursor the stream starts at the outlet's newest event: the client has just loaded a snapshot and needs only what comes next. (Previously no cursor meant replay from the beginning.) A staff cursor older than the 7-day replay window still answers 409 `resync_required`.
3. The stream subscribes to `outlet:{outlet_id}` in Redis first, then replays from `domain_event` everything after the cursor, then relays live messages, skipping any ID not greater than the last one sent.
4. Every 15 seconds it sends a heartbeat comment and re-reads the database for events after its cursor. This catch-up is what bounds the delay to 15 seconds when the worker is down or a pub/sub message was missed.
5. If Redis cannot be reached at start or fails later, the stream keeps running and reads the database every 3 seconds, retrying the subscription on each read.
6. After 5 minutes the server ends the response. The browser reconnects by itself with `Last-Event-ID`, which runs step 1 again.

**Authorization is re-checked on reconnect only.** A staff member who is deactivated, or a guest whose visit is closed, can keep receiving signals for at most 5 minutes. The signals contain IDs and display references; every snapshot request they trigger is authorized and refused. This was preferred to a database check per stream per heartbeat.

### What a guest receives

| Event | Guest sees |
|---|---|
| `visit_id` equals the visit the guest's access is bound to, and type is one of `order.placed`, `line.progress`, `visit.checkout`, `visit.checkout_cancelled`, `visit.closed`, `service_request.opened`, `service_request.resolved` | `{"id", "type"}` |
| `visit_id` is null and type starts with `brand.`, `catalogue.`, `offering.`, `outlet.` or `outlet_modifier.` | `{"id", "type": "menu.changed"}` |
| Anything else (other tables' visits, `table.*`, unknown types) | Nothing |

The filter is an allow-list, so a new event type reaches guests only when someone adds it. Guest frames never contain a payload: an `order.placed` payload holds another phone's order ID and the table ID.

**A guest who has not ordered yet** has an access row with no visit. Their stream opens normally and carries only `menu.changed`. The frontend reopens the stream when the guest's first order is accepted; the new connection reads the access row again, now bound to the visit. A revoked or expired access gets 401, as on every guest route.

### Limits

| Scope | Key | Limit |
|---|---|---|
| Concurrent staff streams | staff session | 4 |
| Concurrent guest streams | access token | 3 |

Over the limit: 429 `TOO_MANY_STREAMS`. A slot is a counter in the Django cache (`api/security/limits.py::StreamCap`), incremented when the stream is accepted and decremented when its generator ends. The key expires 6 minutes after the last stream was accepted, so slots held by a killed process free themselves. Like the other non-login limits it fails open if the cache is unreachable. Opening a stream also counts against the existing `STAFF_DEFAULT` and `GUEST_DEFAULT` request limits.

### Capacity

The API runs gunicorn with uvicorn workers. A stream is an `async` generator, so it does not block a worker. Each open stream costs: one asyncio task, one idle thread (Django runs the view and the stream's database reads in a per-request thread), one Redis connection, and two sockets. It holds **no** database connection between reads: the stream's read function closes the connection after each query, otherwise Django's 60-second persistent connections would pin one PostgreSQL connection per stream and exhaust `max_connections` at about 100 streams.

Database load from catch-up is one indexed query per stream per 15 seconds: 200 streams are about 13 short queries per second. Budget for the pilot: up to 500 concurrent streams per API container with `WEB_CONCURRENCY=3`. Beyond that, the next steps are one shared Redis subscription per process and a connection pooler; neither is needed for one restaurant (roughly 40 tables × 3 phones + 10 staff screens = 130 streams).

### Reverse proxy

`frontend/Caddyfile.aws`:

- The two stream paths are proxied with `flush_interval -1` (write every chunk at once).
- `encode zstd gzip` skips the stream paths; a compressor may hold small frames back.
- Caddy has no response timeout for proxied requests by default; none is added. The 15-second heartbeat keeps idle-connection timers on phones and networks from firing.
- `/readyz` is proxied to the API.

Django sends `Cache-Control: no-cache, no-transform` and `X-Accel-Buffering: no` as today.

The Vercel + Render demonstration path cannot hold a stream open (function time limits; the proxy does not forward `Last-Event-ID`). It builds with `VITE_EVENT_STREAMS=0` and stays on polling.

### Failure behaviour

| Failure | Staff and guests see |
|---|---|
| Redis down | Streams stay open and poll the database every 3 s. Changes appear within 3 s |
| Worker down | Streams deliver from the database at the 15 s catch-up. Changes appear within 15 s |
| Stream refused or API restarting | The hook reports `down`; screens poll at the old interval (10 s staff, 15 s guest) and retry the stream with backoff |
| Proxy buffers the stream | No frames arrive; the 60 s safety poll still refreshes. The manual check in the plan catches this before a pilot |
| Database down | Streams end; snapshot requests fail; screens show their existing error message and keep retrying |

Orders are never at risk: an order is committed by `POST /orders` before any event exists, and the kitchen queue is read from the database.

## 3. Frontend

### `useEventStream`

`frontend/src/useEventStream.ts`:

```ts
useEventStream(path: string | null, onEvent: (event: StreamEvent) => void,
               options?: { restartKey?: string | number; pauseWhenHidden?: boolean }): 'connecting' | 'live' | 'down'
```

- `EventSource` with `withCredentials: true`.
- On every successful open it calls `onEvent({type: 'stream.open'})`, so the screen refetches and nothing missed while disconnected matters.
- It ignores events whose `id` is not greater than the last one handled.
- While the browser is reconnecting by itself (server ended the 5-minute stream, network blip) the status is `connecting`. When the server refuses the connection (401, 429, 5xx) the browser gives up; the hook then retries after 2, 4, 8, … up to 60 seconds and reports `down`.
- `pauseWhenHidden` closes the stream while the tab is hidden and reopens it when visible. Guests use it (phones in pockets should not hold connections); staff do not (the kitchen alert must sound on a background tab).
- `VITE_EVENT_STREAMS=0` or a browser without `EventSource` reports `down` permanently.

### Staff portal

`StaffApp.tsx` keeps its `refresh` function. Events trigger it, debounced by 250 ms so a burst causes one refetch. The interval becomes 60 seconds while the stream is `live` and stays 10 seconds otherwise.

**Kitchen alert.** On `order.placed` the portal plays a two-tone beep generated with the Web Audio API (no audio file to host). Browsers allow sound only after a user gesture, so the audio context is created on the first tap or key press anywhere in the portal. A bell button in the kitchen panel mutes it; the choice is stored in `localStorage` under `dinebridge:kitchen-muted`. Sound is on by default for every role.

### Guest menu

`App.tsx` opens the guest stream when the browser has table access. `menu.changed` refetches the menu. Any other event refetches the guest's orders if they have any or are on the orders tab. The orders interval becomes 60 seconds while `live` and stays 15 seconds otherwise. The stream is reopened when the first order is accepted (section 2).

Edits to the long JSX lines in both files are limited to named anchor strings; new markup goes into new components.

## 4. Live ETA

### Inputs

Two new nullable columns on `outlet`, editable by owners and managers on the existing `PATCH /staff/outlets/{id}/ordering`:

| Column | Meaning | Range | Default when null |
|---|---|---|---|
| `kitchen_parallelism` | Units the kitchen prepares at the same time | 1–20 | 3 |
| `avg_unit_minutes` | Minutes one unit takes once started | 1–120 | 8 |

A unit is one portion of one order line. The defaults live in `api/eta.py`, not in the schema, so they can change without a migration.

### Formula

The outlet's queue is every order line of its `OPEN` and `CHECKOUT` visits, ordered as the kitchen screen orders it: `orders.placed_at, orders.id, order_line.created_at, order_line.id`.

For a line with `units = queued_qty + preparing_qty`:

```
units_through   = units of this line + units of every line before it in the queue
load_ready_at   = now + ceil(units_through / kitchen_parallelism) × avg_unit_minutes
floor_ready_at  = order.placed_at + estimate_min_minutes_snapshot
expected_ready_at = max(load_ready_at, floor_ready_at)        when units > 0
expected_ready_at = order_line.ready_at                       when units = 0
```

- **Never earlier than the item's own minimum.** A dish that takes 20 minutes is not promised in 8 because the kitchen is empty.
- **Frozen once ready.** When no unit of the line is queued or preparing, the value is the stored `ready_at` and no longer moves. A line cancelled before anything was ready has `null`.
- An order's `expected_ready_at` is the latest value among its lines, or `null` if every line is `null`.
- Ready, served and cancelled units do not count as load.

The estimate is relative to `now`, so if the kitchen stops moving it slides later. That is intended: it is an honest estimate of the remaining wait, not a promise made at order time.

`order_line.ready_at` records when the first unit of a line became ready. For a line made ready in two steps the frozen value is the first step's time. This is accepted.

### Worked examples

Outlet with defaults (3 at once, 8 minutes), time 19:00, every item minimum 0:

| Queue position | Line | Units | `units_through` | `ceil(/3) × 8` | Expected |
|---|---|---|---|---|---|
| 1 | 2 × Biryani | 2 | 2 | 8 | 19:08 |
| 2 | 1 × Dal | 1 | 3 | 8 | 19:08 |
| 3 | 4 × Naan | 4 | 7 | 24 | 19:24 |
| 4 | 1 × Kulfi | 1 | 8 | 24 | 19:24 |

Same queue, the Dal was ordered at 18:58 with a minimum estimate of 15 minutes: floor is 19:13, so the Dal shows 19:13 and its order shows the latest of its lines.

At 19:06 the Biryani is marked ready (`ready_at` 19:06) and nothing else has moved: Biryani stays 19:06 for good; Dal `units_through` 1 → 19:14; Naan 5 → 19:22; Kulfi 6 → 19:22.

A small kitchen sets 1 at once, 10 minutes: the same four lines show 19:20, 19:30, 20:10, 20:20.

### Where it is computed

One function, `api/eta.py::line_estimates(outlet_id)`, runs one SQL statement (a window `sum` over the queue) and returns `{line_id: expected_ready_at}`. It is called by:

- `services.order_snapshot` — adds `expected_ready_at` to every line and to the order. Lines of closed visits are not in the queue and fall back to `ready_at`. Routes that return several orders compute the estimates once and pass them in.
- `staff.kitchen_queue` — adds `expected_ready_at` to every line.

Nothing is stored. `catalog.outlet_config` returns the two outlet settings (as stored, nullable) so the settings screen can show them.

Frontend: the guest's order card shows "Ready around 7:24 pm" while any unit is queued or preparing. The kitchen card shows "due 7:24 pm" beside the order reference. A "Kitchen pace" form in Settings edits the two values.

## 5. Operations for a first pilot

### 5.1 Media storage

`api/storage.py`:

| Class | `save(key, content, content_type)` | `url(key)` |
|---|---|---|
| `LocalStorage` | Writes under `MEDIA_ROOT` (today's behaviour) | `/uploads/{key}` |
| `S3Storage` | `put_object` to an S3-compatible bucket through boto3, `Cache-Control: public, max-age=31536000, immutable` | `{MEDIA_PUBLIC_BASE_URL}/{key}` |

Both also have `delete(key)` and `exists(key)`. Failures raise `StorageError`; the upload route turns that into the existing 503 `PHOTO_STORAGE_UNAVAILABLE` and removes anything already written.

`get_storage()` picks the class from `MEDIA_STORAGE` (`local`, the default, or `s3`). It is used by `api/media_views.py::item_images` and `api/catalog.py::_asset_url` (for keys starting `uploaded/`; other keys keep using `ASSET_BASE_URL`).

| Setting | Purpose |
|---|---|
| `MEDIA_STORAGE` | `local` or `s3` |
| `S3_BUCKET` | Required for `s3` |
| `MEDIA_PUBLIC_BASE_URL` | Public URL prefix of the bucket or its CDN; required for `s3` |
| `S3_REGION`, `S3_ENDPOINT_URL` | Region; endpoint for non-AWS providers (R2, B2, MinIO) |
| `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | Optional; boto3's default chain (an EC2 instance role) is used when empty |

Objects are read publicly through the bucket's public URL or a CDN. Menu photos are public content and keys contain a random 128-bit name. The API never needs read access; its credentials need `PutObject`, `DeleteObject` and `GetObject` (for `HEAD`) on the bucket only. The content security policy already allows `https:` images.

`python manage.py copy_media_to_bucket [--dry-run]` copies every `uploaded/…` key in `media_asset` from `MEDIA_ROOT` to the bucket, skips keys already there, and exits non-zero if a key exists in neither place. It is run once, before `MEDIA_STORAGE` is switched, so no URL breaks.

**A pilot must run with `MEDIA_STORAGE=s3`.** Local storage remains for development and is not covered by the backup service.

### 5.2 Backups

For the single-server Compose path, a `backup` service (image built from `deploy/backup/`: `postgres:18.6` plus the AWS CLI) loops:

1. `pg_dump --format=custom` to `/backups/{database}-{UTC timestamp}.dump` (written as `.partial`, then renamed).
2. **Restore verification** (`verify-restore.sh`): restore the dump into a scratch database `{database}_restore_check` on the same server, compare `count(schema_migration)` with the live database, require at least one tenant if the live database has one, drop the scratch database. A dump that does not restore is a failed backup.
3. If `BACKUP_S3_URI` is set, upload the dump.
4. Delete local dumps older than `BACKUP_KEEP_DAYS` (default 14) and write `/backups/LAST_SUCCESS`.

It sleeps `BACKUP_INTERVAL_SECONDS` (default 86400) between runs. A failure is logged and retried at the next interval. `docker compose run --rm backup once` takes a backup immediately; `… backup verify` re-verifies the newest dump.

A looping service was chosen over host cron because `docker compose up -d` is then the whole installation; a forgotten crontab is the usual reason backups do not exist. Bucket retention is a lifecycle rule on the bucket, not the script's job. The service connects as the owner (it must read every table); it is the only long-running container that holds that password.

`pg_dump` does not include roles. Restoring onto a new server needs `CREATE ROLE dinebridge_app NOLOGIN; CREATE ROLE dinebridge_worker NOLOGIN;` first, then `pg_restore`, then `db/set_app_password.py`.

Managed-PostgreSQL deployments (Neon, RDS, Render) do not run this service. They rely on the provider's backups and point-in-time recovery, and the operator performs one provider-side restore test before the pilot.

### 5.3 Observability

**Structured logs.** `LOG_FORMAT=json` (the default when `DJANGO_DEBUG=0`; `text` otherwise) makes every log line one JSON object:

```json
{"ts":"2026-11-30T13:02:11.482+00:00","level":"INFO","logger":"dinebridge.access","msg":"request","request_id":"9f2c…","tenant_id":"…","staff_id":"…","method":"PATCH","route":"api/v1/staff/lines/<uuid:line_id>/progress","status":200,"duration_ms":18.4}
```

- A middleware assigns a request ID (an incoming `X-Request-ID` of 8–64 safe characters is kept), returns it in `X-Request-ID`, and writes one access line per request. Successful `/healthz` and `/readyz` checks are not logged.
- `TenantContext.set` records the tenant and staff IDs for the request, so every line logged while handling it carries them.
- **No log line contains a table token.** `/q/{token}` is the permanent secret of a table. The access line logs the route pattern (`q/<str:token>`), not the path. Django's own `django.request` logger writes the real path for every response of 400 or above (`Not Found: /q/…`, `Too Many Requests: /q/…`), and it does so today; both log formatters therefore replace whatever follows `/q/` with `[redacted]` in every line. Query strings, cookies, bodies and headers are never logged. gunicorn's own access log stays off, and no access log is enabled in Caddy.
- The worker logs through the same configuration.

**Health.** `/healthz` is unchanged and stays the container health check. New `/readyz` is for monitoring:

```json
{"status":"ok","checks":{"database":"ok","redis":"ok","outbox":{"status":"ok","pending":0,"oldest_seconds":0.0}}}
```

| Check | `degraded` (HTTP 200) | `fail` (HTTP 503) |
|---|---|---|
| Database | — | Query fails |
| Redis | — | Cache write fails (`skipped` when `REDIS_URL` is empty in development) |
| Outbox lag: age of the oldest unprocessed entry | ≥ `OUTBOX_LAG_WARN_SECONDS` (10) | ≥ `OUTBOX_LAG_FAIL_SECONDS` (60) |

The API role cannot see other tenants' outbox rows, so the lag comes from a `SECURITY DEFINER` function `outbox_status()` that returns two numbers. `/readyz` must not be used as the container health check: a stalled worker should page someone, not restart the API.

**Sentry.** Optional. When `SENTRY_DSN` is set, `sentry_sdk` is initialised with `send_default_pii=False`, no request bodies, no local variables in stack frames (they hold tokens and passwords), tracing off, and a `before_send` hook that drops cookies and sensitive headers and redacts the token after `/q/` in the request URL, the log message and breadcrumbs. `SENTRY_ENVIRONMENT` names the environment.

### 5.4 The API loses the owner password

Compose services after this phase:

| Service | Image | Database credentials | Runs |
|---|---|---|---|
| `api` | app | `dinebridge_app` only (`APP_DB_USER` is fixed in the Compose file) | Always |
| `worker` | app | `dinebridge_worker` only. No Django secret: it signs nothing, so it gets a placeholder | Always |
| `ops` | app | Owner, plus the two role passwords for `set_app_password.py` | On demand: `docker compose run --rm ops …` |
| `backup` | `deploy/backup` | Owner | Always on the server; behind a profile locally |

`POSTGRES_PASSWORD` and `ALLOW_OWNER_DB_ROLE` are removed from the `api` service. Migrations, `set_app_password.py`, `bootstrap_tenant`, `staff_reset_link`, `seed_local_demo` and `copy_media_to_bucket` run through `ops`. `docker compose exec api python manage.py …` no longer works and every document that shows it is corrected.

Consequence: the phase 1 fallback "clear `APP_DB_USER` and run the API as the owner" no longer exists on the Compose paths. A deployment must have finished the phase 1 upgrade (API running as `dinebridge_app`) before taking this release.

## 6. Tests and CI

No new test dependencies. Async code is driven from ordinary synchronous pytest tests with `asgiref.sync.async_to_sync`, which runs thread-sensitive database calls on the test's own thread and transaction. Streams take their Redis subscription and their database reader as parameters, so most tests use in-memory fakes. Two tests use the real Redis in `TEST_REDIS_URL` and are skipped when it is unset; CI sets it. `fakeredis` is not added: pub/sub timing is the thing under test and a fake would not prove it.

| Suite | Checks |
|---|---|
| Worker role | `dinebridge_worker` is not superuser and cannot bypass RLS; its table privileges are exactly the two tables and four columns; every other statement is refused; it sees events of all tenants while the API role still sees only its own |
| Delivery | Event order across and within outlets; rows marked processed; a failed publish records the error, backs off and holds back that outlet only; the notify trigger fires; the run loop stops cleanly. These tests commit (the worker uses its own connection) and clean the outbox before and after |
| Streams | Replay then live without duplicates; heartbeat; Redis unavailable at start and lost mid-stream; catch-up when nothing is published; database failure ends the stream; the slot is released |
| Guest scoping | A guest frame holds only `id` and `type`; other visits, `table.*` and unknown types produce nothing; menu events become `menu.changed` |
| Stream routes | 200 and headers; 401 without a session or access, and for a revoked access; 429 at the cap; a full response read through the view |
| End to end (real Redis) | An event appended in one connection reaches a subscriber through the worker |
| ETA | Each rule of section 4, the snapshot and queue fields, the settings route, tenant isolation |
| Storage | Both classes against a temporary directory and a fake S3 client; the upload route with each; the copy command |
| Logs and readiness | JSON shape; request ID; the access line names the route and not the token; both formatters redact the token in Django's own request warnings; Sentry scrubbing; each `/readyz` state |
| Existing suites | Unchanged and green: no new table (so `test_every_table_is_protected` is untouched) and no new staff route with URL parameters (route isolation still checks 40) |

CI additions: `WORKER_DB_PASSWORD` in the job environment, and `bash -n` on the two backup scripts. The frontend has no test runner; its checks are `npm run build` and the manual list in the plan. The backup scripts, the Caddy configuration and sub-second delivery are verified manually against a running Compose stack.

## Migrations and rollout

| Migration | Content |
|---|---|
| `013_outbox_delivery` | Role `dinebridge_worker`, grants, three policies, notify trigger, `outbox_status()`, existing pending rows marked processed |
| `014_kitchen_pace` | `outlet.kitchen_parallelism`, `outlet.avg_unit_minutes` |

Both are additive: the phase 1 code runs unchanged on the migrated schema. No table is created.

Deploy order for an existing single-server deployment that already runs as `dinebridge_app`:

1. Take a manual `pg_dump` and copy it off the server.
2. Pull the code and build the images (`api`, `web`, `backup`).
3. Add `WORKER_DB_PASSWORD` (16 or more characters) to the environment file. Add the S3, backup and Sentry settings that will be used.
4. `run --rm ops python db/migrate.py` — applies 013 and 014. The old API keeps serving.
5. `run --rm ops python db/set_app_password.py` — enables `dinebridge_worker`.
6. `up -d` — recreates `api` and `web`, starts `worker` and `backup`.
7. Check `/readyz` is `ok`. Place an order and confirm it appears on the kitchen screen within a second, with sound.
8. Media: create the bucket, `run --rm ops python manage.py copy_media_to_bucket`, then set `MEDIA_STORAGE=s3`, `S3_BUCKET`, `MEDIA_PUBLIC_BASE_URL` and recreate `api`. Confirm an existing photo and a new upload both load.
9. Confirm `/backups/LAST_SUCCESS` exists after the first backup run and that the dump reached the bucket.
10. Point an uptime monitor at `/readyz`.

Rollback: stop `worker` and `backup`, check out the previous release, put `APP_DB_USER=dinebridge_app` back in the environment file (the old Compose file reads it), rebuild and `up -d api web`. The migrations stay; the old code ignores the new columns, role and trigger. Once photos have been switched to the bucket (step 8) there is no rollback past that point, because the previous release cannot serve them: fix forward instead.

## Done when

- An order placed on a phone appears on an open kitchen screen in under one second and plays the alert; marking it ready updates the guest's order card in under one second. Verified by hand on the Compose stack behind Caddy.
- With the `worker` container stopped, the same order appears within 15 seconds; with `redis` stopped, within 3 seconds; with streams disabled (`VITE_EVENT_STREAMS=0`), within 10 seconds. No order is lost in any case.
- A guest stream never emits a frame containing anything but `id` and `type`, and never emits an event of another visit (automated).
- `dinebridge_worker` can read `domain_event` and update four columns of `outbox_entry` and nothing else (automated).
- An order's `expected_ready_at` moves later when another table orders first and never moves once the line is ready (automated).
- A photo uploaded with `MEDIA_STORAGE=s3` is served from `MEDIA_PUBLIC_BASE_URL`, and every earlier photo still loads after `copy_media_to_bucket`.
- The backup container has produced a dump, restored it into the scratch database, and written `LAST_SUCCESS`.
- `/readyz` returns 503 within 60 seconds of stopping the worker while orders are being placed, and `ok` again after it restarts.
- `docker compose exec api env` shows no `POSTGRES_PASSWORD`; logs are JSON lines carrying `request_id`, and searching them for a table's QR token finds nothing.
- `uv run pytest -q` and `npm run build` are green in CI.
