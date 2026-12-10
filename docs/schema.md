# Database schema

The source of truth is the ordered SQL migration set in `db/migrations/`. PostgreSQL currently contains 34 tables, including `schema_migration`. All business primary keys are UUIDs except `domain_event` and `line_progress_event`, whose bigint IDs support ordered replay/history. Prices and totals are integer paise; times are `timestamptz`.

## Ownership and branding

`tenant` is the client account and security boundary. A tenant owns `brand` rows; each brand owns `outlet` rows. `media_asset` holds tenant-owned object-storage references, and `outlet_brand_override` selectively replaces a brand's names, images, colors, and contact fields for one outlet. `domain_mapping` maps a verified hostname to a brand or outlet. The application will resolve outlet values first, then brand defaults. Asset content must be validated at upload and served from object storage with safe content headers.

`staff_user` is designed for a future custom Django auth user; `staff_membership` grants tenant-wide owner/manager roles or outlet-specific roles. The API must authorize membership before setting tenant context.

## Menu and outlet controls

`menu_category`, `menu_item`, `item_variant`, `modifier_group`, and `modifier_option` belong to a brand. `outlet_offering` and `outlet_modifier` supply outlet-level price, availability, and version information. Composite foreign keys ensure an outlet cannot reference another tenant's or brand's catalogue. Referenced menu rows should be archived through `active = false` rather than deleted.

## Visits, orders, and billing

`dining_table` stores the permanent QR token hash and next visit number. `dining_visit` groups orders; a partial unique index permits only one `PENDING`, `OPEN` or `CHECKOUT` visit per table (see "Service flow" below for the states). `browser_access` stores a hash of the browser capability and its expected visit generation. Composite foreign keys ensure a bound access belongs to that table and generation.

`orders` has a unique idempotency key per outlet and a request hash. Customer orders must reference access bound to the same visit. `order_line` stores immutable menu/price/estimate snapshots and current quantity buckets: queued, preparing, ready, served, cancelled. Their sum must equal the ordered quantity. `line_modifier` snapshots selected modifier names and prices. `line_progress_event` records state changes and requires a reason for cancellations. It is append-only.

`service_request` tracks waiter and bill calls: one active call per visit and kind (partial unique index `service_request_active_visit_uq` on `(visit_id, kind)` while not `RESOLVED`; until migration 017 it was one per phone). `closure_record` stores a unique external billing attestation for a visit. The existing POS remains authoritative for payment and invoices.

## Service flow (migrations 015 to 020)

**New columns and tables.**

| Where | Added | Migration |
| --- | --- | --- |
| `outlet` | `visit_gate` (`NONE`, `ACCEPT_FIRST_ORDER`, `STAFF_OPENS`). Rows that existed got `NONE`; the column default for later rows is `ACCEPT_FIRST_ORDER`. | 015 |
| `dining_visit` | States `PENDING` and `VOID`; `confirmed_at` (null while `PENDING`, back-filled from `started_at`), `confirmed_by_id` (the staff member who accepted or opened the table; null when a guest started the visit under `NONE`). | 015 |
| `floor_duty` (new) | One row per person per outlet, created the first time they go on duty and never deleted: `tenant_id`, `outlet_id`, `user_id`, `on_duty_until`, `updated_at`. On duty means `on_duty_until` is in the future. | 016 |
| `dining_table` | `waiter_id`: the table's section, the one waiter new calls and ready food at this table go to. References `floor_duty`. | 016 |
| `service_request` | State `ACKNOWLEDGED`; `reasons` (`WATER`, `CUTLERY`, `OTHER`), `note` (at most 120 characters), `assigned_to_id`, `assigned_by_id` (null when routed automatically or self-claimed), `assigned_at`, `acknowledged_at`, `acknowledged_name`. | 017 |
| `delivery_task` (new) | Who carries a visit's ready food: `visit_id`, `status` (`OPEN`, `ACKNOWLEDGED`, `DONE`, `CANCELLED`), `assigned_to_id`, `assigned_by_id`, `assigned_at`, `acknowledged_at`, `closed_at`, `closed_by_id`, `created_at`. At most one active task per visit (partial unique index). | 018 |
| `line_progress_event` | `reverses_id`, `UNIQUE (line_id, id)`, widened state CHECKs. | 019 |
| `browser_access` | Its two foreign keys to `dining_visit` gain `ON UPDATE CASCADE`. | 020 |

Migration 017 also deletes duplicate open calls (it keeps the oldest per visit and kind) and writes an `audit_event` row `service_request.duplicate_removed` for each; migration 018 gives `resolve_entity` the kind `delivery` and inserts an unassigned task for every active visit that has ready units. Migrations 019 and 020 set `lock_timeout = '5s'`, so on a busy database they fail and change nothing rather than queue behind a long transaction; run them again.

**Visit states.** A table holds at most one visit that is `PENDING`, `OPEN` or `CHECKOUT` (`services.ACTIVE_VISIT`). An order is held exactly when its visit is `PENDING`; there is no flag on `orders`.

