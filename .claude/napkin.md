# Napkin Runbook

## Curation Rules
- Re-prioritize on every read.
- Keep recurring, high-value notes only.
- Max 10 items per category.
- Each item includes date + "Do instead".

## Domain Behavior Guardrails
1. **[2026-11-29] SQL migrations own the schema, not Django**
   Do instead: add a numbered file in `db/migrations/` and run `db/migrate.py`; never run `makemigrations`/`migrate`.
2. **[2026-11-29] Tenant isolation rides on composite FKs `(tenant_id, …, id)`**
   Do instead: give every new business table `tenant_id` (+ `outlet_id` where relevant) and reference parents through the composite unique keys.
3. **[2026-11-29] Money is integer paise; ledgers are append-only**
   Do instead: store `*_paise bigint`; never UPDATE/DELETE `audit_event`, `domain_event`, `line_progress_event`.
4. **[2026-11-29] State changes go through one transaction: lock table row first, `append_event` last**
   Do instead: follow the lock order in `api/services.py::place_order` / `api/staff.py` to avoid deadlocks.
5. **[2026-11-29] Every view needs `staff_route`, `guest_route` or `public_route` (api/security/policy.py)**
   Do instead: never use bare `@api_view`; pass `entity=` so the decorator authorizes and sets the tenant context.
6. **[2026-11-29] New tables need RLS in the same migration**
   Do instead: `ALTER TABLE … ENABLE ROW LEVEL SECURITY` + a `tenant_isolation` policy; run `uv run pytest tests/test_isolation.py`.
7. **[2026-11-29] Direct SQL in tests returns nothing without context; staff tables need tenant AND staff**
   Do instead: call `set_ctx(tenant_id)` from `tests/factory.py` before any `one()/execute()` in a test, again after each client request; use `set_ctx(tenant_id, owner_id)` for `staff_user`/`staff_membership` (tenant-only context sees no staff rows). Each thread has its own connection and needs its own `set_ctx`.
8. **[2026-11-29] The app role cannot UPDATE/DELETE ledgers or `closure_record`**
   Do instead: only INSERT into `audit_event`, `domain_event`, `line_progress_event`, `closure_record` from API code; schema fixes go in a migration (owner role).
9. **[2026-11-30] Events are signals; snapshots are the truth; streams outlive their request**
   Do instead: after a state change call `append_event` (it feeds the outbox) and let clients refetch; keep `streams.guest_frame` an allow-list (id and type only); read through `streams.fetch_events`. In tests drive stream generators with `async_to_sync` (no pytest-asyncio) and close an unread stream with the `close(response)` helper in `tests/test_stream_routes.py`: a plain `response.close()` runs `close_old_connections` and ends the test's transaction.
10. **[2026-11-29] The test client sends no `Accept` header, so it hides content-negotiation failures (EventSource got 406 in every browser)**
   Do instead: open stream routes in tests with `HTTP_ACCEPT="text/event-stream"` (the `sse()` helper in `tests/test_stream_routes.py`); declare a new stream route with `stream=True` on `staff_route`/`guest_route`. Every stream starts with `retry:` then one `hb` frame.

## Runtime
1. **[2026-11-29] Under ASGI a database connection kept after its request is never reused (each request has its own thread) and PostgreSQL runs out**
   Do instead: keep `DB_CONN_MAX_AGE = 0` in `dinebridge/settings.py`; if connection set-up costs too much, add a pooler in front of PostgreSQL. `fetch_events` closes its own connection for the same reason.
2. **[2026-11-29] "Served" on a delivery must say which plates: `{"lines": {line_id: ready_qty}}`**
   Do instead: send what the card listed (`WaiterView.tsx::servedLines`); never add a "serve everything ready" path: food plated after the waiter left the pass must stay ready and open a new task.

## Shell & Command Reliability
1. **[2026-11-29] Catting several source files at once overflows tool output**
   Do instead: read `api/*.py` one or two files per call.
2. **[2026-11-29] Tests and commands use different DB roles**
   Do instead: `uv run pytest -q` (restricted role, `dinebridge_test` DB, in-process cache unless `TEST_REDIS_URL`); `manage.py` (except `runserver` and `run_outbox`) and `db/migrate.py` run as owner.
3. **[2026-11-30] One credential per Compose service: api = `dinebridge_app`, worker = `dinebridge_worker`, ops = owner**
   Do instead: `docker compose run --rm ops python db/migrate.py` / `… ops python manage.py <command>`; never `docker compose exec api python manage.py …` (it has no owner password) and never add `POSTGRES_PASSWORD` to `api` or `worker`. Rebuild with plain `docker compose build`: the three services share one image tag.
4. **[2026-11-29] The browser suite (`frontend/e2e`) needs the rebuilt stack and fails on any unexplained 4xx/5xx**
   Do instead: `docker compose up -d --build api worker` after every API change, Vite on 127.0.0.1:5173, then `npm test` and `npm run test:slow` in `frontend/e2e`; name a deliberate refusal in its test with `allow(...)`; a test that fails restarts the worker and reseeds, so later tests of that file fail for no reason of their own: read the first failure only.
5. **[2026-11-30] Host port 6379 on this machine belongs to an unrelated Redis**
   Do instead: use the port in `REDIS_PORT` from `.env` and a spare database, e.g. `TEST_REDIS_URL=redis://127.0.0.1:$REDIS_PORT/15 uv run pytest -q`; never point tests or tools at 6379 here.
6. **[2026-11-29] With `DJANGO_DEBUG=0`, `/healthz` is 503 while the API connects as the owner**
   Do instead: migrate and run `db/set_app_password.py` through `ops` before starting `api`; keep container health checks on `/healthz`, monitors on `/readyz`. `ALLOW_OWNER_DB_ROLE=1` belongs only to the phase 1 upgrade in `docs/deployment.md`.
