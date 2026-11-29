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

## Shell & Command Reliability
1. **[2026-11-29] Catting several source files at once overflows tool output**
   Do instead: read `api/*.py` one or two files per call.