| From | To | Trigger | Who |
| --- | --- | --- | --- |
| (none) | `OPEN` | A guest's first order or call under gate `NONE`; staff open the table; staff enter the table's first order | Guest; owner, manager, waiter |
| (none) | `PENDING` | A guest's first order under `ACCEPT_FIRST_ORDER`; a guest's first call under `ACCEPT_FIRST_ORDER` or `STAFF_OPENS` | Guest |
| `PENDING` | `OPEN` | Accept: `confirmed_at` and `confirmed_by_id` are set, the held orders reach the kitchen | Owner, manager, waiter |
| `PENDING` | `VOID` | Reject, with a reason: every held unit is cancelled in the ledger | Owner, manager, waiter |
| `OPEN` | `VOID` | Release a table with no live units (no orders, or every unit cancelled) | Owner, manager, waiter |
| `OPEN` | `CHECKOUT` | Start checkout | Owner, manager, cashier |
| `CHECKOUT` | `OPEN` | Cancel checkout | Owner, manager, cashier |
| `CHECKOUT` | `CLOSED` | Complete billing: writes the `closure_record` | Owner, manager, cashier |

`VOID` and `CLOSED` are final. Both set `closed_at`, advance `dining_table.next_visit_number` and revoke every `browser_access` of that table generation; a `VOID` visit has no `closure_record`, because it has no bill. A CHECK ties each state to its timestamps (`PENDING`: none of `confirmed_at`, `checkout_at`, `closed_at`; `OPEN`, `CHECKOUT`, `CLOSED`: `confirmed_at` set; `VOID`: `closed_at` set, `checkout_at` null). Moving a party changes `table_id` and `visit_number`, not the state, and is allowed only while `PENDING` or `OPEN`.

**Calls and deliveries.** Both tables carry the same assignment columns and the same rule: `OPEN` may have an assignee who has not answered; `ACKNOWLEDGED` needs an assignee and `acknowledged_at` (CHECKs on both tables); `(assigned_to_id IS NULL) = (assigned_at IS NULL)`. Assignees reference `floor_duty` through `(tenant_id, outlet_id, assigned_to_id)`, so a task can only be given to someone who has been on duty at that outlet; whether they are on duty now is checked by the API. `service_request.acknowledged_name` is what guests are told about the waiter who answered (the reduced first name described in [api.md](api.md)); it is stored on the row because a guest's database context cannot read `staff_user`, and it is cleared whenever the call returns to `OPEN`. A `delivery_task` has no contents of its own: what it stands for is the `ready_qty` of the visit's lines, kept in step by `api/dispatch.py::sync_delivery` in every transaction that moves units, so the quantity buckets stay the only record of where food is. A closed task (`DONE`, `CANCELLED`) has `closed_at` and `closed_by_id`.

**Undo on the append-only ledger.** `line_progress_event` is still insert-only for the API role. An undo is a new row whose `reverses_id` points at the row it takes back. The composite foreign key `(line_id, reverses_id)` → `(line_id, id)` means it can only point at an event of its own line; a partial unique index on `reverses_id` means an event is reversed at most once; the pair CHECK allows the backward pairs (`PREPARING → QUEUED`, `READY → PREPARING`, `SERVED → READY`) only with `reverses_id` and the forward pairs only without it; and a reversing row must have a reason ("Undo" for one's own move, the manager's reason otherwise). The service moves the same quantity back, clears `served_at` or `ready_at` on the line when the undo emptied what they recorded, and writes an `audit_event` `line.progress_undone` with the buckets before and after. A cancellation and an undo cannot be undone.

**Moving a visit: cascading foreign keys.** `browser_access` references its visit twice, through `(tenant_id, outlet_id, table_id, visit_id)` → `dining_visit(tenant_id, outlet_id, table_id, id)` and `(tenant_id, outlet_id, visit_id, expected_visit_number)` → `dining_visit(tenant_id, outlet_id, id, visit_number)`. Both are `ON UPDATE CASCADE ON DELETE RESTRICT` since migration 020. A move updates `dining_visit.table_id` and `visit_number` (to the target table's `next_visit_number`), and the database carries the new `table_id` and `expected_visit_number` to every access bound to the visit, so the guests keep their cookie. Before that update the service binds the accesses of the source table's generation that were not yet bound (phones that scanned but had not ordered or called), and afterwards it advances the source table's `next_visit_number`, so nothing is left on the old generation.

## Audit and event delivery

`audit_event` and `domain_event` are append-only. Every state change inserts a `domain_event` and an `outbox_entry` in its own transaction, after locking the outlet's `outlet_event_mutex` row (`api/services.py::append_event`), so event IDs are commit-ordered per outlet. A statement trigger on `outbox_entry` sends `NOTIFY dinebridge_outbox` (migration 013). The outbox worker (`python manage.py run_outbox`) claims pending entries in event order with `FOR UPDATE` (deliberately without `SKIP LOCKED`: skipping a locked row would publish an outlet's later events first), waiting at most 5 seconds for a locked row; it publishes each event to the Redis channel `outlet:{outlet_id}` and sets `processed_at`. A failed publish records `attempts`, `last_error` and a `next_attempt_at` 2 to 30 seconds ahead, and later events of that outlet wait behind it. One worker is active per database (an advisory lock); a second instance stands by. Delivery is at-least-once, so consumers deduplicate by event ID. `outbox_status()` returns the number of pending entries and the age of the oldest for `/readyz`. Migration 013 also marked every entry written before the worker existed as processed.

