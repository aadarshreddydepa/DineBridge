# Phase 1 database schema

The source of truth is the ordered SQL migration set in `db/migrations/`. PostgreSQL currently contains 32 tables, including `schema_migration`. All business primary keys are UUIDs except `domain_event` and `line_progress_event`, whose bigint IDs support ordered replay/history. Prices and totals are integer paise; times are `timestamptz`.

## Ownership and branding

`tenant` is the client account and security boundary. A tenant owns `brand` rows; each brand owns `outlet` rows. `media_asset` holds tenant-owned object-storage references, and `outlet_brand_override` selectively replaces a brand's names, images, colors, and contact fields for one outlet. `domain_mapping` maps a verified hostname to a brand or outlet. The application will resolve outlet values first, then brand defaults. Asset content must be validated at upload and served from object storage with safe content headers.

`staff_user` is designed for a future custom Django auth user; `staff_membership` grants tenant-wide owner/manager roles or outlet-specific roles. The API must authorize membership before setting tenant context.

## Menu and outlet controls

`menu_category`, `menu_item`, `item_variant`, `modifier_group`, and `modifier_option` belong to a brand. `outlet_offering` and `outlet_modifier` supply outlet-level price, availability, and version information. Composite foreign keys ensure an outlet cannot reference another tenant's or brand's catalogue. Referenced menu rows should be archived through `active = false` rather than deleted.

## Visits, orders, and billing

`dining_table` stores the permanent QR token hash and next visit number. `dining_visit` groups orders; a partial unique index permits only one `OPEN` or `CHECKOUT` visit per table. `browser_access` stores a hash of the browser capability and its expected visit generation. Composite foreign keys ensure a bound access belongs to that table and generation.

`orders` has a unique idempotency key per outlet and a request hash. Customer orders must reference access bound to the same visit. `order_line` stores immutable menu/price/estimate snapshots and current quantity buckets: queued, preparing, ready, served, cancelled. Their sum must equal the ordered quantity. `line_modifier` snapshots selected modifier names and prices. `line_progress_event` records state changes and requires a reason for cancellations. It is append-only.

`service_request` tracks waiter/bill requests and deduplicates open requests by browser access and kind. `closure_record` stores a unique external billing attestation for a visit. The existing POS remains authoritative for payment and invoices.

## Audit and event delivery

`audit_event` and `domain_event` are append-only. Every state change inserts a `domain_event` and an `outbox_entry` in its own transaction, after locking the outlet's `outlet_event_mutex` row (`api/services.py::append_event`), so event IDs are commit-ordered per outlet. A statement trigger on `outbox_entry` sends `NOTIFY dinebridge_outbox` (migration 013). The outbox worker (`python manage.py run_outbox`) claims pending entries in event order with `FOR UPDATE` (deliberately without `SKIP LOCKED`: skipping a locked row would publish an outlet's later events first), waiting at most 5 seconds for a locked row; it publishes each event to the Redis channel `outlet:{outlet_id}` and sets `processed_at`. A failed publish records `attempts`, `last_error` and a `next_attempt_at` 2 to 30 seconds ahead, and later events of that outlet wait behind it. One worker is active per database (an advisory lock); a second instance stands by. Delivery is at-least-once, so consumers deduplicate by event ID. `outbox_status()` returns the number of pending entries and the age of the oldest for `/readyz`. Migration 013 also marked every entry written before the worker existed as processed.

`outlet.kitchen_parallelism` and `outlet.avg_unit_minutes` (migration 014, both nullable) are the inputs of the ready-time estimate computed in `api/eta.py`; nothing about the estimate is stored.

## Invariants enforced later by transaction services

Database constraints establish ownership and shape, but several lifecycle rules require one transaction with row locks: a scan does not create a visit; the first order does; checkout freezes orders; billing closure advances `next_visit_number` once and revokes access. Order placement must recheck prices, availability, modifier ownership and selection bounds under locks. Progress changes must update quantity buckets and insert `line_progress_event` together. Staff role checks, menu version changes, and external bill reconciliation belong in the backend domain services.

When Django is added, its model/migration state must be aligned with these SQL-owned tables before using Django migrations for later changes. Do not let Django generate a second initial schema over them.

## Tenant isolation (row-level security)

Every table except `schema_migration` has row-level security. Policies on business tables compare `tenant_id` with `app_tenant()`, which reads the `app.tenant_id` session variable the API sets after it has authenticated and authorized a request; with no variable set, queries return nothing. The API connects as `dinebridge_app`, which owns no tables and cannot bypass policies. Migrations and `manage.py` commands (except `runserver` and `run_outbox`) connect as the owner role, which is exempt.

Staff tables need more than a tenant. `staff_user` and `staff_membership` rows are visible to their own account (`app.staff_id`), or to a tenant only when a signed-in staff member is also set, so both `app.tenant_id` and `app.staff_id` are required; a guest's tenant-only context sees no staff rows and cannot create any (migration 011). Since migration 012 that staff member must also be an active member of the tenant (`app_staff_in_tenant()`) to read the tenant's accounts and memberships or to update memberships; a deactivated member or an account from another restaurant sees only its own rows. The two INSERT policies still accept any staff id next to the tenant, because a tenant's first owner is inserted before any membership exists; the database therefore does not by itself stop a context holding a non-member staff id from inserting a membership. `staff_session` rows are visible only to their own account.

Lookups that must happen before a tenant is known (QR token, access token, staff login, session, entity ID to tenant) go through `SECURITY DEFINER` functions defined in migration 008. `staff_session` holds hashed session tokens; `staff_credential_token` holds hashed one-time password links, has no policy and no table privileges for the app role, and is reachable only through those functions. Setting or changing a password marks every unused link of that account as used (`void_credential_tokens`, migration 012).

The outbox worker connects as a third role, `dinebridge_worker` (migration 013, created without a login; `db/set_app_password.py` enables it). It may `SELECT` from `domain_event` and `outbox_entry` and `UPDATE` four delivery columns of `outbox_entry` (`attempts`, `next_attempt_at`, `processed_at`, `last_error`), through three policies granted only to that role; it may also call `outbox_status()`. It has no rights on any other table and cannot bypass row-level security. It needs no tenant context because its policies do not use one. The API role gains nothing from those policies.

The app role also has no `UPDATE` or `DELETE` privilege on `audit_event`, `domain_event`, `line_progress_event` (migration 009) or `closure_record` (migration 011), and no access to `schema_migration`.

**Every migration that creates a table must enable row-level security and add a policy in the same file.** `tests/test_isolation.py::test_every_table_is_protected` fails otherwise.
