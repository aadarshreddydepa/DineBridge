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

## Shell & Command Reliability
1. **[2026-11-29] Catting several source files at once overflows tool output**
   Do instead: read `api/*.py` one or two files per call.
2. **[2026-11-29] Tests and commands use different DB roles**
   Do instead: `uv run pytest -q` (restricted role, `dinebridge_test` DB, in-process cache unless `TEST_REDIS_URL`); `manage.py` (except `runserver`) and `db/migrate.py` run as owner.
3. **[2026-11-29] With `DJANGO_DEBUG=0`, `/healthz` is 503 while the API connects as the owner**
   Do instead: migrate, run `db/set_app_password.py`, then set `APP_DB_USER=dinebridge_app`; `ALLOW_OWNER_DB_ROLE=1` is only for the staged upgrade in `docs/deployment.md`.