`outlet.kitchen_parallelism` and `outlet.avg_unit_minutes` (migration 014, both nullable) are the inputs of the ready-time estimate computed in `api/eta.py`; nothing about the estimate is stored.

## Invariants enforced later by transaction services

Database constraints establish ownership and shape, but several lifecycle rules require one transaction with row locks: a scan does not create a visit; a guest's first order or call does, or staff opening the table, in the state the outlet's `visit_gate` requires; checkout freezes orders; billing closure advances `next_visit_number` once and revokes access. Order placement must recheck prices, availability, modifier ownership and selection bounds under locks. Progress changes must update quantity buckets and insert `line_progress_event` together (`api/lines.py::apply_move`), and bring the visit's delivery task in step in the same transaction. Every change to a visit, its lines, calls or delivery task locks the `dining_table` row first (both rows in ascending ID order for a move), and re-reads the visit's `table_id` after locking, because a visit can change table. Staff role checks, menu version changes, and external bill reconciliation belong in the backend domain services.

When Django is added, its model/migration state must be aligned with these SQL-owned tables before using Django migrations for later changes. Do not let Django generate a second initial schema over them.

## Tenant isolation (row-level security)

Every table except `schema_migration` has row-level security. Policies on business tables compare `tenant_id` with `app_tenant()`, which reads the `app.tenant_id` session variable the API sets after it has authenticated and authorized a request; with no variable set, queries return nothing. The API connects as `dinebridge_app`, which owns no tables and cannot bypass policies. Migrations and `manage.py` commands (except `runserver` and `run_outbox`) connect as the owner role, which is exempt.

Staff tables need more than a tenant. `staff_user` and `staff_membership` rows are visible to their own account (`app.staff_id`), or to a tenant only when a signed-in staff member is also set, so both `app.tenant_id` and `app.staff_id` are required; a guest's tenant-only context sees no staff rows and cannot create any (migration 011). Since migration 012 that staff member must also be an active member of the tenant (`app_staff_in_tenant()`) to read the tenant's accounts and memberships or to update memberships; a deactivated member or an account from another restaurant sees only its own rows. The two INSERT policies still accept any staff id next to the tenant, because a tenant's first owner is inserted before any membership exists; the database therefore does not by itself stop a context holding a non-member staff id from inserting a membership. `staff_session` rows are visible only to their own account.

Lookups that must happen before a tenant is known (QR token, access token, staff login, session, entity ID to tenant) go through `SECURITY DEFINER` functions defined in migration 008. `staff_session` holds hashed session tokens; `staff_credential_token` holds hashed one-time password links, has no policy and no table privileges for the app role, and is reachable only through those functions. Setting or changing a password marks every unused link of that account as used (`void_credential_tokens`, migration 012).

Two tables of the service flow are stricter than the standard policy, because guests must never learn or change who is on the floor.

| Table | Policies | API role (`dinebridge_app`) privileges |
| --- | --- | --- |
| `delivery_task` | `staff_only`, for every command: `tenant_id = app_tenant() AND app_staff_in_tenant()`. A guest's tenant-only context can neither read nor write it. | `SELECT`, `INSERT`, `UPDATE`. No `DELETE`: tasks are closed, never deleted. |
| `floor_duty` | `tenant_read` (`SELECT`): the tenant alone, because a guest's call is routed to the table's waiter inside the guest's own transaction. The table holds user IDs and a timestamp, no names, and no guest route returns it. `staff_insert` and `staff_update`: the tenant and an active staff member of it (`app_staff_in_tenant()`). | `SELECT`, `INSERT`, `UPDATE`. No `DELETE`: tables and tasks reference the rows. |

Migration 008 grants the API role full DML on every table created later, so each of these migrations revokes `DELETE` itself; a later migration that creates a table must likewise take back what the API should not have. In tests, direct SQL on `delivery_task`, and writes to `floor_duty`, need both the tenant and a staff member in the context (`set_ctx(tenant_id, staff_id)`).

The outbox worker connects as a third role, `dinebridge_worker` (migration 013, created without a login; `db/set_app_password.py` enables it). It may `SELECT` from `domain_event` and `outbox_entry` and `UPDATE` four delivery columns of `outbox_entry` (`attempts`, `next_attempt_at`, `processed_at`, `last_error`), through three policies granted only to that role; it may also call `outbox_status()`. It has no rights on any other table and cannot bypass row-level security. It needs no tenant context because its policies do not use one. The API role gains nothing from those policies.

The app role also has no `UPDATE` or `DELETE` privilege on `audit_event`, `domain_event`, `line_progress_event` (migration 009) or `closure_record` (migration 011), and no access to `schema_migration`.

**Every migration that creates a table must enable row-level security and add a policy in the same file.** `tests/test_isolation.py::test_every_table_is_protected` fails otherwise.
