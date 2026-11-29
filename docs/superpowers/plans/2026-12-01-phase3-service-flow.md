# Phase 3 Service Flow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The product behaves like a restaurant floor: a guest who has only scanned calls a waiter with one tap and sees who is coming; every call and every batch of ready food has one responsible waiter or is visibly unassigned; an order from someone who is not in the restaurant never reaches the kitchen; everyone at a table sees the whole table's orders; kitchen, waiter and manager each get a screen built for their job; a mis-tap can be undone, staff can enter an order for a guest, and a party can be moved to another table.

**Architecture:** Three state machines land in the API before any screen uses them. A visit gains the states `PENDING` (started by a guest, not yet confirmed by staff; its orders are held) and `VOID`, controlled by a per-outlet `visit_gate` that existing outlets keep at `NONE`. A waiter call (`service_request`) and a new `delivery_task` share one lifecycle, `OPEN` → `ACKNOWLEDGED` → closed, written once in `api/dispatch.py`; who gets a new task follows table sections (`dining_table.waiter_id`) and a duty register (`floor_duty`). A delivery task has no contents of its own: it is "every ready unit of the visit", kept in step by one function called from every transaction that moves units. Undo is a new row in the append-only line ledger that points at the row it reverses. Events stay signals: every new event type is forwarded to staff as it is and to guests as `{id, type}` through an allow-list, and every screen refetches a snapshot. The staff portal keeps its shell and gains role-specific views under `frontend/src/staff/`; a committed Playwright suite covers what the API tests cannot see.

**Tech Stack:** Django 5.2 + DRF (raw SQL through `api/db.py`, no ORM models), PostgreSQL 18 (row-level security, partial unique indexes, composite foreign keys with `ON UPDATE CASCADE`), psycopg 3, Redis pub/sub, pytest + pytest-django, React 19 + Vite + TypeScript (strict), Playwright 1.65 (Chromium).

**Spec:** `docs/superpowers/specs/2026-11-30-phase3-service-flow-design.md` (revised on 2026-12-01 while this plan was written; its last section lists the revisions).

## Ground rules for this repository

- **Work on a branch:** `git switch phase2-realtime-ops && git switch -c phase3-service-flow` before Task 1. Commit after every task. The full suite must be green before each commit.
- **Stage by explicit path.** Every commit step lists its files. Never `git add -A` or `git add .`; other work may be in the tree.
- **Run Python through uv:** `uv run pytest`, `uv run python db/migrate.py`.
- **SQL migrations own the schema.** Add numbered files in `db/migrations/`; never run `makemigrations` or `migrate`. This plan uses **015 to 020**. Run `ls db/migrations` first: the newest file must be `014_kitchen_pace.sql`. If 015 is already taken, add the same offset to all six numbers everywhere in this plan (file names, the `schema_migration` insert inside each file, comments that name a migration, and the docs in Task 20).
- **Every new table gets row-level security, a policy and explicit REVOKEs in the same migration.** Migration 008 gives `dinebridge_app` full DML on every new table by default, so a new table must take back what the API should not have. This plan creates `floor_duty` (Task 4) and `delivery_task` (Task 7). Each must be added to `TENANT_TABLES` in `tests/test_isolation.py` and seeded in `_seed_every_tenant_table` in the same task; `test_every_table_is_protected` fails until the policy exists.
- **Tests need tenant context.** Tests connect as `dinebridge_app`. Any direct SQL in a test must be preceded by `set_ctx(tenant_id)` from `tests/factory.py` (and `set_ctx(tenant_id, staff_id)` for `staff_user`, `staff_membership`, `delivery_task` and for writing `floor_duty`), again after every client request, because the middleware clears the context.
- **Inside one test everything happens at the same instant.** A test runs in one transaction, so `now()` and every timestamp it writes are equal. Tests that need time to pass move a timestamp back with an `UPDATE` (`assigned_at`, `placed_at`, `on_duty_until`) or, for the append-only ledger, shrink the window in `settings.SERVICE_TIMINGS`. Never `time.sleep`.
- **Tests that commit.** Concurrency tests (Task 11) use real connections on real threads: mark them `django_db(transaction=True)`, take the `committed` fixture, use a restaurant with a unique slug, and give every thread its own `set_ctx` and `connections.close_all()`.
- **Stream tests** open a stream with `HTTP_ACCEPT="text/event-stream"` (the `sse()` helper in `tests/test_stream_routes.py`) and close an unread one with its `close(response)` helper. Async code is driven with `asgiref.sync.async_to_sync`; do not add `pytest-asyncio`.
- **Management commands and migrations on the Compose stack run through `ops`:** `docker compose run --rm ops python db/migrate.py`, `docker compose run --rm ops python manage.py <command>`. The `api` container has no owner credentials.
- **Local services:** `docker compose up -d db redis` must be running for pytest. `.env` supplies `POSTGRES_*`. Never print `.env` values. **Never point anything at port 6379 on this machine** (it belongs to an unrelated Redis): use `REDIS_PORT` from `.env`, e.g. `TEST_REDIS_URL=redis://127.0.0.1:$REDIS_PORT/15`.
- **Money is integer paise; `audit_event`, `domain_event`, `line_progress_event` are append-only**, and the API role cannot update or delete them. Undo (Task 8) inserts; it never updates the ledger.
- **Lock order, for every state change:** the `dining_table` row first (two rows in ascending `id` for a move), then `browser_access` or `dining_visit`, then `order_line` and `orders` rows, then the `service_request` or `delivery_task` row, and `append_event` (which locks `outlet_event_mutex`) last. Collect events in a list and append them at the end with `services.emit`.
- **Long JSX lines.** `frontend/src/App.tsx` and `StaffApp.tsx` contain lines several thousand characters long. Every frontend edit below names a string that occurs exactly once in the file at that point of the plan, or the start of a line that must be replaced whole (keep that line's leading spaces; a multi-line replacement gets the same indentation on every line). Do not reformat those files.

## What was checked while writing this plan, and what was not

- **Checked by execution.** Every migration file and every SQL string in the Python code and tests of this plan was parsed with PostgreSQL's own parser (libpg_query, through `pglast`). The statements that touch only existing columns were run through `EXPLAIN` on the development database (the duplicate-request clean-up of migration 017, the back-fill query of migration 018, the foreign-key rewrite of migration 020, and ten queries of the services). Constraint and index names that the migrations drop were read from the catalog. All Python in the plan was compiled and linted (`pyflakes`), including each intermediate version of the modules that grow over several tasks. Every frontend edit was applied, task by task, to a copy of `frontend/src`, with `tsc --noEmit` passing after each of Tasks 13 to 19 and `vite build` passing at the end; every anchor matched exactly once. The Playwright files were type-checked against Playwright 1.65.1.
- **Not executed.** `pytest` and the Playwright suite were not run: the migrations have not been applied to any database and the screens did not exist. Steps whose first real proof is the run in that step are marked **Unverified:** with what to look for. Treat the first red run of each new test file as information about either the test or the code, read the failure, and fix whichever is wrong; do not weaken an assertion to get to green.

## File structure

| File | Responsibility |
|---|---|
| `db/migrations/015_visit_gate_and_states.sql` | `outlet.visit_gate`; `dining_visit` states `PENDING` and `VOID`, `confirmed_at`, `confirmed_by_id` |
| `db/migrations/016_floor_duty_and_sections.sql` | `floor_duty` with policies and REVOKE; `dining_table.waiter_id` |
| `db/migrations/017_service_request_dispatch.sql` | Duplicate clean-up; assignment, acknowledgement, reasons and note on `service_request`; one active call per visit and kind |
| `db/migrations/018_delivery_task.sql` | `delivery_task` with policy and REVOKE; `resolve_entity` gains `delivery`; tasks for food already at the pass |
| `db/migrations/019_line_progress_undo.sql` | `reverses_id` and the widened CHECKs on `line_progress_event` |
| `db/migrations/020_visit_move_cascades.sql` | `ON UPDATE CASCADE` on the two `browser_access` → `dining_visit` foreign keys |
| `db/tests/001_integrity.sql` | (modify) pending-visit and undo cases |
| `api/lines.py` | `COLUMN`, `FORWARD`, `buckets`, `apply_move`, `progress_event`, `see_order` |
| `api/services.py` | (modify) `ACTIVE_VISIT`, `TABLE_FOR_UPDATE`, `emit`, `active_visit`, `start_visit`, `serving`, `locked_access`, `bind_access`, `_validate_lines`, `_insert_order`, `place_order`, `place_staff_order`, `guest_visit`, `guest_orders`, `guest_order`, `table_snapshot` |
| `api/staff.py` | (modify) `locked_visit`, `_require_serving`, `tables_snapshot`, `kitchen_queue`, `progress_line`, `progress_order`, `undo_line`, `resolve_request` |
| `api/visits.py` | `open_table`, `accept_visit`, `void_visit`, `move_visit` |
| `api/dispatch.py` | `Kind`, `KINDS`, duty (`on_duty`, `route`, `go_on_duty`, `go_off_duty`, `end_duty_without_role`, `off_duty_everywhere`, `duty_snapshot`, `set_table_waiter`), `request_service`, `assign`, `claim`, `release`, `resolve_request`, `sync_delivery`, `serve_delivery`, `tasks_snapshot` |
| `api/floor_views.py` | The new staff routes |
| `api/views.py`, `api/admin_views.py`, `api/team.py`, `api/catalog.py`, `api/eta.py`, `api/streams.py`, `api/serializers.py`, `api/security/limits.py`, `api/security/policy.py` | (modify) guest table routes, gate setting, duty hooks, `released_at`, guest allow-list, inputs, `STAFF_ORDER`, `LABELS` |
| `api/management/commands/seed_e2e_tenant.py` | A throwaway restaurant for one Playwright spec file |
| `dinebridge/settings.py`, `dinebridge/urls.py` | (modify) `SERVICE_TIMINGS`; 18 routes |
| `tests/factory.py` | (modify) gate, table, staff, duty and event helpers |
| `tests/test_lines.py`, `test_visit_gate.py`, `test_visits.py`, `test_duty.py`, `test_calls.py`, `test_table_view.py`, `test_delivery.py`, `test_undo.py`, `test_staff_orders.py`, `test_move.py`, `test_service_concurrency.py` | New suites |
| `tests/test_isolation.py`, `tests/test_route_isolation.py` | (modify) two new tables; `PUT`; `delivery_id`; the route count |
| `frontend/e2e/` (`package.json`, `playwright.config.ts`, `tsconfig.json`, `.gitignore`, `README.md`, `support/world.ts`, `specs/*.spec.ts`) | The Playwright suite |
| `frontend/src/MenuBrowser.tsx` | The menu list, item sheet and basket sheet, shared by guests and staff order entry |
| `frontend/src/CallWaiter.tsx`, `TableOrders.tsx`, `guest-table.css` | The guest's call button and status pill; "Your table" |
| `frontend/src/staff/types.ts`, `time.ts`, `roles.ts`, `useTaskAlert.ts` | Shared shapes, the server clock, role-to-view rules, the task alert |
| `frontend/src/staff/KitchenView.tsx`, `WaiterView.tsx`, `FloorView.tsx`, `TaskCard.tsx`, `TableSheet.tsx`, `StaffOrder.tsx`, `GateSetting.tsx`, `NoAccess.tsx`, `floor.css` | The role-specific screens and their parts |
| `frontend/src/App.tsx`, `StaffApp.tsx`, `DiningTables.tsx`, `api.ts`, `types.ts` | (modify) |
| `README.md`, `docs/api.md`, `docs/schema.md`, `docs/deployment.md`, `.claude/napkin.md` | (modify) documentation and the upgrade procedure |

Names used across tasks (do not rename):

- A **task** is a call (`service_request`) or a delivery (`delivery_task`). `dispatch.KINDS` has the keys `"request"` and `"delivery"`; the URL parameter of a delivery route is `delivery_id`; in the frontend the two kinds are `'call'` and `'delivery'`.
- `services.ACTIVE_VISIT = ["PENDING", "OPEN", "CHECKOUT"]`: the states in which a visit occupies its table. An order is **held** exactly when its visit is `PENDING`.
- Events are `(event_type, payload)` pairs; `services.emit(tenant_id, outlet_id, events, visit_id)` appends a list of them last in the transaction.
- `settings.SERVICE_TIMINGS` holds every timing of this phase. Tests override it with pytest-django's `settings` fixture.
- Role sets: `policy.MANAGERS` (owner, manager), `floor_views.FLOOR` (owner, manager, waiter), `dispatch.DUTY_ROLES` (the same three), `dispatch.DESK_ROLES` (owner, manager, cashier), `staff.KITCHEN_MOVES`, `staff.SERVING_MOVES`.
- Frontend: `Act` (`staff/types.ts`) is the function the shell hands every service screen to run one request; `View` is `'floor' | 'kitchen' | 'waiter' | 'tables' | 'menu' | 'settings' | 'account'`.

Every task ends with the whole API suite green (`uv run pytest -q`), and from Task 12 on with `cd frontend && npm run build` green too. The count of staff route and method combinations asserted by `tests/test_route_isolation.py` changes in the tasks that add routes: 40 → 43 (Task 3) → 46 (Task 4) → 50 (Task 5) → 54 (Task 7) → 56 (Task 8) → 57 (Task 9) → 58 (Task 10).

---

### Task 1: One primitive for moving units of a line

A refactor with no change in behaviour. Today `staff.progress_line` updates the buckets, writes the ledger row and the audit row inline. Rejecting a table (Task 3), "Served" on a delivery (Task 7), the kitchen's ticket button and undo (Task 8) all need the same three writes, so they move to `api/lines.py` first. Two more things that later tasks rely on land here: `services.emit`, and a guard in every function that looks a visit's table up before locking it (a visit can change table from Task 10 on).

**Files:**
- Create: `api/lines.py`, `tests/test_lines.py`
- Modify: `api/services.py`, `api/staff.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_lines.py`:

```python
"""api/lines.py: one move of units between the buckets of an order line."""
import pytest
from django.db import transaction
from django.test import Client

from api import lines
from api.db import all_rows, one
from api.errors import DomainError
from tests.factory import scan_and_order, set_ctx


def locked(line_id):
    return one("SELECT * FROM order_line WHERE id = %s FOR UPDATE", [line_id])


def test_a_move_updates_the_buckets_and_writes_one_ledger_row_and_one_audit_row(alpha):
    line_id = scan_and_order(Client(), alpha)["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with transaction.atomic():
        assert lines.apply_move(locked(line_id), alpha.owner_id, "QUEUED", "PREPARING", 1) == 2
    assert lines.buckets(locked(line_id)) == {"queued_qty": 1, "preparing_qty": 1, "ready_qty": 0,
                                              "served_qty": 0, "cancelled_qty": 0}
    ledger = all_rows("""SELECT from_state, to_state, quantity, line_revision, actor_id, reason
                         FROM line_progress_event WHERE line_id = %s""", [line_id])
    assert ledger == [{"from_state": "QUEUED", "to_state": "PREPARING", "quantity": 1, "line_revision": 2,
                       "actor_id": alpha.owner_id, "reason": None}]
    audit = one("SELECT action, before_state, after_state FROM audit_event WHERE entity_type = 'order_line'")
    assert audit == {"action": "line.progress", "before_state": {"revision": 1},
                     "after_state": {"revision": 2, "to_state": "PREPARING", "quantity": 1}}


def test_a_move_of_more_units_than_the_bucket_holds_is_refused_and_changes_nothing(alpha):
    line_id = scan_and_order(Client(), alpha)["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DomainError) as caught, transaction.atomic():
        lines.apply_move(locked(line_id), alpha.owner_id, "QUEUED", "PREPARING", 3)
    assert caught.value.code == "INVALID_PROGRESS"
    assert locked(line_id)["revision"] == 1
    assert one("SELECT count(*) AS n FROM line_progress_event WHERE line_id = %s", [line_id])["n"] == 0


def test_ready_and_served_times_are_recorded_the_first_time_only(alpha):
    line_id = scan_and_order(Client(), alpha)["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with transaction.atomic():
        lines.apply_move(locked(line_id), alpha.owner_id, "QUEUED", "PREPARING", 2)
        assert locked(line_id)["ready_at"] is None
        lines.apply_move(locked(line_id), alpha.owner_id, "PREPARING", "READY", 1)
        first = locked(line_id)
        assert first["ready_at"] is not None and first["served_at"] is None
        lines.apply_move(locked(line_id), alpha.owner_id, "READY", "SERVED", 1)
        lines.apply_move(locked(line_id), alpha.owner_id, "PREPARING", "READY", 1)
        row = locked(line_id)
    assert row["ready_at"] == first["ready_at"] and row["served_at"] is not None and row["revision"] == 5


def test_the_event_for_a_move_names_the_line_state_and_quantity():
    assert lines.progress_event("line-id", "READY", 2) == (
        "line.progress", {"line_id": "line-id", "to_state": "READY", "quantity": 2})
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_lines.py -q`
Expected: collection error, `ImportError: cannot import name 'lines' from 'api'`.

- [ ] **Step 3: Write `api/lines.py`**

`reverses_id` is the undo of Task 8. It is part of the function from the start so that the function is written once; nothing passes it before migration 019 exists, and the column is only named in the `INSERT` when it is given.

```python
"""Moving units of an order line between its quantity buckets, and recording each move.

The five buckets of an order_line (queued, preparing, ready, served, cancelled) always add up to
its quantity. Every move is one UPDATE of the line, one append-only line_progress_event row and
one audit row. Callers hold the table and line locks, check who may do what, and append the events.
"""
from api.db import execute, one
from api.errors import DomainError
from api.services import audit

COLUMN = {"QUEUED": "queued_qty", "PREPARING": "preparing_qty", "READY": "ready_qty",
          "SERVED": "served_qty", "CANCELLED": "cancelled_qty"}
# The state a forward move comes from.
FORWARD = {"PREPARING": "QUEUED", "READY": "PREPARING", "SERVED": "READY"}


def buckets(line):
    return {column: line[column] for column in COLUMN.values()}


def apply_move(line, actor_id, from_state, to_state, quantity, reason=None, reverses_id=None):
    """Move quantity units of a locked order_line row (SELECT * ... FOR UPDATE) from one bucket to
    another. reverses_id: the line_progress_event this move undoes. Returns the line's new revision."""
    from_col, to_col = COLUMN[from_state], COLUMN[to_state]
    if line[from_col] < quantity:
        raise DomainError("INVALID_PROGRESS", "Not enough units in the source state.", 409)
    after = buckets(line)
    after[from_col] -= quantity
    after[to_col] += quantity
    undo = reverses_id is not None
    revision = line["revision"] + 1
    # Column names come only from COLUMN above. An undo takes back a timestamp it emptied.
    execute(
        f"""UPDATE order_line SET {from_col} = {from_col} - %s, {to_col} = {to_col} + %s,
                revision = revision + 1,
                ready_at = CASE WHEN %s THEN now() WHEN %s THEN NULL ELSE ready_at END,
                served_at = CASE WHEN %s THEN now() WHEN %s THEN NULL ELSE served_at END,
                updated_at = now() WHERE id = %s""",
        [quantity, quantity,
         to_state == "READY" and line["ready_at"] is None, undo and after["ready_qty"] + after["served_qty"] == 0,
         to_state == "SERVED" and line["served_at"] is None, undo and after["served_qty"] == 0,
         line["id"]],
    )
    columns = ["tenant_id", "outlet_id", "line_id", "from_state", "to_state", "quantity",
               "line_revision", "actor_id", "reason"]
    values = [line["tenant_id"], line["outlet_id"], line["id"], from_state, to_state, quantity,
              revision, actor_id, reason or None]
    if undo:  # the column exists from migration 019
        columns.append("reverses_id")
        values.append(reverses_id)
    execute(f"INSERT INTO line_progress_event({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})",
            values)
    before_state = {"revision": line["revision"]}
    after_state = {"revision": revision, "to_state": to_state, "quantity": quantity}
    if undo:
        before_state.update(buckets(line))
        after_state.update(after)
    audit(line["tenant_id"], line["outlet_id"], actor_id, "line.progress_undone" if undo else "line.progress",
          "order_line", line["id"], reason=reason or None, before=before_state, after=after_state)
    return revision


def progress_event(line_id, to_state, quantity):
    return "line.progress", {"line_id": str(line_id), "to_state": to_state, "quantity": quantity}


def see_order(order_id, actor_id):
    """Lock the order and, unless it already is, mark it seen by actor_id. Call inside a transaction."""
    order = one("SELECT id, tenant_id, outlet_id, visit_id, seen_at FROM orders WHERE id = %s FOR UPDATE", [order_id])
    if order and order["seen_at"] is None:
        execute("UPDATE orders SET seen_at = now(), seen_by_id = %s WHERE id = %s", [actor_id, order_id])
        audit(order["tenant_id"], order["outlet_id"], actor_id, "order.seen", "order", order_id)
    return order
```

- [ ] **Step 4: Add `emit` to `api/services.py`**

Directly above `def audit(` add:

```python
def emit(tenant_id, outlet_id, events, visit_id=None):
    """Append several (event_type, payload) pairs in order. Last in the transaction, like append_event."""
    for event_type, payload in events:
        append_event(tenant_id, outlet_id, event_type, payload, visit_id)
```

- [ ] **Step 5: Use it in `api/staff.py`**

Replace the import block at the top of the file with:

```python
from django.db import transaction

from api import eta, lines
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.services import append_event, audit, emit
```

Delete the functions `_locked_visit`, `_see`, `mark_seen` and `progress_line`. Leave `tables_snapshot`, `kitchen_queue` and everything from `start_checkout` down where they are. Add this in place of the deleted functions (`locked_visit` first, the rest after `kitchen_queue`):

```python
def locked_visit(visit_id):
    """Lock the visit's table row, then the visit. Returns (target, table, visit)."""
    target = one("SELECT tenant_id, outlet_id, table_id FROM dining_visit WHERE id = %s", [visit_id])
    if not target:
        raise DomainError("VISIT_NOT_FOUND", "Visit not found.", 404)
    table = one("SELECT id, next_visit_number FROM dining_table WHERE id = %s FOR UPDATE", [target["table_id"]])
    visit = one("SELECT * FROM dining_visit WHERE id = %s FOR UPDATE", [visit_id])
    if visit["table_id"] != target["table_id"]:
        # The visit moved to another table between the unlocked read and the lock.
        raise DomainError("REVISION_CONFLICT", "This visit has just moved to another table. Refresh and try again.", 409)
    return target, table, visit


def _require_serving(status):
    if status == "CLOSED":
        raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)


def mark_seen(order_id, actor_id):
    with transaction.atomic():
        order = lines.see_order(order_id, actor_id)
        if not order:
            raise DomainError("ORDER_NOT_FOUND", "Order not found.", 404)
        return order["outlet_id"]


def _line_target(line_id):
    target = one(
        """SELECT ol.tenant_id, ol.outlet_id, ol.order_id, o.visit_id, dv.table_id
           FROM order_line ol JOIN orders o ON o.id = ol.order_id
           JOIN dining_visit dv ON dv.id = o.visit_id WHERE ol.id = %s""",
        [line_id],
    )
    if not target:
        raise DomainError("LINE_NOT_FOUND", "Order line not found.", 404)
    return target


def _lock_table_of(target):
    """The table row first: every change to a visit's lines takes that lock. Then the visit's state."""
    one("SELECT id FROM dining_table WHERE id = %s FOR UPDATE", [target["table_id"]])
    visit = one("SELECT status, table_id FROM dining_visit WHERE id = %s", [target["visit_id"]])
    if visit["table_id"] != target["table_id"]:
        raise DomainError("REVISION_CONFLICT", "This visit has just moved to another table. Refresh and try again.", 409)
    _require_serving(visit["status"])


def _locked_line(line_id, expected_revision):
    line = one("SELECT * FROM order_line WHERE id = %s FOR UPDATE", [line_id])
    if line["revision"] != expected_revision:
        raise DomainError("REVISION_CONFLICT", "Refresh the line and try again.", 409, {"revision": line["revision"]})
    return line


def _line_buckets(line_id):
    return one("""SELECT queued_qty, preparing_qty, ready_qty, served_qty, cancelled_qty, revision
                  FROM order_line WHERE id = %s""", [line_id])


def progress_line(line_id, actor_id, to_state, quantity, expected_revision, reason, from_state=None):
    target = _line_target(line_id)
    with transaction.atomic():
        _lock_table_of(target)
        line = _locked_line(line_id, expected_revision)
        if to_state == "CANCELLED":
            if not (reason or "").strip():
                raise DomainError("REASON_REQUIRED", "Cancellation requires a reason.", 422)
            if from_state not in {"QUEUED", "PREPARING", "READY"}:
                raise DomainError("INVALID_PROGRESS", "Choose the state to cancel from.", 422)
            source = from_state
        else:
            source = lines.FORWARD[to_state]
        lines.apply_move(line, actor_id, source, to_state, quantity, reason)
        if to_state != "CANCELLED":
            # Staff who cook or serve an order have seen it, whether or not anyone acknowledged it.
            # Table, then line, then order: mark_seen takes the order lock alone, so no cycle.
            lines.see_order(target["order_id"], actor_id)
        emit(target["tenant_id"], target["outlet_id"], [lines.progress_event(line_id, to_state, quantity)], target["visit_id"])
    return _line_buckets(line_id)
```

Then rename the three remaining calls: in `start_checkout`, `cancel_checkout` and `complete_billing`, replace `_locked_visit(visit_id)` with `locked_visit(visit_id)`.

What changed, for the reviewer: the bucket update, ledger insert and audit row are now `lines.apply_move`; `_see` is `lines.see_order`; the event goes through `emit`; `locked_visit` and `_lock_table_of` refuse with `REVISION_CONFLICT` when the visit's table changed between the unlocked read and the lock (it cannot yet). The order is now "move, then mark seen" instead of "check quantity, mark seen, move": both run in one transaction, so a refused move still changes nothing.

- [ ] **Step 6: Run**

Run: `uv run pytest tests/test_lines.py -q`
Expected: `4 passed`.

Run: `uv run pytest -q`
Expected: every test passes. `tests/test_smoke_flow.py::test_progressing_a_line_marks_its_order_seen` and `tests/test_eta.py` exercise the refactored path. **Unverified:** this plan's Python was compiled and linted but not run; if a phase 2 test fails here, the refactor changed behaviour and must be fixed, not the test.

- [ ] **Step 7: Commit**

```bash
git add api/lines.py api/services.py api/staff.py tests/test_lines.py
git commit -m "refactor(lines): one primitive for moving units of an order line"
```

---

### Task 2: Visit gate and the PENDING state

After this task an outlet whose `visit_gate` is `ACCEPT_FIRST_ORDER` holds a table's first order in a `PENDING` visit that the kitchen cannot see, and one set to `STAFF_OPENS` refuses it. Nothing can accept or reject a pending visit until Task 3, and nothing changes for existing outlets: the migration leaves them at `NONE`, and only a manager can switch the gate (on the existing ordering route, from this task on). Outlets created after the migration default to `ACCEPT_FIRST_ORDER`, so do not create one in a deployed system between this task and the next.

**Files:**
- Create: `db/migrations/015_visit_gate_and_states.sql`, `tests/test_visit_gate.py`
- Modify: `api/services.py`, `api/staff.py`, `api/eta.py`, `api/admin_views.py`, `api/catalog.py`, `api/serializers.py`, `dinebridge/settings.py`, `tests/factory.py`, `db/tests/001_integrity.sql`

- [ ] **Step 1: Test helpers for the whole phase**

Replace `tests/factory.py` with the version below. `make_outlet_row` now writes `visit_gate = 'NONE'` explicitly, so the phase 1 and 2 suites keep their meaning; the other additions (`set_gate`, `make_table`, `put`, `scan`, `order_body`, `staff_client`, `member`, `go_on_duty`, `event_types`, and `full_name` on `make_staff`) are used by this and the following tasks. Existing helpers keep their signatures.

```python
"""Seed helpers. Every helper sets the tenant context it needs (required once RLS is on)."""
import hashlib
import json
import uuid
from dataclasses import dataclass

from django.contrib.auth.hashers import make_password

from api.db import all_rows, execute, one

PASSWORD = "correct-horse-battery"


def set_ctx(tenant_id=None, staff_id=None):
    execute("SELECT set_config('app.tenant_id', %s, false), set_config('app.staff_id', %s, false)",
            [str(tenant_id or ""), str(staff_id or "")])


@dataclass
class Restaurant:
    tenant_id: uuid.UUID
    brand_id: uuid.UUID
    outlet_id: uuid.UUID
    category_id: uuid.UUID
    item_id: uuid.UUID
    variant_id: uuid.UUID
    offering_id: uuid.UUID
    table_id: uuid.UUID
    qr_raw: str
    owner_id: uuid.UUID
    owner_email: str


def make_restaurant(slug="alpha", display_name="Smoke Kitchen"):
    tenant_id, owner_id = uuid.uuid4(), uuid.uuid4()
    set_ctx(tenant_id, owner_id)
    execute("INSERT INTO tenant(id, slug, legal_name) VALUES (%s, %s, %s)", [tenant_id, slug, f"{slug} foods"])
    brand = one("INSERT INTO brand(tenant_id, slug, display_name) VALUES (%s, %s, %s) RETURNING id",
                [tenant_id, slug, display_name])
    outlet_id = make_outlet_row(tenant_id, brand["id"], "one")
    category = one("INSERT INTO menu_category(tenant_id, brand_id, name) VALUES (%s, %s, 'Mains') RETURNING id",
                   [tenant_id, brand["id"]])
    item = one("""INSERT INTO menu_item(tenant_id, brand_id, category_id, name)
                  VALUES (%s, %s, %s, 'Biryani') RETURNING id""", [tenant_id, brand["id"], category["id"]])
    variant = one("""INSERT INTO item_variant(tenant_id, brand_id, item_id, name)
                     VALUES (%s, %s, %s, 'Regular') RETURNING id""", [tenant_id, brand["id"], item["id"]])
    offering = one("""INSERT INTO outlet_offering(tenant_id, brand_id, outlet_id, variant_id,
                                                  price_paise, estimate_max_minutes)
                      VALUES (%s, %s, %s, %s, 29900, 30) RETURNING id""",
                   [tenant_id, brand["id"], outlet_id, variant["id"]])
    qr_raw = f"{slug}-qr-token-with-enough-entropy-for-test"
    table = one("""INSERT INTO dining_table(tenant_id, outlet_id, label, qr_token_hash)
                   VALUES (%s, %s, 'T1', %s) RETURNING id""",
                [tenant_id, outlet_id, hashlib.sha256(qr_raw.encode()).digest()])
    owner_email = f"owner@{slug}.invalid"
    execute("INSERT INTO staff_user(id, email, password, full_name) VALUES (%s, %s, %s, %s)",
            [owner_id, owner_email, make_password(PASSWORD), f"{slug} owner"])
    execute("INSERT INTO staff_membership(user_id, tenant_id, role) VALUES (%s, %s, 'OWNER')", [owner_id, tenant_id])
    return Restaurant(tenant_id, brand["id"], outlet_id, category["id"], item["id"], variant["id"],
                      offering["id"], table["id"], qr_raw, owner_id, owner_email)


def make_outlet_row(tenant_id, brand_id, slug, visit_gate="NONE"):
    """NONE unless a test asks otherwise, so the phase 1 and 2 suites keep their meaning: the
    database default for new outlets is ACCEPT_FIRST_ORDER."""
    return one("""INSERT INTO outlet(tenant_id, brand_id, slug, name, ordering_enabled, visit_gate)
                  VALUES (%s, %s, %s, %s, true, %s) RETURNING id""",
               [tenant_id, brand_id, slug, slug.title(), visit_gate])["id"]


def set_gate(restaurant, gate):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    execute("UPDATE outlet SET visit_gate = %s WHERE id = %s", [gate, restaurant.outlet_id])


def make_table(restaurant, label):
    """Another table of the restaurant's outlet. Returns (table_id, qr_raw)."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    qr_raw = f"{label}-{uuid.uuid4().hex}-qr-token-for-test"
    table = one("""INSERT INTO dining_table(tenant_id, outlet_id, label, qr_token_hash)
                   VALUES (%s, %s, %s, %s) RETURNING id""",
                [restaurant.tenant_id, restaurant.outlet_id, label, hashlib.sha256(qr_raw.encode()).digest()])
    return table["id"], qr_raw


def make_staff(restaurant, role, email, password=PASSWORD, full_name=None):
    """Outlet-scoped member, except OWNER which is tenant-wide. Returns (user_id, membership_id)."""
    user_id = uuid.uuid4()
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    execute("INSERT INTO staff_user(id, email, password, full_name) VALUES (%s, %s, %s, %s)",
            [user_id, email, make_password(password), full_name or email.split("@")[0]])
    membership = one("""INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role)
                        VALUES (%s, %s, %s, %s) RETURNING id""",
                     [user_id, restaurant.tenant_id,
                      None if role == "OWNER" else restaurant.outlet_id, role])
    return user_id, membership["id"]


def post(client, path, body, csrf="", **headers):
    return client.post(path, data=json.dumps(body), content_type="application/json",
                       HTTP_X_CSRFTOKEN=csrf, **headers)


def patch(client, path, body, csrf=""):
    return client.patch(path, data=json.dumps(body), content_type="application/json",
                        HTTP_X_CSRFTOKEN=csrf)


def put(client, path, body, csrf=""):
    return client.put(path, data=json.dumps(body), content_type="application/json",
                      HTTP_X_CSRFTOKEN=csrf)


def login(client, email, password=PASSWORD):
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    response = post(client, "/api/v1/staff/login", {"email": email, "password": password}, csrf)
    assert response.status_code == 200, response.content
    return csrf


def scan(client, restaurant, qr_raw=None):
    """Scan a table QR (the restaurant's first table unless qr_raw is given). Returns the CSRF token."""
    assert client.get(f"/q/{qr_raw or restaurant.qr_raw}").status_code == 302
    return client.get("/api/v1/csrf").json()["csrf_token"]


def order_body(restaurant, quantity=2, notes="Mild"):
    return {"lines": [{"offering_id": str(restaurant.offering_id), "quantity": quantity, "expected_version": 1,
                       "expected_price_paise": 29900, "option_ids": [], "notes": notes}]}


def scan_and_order(client, restaurant, key="order-key-one", qr_raw=None):
    csrf = scan(client, restaurant, qr_raw)
    response = post(client, "/api/v1/orders", order_body(restaurant), csrf, HTTP_IDEMPOTENCY_KEY=key)
    assert response.status_code == 201, response.content
    return response.json()


def staff_client(email):
    """A signed-in staff browser. It does not enforce CSRF, so requests need no token."""
    from django.test import Client
    client = Client()
    login(client, email)
    return client


def member(restaurant, role, name):
    """A member called name ("ravi" becomes "Ravi Tester") with a signed-in browser.
    Returns (user_id, client)."""
    email = f"{name}@{restaurant.owner_email.split('@')[1]}"
    user_id, _ = make_staff(restaurant, role, email, full_name=f"{name.title()} Tester")
    return user_id, staff_client(email)


def go_on_duty(client, restaurant):
    response = put(client, f"/api/v1/staff/outlets/{restaurant.outlet_id}/duty", {"on_duty": True})
    assert response.status_code == 200, response.content


def event_types(restaurant):
    """Every event type of the restaurant's outlet, oldest first."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return [row["event_type"] for row in all_rows(
        "SELECT event_type FROM domain_event WHERE outlet_id = %s ORDER BY id", [restaurant.outlet_id])]
```

- [ ] **Step 2: Write the failing tests**

`tests/test_visit_gate.py`:

```python
"""How a visit starts: outlet.visit_gate, the PENDING state and held orders."""
import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import eta, staff
from api.db import all_rows, execute, one
from api.errors import DomainError
from tests.factory import (event_types, login, make_staff, order_body, patch, post, scan, scan_and_order,
                           set_ctx, set_gate, staff_client)


def visit_of(restaurant):
    """The newest visit of the restaurant's first table."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return one("""SELECT id, status, confirmed_at, confirmed_by_id FROM dining_visit
                  WHERE table_id = %s ORDER BY visit_number DESC LIMIT 1""", [restaurant.table_id])


def test_existing_outlets_keep_no_gate_and_new_ones_hold_the_first_order(alpha):
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT visit_gate FROM outlet WHERE id = %s", [alpha.outlet_id])["visit_gate"] == "NONE"
    created = one("""INSERT INTO outlet(tenant_id, brand_id, slug, name)
                     VALUES (%s, %s, 'new', 'New') RETURNING visit_gate""", [alpha.tenant_id, alpha.brand_id])
    assert created["visit_gate"] == "ACCEPT_FIRST_ORDER"


def test_without_a_gate_the_first_order_opens_the_visit_and_reaches_the_kitchen(alpha):
    order = scan_and_order(Client(), alpha)
    assert order["held"] is False and order["expected_ready_at"] is not None
    visit = visit_of(alpha)
    assert visit["status"] == "OPEN" and visit["confirmed_at"] is not None and visit["confirmed_by_id"] is None
    assert len(staff.kitchen_queue(alpha.outlet_id)) == 1
    assert event_types(alpha) == ["order.placed"]


def test_accept_first_order_holds_the_order_until_staff_confirm_the_table(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    order = scan_and_order(Client(), alpha)
    assert order["held"] is True and order["expected_ready_at"] is None
    visit = visit_of(alpha)
    assert visit["status"] == "PENDING" and visit["confirmed_at"] is None
    assert staff.kitchen_queue(alpha.outlet_id) == []
    assert eta.line_estimates(alpha.outlet_id) == {}
    assert event_types(alpha) == ["visit.pending", "order.held"]
    table = staff.tables_snapshot(alpha.outlet_id)["tables"][0]
    assert table["status"] == "PENDING" and table["unseen_orders"] == 0


def test_a_pending_table_may_send_five_orders_and_no_more(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    guest = Client()
    csrf = scan(guest, alpha)
    for index in range(5):
        held = post(guest, "/api/v1/orders", order_body(alpha), csrf, HTTP_IDEMPOTENCY_KEY=f"held-order-{index}")
        assert held.status_code == 201 and held.json()["held"] is True, held.content
    refused = post(guest, "/api/v1/orders", order_body(alpha), csrf, HTTP_IDEMPOTENCY_KEY="held-order-5")
    assert refused.status_code == 409 and refused.json()["code"] == "TOO_MANY_PENDING"
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM orders")["n"] == 5 and one("SELECT count(*) AS n FROM dining_visit")["n"] == 1


def test_an_order_stays_held_while_the_visit_is_pending_even_after_the_gate_is_switched_off(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    guest = Client()
    scan_and_order(guest, alpha)
    set_gate(alpha, "NONE")
    second = post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="second-held-order")
    assert second.status_code == 201 and second.json()["held"] is True
    assert event_types(alpha)[-1] == "order.held"


def test_staff_opens_refuses_an_order_until_the_table_is_open(alpha):
    set_gate(alpha, "STAFF_OPENS")
    guest = Client()
    csrf = scan(guest, alpha)
    refused = post(guest, "/api/v1/orders", order_body(alpha), csrf, HTTP_IDEMPOTENCY_KEY="blocked-order")
    assert refused.status_code == 409 and refused.json()["code"] == "TABLE_NOT_OPEN"
    assert visit_of(alpha) is None and event_types(alpha) == []


def test_a_held_line_cannot_be_progressed_and_a_pending_visit_cannot_be_checked_out(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for attempt in (lambda: staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 1, 1, ""),
                    lambda: staff.start_checkout(order["visit_id"], alpha.owner_id)):
        with pytest.raises(DomainError) as caught:
            attempt()
        assert caught.value.code == "VISIT_PENDING"
    assert one("SELECT revision FROM order_line WHERE id = %s", [order["lines"][0]["id"]])["revision"] == 1


def test_a_pending_visit_occupies_its_table(client, alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    order = scan_and_order(Client(), alpha)
    scan(Client(), alpha)  # a second phone joins the pending visit
    set_ctx(alpha.tenant_id)
    bound = all_rows("SELECT visit_id FROM browser_access WHERE table_id = %s", [alpha.table_id])
    assert [str(row["visit_id"]) for row in bound] == [order["visit_id"]] * 2
    csrf = login(client, alpha.owner_email)
    removed = client.delete(f"/api/v1/staff/tables/{alpha.table_id}", HTTP_X_CSRFTOKEN=csrf)
    assert removed.status_code == 409 and removed.json()["code"] == "TABLE_IN_USE"


def test_managers_choose_the_gate_on_the_ordering_route(client, alpha):
    csrf = login(client, alpha.owner_email)
    path = f"/api/v1/staff/outlets/{alpha.outlet_id}/ordering"
    saved = patch(client, path, {"visit_gate": "STAFF_OPENS"}, csrf)
    assert saved.status_code == 200 and saved.json()["visit_gate"] == "STAFF_OPENS", saved.content
    assert client.get(f"/api/v1/outlets/{alpha.outlet_id}/config").json()["visit_gate"] == "STAFF_OPENS"
    assert patch(client, path, {"visit_gate": "SOMETIMES"}, csrf).status_code == 400
    make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    assert patch(staff_client("waiter@alpha.invalid"), path, {"visit_gate": "NONE"}).status_code == 403


def test_the_queue_and_the_estimate_count_from_when_an_order_was_released(alpha):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE order_line SET estimate_min_minutes_snapshot = 25 WHERE order_id = %s", [order["id"]])
    # As if staff had accepted the table ten minutes after the order was sent.
    execute("UPDATE dining_visit SET confirmed_at = confirmed_at + interval '10 minutes' WHERE id = %s",
            [order["visit_id"]])
    timing = one("""SELECT o.placed_at + interval '10 minutes' AS released_at,
                           o.placed_at + interval '35 minutes' AS floor
                    FROM orders o WHERE o.id = %s""", [order["id"]])
    line = staff.kitchen_queue(alpha.outlet_id)[0]
    assert line["released_at"] == timing["released_at"] and line["source"] == "CUSTOMER"
    assert line["expected_ready_at"] == timing["floor"]


def test_the_database_refuses_impossible_visit_states(alpha):
    set_ctx(alpha.tenant_id, alpha.owner_id)
    insert = """INSERT INTO dining_visit(tenant_id, outlet_id, table_id, visit_number, status, confirmed_at)
                VALUES (%s, %s, %s, 1, %s, {})"""
    scope = [alpha.tenant_id, alpha.outlet_id, alpha.table_id]
    for status, confirmed in (("PENDING", "now()"), ("OPEN", "NULL")):
        with pytest.raises(DatabaseError), transaction.atomic():
            execute(insert.format(confirmed), [*scope, status])
    execute(insert.format("NULL"), [*scope, "PENDING"])
    with pytest.raises(DatabaseError), transaction.atomic():  # one active visit per table, pending included
        execute("INSERT INTO dining_visit(tenant_id, outlet_id, table_id, visit_number) VALUES (%s, %s, %s, 2)", scope)
```

- [ ] **Step 3: Run to confirm failure**

Run: `uv run pytest tests/test_visit_gate.py -q`
Expected: every test errors while its restaurant is created: `column "visit_gate" of relation "outlet" does not exist`. (The rest of the suite is red for the same reason until Step 4.)

- [ ] **Step 4: Write `db/migrations/015_visit_gate_and_states.sql`**

The constraint names dropped here (`dining_visit_status_check`, `dining_visit_check`) and the index name were read from the catalog of a database built from migrations 001 to 014.

```sql
BEGIN;

-- How a table's visit may start (api/services.py::place_order). Existing outlets keep today's
-- behaviour; an outlet created from now on holds a table's first order until staff accept it.
ALTER TABLE outlet
  ADD COLUMN visit_gate text NOT NULL DEFAULT 'NONE'
  CONSTRAINT outlet_visit_gate_check CHECK (visit_gate IN ('NONE','ACCEPT_FIRST_ORDER','STAFF_OPENS'));
ALTER TABLE outlet ALTER COLUMN visit_gate SET DEFAULT 'ACCEPT_FIRST_ORDER';

-- The default keeps code that inserts a visit without naming the column valid during the deploy.
-- New code writes NULL for a PENDING visit.
ALTER TABLE dining_visit
  ADD COLUMN confirmed_at timestamptz DEFAULT now(),
  ADD COLUMN confirmed_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT;
UPDATE dining_visit SET confirmed_at = started_at;

ALTER TABLE dining_visit DROP CONSTRAINT dining_visit_status_check;
ALTER TABLE dining_visit ADD CONSTRAINT dining_visit_status_check
  CHECK (status IN ('PENDING','OPEN','CHECKOUT','CLOSED','VOID'));

-- PENDING: started by a guest, not yet confirmed by staff; its orders are held.
-- VOID: rejected or released without a bill.
ALTER TABLE dining_visit DROP CONSTRAINT dining_visit_check;
ALTER TABLE dining_visit ADD CONSTRAINT dining_visit_check CHECK (
  (status = 'PENDING' AND confirmed_at IS NULL AND checkout_at IS NULL AND closed_at IS NULL) OR
  (status = 'OPEN' AND confirmed_at IS NOT NULL AND checkout_at IS NULL AND closed_at IS NULL) OR
  (status = 'CHECKOUT' AND confirmed_at IS NOT NULL AND checkout_at IS NOT NULL AND closed_at IS NULL) OR
  (status = 'CLOSED' AND confirmed_at IS NOT NULL AND checkout_at IS NOT NULL AND closed_at IS NOT NULL) OR
  (status = 'VOID' AND checkout_at IS NULL AND closed_at IS NOT NULL));
ALTER TABLE dining_visit ADD CONSTRAINT dining_visit_confirmed_check
  CHECK (confirmed_by_id IS NULL OR confirmed_at IS NOT NULL);

-- A table is occupied while its visit is pending, open or in checkout.
DROP INDEX dining_visit_active_table_uq;
CREATE UNIQUE INDEX dining_visit_active_table_uq ON dining_visit(table_id)
  WHERE status IN ('PENDING','OPEN','CHECKOUT');

COMMENT ON COLUMN outlet.visit_gate IS 'NONE: first order opens the visit. ACCEPT_FIRST_ORDER: it waits for staff. STAFF_OPENS: staff open the table first';
COMMENT ON COLUMN dining_visit.confirmed_at IS 'When staff confirmed the guests are at the table; NULL while PENDING';

INSERT INTO schema_migration(version) VALUES ('015_visit_gate_and_states');
COMMIT;
```

- [ ] **Step 5: Timings in `dinebridge/settings.py`**

Directly after the line `OUTBOX_LAG_FAIL_SECONDS = float(os.environ.get("OUTBOX_LAG_FAIL_SECONDS") or 60)` add:

```python

# Service flow. One set of values for every restaurant. /staff/outlets/{id}/tasks returns them, so
# the screens colour and unlock things exactly when the server does.
SERVICE_TIMINGS = {
    "CALL_WARN_SECONDS": 60,           # an unanswered call turns amber
    "CALL_ESCALATE_SECONDS": 120,      # red, on the manager's list; another waiter may take it
    "DELIVERY_WARN_SECONDS": 120,      # food standing at the pass turns amber
    "DELIVERY_ESCALATE_SECONDS": 240,  # red, on the manager's list; another waiter may take it
    "PENDING_WARN_SECONDS": 120,       # a table waiting to be confirmed turns amber
    "UNDO_OWN_SECONDS": 120,           # undo your own tap, no reason asked
    "UNDO_MANAGER_SECONDS": 900,       # a manager undoes anyone's tap, with a reason
    "DUTY_HOURS": 12,                  # the staff session lifetime: a forgotten duty switch ends with it
    "MAX_HELD_ORDERS": 5,              # orders a table may send before staff confirm it
}
```

- [ ] **Step 6: The guest's order in `api/services.py`**

1. Add `from django.conf import settings` on the line before `from django.db import transaction`.

2. Directly above `def access_expiry():` add:

```python
# A table is occupied while its visit is in one of these states. PENDING: started by a guest and not
# yet confirmed by staff; its orders are held (see place_order).
ACTIVE_VISIT = ["PENDING", "OPEN", "CHECKOUT"]


# The guest's table with everything that decides whether they may act there. Locks the table row:
# every change to a table's visit starts with that lock.
TABLE_FOR_UPDATE = """SELECT dt.*, o.brand_id, o.ordering_enabled, o.visit_gate, o.active AS outlet_active,
                             b.active AS brand_active, t.active AS tenant_active
                      FROM dining_table dt JOIN outlet o ON o.id = dt.outlet_id
                      JOIN brand b ON b.id = o.brand_id JOIN tenant t ON t.id = o.tenant_id
                      WHERE dt.id = %s FOR UPDATE OF dt FOR SHARE OF o"""
```

3. In `bootstrap_access`, replace

```python
        visit = one(
            "SELECT id FROM dining_visit WHERE table_id = %s AND status IN ('OPEN','CHECKOUT')",
            [table["id"]],
        )
```

with

```python
        visit = active_visit(table["id"])
```

4. Replace the whole function `place_order` with the following. `_validate_lines` and `_insert_order` are its old loop and its old inserts, unchanged apart from taking who placed the order as arguments (Task 9 calls them for staff orders); the checks keep their order (idempotency, access, generation, pause, checkout, closed visit), so every phase 1 and 2 answer is the same.

```python
def active_visit(table_id):
    """The table's visit in progress, if any. Lock the table row first when the answer must hold."""
    return one("SELECT id, status, visit_number FROM dining_visit WHERE table_id = %s AND status = ANY(%s)",
               [table_id, ACTIVE_VISIT])


def start_visit(table, status, confirmed_by_id=None):
    """Insert the next visit of a locked dining_table row. A PENDING visit is not confirmed yet."""
    return one(
        """INSERT INTO dining_visit(tenant_id, outlet_id, table_id, visit_number, status,
                                    confirmed_at, confirmed_by_id)
           VALUES (%s, %s, %s, %s, %s, CASE WHEN %s = 'PENDING' THEN NULL ELSE now() END, %s)
           RETURNING id, status, visit_number""",
        [table["tenant_id"], table["outlet_id"], table["id"], table["next_visit_number"],
         status, status, confirmed_by_id],
    )


def serving(table):
    """Whether a row read with TABLE_FOR_UPDATE belongs to a table, outlet, brand and tenant in use."""
    return bool(table["active"] and table["outlet_active"] and table["brand_active"] and table["tenant_active"])


def locked_access(table, access_id):
    """Lock a guest's access (after the table row) and refuse one that can no longer act there."""
    access = one("SELECT * FROM browser_access WHERE id = %s FOR UPDATE", [access_id])
    if not access or access["revoked_at"] or access["expires_at"] <= timezone.now():
        raise DomainError("ACCESS_EXPIRED", "Scan the table QR code again.", 401)
    if access["table_id"] != table["id"]:
        # The party was moved to another table between this request's sign-in and its lock.
        raise DomainError("REVISION_CONFLICT", "Your table has just changed. Please try again.", 409)
    if table["next_visit_number"] != access["expected_visit_number"]:
        raise DomainError("VISIT_CLOSED", "This table visit has ended. Scan the QR code again.", 409)
    return access


def bind_access(access, visit_id):
    """Tie a locked access to the table's visit the first time its guest acts."""
    if access["visit_id"] is None:
        execute("UPDATE browser_access SET visit_id = %s, last_used_at = now() WHERE id = %s", [visit_id, access["id"]])
    else:
        execute("UPDATE browser_access SET last_used_at = now() WHERE id = %s", [access["id"]])


def _check_key(idempotency_key):
    if not 8 <= len(idempotency_key) <= 200:
        raise DomainError("IDEMPOTENCY_KEY_REQUIRED", "Provide an Idempotency-Key header of 8 to 200 characters.", 400)


def _validate_lines(outlet_id, lines):
    """Check every requested line against the live menu, under row locks. Returns (validated, subtotal)."""
    validated = []
    subtotal = 0
    for line in sorted(lines, key=lambda value: str(value["offering_id"])):
        offer = one(
            """SELECT oo.id, oo.variant_id, oo.price_paise, oo.version,
                      oo.estimate_min_minutes, oo.estimate_max_minutes,
                      oo.active, oo.available,
                      iv.name AS variant_name, iv.active AS variant_active,
                      mi.name AS item_name, mi.dietary_type, mi.allergens,
                      mi.active AS item_active, c.active AS category_active
               FROM outlet_offering oo
               JOIN item_variant iv ON iv.id = oo.variant_id
               JOIN menu_item mi ON mi.id = iv.item_id
               JOIN menu_category c ON c.id = mi.category_id
               WHERE oo.id = %s AND oo.outlet_id = %s FOR UPDATE OF oo""",
            [line["offering_id"], outlet_id],
        )
        if not offer or not all(offer[k] for k in ("active", "available", "variant_active", "item_active", "category_active")):
            raise DomainError("ITEM_UNAVAILABLE", "An item is no longer available.", 409)
        if offer["version"] != line["expected_version"] or offer["price_paise"] != line["expected_price_paise"]:
            raise DomainError("PRICE_CHANGED", "Review the updated menu price before ordering.", 409,
                              {"offering_id": str(offer["id"]), "price_paise": offer["price_paise"], "version": offer["version"]})
        selected = _selected_modifiers(outlet_id, offer["variant_id"], line["option_ids"])
        modifier_price = sum(option["price_delta_paise"] for option in selected)
        subtotal += (offer["price_paise"] + modifier_price) * line["quantity"]
        validated.append((line, offer, selected, modifier_price))
    return validated, subtotal


def _insert_order(table, visit, validated, subtotal, idempotency_key, request_hash, *,
                  browser_access_id=None, staff_id=None):
    """Write the order and its lines. Exactly one of browser_access_id and staff_id is given.
    Returns (order_id, display_ref)."""
    next_ref = one("SELECT count(*) + 1 AS n FROM orders WHERE visit_id = %s", [visit["id"]])["n"]
    display_ref = f"{table['label']}-{table['next_visit_number']}-{next_ref}"
    order = one(
        """INSERT INTO orders(tenant_id, outlet_id, visit_id, browser_access_id, created_by_staff_id,
                              source, display_ref, idempotency_key, request_hash, subtotal_paise)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        [table["tenant_id"], table["outlet_id"], visit["id"], browser_access_id, staff_id,
         "STAFF" if staff_id else "CUSTOMER", display_ref, idempotency_key, request_hash, subtotal],
    )
    for line, offer, selected, modifier_price in validated:
        saved_line = one(
            """INSERT INTO order_line(tenant_id, outlet_id, order_id, offering_id,
                                      item_name_snapshot, variant_name_snapshot,
                                      dietary_type_snapshot, allergens_snapshot,
                                      base_unit_paise, modifier_unit_paise,
                                      quantity, queued_qty, notes,
                                      estimate_min_minutes_snapshot, estimate_max_minutes_snapshot)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING id""",
            [table["tenant_id"], table["outlet_id"], order["id"], offer["id"],
             offer["item_name"], offer["variant_name"], offer["dietary_type"], Jsonb(offer["allergens"]),
             offer["price_paise"], modifier_price, line["quantity"], line["quantity"], line["notes"],
             offer["estimate_min_minutes"], offer["estimate_max_minutes"]],
        )
        for option in selected:
            execute(
                """INSERT INTO line_modifier(tenant_id, outlet_id, line_id, outlet_modifier_id,
                                             group_name_snapshot, option_name_snapshot, delta_paise_snapshot)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                [table["tenant_id"], table["outlet_id"], saved_line["id"], option["outlet_modifier_id"],
                 option["group_name"], option["option_name"], option["price_delta_paise"]],
            )
    return order["id"], display_ref


def place_order(access, payload, idempotency_key):
    """A guest's order. What the first order of a table does depends on outlet.visit_gate:

    NONE                 it starts an OPEN visit and goes to the kitchen (order.placed)
    ACCEPT_FIRST_ORDER   it starts a PENDING visit and is held until staff accept the table (order.held)
    STAFF_OPENS          it is refused until staff have opened the table (TABLE_NOT_OPEN)

    An order is held exactly when its visit is PENDING; there is no flag on the order.
    """
    _check_key(idempotency_key)
    request_hash = _canonical_hash(payload)
    with transaction.atomic():
        table = one(TABLE_FOR_UPDATE, [access["table_id"]])
        current = one(
            "SELECT id, request_hash, browser_access_id FROM orders WHERE outlet_id = %s AND idempotency_key = %s",
            [access["outlet_id"], idempotency_key],
        )
        if current:
            if current["browser_access_id"] != access["id"] or bytes(current["request_hash"]) != request_hash:
                raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to a different order.", 409)
            return current["id"], False
        guest = locked_access(table, access["id"])
        if not serving(table) or not table["ordering_enabled"]:
            raise DomainError("ORDERING_PAUSED", "Ordering is unavailable for this outlet.", 409)
        visit = active_visit(table["id"])
        if visit and visit["status"] == "CHECKOUT":
            raise DomainError("VISIT_IN_CHECKOUT", "Billing has started for this table.", 409)
        if guest["visit_id"] and (not visit or guest["visit_id"] != visit["id"]):
            raise DomainError("VISIT_CLOSED", "This table visit has ended. Scan the QR code again.", 409)
        held = visit["status"] == "PENDING" if visit else table["visit_gate"] != "NONE"
        if held and table["visit_gate"] == "STAFF_OPENS":
            raise DomainError("TABLE_NOT_OPEN", "Ask the team to open your table before ordering.", 409)
        if held and visit:
            waiting = one("SELECT count(*) AS n FROM orders WHERE visit_id = %s", [visit["id"]])["n"]
            if waiting >= settings.SERVICE_TIMINGS["MAX_HELD_ORDERS"]:
                raise DomainError("TOO_MANY_PENDING",
                                  "The team has not confirmed your table yet. Please ask a team member.", 409)
        validated, subtotal = _validate_lines(table["outlet_id"], payload["lines"])

        events = []
        if not visit:
            visit = start_visit(table, "PENDING" if held else "OPEN")
            if held:
                events.append(("visit.pending", {"visit_id": str(visit["id"]), "table_id": str(table["id"])}))
        bind_access(guest, visit["id"])
        order_id, display_ref = _insert_order(table, visit, validated, subtotal, idempotency_key, request_hash,
                                              browser_access_id=access["id"])
        if held:
            events.append(("order.held", {"order_id": str(order_id), "table_id": str(table["id"])}))
        else:
            events.append(("order.placed", {"order_id": str(order_id), "display_ref": display_ref,
                                            "table_id": str(table["id"])}))
        emit(table["tenant_id"], table["outlet_id"], events, visit["id"])
        return order_id, True
```

5. In `order_snapshot`, replace

```python
    order = one(
        """SELECT id, outlet_id, visit_id, browser_access_id, source, display_ref,
                  subtotal_paise, placed_at, seen_at FROM orders WHERE id = %s""",
        [order_id],
    )
```

with

```python
    order = one(
        """SELECT o.id, o.outlet_id, o.visit_id, o.browser_access_id, o.source, o.display_ref,
                  o.subtotal_paise, o.placed_at, o.seen_at, (dv.status = 'PENDING') AS held
           FROM orders o JOIN dining_visit dv ON dv.id = o.visit_id WHERE o.id = %s""",
        [order_id],
    )
```

- [ ] **Step 7: Kitchen work needs a confirmed visit (`api/staff.py`)**

1. Replace `_require_serving` with:

```python
def _require_serving(status):
    """Kitchen work and checkout need a confirmed visit that has not ended."""
    if status == "PENDING":
        raise DomainError("VISIT_PENDING", "Accept this table before working on its orders.", 409)
    if status not in ("OPEN", "CHECKOUT"):
        raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
```

2. In `start_checkout`, replace

```python
        if visit["status"] == "CLOSED":
            raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
        if visit["status"] == "OPEN":
```

with

```python
        _require_serving(visit["status"])
        if visit["status"] == "OPEN":
```

3. In `tables_snapshot`, replace `LEFT JOIN dining_visit dv ON dv.table_id = dt.id AND dv.status IN ('OPEN','CHECKOUT')` with `LEFT JOIN dining_visit dv ON dv.table_id = dt.id AND dv.status IN ('PENDING','OPEN','CHECKOUT')`, and replace `count(DISTINCT o.id) FILTER (WHERE o.seen_at IS NULL) AS unseen_orders,` with:

```python
                             -- Held orders are not counted: nobody is asked to look at them before the table is accepted.
                             count(DISTINCT o.id) FILTER (WHERE o.seen_at IS NULL AND dv.status <> 'PENDING') AS unseen_orders,
```

(The staff portal beeps when a poll finds more unseen orders; a held order must not beep.)

4. Replace the whole function `kitchen_queue` with the following. Its `WHERE` clause is unchanged (`OPEN` and `CHECKOUT` only), which is what keeps held orders out of the kitchen; new are `released_at`, `source`, `seen_at`, `estimate_max_minutes` and the queue order.

```python
def kitchen_queue(outlet_id):
    # released_at: when the kitchen could first see the order (a held order is released when staff
    # accept its table). Same order as eta.ESTIMATES.
    rows = all_rows(
        """SELECT dt.id AS table_id, dt.label AS table_label,
                  dv.id AS visit_id, o.id AS order_id, o.display_ref, o.placed_at, o.source, o.seen_at,
                  greatest(o.placed_at, dv.confirmed_at) AS released_at,
                  ol.id AS line_id, ol.item_name_snapshot AS item_name,
                  ol.variant_name_snapshot AS variant_name,
                  ol.notes, ol.quantity, ol.queued_qty, ol.preparing_qty,
                  ol.ready_qty, ol.served_qty, ol.cancelled_qty, ol.revision,
                  ol.estimate_max_minutes_snapshot AS estimate_max_minutes
           FROM order_line ol JOIN orders o ON o.id = ol.order_id
           JOIN dining_visit dv ON dv.id = o.visit_id
           JOIN dining_table dt ON dt.id = dv.table_id
           WHERE o.outlet_id = %s AND dv.status IN ('OPEN','CHECKOUT')
             AND (ol.queued_qty + ol.preparing_qty + ol.ready_qty) > 0
           ORDER BY greatest(o.placed_at, dv.confirmed_at), o.placed_at, o.id, ol.created_at, ol.id""",
        [outlet_id],
    )
    line_ids = [row["line_id"] for row in rows]
    modifiers = all_rows(
        """SELECT line_id, group_name_snapshot AS group_name,
                  option_name_snapshot AS option_name FROM line_modifier
           WHERE line_id = ANY(%s) ORDER BY line_id, id""",
        [line_ids],
    ) if line_ids else []
    by_line = {row["line_id"]: row for row in rows}
    for row in rows:
        row["modifiers"] = []
    for modifier in modifiers:
        by_line[modifier.pop("line_id")]["modifiers"].append(modifier)
    estimates = eta.line_estimates(outlet_id)
    for row in rows:
        row["expected_ready_at"] = estimates.get(row["line_id"])
    return rows
```

- [ ] **Step 8: The estimate counts from the release (`api/eta.py`)**

Replace `api/eta.py` with the following. Three things changed: the queue is ordered by `greatest(o.placed_at, dv.confirmed_at)` with `o.placed_at` as the tie-break (without the tie-break, two orders released by the same accept would be ordered by their random IDs); the item's own minimum counts from that release time; the docstring says so.

```python
"""When will each order line be ready? One estimate from the outlet's current kitchen load.

expected_ready_at = max(now + ceil(units_through / parallelism) * unit_minutes,
                        released_at + the item's own minimum estimate)

released_at is when the kitchen could first see the order: greatest(placed_at, the visit's
confirmed_at). An order held for a table that staff accepted late is not treated as overdue.
A held order (its visit is PENDING) is outside the queue: it adds no load and has no estimate.

units_through counts the queued and preparing units of this line and of every line before it in
the kitchen's queue. Once a line has nothing queued or preparing, the estimate is frozen at its
recorded ready_at (None if it was cancelled before anything was ready).
"""
from api.db import all_rows

DEFAULT_PARALLELISM = 3   # units the kitchen prepares at the same time
DEFAULT_UNIT_MINUTES = 8  # minutes one unit takes once started

# Same order as staff.kitchen_queue. ol.id makes the order total, so the window has no peers.
ESTIMATES = """
WITH pace AS (
  SELECT coalesce(kitchen_parallelism, %s) AS parallelism,
         coalesce(avg_unit_minutes, %s) AS unit_minutes
  FROM outlet WHERE id = %s
), queue AS (
  SELECT ol.id AS line_id, greatest(o.placed_at, dv.confirmed_at) AS released_at, ol.ready_at,
         ol.estimate_min_minutes_snapshot AS floor_minutes,
         ol.queued_qty + ol.preparing_qty AS units,
         sum(ol.queued_qty + ol.preparing_qty)
           OVER (ORDER BY greatest(o.placed_at, dv.confirmed_at), o.placed_at, o.id, ol.created_at, ol.id) AS units_through
  FROM order_line ol
  JOIN orders o ON o.id = ol.order_id
  JOIN dining_visit dv ON dv.id = o.visit_id
  WHERE o.outlet_id = %s AND dv.status IN ('OPEN', 'CHECKOUT')
)
SELECT q.line_id,
       CASE WHEN q.units = 0 THEN q.ready_at
            ELSE greatest(
              now() + make_interval(mins => (ceil(q.units_through::numeric / p.parallelism) * p.unit_minutes)::int),
              q.released_at + make_interval(mins => q.floor_minutes))
       END AS expected_ready_at
FROM queue q CROSS JOIN pace p
"""


def line_estimates(outlet_id):
    """{line_id: expected_ready_at} for every line of the outlet's open visits."""
    rows = all_rows(ESTIMATES, [DEFAULT_PARALLELISM, DEFAULT_UNIT_MINUTES, outlet_id, outlet_id])
    return {row["line_id"]: row["expected_ready_at"] for row in rows}


def order_estimate(line_values):
    """An order is ready when its last line is. None when no line has an estimate."""
    known = [value for value in line_values if value is not None]
    return max(known) if known else None
```

- [ ] **Step 9: The setting, and one constant for "is this table occupied"**

In `api/serializers.py`, add to `OutletOrderingInput`, directly above its `kitchen_parallelism` field:

```python
    visit_gate = serializers.ChoiceField(choices=["NONE", "ACCEPT_FIRST_ORDER", "STAFF_OPENS"], required=False)
```

In `api/admin_views.py`:

1. Replace `from api.services import append_event, audit` with:

```python
from api import services
from api.services import append_event, audit
```

2. In `outlet_ordering_update`, replace

```python
    fields = _changes(data, ("ordering_enabled", "delay_message", "kitchen_parallelism", "avg_unit_minutes"))
```

with

```python
    fields = _changes(data, ("ordering_enabled", "delay_message", "kitchen_parallelism", "avg_unit_minutes",
                             "visit_gate"))
```

and replace `delay_message, menu_version, kitchen_parallelism, avg_unit_minutes""",` with `delay_message, menu_version, kitchen_parallelism, avg_unit_minutes, visit_gate""",`.

3. In `table_delete`, replace

```python
        active_visit = one("SELECT id FROM dining_visit WHERE table_id = %s AND status IN ('OPEN','CHECKOUT')", [table_id])
```

with

```python
        active_visit = services.active_visit(table_id)
```

In `api/catalog.py::outlet_config`, replace `o.kitchen_parallelism, o.avg_unit_minutes,` with `o.kitchen_parallelism, o.avg_unit_minutes, o.visit_gate,`. The gate is not a secret: the guest app needs it to word its basket button (Task 19).

- [ ] **Step 10: SQL integrity check**

In `db/tests/001_integrity.sql`, directly above the line `  INSERT INTO audit_event(tenant_id, outlet_id, action, entity_type, entity_id)` add:

```sql
  -- A pending visit is unconfirmed, and a table holds one active visit, pending included (migration 015).
  BEGIN
    INSERT INTO dining_visit(tenant_id, outlet_id, table_id, visit_number, status)
      VALUES (tenant_b, outlet_b, table_b, 1, 'PENDING');
    RAISE EXCEPTION 'confirmed pending visit accepted';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
  INSERT INTO dining_visit(tenant_id, outlet_id, table_id, visit_number, status, confirmed_at)
    VALUES (tenant_b, outlet_b, table_b, 1, 'PENDING', NULL);
  BEGIN
    INSERT INTO dining_visit(tenant_id, outlet_id, table_id, visit_number)
      VALUES (tenant_b, outlet_b, table_b, 2);
    RAISE EXCEPTION 'second active visit beside a pending one accepted';
  EXCEPTION WHEN unique_violation THEN NULL;
  END;
```

- [ ] **Step 11: Run**

Run: `uv run pytest tests/test_visit_gate.py -q`
Expected: `11 passed`.

Run: `uv run pytest -q`
Expected: every test passes. The phase 2 estimate tests (`tests/test_eta.py`) must pass unchanged: within one test `placed_at` equals `confirmed_at`, so `released_at` is `placed_at`. If a test compares a whole order or queue row for equality and fails on the added keys (`held`, `released_at`, `source`, `seen_at`, `estimate_max_minutes`), add the keys to its expectation.

Run: `uv run python db/migrate.py && docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/tests/001_integrity.sql`
Expected: `Applied: 015_visit_gate_and_states`, then the integrity script ends with `ROLLBACK` and no error. **Unverified:** this is the first time migration 015 runs anywhere. If it fails on a constraint name, list the real names with `\d dining_visit` and correct the two `DROP CONSTRAINT` lines.

- [ ] **Step 12: Commit**

```bash
git add db/migrations/015_visit_gate_and_states.sql db/tests/001_integrity.sql api/services.py api/staff.py api/eta.py api/admin_views.py api/catalog.py api/serializers.py dinebridge/settings.py tests/factory.py tests/test_visit_gate.py
git commit -m "feat(visits): per-outlet visit gate; a table's first order can wait for staff"
```

---

### Task 3: Staff accept, reject, open and release tables

**Rules and the tests that prove them.** Owners, managers and waiters may open, accept, reject and release; kitchen and cashier get 403 (`test_owners_managers_and_waiters_confirm_tables_and_nobody_else`). Another tenant's table or visit ID answers 403 and changes nothing (`tests/test_route_isolation.py`, count 43). Guests learn of `visit.pending`, `visit.opened`, `visit.voided` and `order.held` as `{id, type}` only, and never for another table's visit (`test_guests_are_told_that_their_visit_changed_and_nothing_more`).

**Files:**
- Create: `api/visits.py`, `api/floor_views.py`, `tests/test_visits.py`
- Modify: `api/serializers.py`, `api/streams.py`, `dinebridge/urls.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_visits.py`:

```python
"""Staff confirm, reject, open and release tables (api/visits.py)."""
import json

import pytest
from django.test import Client

from api import staff, streams
from api.db import all_rows, execute, one
from tests.factory import (event_types, make_staff, make_table, order_body, post, scan_and_order, set_ctx,
                           set_gate, staff_client)


def held_order(restaurant):
    """A guest's first order under ACCEPT_FIRST_ORDER. Returns (guest client, order)."""
    set_gate(restaurant, "ACCEPT_FIRST_ORDER")
    guest = Client()
    return guest, scan_and_order(guest, restaurant, key="held-order-one")


def open_path(table_id):
    return f"/api/v1/staff/tables/{table_id}/open"


def visit_path(visit_id, action):
    return f"/api/v1/staff/visits/{visit_id}/{action}"


def test_accept_releases_the_held_orders_oldest_first_and_tells_the_kitchen(alpha):
    guest, first = held_order(alpha)
    second = post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="held-order-two").json()
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE orders SET placed_at = placed_at - interval '1 minute' WHERE id = %s", [first["id"]])
    owner = staff_client(alpha.owner_email)

    accepted = post(owner, visit_path(first["visit_id"], "accept"), {})
    assert accepted.status_code == 200 and accepted.json()["status"] == "OPEN", accepted.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visit = one("SELECT status, confirmed_at, confirmed_by_id FROM dining_visit WHERE id = %s", [first["visit_id"]])
    assert visit["status"] == "OPEN" and visit["confirmed_at"] is not None
    assert visit["confirmed_by_id"] == alpha.owner_id
    released = all_rows("""SELECT event_type, payload FROM domain_event WHERE outlet_id = %s
                           ORDER BY id DESC LIMIT 3""", [alpha.outlet_id])[::-1]
    assert [event["event_type"] for event in released] == ["visit.opened", "order.placed", "order.placed"]
    assert [event["payload"]["order_id"] for event in released[1:]] == [first["id"], second["id"]]
    assert [str(line["order_id"]) for line in staff.kitchen_queue(alpha.outlet_id)] == [first["id"], second["id"]]
    assert one("SELECT action FROM audit_event WHERE entity_id = %s AND action = 'visit.accepted'",
               [first["visit_id"]]) is not None
    # Accepting again (a second waiter, a double tap) changes nothing.
    events_before = len(event_types(alpha))
    assert post(owner, visit_path(first["visit_id"], "accept"), {}).status_code == 200
    assert len(event_types(alpha)) == events_before


def test_reject_cancels_the_held_lines_ends_every_access_and_frees_the_table(alpha):
    guest, order = held_order(alpha)
    owner = staff_client(alpha.owner_email)
    without_reason = post(owner, visit_path(order["visit_id"], "void"), {})
    assert without_reason.status_code == 422 and without_reason.json()["code"] == "REASON_REQUIRED"
    rejected = post(owner, visit_path(order["visit_id"], "void"), {"reason": "Nobody at the table"})
    assert rejected.status_code == 200 and rejected.json()["status"] == "VOID", rejected.content

    set_ctx(alpha.tenant_id, alpha.owner_id)
    visit = one("SELECT status, closed_at, checkout_at FROM dining_visit WHERE id = %s", [order["visit_id"]])
    assert visit["status"] == "VOID" and visit["closed_at"] is not None and visit["checkout_at"] is None
    line_id = order["lines"][0]["id"]
    assert one("SELECT queued_qty, cancelled_qty, revision FROM order_line WHERE id = %s", [line_id]) == {
        "queued_qty": 0, "cancelled_qty": 2, "revision": 2}
    assert one("SELECT from_state, to_state, quantity, reason FROM line_progress_event WHERE line_id = %s",
               [line_id]) == {"from_state": "QUEUED", "to_state": "CANCELLED", "quantity": 2,
                              "reason": "Nobody at the table"}
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert one("SELECT count(*) AS n FROM browser_access WHERE table_id = %s AND revoked_at IS NULL",
               [alpha.table_id])["n"] == 0
    assert one("SELECT count(*) AS n FROM closure_record")["n"] == 0
    assert one("SELECT reason FROM audit_event WHERE action = 'visit.voided'")["reason"] == "Nobody at the table"
    types = event_types(alpha)
    assert types[-1] == "visit.voided" and "order.placed" not in types
    assert staff.kitchen_queue(alpha.outlet_id) == []
    assert guest.get("/api/v1/orders").status_code == 401

    # The table is free: the next scan belongs to a new visit.
    again = scan_and_order(Client(), alpha, key="after-the-reject")
    assert again["visit_id"] != order["visit_id"] and again["display_ref"] == "T1-2-1"


def test_staff_open_a_table_and_its_first_order_goes_straight_to_the_kitchen(alpha):
    set_gate(alpha, "STAFF_OPENS")
    owner = staff_client(alpha.owner_email)
    opened = post(owner, open_path(alpha.table_id), {})
    assert opened.status_code == 201 and opened.json()["status"] == "OPEN", opened.content
    again = post(owner, open_path(alpha.table_id), {})
    assert again.status_code == 200 and again.json()["visit_id"] == opened.json()["visit_id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visit = one("SELECT confirmed_at, confirmed_by_id FROM dining_visit WHERE id = %s", [opened.json()["visit_id"]])
    assert visit["confirmed_at"] is not None and visit["confirmed_by_id"] == alpha.owner_id
    assert event_types(alpha) == ["visit.opened"]

    order = scan_and_order(Client(), alpha)
    assert order["held"] is False and order["visit_id"] == opened.json()["visit_id"]
    assert event_types(alpha)[-1] == "order.placed"


def test_opening_a_table_where_guests_are_waiting_points_at_them_instead(alpha):
    _, order = held_order(alpha)
    refused = post(staff_client(alpha.owner_email), open_path(alpha.table_id), {})
    assert refused.status_code == 409 and refused.json()["code"] == "VISIT_PENDING"
    assert refused.json()["details"] == {"visit_id": order["visit_id"]}
    set_ctx(alpha.tenant_id)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [order["visit_id"]])["status"] == "PENDING"


def test_a_table_is_released_only_when_nothing_live_is_on_it(alpha):
    owner = staff_client(alpha.owner_email)
    empty = post(owner, open_path(alpha.table_id), {}).json()["visit_id"]
    assert post(owner, visit_path(empty, "void"), {}).status_code == 200  # no reason needed to release
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT reason FROM audit_event WHERE action = 'visit.voided'")["reason"] == "Table released"

    order = scan_and_order(Client(), alpha)
    refused = post(owner, visit_path(order["visit_id"], "void"), {"reason": "Guests left"})
    assert refused.status_code == 409 and refused.json()["code"] == "VISIT_HAS_ORDERS"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "CANCELLED", 2, 1, "Guests left", "QUEUED")
    assert post(owner, visit_path(order["visit_id"], "void"), {"reason": "Guests left"}).status_code == 200
    # A visit that is over cannot be voided again.
    assert post(owner, visit_path(order["visit_id"], "void"), {"reason": "again"}).json()["code"] == "VISIT_CLOSED"


def test_a_visit_in_checkout_is_closed_through_billing_not_voided(alpha):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    refused = post(staff_client(alpha.owner_email), visit_path(order["visit_id"], "void"), {"reason": "x"})
    assert refused.status_code == 409 and refused.json()["code"] == "INVALID_VISIT_STATE"


@pytest.mark.parametrize("role, allowed", [("MANAGER", True), ("WAITER", True), ("KITCHEN", False), ("CASHIER", False)])
def test_owners_managers_and_waiters_confirm_tables_and_nobody_else(alpha, role, allowed):
    _, order = held_order(alpha)
    second_table, _ = make_table(alpha, "T2")
    make_staff(alpha, role, "member@alpha.invalid")
    member = staff_client("member@alpha.invalid")
    opened = post(member, open_path(second_table), {})
    accepted = post(member, visit_path(order["visit_id"], "accept"), {})
    released = post(member, visit_path(opened.json().get("visit_id", order["visit_id"]), "void"), {"reason": "x"})
    expected = [201, 200, 200] if allowed else [403, 403, 403]
    assert [opened.status_code, accepted.status_code, released.status_code] == expected
    set_ctx(alpha.tenant_id)
    status = one("SELECT status FROM dining_visit WHERE id = %s", [order["visit_id"]])["status"]
    assert status == ("OPEN" if allowed else "PENDING")


def test_guests_are_told_that_their_visit_changed_and_nothing_more():
    mine, other = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    for kind in ("visit.pending", "visit.opened", "visit.voided", "order.held"):
        event = {"id": 7, "type": kind, "visit_id": mine, "payload": {"table_id": "the-table", "order_id": "x"}}
        frame = streams.guest_frame(event, mine)
        assert json.loads(frame.split("data: ", 1)[1]) == {"id": 7, "type": kind}
        assert streams.guest_frame({**event, "visit_id": other}, mine) is None
```

In `tests/test_route_isolation.py`, change `assert checked == 40` to `assert checked == 43`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_visits.py tests/test_route_isolation.py -q`
Expected: the route tests fail with 404 (`assert 404 == 200` and the like), the stream test fails with `AttributeError: 'NoneType' object has no attribute 'split'`, and the isolation test fails with `assert 40 == 43`.

- [ ] **Step 3: Write `api/visits.py`**

`void_visit` cancels held lines through `lines.apply_move`, so each cancellation is a ledger row with the reason. No `closure_record` is written: a void visit has no bill.

```python
"""A visit's life outside ordering and billing: opened or accepted by staff, rejected, released, moved."""
from django.db import transaction

from api import lines, services
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.services import append_event, audit, emit
from api.staff import locked_visit


def _event(visit_id, table_id):
    return {"visit_id": str(visit_id), "table_id": str(table_id)}


def open_table(table_id, actor_id):
    """Staff seat guests: an OPEN visit with no orders, so the first order goes straight to the
    kitchen under every visit gate. Returns (visit, created)."""
    with transaction.atomic():
        table = one("SELECT * FROM dining_table WHERE id = %s AND active FOR UPDATE", [table_id])
        if not table:
            raise DomainError("TABLE_NOT_FOUND", "Table not found.", 404)
        visit = services.active_visit(table_id)
        if visit and visit["status"] == "PENDING":
            # Never accept unseen what a guest sent a moment ago: the screen shows the accept dialog.
            raise DomainError("VISIT_PENDING", "Guests are waiting to be confirmed at this table.", 409,
                              {"visit_id": str(visit["id"])})
        if visit:
            return visit, False
        visit = services.start_visit(table, "OPEN", actor_id)
        audit(table["tenant_id"], table["outlet_id"], actor_id, "visit.opened_by_staff", "dining_visit", visit["id"])
        append_event(table["tenant_id"], table["outlet_id"], "visit.opened", _event(visit["id"], table_id), visit["id"])
        return visit, True


def accept_visit(visit_id, actor_id):
    """Confirm that the guests are at the table. Their held orders reach the kitchen now, oldest
    first, each announced as order.placed (which is what sounds the kitchen alert)."""
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        if visit["status"] in ("OPEN", "CHECKOUT"):
            return {"visit_id": visit_id, "status": visit["status"]}  # someone else accepted it first
        if visit["status"] != "PENDING":
            raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
        execute("""UPDATE dining_visit SET status = 'OPEN', confirmed_at = now(), confirmed_by_id = %s,
                          revision = revision + 1 WHERE id = %s""", [actor_id, visit_id])
        held = all_rows("SELECT id, display_ref FROM orders WHERE visit_id = %s ORDER BY placed_at, id", [visit_id])
        audit(target["tenant_id"], target["outlet_id"], actor_id, "visit.accepted", "dining_visit", visit_id,
              after={"orders": len(held)})
        events = [("visit.opened", _event(visit_id, table["id"]))]
        events += [("order.placed", {"order_id": str(order["id"]), "display_ref": order["display_ref"],
                                     "table_id": str(table["id"])}) for order in held]
        emit(target["tenant_id"], target["outlet_id"], events, visit_id)
    return {"visit_id": visit_id, "status": "OPEN"}


def void_visit(visit_id, actor_id, reason):
    """End a visit without a bill: reject a PENDING one ("Not our guest", reason required), or
    release an OPEN one that has nothing live on it. The table is free again and every phone of
    this visit has to scan again. No closure_record: a void visit has no bill."""
    reason = (reason or "").strip()
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        if visit["status"] == "CHECKOUT":
            raise DomainError("INVALID_VISIT_STATE", "Billing has started. Return the table to ordering first.", 409)
        if visit["status"] not in ("PENDING", "OPEN"):
            raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
        pending = visit["status"] == "PENDING"
        if pending and not reason:
            raise DomainError("REASON_REQUIRED", "Say why this table is being rejected.", 422)
        reason = reason or "Table released"
        rows = all_rows(
            """SELECT ol.* FROM order_line ol JOIN orders o ON o.id = ol.order_id
               WHERE o.visit_id = %s ORDER BY ol.id FOR UPDATE OF ol""",
            [visit_id],
        )
        if not pending and any(line["quantity"] != line["cancelled_qty"] for line in rows):
            raise DomainError("VISIT_HAS_ORDERS", "This table has orders. Close it through checkout.", 409)
        for line in rows:
            # Held lines cannot be progressed, so everything live on a PENDING visit is still queued.
            if line["queued_qty"]:
                lines.apply_move(line, actor_id, "QUEUED", "CANCELLED", line["queued_qty"], reason)
        execute("""UPDATE service_request SET status = 'RESOLVED', resolved_at = now(), resolved_by_id = %s
                   WHERE visit_id = %s AND status <> 'RESOLVED'""", [actor_id, visit_id])
        execute("UPDATE dining_visit SET status = 'VOID', closed_at = now(), revision = revision + 1 WHERE id = %s",
                [visit_id])
        execute("UPDATE dining_table SET next_visit_number = next_visit_number + 1, updated_at = now() WHERE id = %s",
                [table["id"]])
        execute("""UPDATE browser_access SET revoked_at = now()
                   WHERE table_id = %s AND expected_visit_number = %s AND revoked_at IS NULL""",
                [table["id"], visit["visit_number"]])
        audit(target["tenant_id"], target["outlet_id"], actor_id, "visit.voided", "dining_visit", visit_id,
              reason=reason, before={"status": visit["status"]}, after={"status": "VOID"})
        append_event(target["tenant_id"], target["outlet_id"], "visit.voided", _event(visit_id, table["id"]), visit_id)
    return {"visit_id": visit_id, "status": "VOID"}
```

- [ ] **Step 4: Routes**

Append to `api/serializers.py`:

```python
class VoidInput(serializers.Serializer):
    reason = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")
```

Create `api/floor_views.py`:

```python
"""Staff routes of the service flow: tables and visits, duty and sections, calls and deliveries,
the kitchen's bulk move and undo, and orders entered by staff."""
from rest_framework.response import Response

from api import visits
from api.security.policy import staff_route
from api.serializers import VoidInput

FLOOR = frozenset({"OWNER", "MANAGER", "WAITER"})  # the people who stand at tables


@staff_route(["POST"], entity="table", roles=FLOOR)
def table_open(request, principal, target, table_id):
    visit, created = visits.open_table(table_id, principal.id)
    return Response({"visit_id": visit["id"], "status": visit["status"]}, status=201 if created else 200)


@staff_route(["POST"], entity="visit", roles=FLOOR)
def visit_accept(request, principal, target, visit_id):
    return Response(visits.accept_visit(visit_id, principal.id))


@staff_route(["POST"], entity="visit", roles=FLOOR)
def visit_void(request, principal, target, visit_id):
    serializer = VoidInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(visits.void_visit(visit_id, principal.id, serializer.validated_data["reason"]))
```

In `dinebridge/urls.py`, replace `from api import admin_views, ai_views, media_views, team_views, views` with `from api import admin_views, ai_views, floor_views, media_views, team_views, views`, and add after the `admin_views.table_delete` line:

```python
    path("api/v1/staff/tables/<uuid:table_id>/open", floor_views.table_open),
    path("api/v1/staff/visits/<uuid:visit_id>/accept", floor_views.visit_accept),
    path("api/v1/staff/visits/<uuid:visit_id>/void", floor_views.visit_void),
```

- [ ] **Step 5: Tell the guests (`api/streams.py`)**

In `GUEST_VISIT_EVENTS`, add a line after `"service_request.opened", "service_request.resolved",`:

```python
    "visit.pending", "visit.opened", "visit.voided", "order.held",
```

`guest_frame` still sends the type and the id, never the payload.

- [ ] **Step 6: Run**

Run: `uv run pytest tests/test_visits.py tests/test_route_isolation.py tests/test_route_declarations.py -q`
Expected: `13 passed`.

Run: `uv run pytest -q`
Expected: every test passes.

- [ ] **Step 7: Commit**

```bash
git add api/visits.py api/floor_views.py api/serializers.py api/streams.py dinebridge/urls.py tests/test_visits.py tests/test_route_isolation.py
git commit -m "feat(visits): staff accept, reject, open and release tables"
```

---

### Task 4: Duty and table sections

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| `floor_duty` has row-level security; a guest context (tenant only) can read it for routing and cannot insert or update; nobody can delete; the worker role sees nothing | `test_a_guest_context_reads_duty_for_routing_but_only_staff_change_it`, `test_every_table_is_protected`, `test_floor_tables_are_written_but_never_deleted_from` |
| Another tenant never sees a row | `test_rows_of_another_tenant_are_invisible` (the table is added to `TENANT_TABLES` and seeded) |
| Owner, manager, waiter go on duty; kitchen and cashier get 403; everyone reads the list | `test_owners_managers_and_waiters_go_on_duty_and_everyone_sees_who_is` |
| A waiter takes a free table and drops their own; cannot take, drop or give away a colleague's | `test_a_waiter_takes_a_free_table_and_drops_it_but_never_touches_a_colleagues` |
| A table or a duty change naming a user of another tenant, or a user not on duty, is refused or does nothing | `test_a_manager_moves_a_table_to_anyone_on_duty_and_to_nobody_else`, `test_a_manager_switches_someone_off_duty_but_nobody_switches_another_person_on` |
| Sign-out, deactivation and a change of role end the duty | `test_signing_out_goes_off_duty`, `test_losing_the_role_ends_the_duty` |
| `PUT` routes are covered by the route-isolation sweep | the method list gains `"put"`; count 46 |

**Files:**
- Create: `db/migrations/016_floor_duty_and_sections.sql`, `api/dispatch.py`, `tests/test_duty.py`
- Modify: `api/floor_views.py`, `api/serializers.py`, `api/views.py`, `api/team.py`, `dinebridge/urls.py`, `tests/test_isolation.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_duty.py`:

```python
"""Who is on the floor and which tables are theirs (floor_duty, dining_table.waiter_id)."""
from datetime import timedelta

import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import dispatch
from api.db import all_rows, execute, one
from tests.factory import go_on_duty, member, patch, post, put, set_ctx, staff_client


def duty_path(restaurant):
    return f"/api/v1/staff/outlets/{restaurant.outlet_id}/duty"


def waiter_path(table_id):
    return f"/api/v1/staff/tables/{table_id}/waiter"


def table_waiter(restaurant):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return one("SELECT waiter_id FROM dining_table WHERE id = %s", [restaurant.table_id])["waiter_id"]


def end_duty(restaurant, user_id):
    """As if twelve hours had passed since they went on duty."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    execute("UPDATE floor_duty SET on_duty_until = now() - interval '1 second' WHERE user_id = %s", [user_id])


def test_owners_managers_and_waiters_go_on_duty_and_everyone_sees_who_is(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    _, cook = member(alpha, "KITCHEN", "cook")
    _, cashier = member(alpha, "CASHIER", "cashier")
    on = put(ravi, duty_path(alpha), {"on_duty": True})
    assert on.status_code == 200, on.content
    assert [(row["user_id"], row["full_name"], row["table_ids"]) for row in on.json()["duty"]] == [
        (str(ravi_id), "Ravi Tester", [])]
    for other in (cook, cashier):
        assert put(other, duty_path(alpha), {"on_duty": True}).status_code == 403
        assert other.get(duty_path(alpha)).status_code == 200
    go_on_duty(staff_client(alpha.owner_email), alpha)
    assert len(cook.get(duty_path(alpha)).json()["duty"]) == 2


def test_duty_lasts_twelve_hours_and_then_ends_by_itself(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    assert put(ravi, waiter_path(alpha.table_id), {"user_id": str(ravi_id)}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT on_duty_until - now() AS left FROM floor_duty WHERE user_id = %s", [ravi_id])["left"] == \
        timedelta(hours=12)
    assert dispatch.route(alpha.table_id) == ravi_id
    end_duty(alpha, ravi_id)
    assert dispatch.route(alpha.table_id) is None and dispatch.duty_snapshot(alpha.outlet_id) == []
    assert dispatch.on_duty(alpha.outlet_id, ravi_id) is False


def test_a_waiter_takes_a_free_table_and_drops_it_but_never_touches_a_colleagues(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    path = waiter_path(alpha.table_id)
    off_duty = put(ravi, path, {"user_id": str(ravi_id)})
    assert off_duty.status_code == 409 and off_duty.json()["code"] == "NOT_ON_DUTY"
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    assert put(ravi, path, {"user_id": str(ravi_id)}).status_code == 200
    assert table_waiter(alpha) == ravi_id

    taken = put(asha, path, {"user_id": str(asha_id)})
    assert taken.status_code == 409 and taken.json()["code"] == "TABLE_TAKEN"
    assert put(asha, path, {"user_id": None}).status_code == 403           # not her table to drop
    assert put(asha, path, {"user_id": str(ravi_id)}).status_code == 403   # nor to give away
    assert table_waiter(alpha) == ravi_id

    assert put(ravi, path, {"user_id": None}).status_code == 200
    assert table_waiter(alpha) is None
    assert put(asha, path, {"user_id": str(asha_id)}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'table.waiter_changed'")["n"] == 3
    assert one("SELECT count(*) AS n FROM domain_event WHERE event_type = 'table.waiter_changed'")["n"] == 3


def test_a_waiter_takes_over_a_table_whose_waiter_has_gone_off_duty(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    put(ravi, waiter_path(alpha.table_id), {"user_id": str(ravi_id)})
    end_duty(alpha, ravi_id)
    assert put(asha, waiter_path(alpha.table_id), {"user_id": str(asha_id)}).status_code == 200
    assert table_waiter(alpha) == asha_id


def test_a_manager_moves_a_table_to_anyone_on_duty_and_to_nobody_else(alpha, beta):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    cook_id, _ = member(alpha, "KITCHEN", "cook")
    owner = staff_client(alpha.owner_email)
    path = waiter_path(alpha.table_id)
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    assert put(ravi, path, {"user_id": str(ravi_id)}).status_code == 200
    assert put(owner, path, {"user_id": str(asha_id)}).status_code == 200
    assert table_waiter(alpha) == asha_id
    for stranger in (cook_id, beta.owner_id):  # not on duty here; the second is not even of this restaurant
        refused = put(owner, path, {"user_id": str(stranger)})
        assert refused.status_code == 409 and refused.json()["code"] == "NOT_ON_DUTY"
    assert table_waiter(alpha) == asha_id
    assert put(owner, path, {"user_id": None}).status_code == 200


def test_going_off_duty_empties_the_section(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    put(ravi, waiter_path(alpha.table_id), {"user_id": str(ravi_id)})
    off = put(ravi, duty_path(alpha), {"on_duty": False})
    assert off.status_code == 200 and off.json()["duty"] == []
    assert table_waiter(alpha) is None and dispatch.route(alpha.table_id) is None
    events = all_rows("""SELECT payload FROM domain_event WHERE outlet_id = %s AND event_type = 'duty.changed'
                         ORDER BY id""", [alpha.outlet_id])
    assert [event["payload"] for event in events] == [{"user_id": str(ravi_id), "on_duty": True},
                                                      {"user_id": str(ravi_id), "on_duty": False}]
    actions = all_rows("SELECT action FROM audit_event WHERE action IN ('duty.on', 'duty.off')")
    assert sorted(row["action"] for row in actions) == ["duty.off", "duty.on"]
    # The row stays: tables and tasks reference it.
    assert one("SELECT count(*) AS n FROM floor_duty WHERE user_id = %s", [ravi_id])["n"] == 1


def test_a_manager_switches_someone_off_duty_but_nobody_switches_another_person_on(alpha, beta):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    _, asha = member(alpha, "WAITER", "asha")
    owner = staff_client(alpha.owner_email)
    go_on_duty(ravi, alpha)
    assert put(asha, duty_path(alpha), {"on_duty": False, "user_id": str(ravi_id)}).status_code == 403
    assert put(owner, duty_path(alpha), {"on_duty": True, "user_id": str(ravi_id)}).status_code == 403
    assert put(owner, duty_path(alpha), {"on_duty": False, "user_id": str(ravi_id)}).json()["duty"] == []
    # Someone unknown here: nothing to do, nothing revealed.
    assert put(owner, duty_path(alpha), {"on_duty": False, "user_id": str(beta.owner_id)}).json()["duty"] == []


def test_signing_out_goes_off_duty(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    put(ravi, waiter_path(alpha.table_id), {"user_id": str(ravi_id)})
    assert post(ravi, "/api/v1/staff/logout", {}).status_code == 200
    assert table_waiter(alpha) is None
    assert dispatch.on_duty(alpha.outlet_id, ravi_id) is False
    assert ravi.get("/api/v1/staff/me").status_code == 401


@pytest.mark.parametrize("change", [{"active": False}, {"role": "KITCHEN"}])
def test_losing_the_role_ends_the_duty(alpha, change):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    put(ravi, waiter_path(alpha.table_id), {"user_id": str(ravi_id)})
    set_ctx(alpha.tenant_id, alpha.owner_id)
    membership = one("SELECT id FROM staff_membership WHERE user_id = %s", [ravi_id])["id"]
    changed = patch(staff_client(alpha.owner_email), f"/api/v1/staff/memberships/{membership}", change)
    assert changed.status_code == 200, changed.content
    assert table_waiter(alpha) is None
    assert dispatch.on_duty(alpha.outlet_id, ravi_id) is False


def test_a_guest_context_reads_duty_for_routing_but_only_staff_change_it(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    set_ctx(alpha.tenant_id)  # what a guest's request has: a tenant and no staff member
    assert dispatch.on_duty(alpha.outlet_id, ravi_id) is True
    assert execute("UPDATE floor_duty SET on_duty_until = NULL WHERE user_id = %s", [ravi_id]) == 0
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("INSERT INTO floor_duty(tenant_id, outlet_id, user_id) VALUES (%s, %s, %s)",
                [alpha.tenant_id, alpha.outlet_id, alpha.owner_id])
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DatabaseError), transaction.atomic():  # nobody deletes: the privilege is revoked
        execute("DELETE FROM floor_duty WHERE user_id = %s", [ravi_id])
    assert one("SELECT has_table_privilege('dinebridge_worker', 'floor_duty', 'SELECT') AS ok")["ok"] is False


def test_a_section_needs_a_duty_row_and_duty_is_private_to_the_restaurant(alpha, beta):
    _, ravi = member(beta, "WAITER", "ravi")
    go_on_duty(ravi, beta)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DatabaseError), transaction.atomic():
        # The owner has never been on duty here, so has no floor_duty row: the foreign key refuses.
        execute("UPDATE dining_table SET waiter_id = %s WHERE id = %s", [alpha.owner_id, alpha.table_id])
    assert Client().get(duty_path(alpha)).status_code == 401
    assert ravi.get(duty_path(alpha)).status_code == 403
```

In `tests/test_isolation.py`:

1. In `TENANT_TABLES`, add `"floor_duty",` between `"domain_mapping",` and `"item_variant",`.
2. After `test_ledgers_are_insert_only_and_credential_tokens_are_unreachable` add:

```python


def test_floor_tables_are_written_but_never_deleted_from():
    """Migration 008 gives the API role full DML on every new table; these revoke DELETE."""
    for table in ("floor_duty",):
        assert (_can(table, "SELECT"), _can(table, "INSERT"), _can(table, "UPDATE")) == (True, True, True), table
        assert _can(table, "DELETE") is False, table
```

3. In `_seed_every_tenant_table`, after the `INSERT INTO domain_mapping` statement add:

```python
    execute("""INSERT INTO floor_duty(tenant_id, outlet_id, user_id, on_duty_until)
               VALUES (%s, %s, %s, now() + interval '1 hour')""", [r.tenant_id, r.outlet_id, r.owner_id])
```

In `tests/test_route_isolation.py`, replace `for method in ("get", "post", "patch", "delete"):` with `for method in ("get", "post", "put", "patch", "delete"):` and `assert checked == 43` with `assert checked == 46`. Until now no staff route used `PUT`, so the sweep never tried one.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_duty.py tests/test_isolation.py tests/test_route_isolation.py -q`
Expected: `tests/test_duty.py` fails to import (`cannot import name 'dispatch' from 'api'`); the isolation tests fail with `relation "floor_duty" does not exist`; the route sweep fails with `assert 43 == 46`.

- [ ] **Step 3: Write `db/migrations/016_floor_duty_and_sections.sql`**

```sql
BEGIN;

-- Who is on the floor. One row per person per outlet, created the first time they go on duty and
-- never deleted (tasks and tables reference it). on_duty_until NULL or in the past: off duty.
CREATE TABLE floor_duty (
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  user_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  on_duty_until timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (outlet_id, user_id),
  UNIQUE (tenant_id, outlet_id, user_id),
  FOREIGN KEY (tenant_id, outlet_id) REFERENCES outlet(tenant_id, id) ON DELETE RESTRICT
);

-- Reading needs only the tenant: a guest's call is routed inside the guest's own transaction, and
-- the table holds user IDs and a timestamp, no names. Writing needs a signed-in member of the tenant.
ALTER TABLE floor_duty ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_read ON floor_duty FOR SELECT USING (tenant_id = app_tenant());
CREATE POLICY staff_insert ON floor_duty FOR INSERT
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
CREATE POLICY staff_update ON floor_duty FOR UPDATE
  USING (tenant_id = app_tenant() AND app_staff_in_tenant())
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
-- Migration 008 grants the API role full DML on every new table. Rows here are never deleted.
REVOKE DELETE ON floor_duty FROM dinebridge_app;

-- A table's section: the one waiter new calls and ready food at this table are routed to.
ALTER TABLE dining_table
  ADD COLUMN waiter_id uuid,
  ADD CONSTRAINT dining_table_waiter_fkey FOREIGN KEY (tenant_id, outlet_id, waiter_id)
    REFERENCES floor_duty(tenant_id, outlet_id, user_id) ON DELETE RESTRICT;
CREATE INDEX dining_table_waiter_idx ON dining_table(waiter_id) WHERE waiter_id IS NOT NULL;

INSERT INTO schema_migration(version) VALUES ('016_floor_duty_and_sections');
COMMIT;
```

- [ ] **Step 4: Write `api/dispatch.py`**

This is the first part of the module: duty and sections. `Kind` and the empty `KINDS` are here already because going off duty returns a person's unanswered tasks to the pool, for every kind of task there is; Tasks 5 and 7 add the two kinds.

```python
"""Who is responsible for what on the floor: duty, table sections, waiter calls and delivery tasks.

A task is a service_request (a guest's call) or a delivery_task (ready food for one visit). Both
have the same lifecycle, written once here:

    OPEN (maybe assigned, nobody has reacted) -> ACKNOWLEDGED (one named person) -> closed

Lock order for every task action: the dining_table row, then the task row, events last.
"""
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction

from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.context import TenantContext
from api.security.policy import MANAGERS
from api.services import append_event, audit

DUTY_ROLES = frozenset({"OWNER", "MANAGER", "WAITER"})


@dataclass(frozen=True)
class Kind:
    """One kind of task. Every string here is fixed in this file and safe to put into SQL."""
    table: str
    event: str       # prefix of its events and audit actions
    id_key: str      # name of the task's ID in event payloads
    escalate: str    # SERVICE_TIMINGS key: when another waiter may take an unanswered task
    label: str
    not_found: str
    columns: str     # kind-specific columns of the staff snapshot
    names: bool      # whether the row keeps the acknowledging waiter's first name for guests


# Filled in by the tasks that add each kind of task: calls (service_request), deliveries (delivery_task).
KINDS = {}


# --- duty and sections -------------------------------------------------------------------------

def on_duty(outlet_id, user_id):
    return one("SELECT 1 AS yes FROM floor_duty WHERE outlet_id = %s AND user_id = %s AND on_duty_until > now()",
               [outlet_id, user_id]) is not None


def route(table_id):
    """Who a new task at this table goes to: the table's waiter while on duty, otherwise nobody.
    Reads floor_duty and never staff_membership, so it also works inside a guest's transaction."""
    row = one(
        """SELECT dt.waiter_id FROM dining_table dt
           JOIN floor_duty fd ON fd.outlet_id = dt.outlet_id AND fd.user_id = dt.waiter_id
           WHERE dt.id = %s AND fd.on_duty_until > now()""",
        [table_id],
    )
    return row["waiter_id"] if row else None


def go_on_duty(tenant_id, outlet_id, user_id):
    with transaction.atomic():
        execute(
            """INSERT INTO floor_duty(tenant_id, outlet_id, user_id, on_duty_until)
               VALUES (%s, %s, %s, now() + make_interval(hours => %s))
               ON CONFLICT (outlet_id, user_id)
               DO UPDATE SET on_duty_until = EXCLUDED.on_duty_until, updated_at = now()""",
            [tenant_id, outlet_id, user_id, settings.SERVICE_TIMINGS["DUTY_HOURS"]],
        )
        audit(tenant_id, outlet_id, user_id, "duty.on", "staff_user", user_id)
        append_event(tenant_id, outlet_id, "duty.changed", {"user_id": str(user_id), "on_duty": True})


def go_off_duty(tenant_id, outlet_id, user_id, actor_id):
    """Their tables lose their waiter and the tasks they have not answered return to the pool.
    Tasks they acknowledged stay with them and show on the manager's attention list.
    Tables are locked before tasks, in ID order. Returns False for someone who was not on duty."""
    with transaction.atomic():
        if not on_duty(outlet_id, user_id):
            return False
        all_rows("SELECT id FROM dining_table WHERE outlet_id = %s AND waiter_id = %s ORDER BY id FOR UPDATE",
                 [outlet_id, user_id])
        execute("UPDATE dining_table SET waiter_id = NULL, updated_at = now() WHERE outlet_id = %s AND waiter_id = %s",
                [outlet_id, user_id])
        for kind in KINDS.values():
            execute(f"""UPDATE {kind.table} SET assigned_to_id = NULL, assigned_by_id = NULL, assigned_at = NULL
                        WHERE outlet_id = %s AND assigned_to_id = %s AND status = 'OPEN'""", [outlet_id, user_id])
        execute("UPDATE floor_duty SET on_duty_until = now(), updated_at = now() WHERE outlet_id = %s AND user_id = %s",
                [outlet_id, user_id])
        audit(tenant_id, outlet_id, actor_id, "duty.off", "staff_user", user_id)
        append_event(tenant_id, outlet_id, "duty.changed", {"user_id": str(user_id), "on_duty": False})
    return True


def end_duty_without_role(tenant_id, user_id, actor_id):
    """After a membership change: off duty wherever the person no longer holds a role that may be on
    duty. Guest transactions cannot read staff_membership, so routing trusts floor_duty; this hook
    and off_duty_everywhere are what keep it honest."""
    rows = all_rows(
        """SELECT fd.outlet_id FROM floor_duty fd
           WHERE fd.tenant_id = %s AND fd.user_id = %s AND fd.on_duty_until > now()
             AND NOT EXISTS (SELECT 1 FROM staff_membership m
                             WHERE m.user_id = fd.user_id AND m.tenant_id = fd.tenant_id AND m.active
                               AND m.role IN ('OWNER', 'MANAGER', 'WAITER')
                               AND (m.outlet_id IS NULL OR m.outlet_id = fd.outlet_id))
           ORDER BY fd.outlet_id""",
        [tenant_id, user_id],
    )
    for row in rows:
        go_off_duty(tenant_id, row["outlet_id"], user_id, actor_id)


def off_duty_everywhere(user_id):
    """Sign-out: off duty in every outlet of the account. The caller has set app.staff_id to user_id,
    which makes the member's own memberships readable. Leaves a staff-only context behind."""
    tenants = all_rows("SELECT DISTINCT tenant_id FROM staff_membership WHERE user_id = %s AND active", [user_id])
    for tenant in tenants:
        TenantContext.set(tenant_id=tenant["tenant_id"], staff_id=user_id)
        outlets = all_rows("""SELECT outlet_id FROM floor_duty WHERE user_id = %s AND on_duty_until > now()
                              ORDER BY outlet_id""", [user_id])
        for row in outlets:
            go_off_duty(tenant["tenant_id"], row["outlet_id"], user_id, user_id)
    TenantContext.set(staff_id=user_id)


def duty_snapshot(outlet_id):
    """Everyone on duty at the outlet, with the tables of their section."""
    return all_rows(
        """SELECT fd.user_id, u.full_name, fd.on_duty_until,
                  coalesce((SELECT jsonb_agg(dt.id ORDER BY dt.label) FROM dining_table dt
                            WHERE dt.outlet_id = fd.outlet_id AND dt.waiter_id = fd.user_id AND dt.active),
                           '[]'::jsonb) AS table_ids
           FROM floor_duty fd JOIN staff_user u ON u.id = fd.user_id
           WHERE fd.outlet_id = %s AND fd.on_duty_until > now()
           ORDER BY u.full_name, fd.user_id""",
        [outlet_id],
    )


def set_table_waiter(table_id, actor_id, roles, user_id):
    """Put a table into someone's section (user_id) or take it out of every section (None).
    A waiter may take a table nobody on duty holds and drop their own; a manager moves any table."""
    with transaction.atomic():
        table = one(
            """SELECT dt.id, dt.tenant_id, dt.outlet_id, dt.waiter_id,
                      (fd.on_duty_until > now()) IS TRUE AS waiter_on_duty
               FROM dining_table dt
               LEFT JOIN floor_duty fd ON fd.outlet_id = dt.outlet_id AND fd.user_id = dt.waiter_id
               WHERE dt.id = %s AND dt.active FOR UPDATE OF dt""",
            [table_id],
        )
        if not table:
            raise DomainError("TABLE_NOT_FOUND", "Table not found.", 404)
        if not roles & MANAGERS:
            if user_id is None and table["waiter_id"] != actor_id:
                raise DomainError("FORBIDDEN", "You can only drop a table of your own section.", 403)
            if user_id is not None and user_id != actor_id:
                raise DomainError("FORBIDDEN", "Only a manager gives a table to someone else.", 403)
            if user_id is not None and table["waiter_id"] not in (None, actor_id) and table["waiter_on_duty"]:
                raise DomainError("TABLE_TAKEN", "Another waiter has this table. Ask a manager to move it.", 409)
        if user_id is not None and not on_duty(table["outlet_id"], user_id):
            raise DomainError("NOT_ON_DUTY", "That person is not on duty at this outlet.", 409)
        execute("UPDATE dining_table SET waiter_id = %s, updated_at = now() WHERE id = %s", [user_id, table_id])
        audit(table["tenant_id"], table["outlet_id"], actor_id, "table.waiter_changed", "dining_table", table_id,
              before={"waiter_id": str(table["waiter_id"]) if table["waiter_id"] else None},
              after={"waiter_id": str(user_id) if user_id else None})
        append_event(table["tenant_id"], table["outlet_id"], "table.waiter_changed",
                     {"table_id": str(table_id), "waiter_id": str(user_id) if user_id else None})
    return {"table_id": table_id, "waiter_id": user_id}
```

- [ ] **Step 5: Routes**

Append to `api/serializers.py`:

```python
class DutyInput(serializers.Serializer):
    on_duty = serializers.BooleanField()
    user_id = serializers.UUIDField(required=False, allow_null=True)


class AssignInput(serializers.Serializer):
    """Who gets a table or a task. null means nobody."""
    user_id = serializers.UUIDField(allow_null=True)
```

In `api/floor_views.py`, replace the import block with:

```python
from rest_framework.response import Response

from api import dispatch, visits
from api.errors import DomainError
from api.security.policy import MANAGERS, AccessPolicy, staff_route
from api.serializers import AssignInput, DutyInput, VoidInput
```

and append:

```python
@staff_route(["GET", "PUT"], entity="outlet")
def duty(request, principal, target, outlet_id):
    """GET: who is on duty (all staff). PUT {on_duty, user_id?}: yourself on or off (owner, manager,
    waiter), or another person off (owner, manager)."""
    if request.method == "PUT":
        serializer = DutyInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user_id = data.get("user_id") or principal.id
        if user_id != principal.id:
            AccessPolicy.require_role(target, MANAGERS)
            if data["on_duty"]:
                raise DomainError("FORBIDDEN", "People go on duty themselves.", 403)
        else:
            AccessPolicy.require_role(target, dispatch.DUTY_ROLES)
        if data["on_duty"]:
            dispatch.go_on_duty(target.tenant_id, outlet_id, principal.id)
        else:
            dispatch.go_off_duty(target.tenant_id, outlet_id, user_id, principal.id)
    return Response({"outlet_id": outlet_id, "duty": dispatch.duty_snapshot(outlet_id)})


@staff_route(["PUT"], entity="table", roles=FLOOR)
def table_waiter(request, principal, target, table_id):
    serializer = AssignInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(dispatch.set_table_waiter(table_id, principal.id, target.roles,
                                              serializer.validated_data["user_id"]))
```

In `dinebridge/urls.py`, add after the `floor_views.visit_void` line:

```python
    path("api/v1/staff/outlets/<uuid:outlet_id>/duty", floor_views.duty),
    path("api/v1/staff/tables/<uuid:table_id>/waiter", floor_views.table_waiter),
```

- [ ] **Step 6: The two hooks that keep `floor_duty` honest**

A guest's transaction cannot read `staff_membership`, so routing trusts `floor_duty`. Duty therefore has to end when the person signs out or loses the role.

In `api/views.py`, replace `from api import admin_views, catalog, eta, outbox, services, staff, streams` with `from api import admin_views, catalog, dispatch, eta, outbox, services, staff, streams`, and in `staff_logout` replace

```python
    if principal:
        TenantContext.set(staff_id=principal.id)
        SessionStore.revoke(principal.session_id)
```

with

```python
    if principal:
        TenantContext.set(staff_id=principal.id)
        try:
            dispatch.off_duty_everywhere(principal.id)
        except Exception:  # signing out must work even if this fails; duty also ends by itself
            logger.exception("Could not take the member off duty at sign-out")
            TenantContext.set(staff_id=principal.id)
        SessionStore.revoke(principal.session_id)
```

In `api/team.py`, add `from api import dispatch` on the line before `from api.db import all_rows, execute, one`, and in `TeamService.update` replace

```python
                if row["active"] and not new_active:
                    SessionStore.revoke_all(row["user_id"])
```

with

```python
                if row["active"] and not new_active:
                    SessionStore.revoke_all(row["user_id"])
                # A person who may no longer be on the floor must stop receiving its tasks.
                dispatch.end_duty_without_role(self.target.tenant_id, row["user_id"], self.principal.id)
```

- [ ] **Step 7: Run**

Run: `uv run pytest tests/test_duty.py tests/test_isolation.py tests/test_route_isolation.py -q`
Expected: `25 passed` (12 + 12 + 1).

Run: `uv run pytest -q`
Expected: every test passes, `tests/test_team.py` included (deactivating a member who was never on duty finds no `floor_duty` row and does nothing).

- [ ] **Step 8: Commit**

```bash
git add db/migrations/016_floor_duty_and_sections.sql api/dispatch.py api/floor_views.py api/serializers.py api/views.py api/team.py dinebridge/urls.py tests/test_duty.py tests/test_isolation.py tests/test_route_isolation.py
git commit -m "feat(floor): duty register and table sections"
```

---

### Task 5: Waiter calls with one responsible person

The migration and the code ship together: once the unique index is per visit, the old `service_requests` view would answer 500 to a second phone at a table.

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| A guest who has only scanned can call; the call starts the visit (`OPEN` without a gate, `PENDING` under one) | `test_a_guest_who_has_only_scanned_can_call_and_that_starts_the_visit`, `test_under_a_gate_a_call_starts_a_pending_visit` |
| One active call per visit and kind; a second phone gets the same row with its reasons merged; the database is the backstop | `test_a_second_phone_gets_the_same_call_back_with_its_reasons_merged`, `test_the_database_allows_one_active_call_per_visit_and_kind` |
| The guest is told a first name only after the waiter has answered, and no staff identifier ever | `test_the_guest_sees_a_first_name_only_once_the_waiter_has_answered` |
| Guests hear `service_request.updated`, `.acknowledged`, `.released`; never `.assigned`, `duty.changed` or `table.waiter_changed` | `test_guests_hear_about_answers_and_never_about_assignment_or_duty` |
| Role matrix: waiter cannot assign; claiming needs duty; an answered call cannot be taken or resolved by another waiter; take-over only after the escalation time; assignment only to someone on duty at this outlet; cashier still resolves; kitchen cannot | the tests under "who may do what" |
| Another tenant's request or outlet: 403, nothing changes, nothing listed | `test_tasks_never_cross_restaurants`, the route sweep (count 50) |

**Files:**
- Create: `db/migrations/017_service_request_dispatch.sql`, `tests/test_calls.py`
- Modify: `api/dispatch.py`, `api/staff.py`, `api/views.py`, `api/floor_views.py`, `api/serializers.py`, `api/streams.py`, `dinebridge/urls.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_calls.py`:

```python
"""Waiter calls: the guest's side, routing, and who may do what with a call."""
import json

import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import dispatch, staff, streams
from api.db import all_rows, execute, one
from tests.factory import (event_types, go_on_duty, make_table, member, post, put, scan, scan_and_order,
                           set_ctx, set_gate, staff_client)

CALL = "/api/v1/service-requests"


def call(guest, **body):
    return post(guest, CALL, {"kind": "WAITER", **body})


def action(client, request_id, name, body=None):
    return post(client, f"/api/v1/staff/service-requests/{request_id}/{name}", body or {})


def row(restaurant, request_id):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return one("""SELECT status, assigned_to_id, assigned_by_id, assigned_at, acknowledged_at, acknowledged_name,
                         resolved_by_id FROM service_request WHERE id = %s""", [request_id])


def waiter_with_table(restaurant, name="ravi", table_id=None):
    """A waiter on duty whose section holds the table. Returns (user_id, client)."""
    user_id, client = member(restaurant, "WAITER", name)
    go_on_duty(client, restaurant)
    taken = put(client, f"/api/v1/staff/tables/{table_id or restaurant.table_id}/waiter", {"user_id": str(user_id)})
    assert taken.status_code == 200, taken.content
    return user_id, client


def seated_guest(restaurant):
    guest = Client()
    scan(guest, restaurant)
    return guest


# --- the guest's side ---------------------------------------------------------------------------

def test_a_guest_who_has_only_scanned_can_call_and_that_starts_the_visit(alpha):
    guest = seated_guest(alpha)
    made = call(guest)
    assert made.status_code == 201, made.content
    assert made.json()["status"] == "OPEN" and made.json()["acknowledged_name"] is None
    assert set(made.json()) == {"id", "kind", "status", "reasons", "note", "requested_at", "acknowledged_name"}
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visit = one("SELECT id, status FROM dining_visit WHERE table_id = %s", [alpha.table_id])
    assert visit["status"] == "OPEN"
    assert one("SELECT visit_id FROM browser_access WHERE table_id = %s", [alpha.table_id])["visit_id"] == visit["id"]
    assert one("SELECT count(*) AS n FROM orders")["n"] == 0
    assert event_types(alpha) == ["service_request.opened"]


@pytest.mark.parametrize("gate", ["ACCEPT_FIRST_ORDER", "STAFF_OPENS"])
def test_under_a_gate_a_call_starts_a_pending_visit(alpha, gate):
    set_gate(alpha, gate)
    assert call(seated_guest(alpha)).status_code == 201
    set_ctx(alpha.tenant_id)
    assert one("SELECT status FROM dining_visit WHERE table_id = %s", [alpha.table_id])["status"] == "PENDING"
    assert event_types(alpha) == ["visit.pending", "service_request.opened"]


def test_a_second_phone_gets_the_same_call_back_with_its_reasons_merged(alpha):
    first, second = seated_guest(alpha), seated_guest(alpha)
    made = call(first, reasons=["WATER"])
    again = call(second, reasons=["CUTLERY", "WATER"], note="Two spoons please")
    assert (made.status_code, again.status_code) == (201, 200)
    assert again.json()["id"] == made.json()["id"]
    assert again.json()["reasons"] == ["WATER", "CUTLERY"] and again.json()["note"] == "Two spoons please"
    unchanged = call(first, reasons=["WATER"], note="A different note")
    assert unchanged.status_code == 200 and unchanged.json()["note"] == "Two spoons please"
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM service_request")["n"] == 1
    assert event_types(alpha) == ["service_request.opened", "service_request.updated"]


def test_reasons_and_note_are_validated(alpha):
    guest = seated_guest(alpha)
    assert call(guest, reasons=["COFFEE"]).status_code == 400
    assert call(guest, note="x" * 121).status_code == 400
    assert post(guest, CALL, {"kind": "MANAGER"}).status_code == 400


def test_the_bill_can_be_asked_for_only_when_there_is_something_to_bill(alpha):
    guest = seated_guest(alpha)
    nothing = post(guest, CALL, {"kind": "BILL"})
    assert nothing.status_code == 409 and nothing.json()["code"] == "NOTHING_TO_BILL"
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM dining_visit")["n"] == 0  # a refused call starts no visit
    scan_and_order(guest, alpha)
    assert post(guest, CALL, {"kind": "BILL"}).status_code == 201
    assert call(guest).status_code == 201  # one active call per kind: the waiter call is separate


def test_the_bill_cannot_be_asked_for_while_the_table_is_not_confirmed(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    guest = Client()
    scan_and_order(guest, alpha)
    assert post(guest, CALL, {"kind": "BILL"}).json()["code"] == "NOTHING_TO_BILL"


def test_calls_work_while_ordering_is_paused_but_not_at_a_removed_table(alpha):
    guest = seated_guest(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet SET ordering_enabled = false WHERE id = %s", [alpha.outlet_id])
    assert call(guest).status_code == 201
    other = seated_guest(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE dining_table SET active = false WHERE id = %s", [alpha.table_id])
    assert call(other).json()["code"] == "TABLE_UNAVAILABLE"


def test_the_database_allows_one_active_call_per_visit_and_kind(alpha):
    guest = seated_guest(alpha)
    made = call(guest).json()
    set_ctx(alpha.tenant_id)
    copy = """INSERT INTO service_request(tenant_id, outlet_id, visit_id, browser_access_id, kind)
              SELECT tenant_id, outlet_id, visit_id, browser_access_id, kind FROM service_request WHERE id = %s"""
    with pytest.raises(DatabaseError), transaction.atomic():
        execute(copy, [made["id"]])
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.resolve_request(made["id"], alpha.owner_id)
    assert execute(copy, [made["id"]]) == 1  # a resolved call no longer blocks a new one


# --- routing and what the guest is told ---------------------------------------------------------

def test_a_call_goes_to_the_tables_waiter_while_they_are_on_duty(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    made = call(seated_guest(alpha)).json()
    assigned = row(alpha, made["id"])
    assert assigned["status"] == "OPEN" and assigned["assigned_to_id"] == ravi_id
    assert assigned["assigned_by_id"] is None and assigned["assigned_at"] is not None
    task = ravi.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()["requests"][0]
    assert (task["id"], task["assigned_to_id"], task["assigned_to_name"]) == (made["id"], str(ravi_id), "Ravi Tester")
    assert task["table_label"] == "T1" and task["assignee_on_duty"] is True and task["kind"] == "WAITER"


def test_with_nobody_on_duty_at_the_table_a_call_is_unassigned(alpha):
    ravi_id, _ = waiter_with_table(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE floor_duty SET on_duty_until = now() - interval '1 second' WHERE user_id = %s", [ravi_id])
    made = call(seated_guest(alpha)).json()
    assert row(alpha, made["id"])["assigned_to_id"] is None


def test_the_guest_sees_a_first_name_only_once_the_waiter_has_answered(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    guest = seated_guest(alpha)
    made = call(guest).json()
    assert made["acknowledged_name"] is None  # assigned, but Ravi has not reacted
    claimed = action(ravi, made["id"], "claim")
    assert claimed.status_code == 200 and claimed.json()["status"] == "ACKNOWLEDGED", claimed.content
    told = call(guest)
    assert told.status_code == 200 and told.json()["status"] == "ACKNOWLEDGED"
    assert told.json()["acknowledged_name"] == "Ravi"
    for secret in (str(ravi_id), "Tester", "ravi@", "assigned"):
        assert secret not in told.content.decode()
    assert action(ravi, made["id"], "release").status_code == 200
    assert call(guest).json()["acknowledged_name"] is None
    assert event_types(alpha)[-3:] == ["service_request.opened", "service_request.acknowledged",
                                       "service_request.released"]


def test_guests_hear_about_answers_and_never_about_assignment_or_duty():
    mine = "11111111-1111-1111-1111-111111111111"
    for kind in ("service_request.updated", "service_request.acknowledged", "service_request.released"):
        frame = streams.guest_frame({"id": 3, "type": kind, "visit_id": mine, "payload": {"request_id": "r"}}, mine)
        assert json.loads(frame.split("data: ", 1)[1]) == {"id": 3, "type": kind}
    assigned = {"id": 4, "type": "service_request.assigned", "visit_id": mine, "payload": {"assigned_to_id": "u"}}
    assert streams.guest_frame(assigned, mine) is None
    for kind in ("duty.changed", "table.waiter_changed"):
        assert streams.guest_frame({"id": 5, "type": kind, "visit_id": None, "payload": {"user_id": "u"}}, mine) is None


# --- who may do what ----------------------------------------------------------------------------

def test_claiming_needs_duty_and_assigning_needs_a_manager(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    made = call(seated_guest(alpha)).json()
    off_duty = action(ravi, made["id"], "claim")
    assert off_duty.status_code == 409 and off_duty.json()["code"] == "NOT_ON_DUTY"
    go_on_duty(ravi, alpha)
    assert action(ravi, made["id"], "assign", {"user_id": str(ravi_id)}).status_code == 403
    assert action(ravi, made["id"], "claim").status_code == 200
    assert action(ravi, made["id"], "claim").status_code == 200  # a double tap changes nothing
    claimed = row(alpha, made["id"])
    assert (claimed["status"], claimed["assigned_to_id"], claimed["acknowledged_name"]) == ("ACKNOWLEDGED", ravi_id, "Ravi")
    assert claimed["assigned_by_id"] is None  # self-claimed


def test_a_call_someone_answered_cannot_be_taken_or_resolved_by_another_waiter(alpha):
    _, ravi = waiter_with_table(alpha)
    _, asha = member(alpha, "WAITER", "asha")
    go_on_duty(asha, alpha)
    made = call(seated_guest(alpha)).json()
    action(ravi, made["id"], "claim")
    for name in ("claim", "resolve"):
        refused = action(asha, made["id"], name)
        assert refused.status_code == 409 and refused.json()["code"] == "TASK_TAKEN", name
        assert refused.json()["details"] == {"holder_name": "Ravi"}
    assert action(asha, made["id"], "release").status_code == 403
    assert row(alpha, made["id"])["status"] == "ACKNOWLEDGED"


def test_an_unanswered_call_can_be_taken_over_after_the_escalation_time_and_not_before(alpha):
    ravi_id, _ = waiter_with_table(alpha)
    asha_id, asha = member(alpha, "WAITER", "asha")
    go_on_duty(asha, alpha)
    made = call(seated_guest(alpha)).json()
    early = action(asha, made["id"], "claim")
    assert early.status_code == 409 and early.json()["code"] == "TASK_TAKEN"
    assert row(alpha, made["id"])["assigned_to_id"] == ravi_id
    execute("UPDATE service_request SET assigned_at = assigned_at - interval '120 seconds' WHERE id = %s", [made["id"]])
    assert action(asha, made["id"], "claim").status_code == 200
    taken = row(alpha, made["id"])
    assert (taken["status"], taken["assigned_to_id"], taken["acknowledged_name"]) == ("ACKNOWLEDGED", asha_id, "Asha")


def test_a_call_whose_waiter_went_off_duty_is_up_for_grabs(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    _, asha = member(alpha, "WAITER", "asha")
    go_on_duty(asha, alpha)
    second_table, second_qr = make_table(alpha, "T2")
    put(ravi, f"/api/v1/staff/tables/{second_table}/waiter", {"user_id": str(ravi_id)})
    unanswered = call(seated_guest(alpha)).json()
    other_guest = Client()
    scan(other_guest, alpha, second_qr)
    answered = call(other_guest).json()
    action(ravi, answered["id"], "claim")

    assert put(ravi, f"/api/v1/staff/outlets/{alpha.outlet_id}/duty", {"on_duty": False}).status_code == 200
    assert row(alpha, unanswered["id"])["assigned_to_id"] is None       # back in the pool
    kept = row(alpha, answered["id"])
    assert (kept["status"], kept["assigned_to_id"]) == ("ACKNOWLEDGED", ravi_id)  # the manager sees this one
    tasks = asha.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()["requests"]
    assert {task["id"]: task["assignee_on_duty"] for task in tasks} == {unanswered["id"]: False, answered["id"]: False}
    assert action(asha, unanswered["id"], "claim").status_code == 200


def test_a_manager_assigns_reassigns_and_unassigns(alpha, beta):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    cook_id, _ = member(alpha, "KITCHEN", "cook")
    owner = staff_client(alpha.owner_email)
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    made = call(seated_guest(alpha)).json()
    for stranger in (cook_id, beta.owner_id):
        refused = action(owner, made["id"], "assign", {"user_id": str(stranger)})
        assert refused.status_code == 409 and refused.json()["code"] == "NOT_ON_DUTY"

    assert action(owner, made["id"], "assign", {"user_id": str(ravi_id)}).status_code == 200
    given = row(alpha, made["id"])
    assert (given["status"], given["assigned_to_id"], given["assigned_by_id"]) == ("OPEN", ravi_id, alpha.owner_id)
    action(ravi, made["id"], "claim")
    assert row(alpha, made["id"])["assigned_by_id"] == alpha.owner_id  # still the manager's assignment

    assert action(owner, made["id"], "assign", {"user_id": str(asha_id)}).status_code == 200
    moved = row(alpha, made["id"])
    assert (moved["status"], moved["assigned_to_id"], moved["acknowledged_name"]) == ("OPEN", asha_id, None)
    assert event_types(alpha)[-2:] == ["service_request.assigned", "service_request.released"]

    assert action(owner, made["id"], "assign", {"user_id": None}).status_code == 200
    pooled = row(alpha, made["id"])
    assert (pooled["assigned_to_id"], pooled["assigned_by_id"], pooled["assigned_at"]) == (None, None, None)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'service_request.assigned'")["n"] == 3


def test_who_may_resolve_a_call(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    _, cook = member(alpha, "KITCHEN", "cook")
    _, cashier = member(alpha, "CASHIER", "cashier")
    guest = seated_guest(alpha)
    first = call(guest).json()
    assert action(cook, first["id"], "resolve").status_code == 403
    off_duty = action(ravi, first["id"], "resolve")
    assert off_duty.status_code == 409 and off_duty.json()["code"] == "NOT_ON_DUTY"
    go_on_duty(ravi, alpha)
    assert action(ravi, first["id"], "resolve").status_code == 200
    done = row(alpha, first["id"])
    # A waiter who resolves a call nobody held is recorded as the one who took it.
    assert (done["status"], done["assigned_to_id"], done["resolved_by_id"]) == ("RESOLVED", ravi_id, ravi_id)
    assert action(ravi, first["id"], "resolve").status_code == 200  # again: nothing changes
    closed = action(ravi, first["id"], "claim")
    assert closed.status_code == 409 and closed.json()["code"] == "TASK_CLOSED"

    second = call(guest).json()
    assert second["id"] != first["id"]
    action(ravi, second["id"], "claim")
    assert action(cashier, second["id"], "resolve").status_code == 200  # the cashier still may, as before
    assert row(alpha, second["id"])["assigned_to_id"] == ravi_id
    assert event_types(alpha).count("service_request.resolved") == 2


def test_an_answered_call_still_counts_as_unfinished(alpha):
    _, ravi = waiter_with_table(alpha)
    guest = Client()
    order = scan_and_order(guest, alpha)
    made = call(guest).json()
    action(ravi, made["id"], "claim")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert staff.reconciliation(order["visit_id"])["open_service_requests"] == 1
    assert staff.tables_snapshot(alpha.outlet_id)["tables"][0]["open_requests"] == 1
    listed = ravi.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/service-requests").json()["requests"]
    assert [(entry["id"], entry["status"]) for entry in listed] == [(made["id"], "ACKNOWLEDGED")]


def test_the_tasks_snapshot_lists_calls_tables_to_confirm_duty_and_the_timings(alpha, settings):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    ravi_id, ravi = waiter_with_table(alpha)
    guest = Client()
    order = scan_and_order(guest, alpha)
    call(guest, reasons=["WATER"], note="No ice")
    snapshot = ravi.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()
    assert set(snapshot) == {"outlet_id", "requests", "deliveries", "pending_visits", "duty", "timings", "now"}
    assert snapshot["timings"] == settings.SERVICE_TIMINGS and snapshot["deliveries"] == []
    assert [(task["reasons"], task["note"], task["status"]) for task in snapshot["requests"]] == [(["WATER"], "No ice", "OPEN")]
    pending = snapshot["pending_visits"]
    assert [(visit["visit_id"], visit["table_label"], visit["waiter_id"]) for visit in pending] == [
        (order["visit_id"], "T1", str(ravi_id))]
    assert [(line["item_name"], line["quantity"], line["notes"]) for line in pending[0]["lines"]] == [("Biryani", 2, "Mild")]
    assert [(entry["user_id"], entry["table_ids"]) for entry in snapshot["duty"]] == [(str(ravi_id), [str(alpha.table_id)])]


def test_tasks_never_cross_restaurants(alpha, beta):
    made = call(seated_guest(beta)).json()
    owner = staff_client(alpha.owner_email)
    assert owner.get(f"/api/v1/staff/outlets/{beta.outlet_id}/tasks").status_code == 403
    for name in ("assign", "claim", "release", "resolve"):
        assert action(owner, made["id"], name, {"user_id": None}).status_code == 403
    set_ctx(alpha.tenant_id, alpha.owner_id)
    snapshot = dispatch.tasks_snapshot(beta.outlet_id)
    assert (snapshot["requests"], snapshot["pending_visits"], snapshot["duty"]) == ([], [], [])
    assert all_rows("SELECT id FROM service_request") == []
```

In `tests/test_route_isolation.py`, change `assert checked == 46` to `assert checked == 50`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_calls.py tests/test_route_isolation.py -q`
Expected: failures throughout: `409 NO_ACTIVE_VISIT` where 201 is expected, `KeyError: 'acknowledged_name'`, 404 for the new routes, `assert 46 == 50`.

- [ ] **Step 3: Write `db/migrations/017_service_request_dispatch.sql`**

The clean-up statement was run through `EXPLAIN` on the development database, which held no duplicates. On a database that has some, the `NOTICE` says how many were removed and each has an `audit_event` row.

```sql
BEGIN;

-- One active call per visit and kind. Until now it was one per phone, so a visit can hold several
-- open calls of one kind: keep the oldest. service_request is not a ledger; each removal is audited.
DO $$ DECLARE removed integer; BEGIN
  WITH ranked AS (
    SELECT id, row_number() OVER (PARTITION BY visit_id, kind ORDER BY requested_at, id) AS position
    FROM service_request WHERE status = 'OPEN'
  ), gone AS (
    DELETE FROM service_request sr USING ranked r
    WHERE sr.id = r.id AND r.position > 1
    RETURNING sr.id, sr.tenant_id, sr.outlet_id
  ), logged AS (
    INSERT INTO audit_event(tenant_id, outlet_id, action, entity_type, entity_id, reason)
    SELECT tenant_id, outlet_id, 'service_request.duplicate_removed', 'service_request', id,
           'migration 017: one active request per visit and kind'
    FROM gone RETURNING 1
  )
  SELECT count(*) INTO removed FROM logged;
  RAISE NOTICE 'service_request: removed % duplicate open request(s)', removed;
END $$;

ALTER TABLE service_request
  ADD COLUMN reasons text[] NOT NULL DEFAULT '{}'
    CONSTRAINT service_request_reasons_check CHECK (reasons <@ ARRAY['WATER','CUTLERY','OTHER']),
  ADD COLUMN note text NOT NULL DEFAULT ''
    CONSTRAINT service_request_note_check CHECK (length(note) <= 120),
  ADD COLUMN assigned_to_id uuid,
  ADD COLUMN assigned_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  ADD COLUMN assigned_at timestamptz,
  ADD COLUMN acknowledged_at timestamptz,
  -- The first word of the waiter's name, copied when they acknowledge: guests cannot read staff_user.
  ADD COLUMN acknowledged_name text
    CONSTRAINT service_request_acknowledged_name_check CHECK (length(acknowledged_name) BETWEEN 1 AND 40),
  ADD CONSTRAINT service_request_assignee_fkey FOREIGN KEY (tenant_id, outlet_id, assigned_to_id)
    REFERENCES floor_duty(tenant_id, outlet_id, user_id) ON DELETE RESTRICT,
  ADD CONSTRAINT service_request_assigned_check CHECK ((assigned_to_id IS NULL) = (assigned_at IS NULL));

ALTER TABLE service_request DROP CONSTRAINT service_request_status_check;
ALTER TABLE service_request ADD CONSTRAINT service_request_status_check
  CHECK (status IN ('OPEN','ACKNOWLEDGED','RESOLVED'));

-- Assignment is separate from acknowledgement: an OPEN call may have an assignee who has not reacted.
ALTER TABLE service_request DROP CONSTRAINT service_request_check;
ALTER TABLE service_request ADD CONSTRAINT service_request_check CHECK (
  (status = 'OPEN' AND acknowledged_at IS NULL AND acknowledged_name IS NULL
     AND resolved_at IS NULL AND resolved_by_id IS NULL) OR
  (status = 'ACKNOWLEDGED' AND assigned_to_id IS NOT NULL AND acknowledged_at IS NOT NULL
     AND acknowledged_name IS NOT NULL AND resolved_at IS NULL AND resolved_by_id IS NULL) OR
  (status = 'RESOLVED' AND resolved_at IS NOT NULL AND resolved_by_id IS NOT NULL));

DROP INDEX service_request_open_access_uq;
CREATE UNIQUE INDEX service_request_active_visit_uq ON service_request(visit_id, kind)
  WHERE status <> 'RESOLVED';
DROP INDEX service_request_open_outlet_idx;
CREATE INDEX service_request_open_outlet_idx ON service_request(outlet_id, requested_at)
  WHERE status <> 'RESOLVED';
CREATE INDEX service_request_assignee_idx ON service_request(assigned_to_id)
  WHERE status <> 'RESOLVED';

INSERT INTO schema_migration(version) VALUES ('017_service_request_dispatch');
COMMIT;
```

- [ ] **Step 4: Calls in `api/dispatch.py`**

1. Replace the import block and the `DUTY_ROLES` line at the top of the module (everything between the module docstring and `@dataclass(frozen=True)`) with:

```python
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from api import services
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.context import TenantContext
from api.security.policy import MANAGERS
from api.services import append_event, audit, emit

DUTY_ROLES = frozenset({"OWNER", "MANAGER", "WAITER"})
DESK_ROLES = frozenset({"OWNER", "MANAGER", "CASHIER"})  # may resolve any call
```

2. Replace the comment and the line `KINDS = {}` with:

```python
KINDS = {
    "request": Kind("service_request", "service_request", "request_id", "CALL_ESCALATE_SECONDS",
                    "Service request", "REQUEST_NOT_FOUND",
                    "t.kind, t.reasons, t.note, t.requested_at AS created_at", True),
}
```

3. Add `first_name` directly below `KINDS`, and append the rest at the end of the module:

```python
def first_name(full_name):
    """What a guest is told about the waiter who answered: the first word of their name, no more."""
    words = (full_name or "").split()
    return words[0][:40] if words else "Your waiter"


# --- the guest's side of a call ----------------------------------------------------------------

def request_service(access, kind_code, reasons, note):
    """A guest calls the team: allowed as soon as they have scanned, even while ordering is paused.
    One active call per visit and kind: a second phone gets the first one's call back, with its
    reasons merged in. Returns (the request as the guest may see it, created)."""
    with transaction.atomic():
        table = one(services.TABLE_FOR_UPDATE, [access["table_id"]])
        guest = services.locked_access(table, access["id"])
        if not services.serving(table):
            raise DomainError("TABLE_UNAVAILABLE", "This table is not in use. Please ask a team member.", 409)
        visit = services.active_visit(table["id"])
        if guest["visit_id"] and (not visit or guest["visit_id"] != visit["id"]):
            raise DomainError("VISIT_CLOSED", "This table visit has ended. Scan the QR code again.", 409)
        if kind_code == "BILL":
            billable = visit and visit["status"] != "PENDING" and one(
                "SELECT 1 AS found FROM orders WHERE visit_id = %s LIMIT 1", [visit["id"]])
            if not billable:
                raise DomainError("NOTHING_TO_BILL", "There is nothing to bill at this table yet.", 409)
        events = []
        if not visit:
            # Under either gate a call cannot confirm the guests are really here: staff do that.
            visit = services.start_visit(table, "OPEN" if table["visit_gate"] == "NONE" else "PENDING")
            if visit["status"] == "PENDING":
                events.append(("visit.pending", {"visit_id": str(visit["id"]), "table_id": str(table["id"])}))
        services.bind_access(guest, visit["id"])
        existing = one(
            """SELECT id, reasons, note FROM service_request
               WHERE visit_id = %s AND kind = %s AND status <> 'RESOLVED' FOR UPDATE""",
            [visit["id"], kind_code],
        )
        if existing:
            request_id = existing["id"]
            merged = existing["reasons"] + [reason for reason in reasons if reason not in existing["reasons"]]
            kept_note = existing["note"] or note
            if merged != existing["reasons"] or kept_note != existing["note"]:
                execute("UPDATE service_request SET reasons = %s, note = %s WHERE id = %s",
                        [merged, kept_note, request_id])
                events.append(("service_request.updated", {"request_id": str(request_id)}))
        else:
            waiter_id = route(table["id"])
            request_id = one(
                """INSERT INTO service_request(tenant_id, outlet_id, visit_id, browser_access_id, kind,
                                               reasons, note, assigned_to_id, assigned_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CASE WHEN %s::uuid IS NULL THEN NULL ELSE now() END)
                   RETURNING id""",
                [table["tenant_id"], table["outlet_id"], visit["id"], access["id"], kind_code,
                 reasons, note, waiter_id, waiter_id],
            )["id"]
            events.append(("service_request.opened", {"request_id": str(request_id), "kind": kind_code}))
        emit(table["tenant_id"], table["outlet_id"], events, visit["id"])
        saved = one(
            """SELECT id, kind, status, reasons, note, requested_at,
                      CASE WHEN status = 'ACKNOWLEDGED' THEN acknowledged_name END AS acknowledged_name
               FROM service_request WHERE id = %s""",
            [request_id],
        )
    return saved, not existing


# --- staff actions on a task -------------------------------------------------------------------

def _locked(kind, task_id):
    """Find the task's table without a lock, lock the table row, then the task, and read it again."""
    found = one(f"SELECT dv.table_id FROM {kind.table} t JOIN dining_visit dv ON dv.id = t.visit_id WHERE t.id = %s",
                [task_id])
    if not found:
        raise DomainError(kind.not_found, f"{kind.label} not found.", 404)
    one("SELECT id FROM dining_table WHERE id = %s FOR UPDATE", [found["table_id"]])
    task = one(
        f"""SELECT t.*, dv.table_id, u.full_name AS assignee_name,
                   (fd.on_duty_until > now()) IS TRUE AS assignee_on_duty,
                   extract(epoch FROM now() - t.assigned_at) AS assigned_seconds
            FROM {kind.table} t JOIN dining_visit dv ON dv.id = t.visit_id
            LEFT JOIN staff_user u ON u.id = t.assigned_to_id
            LEFT JOIN floor_duty fd ON fd.outlet_id = t.outlet_id AND fd.user_id = t.assigned_to_id
            WHERE t.id = %s FOR UPDATE OF t""",
        [task_id],
    )
    if task["table_id"] != found["table_id"]:
        raise DomainError("REVISION_CONFLICT", "This visit has just moved to another table. Refresh and try again.", 409)
    return task


def _require_active(task):
    if task["status"] not in ("OPEN", "ACKNOWLEDGED"):
        raise DomainError("TASK_CLOSED", "This task is already finished.", 409)


def _taken(task):
    return DomainError("TASK_TAKEN", f"{first_name(task['assignee_name'])} has this one.", 409,
                       {"holder_name": first_name(task["assignee_name"])})


def _payload(kind, task, **extra):
    payload = {kind.id_key: str(task["id"]), **extra}
    if kind.table == "delivery_task":
        payload["table_id"] = str(task["table_id"])
    return payload


def _summary(kind, task_id):
    return one(f"SELECT id, status, assigned_to_id, assigned_at, acknowledged_at FROM {kind.table} WHERE id = %s",
               [task_id])


def _reset(kind, task_id, assignee_id, assigned_by_id):
    """Back to OPEN with this assignee, or with none. Whoever now holds it has not reacted yet."""
    clear_name = ", acknowledged_name = NULL" if kind.names else ""
    execute(
        f"""UPDATE {kind.table} SET status = 'OPEN', assigned_to_id = %s, assigned_by_id = %s,
                assigned_at = CASE WHEN %s::uuid IS NULL THEN NULL ELSE now() END,
                acknowledged_at = NULL{clear_name} WHERE id = %s""",
        [assignee_id, assigned_by_id, assignee_id, task_id],
    )


def _waiter_may_finish(task, actor_id):
    """A waiter finishes their own task, or one that nobody on duty holds while they are on duty
    themselves. Returns True when they must be recorded as its assignee."""
    if task["assigned_to_id"] == actor_id:
        return False
    if task["assigned_to_id"] is not None and task["assignee_on_duty"]:
        raise _taken(task)
    if not on_duty(task["outlet_id"], actor_id):
        raise DomainError("NOT_ON_DUTY", "Go on duty to take tasks.", 409)
    return True


def assign(kind_name, task_id, actor_id, user_id):
    """A manager gives a task to someone on duty, or returns it to the pool (user_id None).
    An acknowledged task becomes OPEN again: its new holder has to claim it."""
    kind = KINDS[kind_name]
    with transaction.atomic():
        task = _locked(kind, task_id)
        _require_active(task)
        if user_id is not None and not on_duty(task["outlet_id"], user_id):
            raise DomainError("NOT_ON_DUTY", "That person is not on duty at this outlet.", 409)
        _reset(kind, task_id, user_id, actor_id if user_id else None)
        assignee = str(user_id) if user_id else None
        audit(task["tenant_id"], task["outlet_id"], actor_id, f"{kind.event}.assigned", kind.table, task_id,
              before={"assigned_to_id": str(task["assigned_to_id"]) if task["assigned_to_id"] else None,
                      "status": task["status"]},
              after={"assigned_to_id": assignee, "status": "OPEN"})
        events = [(f"{kind.event}.assigned", _payload(kind, task, assigned_to_id=assignee))]
        if task["status"] == "ACKNOWLEDGED":
            # Guests were told a name. This event is on their allow-list; .assigned is not.
            events.append((f"{kind.event}.released", _payload(kind, task)))
        emit(task["tenant_id"], task["outlet_id"], events, task["visit_id"])
        return _summary(kind, task_id)


def claim(kind_name, task_id, principal, roles):
    """ "On my way" / "Got it": the task now has one named person. Allowed for its assignee; for
    anyone on duty when it is unassigned, its assignee is off duty, or the assignee has not reacted
    within the escalation time; and for a manager on duty at any time."""
    kind = KINDS[kind_name]
    with transaction.atomic():
        task = _locked(kind, task_id)
        _require_active(task)
        mine = task["assigned_to_id"] == principal.id
        if task["status"] == "ACKNOWLEDGED":
            if mine:
                return _summary(kind, task_id)
            raise _taken(task)
        if not on_duty(task["outlet_id"], principal.id):
            raise DomainError("NOT_ON_DUTY", "Go on duty to take tasks.", 409)
        free = (task["assigned_to_id"] is None or mine or not task["assignee_on_duty"]
                or task["assigned_seconds"] >= settings.SERVICE_TIMINGS[kind.escalate])
        if not free and not roles & MANAGERS:
            raise _taken(task)
        set_name, name = (", acknowledged_name = %s", [first_name(principal.full_name)]) if kind.names else ("", [])
        # The CASE expressions read the row as it was: a self-claim or take-over starts a new assignment.
        execute(
            f"""UPDATE {kind.table} SET status = 'ACKNOWLEDGED', assigned_to_id = %s,
                    assigned_by_id = CASE WHEN assigned_to_id = %s THEN assigned_by_id END,
                    assigned_at = CASE WHEN assigned_to_id = %s THEN assigned_at ELSE now() END,
                    acknowledged_at = now(){set_name} WHERE id = %s""",
            [principal.id, principal.id, principal.id, *name, task_id],
        )
        audit(task["tenant_id"], task["outlet_id"], principal.id, f"{kind.event}.acknowledged", kind.table, task_id,
              before={"assigned_to_id": str(task["assigned_to_id"]) if task["assigned_to_id"] else None})
        emit(task["tenant_id"], task["outlet_id"], [(f"{kind.event}.acknowledged", _payload(kind, task))],
             task["visit_id"])
        return _summary(kind, task_id)


def release(kind_name, task_id, actor_id):
    """ "Can't do it": the person holding a task hands it back to the pool."""
    kind = KINDS[kind_name]
    with transaction.atomic():
        task = _locked(kind, task_id)
        _require_active(task)
        if task["assigned_to_id"] != actor_id:
            raise DomainError("FORBIDDEN", "Only the person holding a task can release it.", 403)
        _reset(kind, task_id, None, None)
        audit(task["tenant_id"], task["outlet_id"], actor_id, f"{kind.event}.released", kind.table, task_id)
        emit(task["tenant_id"], task["outlet_id"], [(f"{kind.event}.released", _payload(kind, task))],
             task["visit_id"])
        return _summary(kind, task_id)


def resolve_request(request_id, actor_id, roles):
    """ "Done". Owners, managers and cashiers resolve any call. A waiter resolves their own, or one
    nobody on duty holds, and is then recorded as its assignee. Repeating it changes nothing."""
    kind = KINDS["request"]
    with transaction.atomic():
        task = _locked(kind, request_id)
        if task["status"] != "RESOLVED":
            take = False if roles & DESK_ROLES else _waiter_may_finish(task, actor_id)
            execute(
                """UPDATE service_request SET status = 'RESOLVED', resolved_at = now(), resolved_by_id = %s,
                       assigned_to_id = CASE WHEN %s THEN %s ELSE assigned_to_id END,
                       assigned_by_id = CASE WHEN %s THEN NULL ELSE assigned_by_id END,
                       assigned_at = CASE WHEN %s THEN now() ELSE assigned_at END
                   WHERE id = %s""",
                [actor_id, take, actor_id, take, take, request_id],
            )
            audit(task["tenant_id"], task["outlet_id"], actor_id, "service_request.resolved", "service_request", request_id)
            append_event(task["tenant_id"], task["outlet_id"], "service_request.resolved",
                         {"request_id": str(request_id)}, task["visit_id"])
        return {"id": request_id, "status": "RESOLVED"}


# --- what the staff screens read ---------------------------------------------------------------

def _tasks(kind, outlet_id):
    return all_rows(
        f"""SELECT t.id, t.visit_id, dv.table_id, dt.label AS table_label, t.status, {kind.columns},
                   t.assigned_to_id, u.full_name AS assigned_to_name, t.assigned_by_id, t.assigned_at,
                   t.acknowledged_at, (fd.on_duty_until > now()) IS TRUE AS assignee_on_duty
            FROM {kind.table} t JOIN dining_visit dv ON dv.id = t.visit_id
            JOIN dining_table dt ON dt.id = dv.table_id
            LEFT JOIN staff_user u ON u.id = t.assigned_to_id
            LEFT JOIN floor_duty fd ON fd.outlet_id = t.outlet_id AND fd.user_id = t.assigned_to_id
            WHERE t.outlet_id = %s AND t.status IN ('OPEN','ACKNOWLEDGED') ORDER BY created_at, t.id""",
        [outlet_id],
    )


def _pending_visits(outlet_id):
    """Tables waiting for staff to confirm their guests, with what those guests asked for."""
    visits = all_rows(
        """SELECT dv.id AS visit_id, dv.table_id, dt.label AS table_label, dt.waiter_id, dv.started_at
           FROM dining_visit dv JOIN dining_table dt ON dt.id = dv.table_id
           WHERE dv.outlet_id = %s AND dv.status = 'PENDING' ORDER BY dv.started_at, dv.id""",
        [outlet_id],
    )
    held = all_rows(
        """SELECT o.visit_id, o.id AS order_id, o.display_ref, ol.item_name_snapshot AS item_name,
                  ol.variant_name_snapshot AS variant_name, ol.quantity, ol.notes
           FROM order_line ol JOIN orders o ON o.id = ol.order_id
           WHERE o.visit_id = ANY(%s) ORDER BY o.placed_at, o.id, ol.created_at, ol.id""",
        [[visit["visit_id"] for visit in visits]],
    ) if visits else []
    for visit in visits:
        visit["lines"] = [line for line in held if line["visit_id"] == visit["visit_id"]]
    return visits


def tasks_snapshot(outlet_id):
    """One read for the kitchen, waiter and floor screens. timings and now let them colour ages
    exactly as the server judges them, whatever the device's clock says."""
    return {"outlet_id": outlet_id,
            "requests": _tasks(KINDS["request"], outlet_id),
            "deliveries": [],  # delivery tasks arrive with migration 018
            "pending_visits": _pending_visits(outlet_id),
            "duty": duty_snapshot(outlet_id),
            "timings": dict(settings.SERVICE_TIMINGS),
            "now": timezone.now()}
```

Reading notes: every action goes through `_locked` (table row, then task row). `claim` is the one place that decides who may take a task; the frontend mirrors it in Task 15 so that "Take" is offered exactly when it will work. `resolve_request` replaces the body of `staff.resolve_request`.

- [ ] **Step 5: `api/staff.py`**

1. Replace the import block at the top of the file with:

```python
from django.db import transaction

from api import dispatch, eta, lines
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.policy import MANAGERS
from api.services import append_event, audit, emit
```

2. Replace the whole function `resolve_request` with:

```python
def resolve_request(request_id, actor_id):
    """Resolve a call with a manager's authority. Routes use dispatch.resolve_request with the caller's roles."""
    return dispatch.resolve_request(request_id, actor_id, MANAGERS)
```

3. An answered call is still unfinished. In `reconciliation`, replace `WHERE visit_id = %s AND status = 'OPEN') AS requests` with `WHERE visit_id = %s AND status <> 'RESOLVED') AS requests`. In `tables_snapshot`, replace `count(DISTINCT sr.id) FILTER (WHERE sr.status = 'OPEN') AS open_requests` with `count(DISTINCT sr.id) FILTER (WHERE sr.status <> 'RESOLVED') AS open_requests`.

- [ ] **Step 6: `api/views.py`**

1. Delete the line `from django.db import transaction` (nothing else in the module uses it after this step).

2. In `service_requests`, replace everything from `    kind = serializer.validated_data["kind"]` to the end of the function with:

```python
    data = serializer.validated_data
    saved, created = dispatch.request_service(access, data["kind"], data["reasons"], data["note"])
    return Response(saved, status=201 if created else 200)
```

3. In `staff_requests`, replace the query with:

```python
    rows = all_rows(
        """SELECT sr.id, sr.visit_id, sr.kind, sr.status, sr.reasons, sr.note, sr.requested_at,
                  sr.assigned_to_id, dt.label AS table_label
           FROM service_request sr JOIN dining_visit dv ON dv.id = sr.visit_id
           JOIN dining_table dt ON dt.id = dv.table_id
           WHERE sr.outlet_id = %s AND sr.status <> 'RESOLVED' ORDER BY sr.requested_at""",
        [outlet_id],
    )
```

4. In `staff_resolve_request`, replace `return Response(staff.resolve_request(request_id, principal.id))` with `return Response(dispatch.resolve_request(request_id, principal.id, target.roles))`.

- [ ] **Step 7: Inputs, routes, guest allow-list**

In `api/serializers.py`, replace `ServiceRequestInput` with:

```python
class ServiceRequestInput(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["WAITER", "BILL"])
    reasons = serializers.ListField(child=serializers.ChoiceField(choices=["WATER", "CUTLERY", "OTHER"]),
                                    required=False, default=list, max_length=3)
    note = serializers.CharField(max_length=120, allow_blank=True, required=False, default="")

    def validate_reasons(self, value):
        return list(dict.fromkeys(value))  # each reason once, in the order given
```

Append to `api/floor_views.py`:

```python
@staff_route(["GET"], entity="outlet")
def tasks(request, principal, target, outlet_id):
    return Response(dispatch.tasks_snapshot(outlet_id))


def _assign(kind):
    def view(request, principal, target, **ids):
        serializer = AssignInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(dispatch.assign(kind, ids[f"{kind}_id"], principal.id, serializer.validated_data["user_id"]))
    return staff_route(["POST"], entity=kind, roles=MANAGERS)(view)


def _claim(kind):
    def view(request, principal, target, **ids):
        return Response(dispatch.claim(kind, ids[f"{kind}_id"], principal, target.roles))
    return staff_route(["POST"], entity=kind, roles=FLOOR)(view)


def _release(kind):
    def view(request, principal, target, **ids):
        return Response(dispatch.release(kind, ids[f"{kind}_id"], principal.id))
    return staff_route(["POST"], entity=kind, roles=FLOOR)(view)


request_assign, request_claim, request_release = _assign("request"), _claim("request"), _release("request")
```

In `dinebridge/urls.py`, add after the `floor_views.table_waiter` line:

```python
    path("api/v1/staff/outlets/<uuid:outlet_id>/tasks", floor_views.tasks),
    path("api/v1/staff/service-requests/<uuid:request_id>/assign", floor_views.request_assign),
    path("api/v1/staff/service-requests/<uuid:request_id>/claim", floor_views.request_claim),
    path("api/v1/staff/service-requests/<uuid:request_id>/release", floor_views.request_release),
```

In `api/streams.py`, add to `GUEST_VISIT_EVENTS` after the line added in Task 3:

```python
    "service_request.updated", "service_request.acknowledged", "service_request.released",
```

`service_request.assigned`, `duty.changed` and `table.waiter_changed` stay off the list.

- [ ] **Step 8: Run**

Run: `uv run pytest tests/test_calls.py tests/test_route_isolation.py -q`
Expected: `23 passed`.

Run: `uv run pytest -q`
Expected: every test passes. Phase 2 tests that post a service request after an order (`tests/test_isolation.py`, `tests/test_route_isolation.py`) still get 201.

- [ ] **Step 9: Commit**

```bash
git add db/migrations/017_service_request_dispatch.sql api/dispatch.py api/staff.py api/views.py api/floor_views.py api/serializers.py api/streams.py dinebridge/urls.py tests/test_calls.py tests/test_route_isolation.py
git commit -m "feat(calls): one call per visit, routed to the table's waiter, answered by name"
```

---

### Task 6: The table-wide view for guests

**Rules and the tests that prove them.** The guest's visit is the active visit of their table for the generation they scanned (`services.guest_visit`): never another table's (`test_another_tables_guest_and_an_earlier_visits_guest_see_nothing`), never an earlier visit of the same table (same test), and without needing to have ordered (`test_a_phone_that_scanned_before_the_first_order_sees_the_table_without_ordering`). The snapshot holds no access or staff identifier, only the first name on an answered call (`test_the_view_holds_no_access_or_staff_identifier`). The stream delivers the table's visit events to a phone that never ordered, as `{id, type}` only, and nothing of another table (`test_a_guest_who_never_ordered_hears_about_the_tables_visit_and_only_that`).

**Files:**
- Create: `tests/test_table_view.py`
- Modify: `api/services.py`, `api/views.py`, `api/streams.py`, `dinebridge/urls.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_table_view.py`:

```python
"""What a guest sees of their table: every phone at the table sees the same orders and calls."""
import pytest
from django.test import Client

from api import services, staff, streams, visits
from api.db import all_rows, one
from tests.factory import (go_on_duty, make_table, member, order_body, post, scan, scan_and_order, set_ctx,
                           set_gate)
from tests.test_stream_routes import GUEST, event_ids, events_in, read_stream, sse

TABLE = "/api/v1/table"
BILL = {"external_bill_ref": "B-1", "external_total_paise": 59800, "payment_method_label": "cash"}


@pytest.fixture
def quick_streams(monkeypatch):
    monkeypatch.setattr(streams, "LIFETIME_SECONDS", 0.2)
    monkeypatch.setattr(streams, "CATCHUP_SECONDS", 0.05)
    monkeypatch.setattr(streams, "FALLBACK_POLL_SECONDS", 0.05)


def test_two_phones_at_one_table_see_the_same_orders_each_marking_its_own(alpha):
    first, second = Client(), Client()
    mine = scan_and_order(first, alpha, key="first-phone-order")
    theirs = scan_and_order(second, alpha, key="second-phone-order")
    assert mine["placed_from_this_phone"] is True
    for phone, own in ((first, mine), (second, theirs)):
        view = phone.get(TABLE).json()
        assert {order["id"] for order in view["orders"]} == {mine["id"], theirs["id"]}
        assert {order["id"]: order["placed_from_this_phone"] for order in view["orders"]} == {
            mine["id"]: own is mine, theirs["id"]: own is theirs}
        assert view["table_subtotal_paise"] == 2 * 59800 and view["table_label"] == "T1"
        assert view["visit"]["status"] == "OPEN" and view["visit_gate"] == "NONE"
        listed = phone.get("/api/v1/orders").json()["orders"]
        assert [order["id"] for order in listed] == [order["id"] for order in view["orders"]]
    other_phones_order = first.get(f"/api/v1/orders/{theirs['id']}")
    assert other_phones_order.status_code == 200 and other_phones_order.json()["placed_from_this_phone"] is False


def test_a_phone_that_scanned_before_the_first_order_sees_the_table_without_ordering(alpha):
    early, late = Client(), Client()
    scan(early, alpha)
    empty = early.get(TABLE).json()
    assert (empty["visit"], empty["orders"], empty["requests"], empty["table_subtotal_paise"]) == (None, [], [], 0)
    order = scan_and_order(late, alpha)
    view = early.get(TABLE).json()
    assert [(entry["id"], entry["placed_from_this_phone"]) for entry in view["orders"]] == [(order["id"], False)]
    set_ctx(alpha.tenant_id)
    unbound = all_rows("SELECT visit_id FROM browser_access WHERE table_id = %s AND visit_id IS NULL", [alpha.table_id])
    assert len(unbound) == 1  # seeing the table does not bind the access


def test_another_tables_guest_and_an_earlier_visits_guest_see_nothing(alpha):
    mine, lurker, neighbour = Client(), Client(), Client()
    scan(lurker, alpha)  # scans, never orders: stays unbound
    order = scan_and_order(mine, alpha)
    _, second_qr = make_table(alpha, "T2")
    scan(neighbour, alpha, second_qr)
    view = neighbour.get(TABLE).json()
    assert (view["table_label"], view["visit"], view["orders"]) == ("T2", None, [])
    assert neighbour.get("/api/v1/orders").json()["orders"] == []
    assert neighbour.get(f"/api/v1/orders/{order['id']}").status_code == 404

    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    staff.complete_billing(order["visit_id"], alpha.owner_id, BILL)
    # Closing revokes every access of the visit's generation, bound or not.
    assert lurker.get(TABLE).status_code == 401 and mine.get(TABLE).status_code == 401
    newcomer = Client()
    scan(newcomer, alpha)
    assert newcomer.get(TABLE).json()["orders"] == []
    assert newcomer.get(f"/api/v1/orders/{order['id']}").status_code == 404


def test_the_view_holds_no_access_or_staff_identifier(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    guest, other = Client(), Client()
    order = scan_and_order(guest, alpha)
    scan_and_order(other, alpha, key="other-phone-order")
    request_id = post(guest, "/api/v1/service-requests", {"kind": "WAITER", "reasons": ["WATER"]}).json()["id"]
    assert post(ravi, f"/api/v1/staff/service-requests/{request_id}/claim", {}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")

    response = guest.get(TABLE)
    view = response.json()
    assert set(view) == {"table_label", "visit_gate", "visit", "orders", "requests", "table_subtotal_paise"}
    assert set(view["visit"]) == {"id", "status", "started_at"}
    assert view["requests"] == [{"id": request_id, "kind": "WAITER", "status": "ACKNOWLEDGED", "reasons": ["WATER"],
                                 "note": "", "requested_at": view["requests"][0]["requested_at"],
                                 "acknowledged_name": "Ravi"}]
    assert not {"browser_access_id", "created_by_staff_id", "seen_by_id", "assigned_to_id"} & set(view["orders"][0])
    set_ctx(alpha.tenant_id, alpha.owner_id)
    secrets = [str(row["id"]) for row in all_rows("SELECT id FROM browser_access")]
    secrets += [str(ravi_id), str(alpha.owner_id), "Tester", "@alpha.invalid", str(alpha.table_id)]
    for secret in secrets:
        assert secret not in response.content.decode(), secret


def test_cancelled_units_leave_the_table_subtotal_and_held_orders_are_marked(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    guest = Client()
    order = scan_and_order(guest, alpha)
    held = guest.get(TABLE).json()
    assert held["visit"]["status"] == "PENDING" and held["visit_gate"] == "ACCEPT_FIRST_ORDER"
    assert [(entry["held"], entry["expected_ready_at"]) for entry in held["orders"]] == [(True, None)]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visits.accept_visit(order["visit_id"], alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "CANCELLED", 1, 1, "Out of stock", "QUEUED")
    view = guest.get(TABLE).json()
    assert view["orders"][0]["held"] is False and view["orders"][0]["expected_ready_at"] is not None
    assert view["table_subtotal_paise"] == 29900


def test_a_guest_who_never_ordered_hears_about_the_tables_visit_and_only_that(alpha, quick_streams):
    watcher, orderer, neighbour = Client(), Client(), Client()
    scan(watcher, alpha)
    order = scan_and_order(orderer, alpha)
    _, second_qr = make_table(alpha, "T2")
    theirs = scan_and_order(neighbour, alpha, key="neighbour-order", qr_raw=second_qr)
    cursor = event_ids(alpha)["order.placed"]  # the newest order.placed: the neighbour's

    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(theirs["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    request_id = post(orderer, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    mine = {row["event_type"]: row["id"] for row in all_rows(
        "SELECT id, event_type FROM domain_event WHERE visit_id = %s AND id > %s ORDER BY id", [order["visit_id"], cursor])}

    body = read_stream(sse(watcher, GUEST, HTTP_LAST_EVENT_ID=str(cursor)))
    assert events_in(body) == [{"id": mine["line.progress"], "type": "line.progress"},
                               {"id": mine["service_request.opened"], "type": "service_request.opened"}]
    for leaked in ("payload", "line_id", "request_id", request_id, theirs["id"], theirs["visit_id"]):
        assert leaked not in body
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM browser_access WHERE visit_id IS NULL")["n"] == 1  # still unbound


def test_a_guest_whose_table_has_no_visit_yet_hears_only_menu_changes(alpha, quick_streams):
    watcher = Client()
    scan(watcher, alpha)
    _, second_qr = make_table(alpha, "T2")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    cursor = services.append_event(alpha.tenant_id, alpha.outlet_id, "catalogue.item_created", {"entity_id": "x"})
    scan_and_order(Client(), alpha, qr_raw=second_qr)  # another table's visit: not this guest's business
    set_ctx(alpha.tenant_id, alpha.owner_id)
    menu_event = services.append_event(alpha.tenant_id, alpha.outlet_id, "offering.updated", {"offering_id": "x"})
    body = read_stream(sse(watcher, GUEST, HTTP_LAST_EVENT_ID=str(cursor)))
    assert events_in(body) == [{"id": menu_event, "type": "menu.changed"}]


def test_a_new_order_body_still_says_whose_phone_it_came_from(alpha):
    guest = Client()
    csrf = scan(guest, alpha)
    created = post(guest, "/api/v1/orders", order_body(alpha), csrf, HTTP_IDEMPOTENCY_KEY="flagged-order")
    assert created.status_code == 201 and created.json()["placed_from_this_phone"] is True
    assert "browser_access_id" not in created.json()
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_table_view.py -q`
Expected: `KeyError: 'placed_from_this_phone'`, 404 for `/api/v1/table`, and the stream test receives only what the old binding rule allowed.

- [ ] **Step 3: `api/services.py`**

1. In `order_snapshot`, replace the signature and docstring

```python
def order_snapshot(order_id, estimates=None):
    """estimates: eta.line_estimates(outlet_id), passed in by callers that return several orders."""
```

with

```python
def order_snapshot(order_id, estimates=None, for_access=None):
    """estimates: eta.line_estimates(outlet_id), passed in by callers that return several orders.
    for_access: a guest's access ID; the snapshot then says whether that phone placed the order."""
```

and replace the line `    order.pop("browser_access_id")` with:

```python
    placed_by = order.pop("browser_access_id")
    if for_access is not None:
        order["placed_from_this_phone"] = placed_by == for_access
```

2. Append to the module:

```python
def guest_visit(access):
    """The guest's current visit: the active visit of their table for the generation they scanned.

    It does not use browser_access.visit_id, so a guest who has not ordered sees the table's visit.
    Another table's visit can never match, nor an earlier visit of this table (a different number).
    """
    return one(
        """SELECT id, status, started_at FROM dining_visit
           WHERE table_id = %s AND visit_number = %s AND status = ANY(%s)""",
        [access["table_id"], access["expected_visit_number"], ACTIVE_VISIT],
    )


def guest_orders(access, visit):
    """Every order of the guest's visit, oldest first, each marked if this phone placed it."""
    if not visit:
        return []
    rows = all_rows("SELECT id FROM orders WHERE visit_id = %s ORDER BY placed_at, id", [visit["id"]])
    estimates = eta.line_estimates(access["outlet_id"])
    return [order_snapshot(row["id"], estimates, for_access=access["id"]) for row in rows]


def guest_order(access, order_id):
    """One order of the guest's visit, whichever phone or staff member placed it."""
    visit = guest_visit(access)
    if not visit or not one("SELECT 1 AS found FROM orders WHERE id = %s AND visit_id = %s", [order_id, visit["id"]]):
        raise DomainError("ORDER_NOT_FOUND", "Order not found.", 404)
    return order_snapshot(order_id, for_access=access["id"])


def table_snapshot(access):
    """Everything a guest's screen shows about their table. Holds no staff or access identifier:
    the only thing said about staff is the first name stored on an acknowledged request."""
    table = one(
        """SELECT dt.label, o.visit_gate FROM dining_table dt JOIN outlet o ON o.id = dt.outlet_id
           WHERE dt.id = %s AND dt.active""",
        [access["table_id"]],
    )
    if not table:
        raise DomainError("ACCESS_EXPIRED", "Scan the table QR code again.", 401)
    visit = guest_visit(access)
    orders = guest_orders(access, visit)
    requests = all_rows(
        """SELECT id, kind, status, reasons, note, requested_at,
                  CASE WHEN status = 'ACKNOWLEDGED' THEN acknowledged_name END AS acknowledged_name
           FROM service_request WHERE visit_id = %s AND status <> 'RESOLVED' ORDER BY requested_at, id""",
        [visit["id"]],
    ) if visit else []
    subtotal = sum((line["base_unit_paise"] + line["modifier_unit_paise"]) * (line["quantity"] - line["cancelled_qty"])
                   for order in orders for line in order["lines"])
    return {"table_label": table["label"], "visit_gate": table["visit_gate"], "visit": visit,
            "orders": orders, "requests": requests, "table_subtotal_paise": subtotal}
```

- [ ] **Step 4: `api/views.py`**

1. In `orders`, replace

```python
    if request.method == "GET":
        owned = all_rows("SELECT id FROM orders WHERE browser_access_id = %s ORDER BY placed_at, id", [access["id"]])
        estimates = eta.line_estimates(access["outlet_id"])
        return Response({"orders": [services.order_snapshot(row["id"], estimates) for row in owned]})
```

with

```python
    if request.method == "GET":
        # The whole table's orders: a table is one bill.
        return Response({"orders": services.guest_orders(access, services.guest_visit(access))})
```

and replace the last line of `orders`, `    return Response(services.order_snapshot(order_id), status=201 if created else 200)`, with `    return Response(services.order_snapshot(order_id, for_access=access["id"]), status=201 if created else 200)`.

2. Replace the whole function `order_detail` with:

```python
@guest_route(["GET"])
def order_detail(request, principal, order_id):
    return Response(services.guest_order(principal.access, order_id))


@guest_route(["GET"])
def guest_table(request, principal):
    """The one snapshot the guest app refetches on events: table, visit, orders, calls."""
    return Response(services.table_snapshot(principal.access))
```

3. In `guest_event_stream`, replace

```python
    access = principal.access
    scope = streams.Scope(tenant_id=access["tenant_id"], outlet_id=access["outlet_id"],
                          guest=True, visit_id=access["visit_id"],
                          still_allowed=partial(guest_still_allowed, access["id"]))
    return _open_stream(scope, _event_cursor(request), partial(streams.guest_frame, visit_id=access["visit_id"]),
```

with

```python
    access = principal.access
    # The table's visit, not the one this access is bound to: a guest who has not ordered or called
    # is bound to none and must still hear about the table's orders. Read once, when the stream
    # opens; the app reopens its stream when a visit appears.
    visit = services.guest_visit(access)
    visit_id = visit["id"] if visit else None
    scope = streams.Scope(tenant_id=access["tenant_id"], outlet_id=access["outlet_id"],
                          guest=True, visit_id=visit_id,
                          still_allowed=partial(guest_still_allowed, access["id"]))
    return _open_stream(scope, _event_cursor(request), partial(streams.guest_frame, visit_id=visit_id),
```

The two caps passed to `_open_stream` (per access and per client address) and `stream=True` on the route stay exactly as they are.

In `dinebridge/urls.py`, add before the `views.guest_event_stream` line:

```python
    path("api/v1/table", views.guest_table),
```

In `api/streams.py`, the docstring of `Scope` describes the old rule. Replace its first two lines

```python
    """Whose stream this is. staff_id for a staff stream; guest=True (and the visit the access is
    bound to, if any) for a guest stream.
```

with

```python
    """Whose stream this is. staff_id for a staff stream; guest=True (and the guest's current visit,
    if their table has one: services.guest_visit) for a guest stream.
```

- [ ] **Step 5: Run**

Run: `uv run pytest tests/test_table_view.py tests/test_stream_routes.py tests/test_streams.py -q`
Expected: every test passes (8 new ones). `test_guest_stream_delivers_only_the_guests_own_visit_and_never_a_payload` from phase 2 must pass unchanged: a guest who ordered has the same visit under both rules.

Run: `uv run pytest -q`
Expected: every test passes. `tests/test_smoke_flow.py` asserts `len(own_orders.json()["orders"]) == 1` for a table with one phone: still true.

- [ ] **Step 6: Commit**

```bash
git add api/services.py api/views.py api/streams.py dinebridge/urls.py tests/test_table_view.py
git commit -m "feat(guest): everyone at a table sees the table's orders and calls"
```

---

### Task 7: Delivery tasks

**Rules and the tests that prove them.**

| Rule | Test |
|---|---|
| `delivery_task` is readable and writable only by a signed-in member of the tenant: not by a guest context of the same tenant, not by another tenant's owner, not by a non-member; nobody deletes; the worker role sees nothing | `test_delivery_tasks_are_for_staff_of_the_restaurant_only`, `test_floor_tables_are_written_but_never_deleted_from`, `test_every_table_is_protected`, `test_rows_of_another_tenant_are_invisible` |
| `resolve_entity('delivery', id)` resolves the tenant; another tenant's delivery ID answers 403 on all four routes | same test; the route sweep with `delivery_id` (count 54) |
| One active task per visit, opened by the first ready unit, closed `DONE` by serving the last one and `CANCELLED` otherwise | the tests under "the task follows the buckets" |
| "Served" writes one ledger row per line; the kitchen never marks served; a waiter serves their own or an unassigned task and is recorded | the tests under "acting on a task" |
| The per-line route is never blocked by who holds the task | `test_marking_one_line_served_is_never_blocked_by_who_holds_the_task` |
| Guests receive no `delivery.*` event | `test_guests_never_hear_about_deliveries` |

**Files:**
- Create: `db/migrations/018_delivery_task.sql`, `tests/test_delivery.py`
- Modify: `api/dispatch.py`, `api/staff.py`, `api/floor_views.py`, `api/security/policy.py`, `dinebridge/urls.py`, `tests/test_isolation.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_delivery.py`:

```python
"""Ready food: one delivery task per visit, kept in step with the ready units of its lines."""
import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import dispatch, staff, streams
from api.db import all_rows, execute, one
from api.errors import DomainError
from tests.factory import (event_types, go_on_duty, member, order_body, patch, post, put, scan_and_order,
                           set_ctx, staff_client)


def line_ids(order):
    return [line["id"] for line in order["lines"]]


def two_line_order(restaurant):
    """One visit with two orders of two units each. Returns (first line id, second line id, visit id)."""
    guest = Client()
    first = scan_and_order(guest, restaurant, key="delivery-order-one")
    second = post(guest, "/api/v1/orders", order_body(restaurant), HTTP_IDEMPOTENCY_KEY="delivery-order-two").json()
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return first["lines"][0]["id"], second["lines"][0]["id"], first["visit_id"]


def make_ready(restaurant, line_id, quantity=2):
    """Queued to ready as the owner. Leaves the line at revision 3."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    staff.progress_line(line_id, restaurant.owner_id, "PREPARING", quantity, 1, "")
    staff.progress_line(line_id, restaurant.owner_id, "READY", quantity, 2, "")


def tasks(restaurant):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return all_rows("""SELECT id, status, assigned_to_id, assigned_at, acknowledged_at, closed_by_id
                       FROM delivery_task ORDER BY created_at, id""")


def action(client, task_id, name, body=None):
    return post(client, f"/api/v1/staff/deliveries/{task_id}/{name}", body or {})


def waiter_with_table(restaurant, name="ravi"):
    user_id, client = member(restaurant, "WAITER", name)
    go_on_duty(client, restaurant)
    assert put(client, f"/api/v1/staff/tables/{restaurant.table_id}/waiter", {"user_id": str(user_id)}).status_code == 200
    return user_id, client


# --- the task follows the buckets ---------------------------------------------------------------

def test_the_first_ready_unit_opens_one_task_and_more_ready_units_join_it(alpha):
    ravi_id, _ = waiter_with_table(alpha)
    first, second, _ = two_line_order(alpha)
    staff.progress_line(first, alpha.owner_id, "PREPARING", 2, 1, "")
    assert tasks(alpha) == []
    staff.progress_line(first, alpha.owner_id, "READY", 1, 2, "")
    opened = tasks(alpha)
    assert [(task["status"], task["assigned_to_id"]) for task in opened] == [("OPEN", ravi_id)]
    assert opened[0]["assigned_at"] is not None
    assert event_types(alpha)[-2:] == ["line.progress", "delivery.opened"]
    staff.progress_line(first, alpha.owner_id, "READY", 1, 3, "")
    make_ready(alpha, second)
    assert [task["id"] for task in tasks(alpha)] == [opened[0]["id"]]
    assert event_types(alpha).count("delivery.opened") == 1


def test_with_no_waiter_on_duty_at_the_table_the_task_is_unassigned(alpha):
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    assert [(task["status"], task["assigned_to_id"], task["assigned_at"]) for task in tasks(alpha)] == [("OPEN", None, None)]
    payload = one("SELECT payload FROM domain_event WHERE event_type = 'delivery.opened'")["payload"]
    assert payload == {"task_id": str(tasks(alpha)[0]["id"]), "table_id": str(alpha.table_id), "assigned_to_id": None}


def test_serving_the_last_ready_unit_closes_the_task_as_done(alpha):
    first, second, _ = two_line_order(alpha)
    make_ready(alpha, first)
    make_ready(alpha, second)
    staff.progress_line(first, alpha.owner_id, "SERVED", 2, 3, "")
    assert tasks(alpha)[0]["status"] == "OPEN"  # the second line is still at the pass
    staff.progress_line(second, alpha.owner_id, "SERVED", 2, 3, "")
    done = tasks(alpha)[0]
    assert (done["status"], done["closed_by_id"]) == ("DONE", alpha.owner_id)
    assert event_types(alpha)[-2:] == ["line.progress", "delivery.done"]
    # Food that becomes ready later is a new task.
    guest_line = scan_and_order(Client(), alpha, key="a-later-order")["lines"][0]["id"]
    make_ready(alpha, guest_line)
    assert sorted(task["status"] for task in tasks(alpha)) == ["DONE", "OPEN"]


def test_cancelling_the_last_ready_unit_closes_the_task_as_cancelled(alpha):
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    staff.progress_line(first, alpha.owner_id, "CANCELLED", 2, 3, "Dropped", "READY")
    assert tasks(alpha)[0]["status"] == "CANCELLED"
    assert event_types(alpha)[-2:] == ["line.progress", "delivery.cancelled"]


def test_the_database_allows_one_active_task_per_visit_and_checks_its_state(alpha):
    first, _, visit_id = two_line_order(alpha)
    make_ready(alpha, first)
    scope = [alpha.tenant_id, alpha.outlet_id, visit_id]
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("INSERT INTO delivery_task(tenant_id, outlet_id, visit_id) VALUES (%s, %s, %s)", scope)
    with pytest.raises(DatabaseError), transaction.atomic():  # acknowledged needs a person
        execute("UPDATE delivery_task SET status = 'ACKNOWLEDGED', acknowledged_at = now() WHERE visit_id = %s", [visit_id])
    with pytest.raises(DatabaseError), transaction.atomic():  # closed needs who and when
        execute("UPDATE delivery_task SET status = 'DONE' WHERE visit_id = %s", [visit_id])


# --- acting on a task ---------------------------------------------------------------------------

def test_served_on_a_task_moves_every_ready_unit_with_one_ledger_row_per_line(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    first, second, _ = two_line_order(alpha)
    make_ready(alpha, first)
    make_ready(alpha, second, quantity=1)  # one unit of the second line is still queued
    task_id = tasks(alpha)[0]["id"]
    snapshot = ravi.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()["deliveries"]
    assert [(task["id"], task["table_label"], task["assigned_to_name"]) for task in snapshot] == [
        (str(task_id), "T1", "Ravi Tester")]
    assert sorted((line["line_id"], line["ready_qty"]) for line in snapshot[0]["lines"]) == sorted(
        [(first, 2), (second, 1)])

    assert action(ravi, task_id, "claim").json()["status"] == "ACKNOWLEDGED"
    served = action(ravi, task_id, "served")
    assert served.status_code == 200 and served.json()["status"] == "DONE", served.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    rows = all_rows("""SELECT line_id, quantity, actor_id FROM line_progress_event
                       WHERE to_state = 'SERVED' ORDER BY quantity DESC""")
    assert [(str(row["line_id"]), row["quantity"], row["actor_id"]) for row in rows] == [
        (first, 2, ravi_id), (second, 1, ravi_id)]
    assert one("SELECT served_qty, queued_qty FROM order_line WHERE id = %s", [second]) == {"served_qty": 1, "queued_qty": 1}
    assert event_types(alpha)[-3:] == ["line.progress", "line.progress", "delivery.done"]
    assert tasks(alpha)[0]["closed_by_id"] == ravi_id
    closed = action(ravi, task_id, "served")
    assert closed.status_code == 409 and closed.json()["code"] == "TASK_CLOSED"


def test_a_waiter_serves_an_unassigned_task_and_is_recorded_but_not_a_colleagues(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    _, cook = member(alpha, "KITCHEN", "cook")
    first, second, _ = two_line_order(alpha)
    make_ready(alpha, first)
    task_id = tasks(alpha)[0]["id"]
    assert action(cook, task_id, "served").status_code == 403       # the kitchen never marks served
    assert action(cook, task_id, "claim").status_code == 403
    assert action(ravi, task_id, "served").json()["code"] == "NOT_ON_DUTY"
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    assert action(ravi, task_id, "claim").status_code == 200
    taken = action(asha, task_id, "served")
    assert taken.status_code == 409 and taken.json()["details"] == {"holder_name": "Ravi"}
    assert action(ravi, task_id, "release").status_code == 200
    assert action(asha, task_id, "served").status_code == 200
    done = tasks(alpha)[0]
    assert (done["status"], done["assigned_to_id"], done["closed_by_id"]) == ("DONE", asha_id, asha_id)


def test_a_manager_assigns_a_delivery_and_take_over_follows_the_delivery_timing(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    owner = staff_client(alpha.owner_email)
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    task_id = tasks(alpha)[0]["id"]
    assert action(ravi, task_id, "assign", {"user_id": str(ravi_id)}).status_code == 403
    assert action(owner, task_id, "assign", {"user_id": str(ravi_id)}).status_code == 200
    assert action(asha, task_id, "claim").json()["code"] == "TASK_TAKEN"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE delivery_task SET assigned_at = assigned_at - interval '239 seconds' WHERE id = %s", [task_id])
    assert action(asha, task_id, "claim").json()["code"] == "TASK_TAKEN"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE delivery_task SET assigned_at = assigned_at - interval '1 second' WHERE id = %s", [task_id])
    assert action(asha, task_id, "claim").status_code == 200
    assert tasks(alpha)[0]["assigned_to_id"] == asha_id
    payloads = [row["payload"] for row in all_rows(
        "SELECT payload FROM domain_event WHERE event_type IN ('delivery.assigned', 'delivery.acknowledged') ORDER BY id")]
    assert payloads == [{"task_id": str(task_id), "table_id": str(alpha.table_id), "assigned_to_id": str(ravi_id)},
                        {"task_id": str(task_id), "table_id": str(alpha.table_id)}]


def test_marking_one_line_served_is_never_blocked_by_who_holds_the_task(alpha):
    _, ravi = waiter_with_table(alpha)
    _, asha = member(alpha, "WAITER", "asha")
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    action(ravi, tasks(alpha)[0]["id"], "claim")
    served = patch(asha, f"/api/v1/staff/lines/{first}/progress",
                   {"to_state": "SERVED", "quantity": 2, "expected_revision": 3})
    assert served.status_code == 200, served.content
    assert tasks(alpha)[0]["status"] == "DONE"


def test_going_off_duty_returns_an_unanswered_delivery_to_the_pool(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    assert tasks(alpha)[0]["assigned_to_id"] == ravi_id
    put(ravi, f"/api/v1/staff/outlets/{alpha.outlet_id}/duty", {"on_duty": False})
    assert tasks(alpha)[0]["assigned_to_id"] is None


# --- isolation ----------------------------------------------------------------------------------

def test_delivery_tasks_are_for_staff_of_the_restaurant_only(alpha, beta):
    first, _, _ = two_line_order(beta)
    make_ready(beta, first)
    task_id = tasks(beta)[0]["id"]
    for context in ((beta.tenant_id, None), (alpha.tenant_id, alpha.owner_id), (beta.tenant_id, alpha.owner_id)):
        set_ctx(*context)  # a guest of the restaurant, another restaurant's owner, a non-member
        assert one("SELECT count(*) AS n FROM delivery_task")["n"] == 0, context
        assert execute("UPDATE delivery_task SET status = 'CANCELLED' WHERE id = %s", [task_id]) == 0
    set_ctx(beta.tenant_id, beta.owner_id)
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("DELETE FROM delivery_task WHERE id = %s", [task_id])
    assert one("SELECT has_table_privilege('dinebridge_worker', 'delivery_task', 'SELECT') AS ok")["ok"] is False
    assert one("SELECT tenant_id, outlet_id FROM resolve_entity('delivery', %s)", [task_id]) == {
        "tenant_id": beta.tenant_id, "outlet_id": beta.outlet_id}
    owner = staff_client(alpha.owner_email)
    for name in ("assign", "claim", "release", "served"):
        assert action(owner, task_id, name, {"user_id": None}).status_code == 403
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DomainError) as caught:
        dispatch.serve_delivery(task_id, alpha.owner_id, frozenset({"OWNER"}))
    assert caught.value.code == "DELIVERY_NOT_FOUND"


def test_the_tables_snapshot_says_what_is_waiting_at_each_table(alpha):
    ravi_id, _ = waiter_with_table(alpha)
    guest = Client()
    order = scan_and_order(guest, alpha)
    post(guest, "/api/v1/service-requests", {"kind": "BILL"})
    make_ready(alpha, order["lines"][0]["id"], quantity=1)
    table = staff.tables_snapshot(alpha.outlet_id)["tables"][0]
    assert (table["status"], table["waiter_id"], table["order_count"], table["ready_units"]) == ("OPEN", str(ravi_id), 1, 1)
    assert (table["open_requests"], table["bill_requests"], table["unseen_orders"]) == (1, 1, 0)
    assert table["confirmed_at"] is not None and table["waiting_since"] is not None


def test_guests_never_hear_about_deliveries():
    mine = "11111111-1111-1111-1111-111111111111"
    for kind in ("delivery.opened", "delivery.assigned", "delivery.acknowledged", "delivery.released",
                 "delivery.done", "delivery.cancelled"):
        event = {"id": 1, "type": kind, "visit_id": mine, "payload": {"task_id": "t", "table_id": "x"}}
        assert streams.guest_frame(event, mine) is None, kind
```

In `tests/test_isolation.py`: add `"delivery_task",` to `TENANT_TABLES` between `"closure_record",` and `"dining_table",`; in `test_floor_tables_are_written_but_never_deleted_from` replace `for table in ("floor_duty",):` with `for table in ("floor_duty", "delivery_task"):`. `_seed_every_tenant_table` needs no new statement: it already moves a line to `READY`, which from this task on opens a delivery task.

In `tests/test_route_isolation.py`:

1. Add `from api import staff` on the line before `from api.db import one`.
2. In `_beta_ids`, after the line `membership = one(...)` add:

```python
    # Food at the pass, so that tenant B has a delivery task to aim at.
    staff.progress_line(order["lines"][0]["id"], beta.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(order["lines"][0]["id"], beta.owner_id, "READY", 2, 2, "")
    delivery = one("SELECT id FROM delivery_task")
```

3. In the dictionary it returns, add `"delivery_id": delivery["id"],`.
4. Change `assert checked == 50` to `assert checked == 54`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_delivery.py tests/test_isolation.py tests/test_route_isolation.py -q`
Expected: `relation "delivery_task" does not exist` throughout.

- [ ] **Step 3: Write `db/migrations/018_delivery_task.sql`**

`resolve_entity` is replaced whole; the twelve existing kinds are restated exactly as in migration 008.

```sql
BEGIN;

-- Who carries ready food to a table. At most one active task per visit; what it contains is
-- "every unit of the visit now in order_line.ready_qty", so the buckets stay the only record of
-- where food is (api/dispatch.py::sync_delivery).
CREATE TABLE delivery_task (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  outlet_id uuid NOT NULL,
  visit_id uuid NOT NULL,
  status text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','ACKNOWLEDGED','DONE','CANCELLED')),
  assigned_to_id uuid,
  assigned_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  assigned_at timestamptz,
  acknowledged_at timestamptz,
  closed_at timestamptz,
  closed_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, outlet_id, id),
  CONSTRAINT delivery_task_assigned_check CHECK ((assigned_to_id IS NULL) = (assigned_at IS NULL)),
  CONSTRAINT delivery_task_state_check CHECK (
    (status = 'OPEN' AND acknowledged_at IS NULL AND closed_at IS NULL AND closed_by_id IS NULL) OR
    (status = 'ACKNOWLEDGED' AND assigned_to_id IS NOT NULL AND acknowledged_at IS NOT NULL
       AND closed_at IS NULL AND closed_by_id IS NULL) OR
    (status IN ('DONE','CANCELLED') AND closed_at IS NOT NULL AND closed_by_id IS NOT NULL)),
  FOREIGN KEY (tenant_id, outlet_id, visit_id) REFERENCES dining_visit(tenant_id, outlet_id, id) ON DELETE RESTRICT,
  CONSTRAINT delivery_task_assignee_fkey FOREIGN KEY (tenant_id, outlet_id, assigned_to_id)
    REFERENCES floor_duty(tenant_id, outlet_id, user_id) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX delivery_task_active_visit_uq ON delivery_task(visit_id)
  WHERE status IN ('OPEN','ACKNOWLEDGED');
CREATE INDEX delivery_task_outlet_active_idx ON delivery_task(outlet_id, created_at)
  WHERE status IN ('OPEN','ACKNOWLEDGED');
CREATE INDEX delivery_task_assignee_idx ON delivery_task(assigned_to_id)
  WHERE status IN ('OPEN','ACKNOWLEDGED');

-- Staff only, for reading too: no guest route shows who carries the food.
ALTER TABLE delivery_task ENABLE ROW LEVEL SECURITY;
CREATE POLICY staff_only ON delivery_task
  USING (tenant_id = app_tenant() AND app_staff_in_tenant())
  WITH CHECK (tenant_id = app_tenant() AND app_staff_in_tenant());
-- Migration 008 grants the API role full DML on every new table. Tasks are closed, never deleted.
REVOKE DELETE ON delivery_task FROM dinebridge_app;

-- Every kind from migration 008, plus 'delivery'. CREATE OR REPLACE keeps the grants from 008
-- (EXECUTE for dinebridge_app only).
CREATE OR REPLACE FUNCTION resolve_entity(p_kind text, p_id uuid)
RETURNS TABLE(tenant_id uuid, outlet_id uuid, brand_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  CASE p_kind
    WHEN 'outlet' THEN RETURN QUERY SELECT e.tenant_id, e.id, e.brand_id FROM outlet e WHERE e.id = p_id;
    WHEN 'brand' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.id FROM brand e WHERE e.id = p_id;
    WHEN 'category' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM menu_category e WHERE e.id = p_id;
    WHEN 'item' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM menu_item e WHERE e.id = p_id;
    WHEN 'variant' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM item_variant e WHERE e.id = p_id;
    WHEN 'group' THEN RETURN QUERY SELECT e.tenant_id, NULL::uuid, e.brand_id FROM modifier_group e WHERE e.id = p_id;
    WHEN 'table' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM dining_table e WHERE e.id = p_id;
    WHEN 'visit' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM dining_visit e WHERE e.id = p_id;
    WHEN 'order' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM orders e WHERE e.id = p_id;
    WHEN 'line' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM order_line e WHERE e.id = p_id;
    WHEN 'request' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM service_request e WHERE e.id = p_id;
    WHEN 'membership' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM staff_membership e WHERE e.id = p_id;
    WHEN 'delivery' THEN RETURN QUERY SELECT e.tenant_id, e.outlet_id, NULL::uuid FROM delivery_task e WHERE e.id = p_id;
    ELSE RAISE EXCEPTION 'unknown entity kind %', p_kind;
  END CASE;
END $$;

-- Food already standing at the pass when this is deployed gets a task, unassigned.
INSERT INTO delivery_task(tenant_id, outlet_id, visit_id)
SELECT dv.tenant_id, dv.outlet_id, dv.id
FROM dining_visit dv
WHERE dv.status IN ('OPEN','CHECKOUT')
  AND EXISTS (SELECT 1 FROM order_line ol JOIN orders o ON o.id = ol.order_id
              WHERE o.visit_id = dv.id AND ol.ready_qty > 0);

INSERT INTO schema_migration(version) VALUES ('018_delivery_task');
COMMIT;
```

- [ ] **Step 4: Deliveries in `api/dispatch.py`**

1. Replace the import line `from api import services` with `from api import lines, services`.

2. Add the second kind to `KINDS`, after the `"request"` entry:

```python
    "delivery": Kind("delivery_task", "delivery", "task_id", "DELIVERY_ESCALATE_SECONDS",
                     "Delivery task", "DELIVERY_NOT_FOUND", "t.created_at", False),
```

From this line on, going off duty and (in Task 10) moving a visit also handle deliveries: both loop over `KINDS`. `assign`, `claim` and `release` work for deliveries without a change.

3. Add directly above the comment line `# --- what the staff screens read ---`:

```python
# --- delivery ----------------------------------------------------------------------------------

def sync_delivery(visit_id, actor_id, cause):
    """Keep the visit's delivery task in step with its ready units. Call in every transaction that
    changes a bucket: after the line update, with the table row locked, before appending events.

    cause: the state the units moved to. Emptying the task by serving closes it DONE; emptying it
    any other way (cancel, undo) closes it CANCELLED. Returns the events for the caller to append.
    """
    visit = one("SELECT tenant_id, outlet_id, table_id FROM dining_visit WHERE id = %s", [visit_id])
    ready = one(
        """SELECT coalesce(sum(ol.ready_qty), 0) AS units
           FROM order_line ol JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = %s""",
        [visit_id],
    )["units"]
    task = one("SELECT id FROM delivery_task WHERE visit_id = %s AND status IN ('OPEN','ACKNOWLEDGED') FOR UPDATE",
               [visit_id])
    table_id = str(visit["table_id"])
    if ready > 0 and not task:
        waiter_id = route(visit["table_id"])
        task = one(
            """INSERT INTO delivery_task(tenant_id, outlet_id, visit_id, assigned_to_id, assigned_at)
               VALUES (%s, %s, %s, %s, CASE WHEN %s::uuid IS NULL THEN NULL ELSE now() END) RETURNING id""",
            [visit["tenant_id"], visit["outlet_id"], visit_id, waiter_id, waiter_id],
        )
        return [("delivery.opened", {"task_id": str(task["id"]), "table_id": table_id,
                                     "assigned_to_id": str(waiter_id) if waiter_id else None})]
    if ready == 0 and task:
        status = "DONE" if cause == "SERVED" else "CANCELLED"
        execute("UPDATE delivery_task SET status = %s, closed_at = now(), closed_by_id = %s WHERE id = %s",
                [status, actor_id, task["id"]])
        return [(f"delivery.{status.lower()}", {"task_id": str(task["id"]), "table_id": table_id})]
    return []


def serve_delivery(task_id, actor_id, roles):
    """ "Served" on a task: every ready unit of the visit has reached the table. Each line gets its
    own ledger row and line.progress event, exactly as if it had been tapped by itself."""
    kind = KINDS["delivery"]
    with transaction.atomic():
        task = _locked(kind, task_id)
        _require_active(task)
        take = False if roles & MANAGERS else _waiter_may_finish(task, actor_id)
        status = one("SELECT status FROM dining_visit WHERE id = %s", [task["visit_id"]])["status"]
        if status not in ("OPEN", "CHECKOUT"):
            raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
        ready = all_rows(
            """SELECT ol.* FROM order_line ol JOIN orders o ON o.id = ol.order_id
               WHERE o.visit_id = %s AND ol.ready_qty > 0 ORDER BY ol.id FOR UPDATE OF ol""",
            [task["visit_id"]],
        )
        if take:
            execute("UPDATE delivery_task SET assigned_to_id = %s, assigned_by_id = NULL, assigned_at = now() WHERE id = %s",
                    [actor_id, task_id])
        for order_id in sorted({line["order_id"] for line in ready}):
            lines.see_order(order_id, actor_id)
        events = []
        for line in ready:
            lines.apply_move(line, actor_id, "READY", "SERVED", line["ready_qty"])
            events.append(lines.progress_event(line["id"], "SERVED", line["ready_qty"]))
        events += sync_delivery(task["visit_id"], actor_id, "SERVED")
        audit(task["tenant_id"], task["outlet_id"], actor_id, "delivery.served", "delivery_task", task_id,
              after={"lines": len(ready)})
        emit(task["tenant_id"], task["outlet_id"], events, task["visit_id"])
        return _summary(kind, task_id)
```

4. Add directly above `def _pending_visits(`:

```python
def _deliveries(outlet_id):
    """Active delivery tasks, each with what it contains now: the ready lines of its visit."""
    tasks = _tasks(KINDS["delivery"], outlet_id)
    ready = all_rows(
        """SELECT o.visit_id, ol.id AS line_id, ol.order_id, ol.item_name_snapshot AS item_name,
                  ol.variant_name_snapshot AS variant_name, ol.ready_qty, ol.revision
           FROM order_line ol JOIN orders o ON o.id = ol.order_id
           WHERE o.visit_id = ANY(%s) AND ol.ready_qty > 0 ORDER BY o.placed_at, o.id, ol.created_at, ol.id""",
        [[task["visit_id"] for task in tasks]],
    ) if tasks else []
    for task in tasks:
        task["lines"] = [line for line in ready if line["visit_id"] == task["visit_id"]]
    return tasks
```

5. In `tasks_snapshot`, replace `"deliveries": [],  # delivery tasks arrive with migration 018` with `"deliveries": _deliveries(outlet_id),`.

- [ ] **Step 5: Every bucket change keeps the task in step (`api/staff.py`)**

1. In `progress_line`, replace

```python
        emit(target["tenant_id"], target["outlet_id"], [lines.progress_event(line_id, to_state, quantity)], target["visit_id"])
```

with

```python
        events = [lines.progress_event(line_id, to_state, quantity)] + dispatch.sync_delivery(target["visit_id"], actor_id, to_state)
        emit(target["tenant_id"], target["outlet_id"], events, target["visit_id"])
```

2. Replace `from api.services import append_event, audit, emit` with `from api.services import ACTIVE_VISIT, append_event, audit, emit`, and replace the whole function `tables_snapshot` with the following: the screens of Tasks 15 and 16 need the table's waiter, what is waiting there and since when.

```python
def tables_snapshot(outlet_id):
    snapshot = one(
        """SELECT (SELECT coalesce(max(id), 0) FROM domain_event WHERE outlet_id = %s) AS cursor,
                  coalesce((
                    SELECT jsonb_agg(to_jsonb(t) ORDER BY t.label)
                    FROM (
                      SELECT dt.id, dt.label, dt.seating_capacity, dt.active, dt.waiter_id,
                             dv.id AS visit_id, dv.status, dv.started_at, dv.confirmed_at, dv.checkout_at,
                             (SELECT count(*) FROM orders o WHERE o.visit_id = dv.id) AS order_count,
                             -- Held orders are not counted: nobody is asked to look at them before the table is accepted.
                             (SELECT count(*) FROM orders o WHERE o.visit_id = dv.id AND o.seen_at IS NULL
                                AND dv.status <> 'PENDING') AS unseen_orders,
                             (SELECT count(*) FROM service_request sr
                              WHERE sr.visit_id = dv.id AND sr.status <> 'RESOLVED') AS open_requests,
                             (SELECT count(*) FROM service_request sr
                              WHERE sr.visit_id = dv.id AND sr.status <> 'RESOLVED' AND sr.kind = 'BILL') AS bill_requests,
                             (SELECT coalesce(sum(ol.ready_qty), 0) FROM order_line ol
                              JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = dv.id) AS ready_units,
                             (SELECT min(sr.requested_at) FROM service_request sr
                              WHERE sr.visit_id = dv.id AND sr.status <> 'RESOLVED') AS waiting_since
                      FROM dining_table dt
                      LEFT JOIN dining_visit dv ON dv.table_id = dt.id AND dv.status = ANY(%s)
                      WHERE dt.outlet_id = %s AND dt.active
                    ) t
                  ), '[]'::jsonb) AS tables""",
        [outlet_id, ACTIVE_VISIT, outlet_id],
    )
    return {"outlet_id": outlet_id, **snapshot}
```

`visits.void_visit` needs no change: a visit it accepts has no ready units (a held line cannot be progressed, and a released table has nothing live), so it has no active delivery task.

- [ ] **Step 6: Routes**

In `api/security/policy.py`, add `"delivery": "Delivery task",` to `LABELS`.

Append to `api/floor_views.py`:

```python
delivery_assign, delivery_claim, delivery_release = _assign("delivery"), _claim("delivery"), _release("delivery")


@staff_route(["POST"], entity="delivery", roles=FLOOR)
def delivery_served(request, principal, target, delivery_id):
    return Response(dispatch.serve_delivery(delivery_id, principal.id, target.roles))
```

In `dinebridge/urls.py`, add after the `floor_views.request_release` line:

```python
    path("api/v1/staff/deliveries/<uuid:delivery_id>/assign", floor_views.delivery_assign),
    path("api/v1/staff/deliveries/<uuid:delivery_id>/claim", floor_views.delivery_claim),
    path("api/v1/staff/deliveries/<uuid:delivery_id>/release", floor_views.delivery_release),
    path("api/v1/staff/deliveries/<uuid:delivery_id>/served", floor_views.delivery_served),
```

- [ ] **Step 7: Run**

Run: `uv run pytest tests/test_delivery.py tests/test_isolation.py tests/test_route_isolation.py -q`
Expected: `26 passed`.

Run: `uv run pytest -q`
Expected: every test passes. Phase 2 tests that count events after a line becomes ready or is served now see `delivery.opened` and `delivery.done` as well; if one compares an exact list of event types, add the two types where a line reaches `READY` and where the last ready unit is served.

- [ ] **Step 8: Commit**

```bash
git add db/migrations/018_delivery_task.sql api/dispatch.py api/staff.py api/floor_views.py api/security/policy.py dinebridge/urls.py tests/test_delivery.py tests/test_isolation.py tests/test_route_isolation.py
git commit -m "feat(delivery): one delivery task per visit, kept in step with the ready units"
```

---

### Task 8: The kitchen's ticket button, and undo

**Rules and the tests that prove them.** The ticket button is for owner, manager and kitchen, and only to `PREPARING` or `READY` (`test_the_ticket_button_is_for_the_kitchen_and_never_serves`). Undo: only the latest event of a line, once, never a cancellation; the person who made the move within `UNDO_OWN_SECONDS`, or an owner or manager within `UNDO_MANAGER_SECONDS` with a reason; and the person undoing must hold a role that may make the original move (`tests/test_undo.py`, one test per rule). Nothing in the ledger is updated or deleted: the API role cannot, and the database rejects a reverse pair that reverses nothing, an undo without a reason, an undo of another line's event and a second reversal (`test_the_database_rejects_a_reverse_pair_without_a_reversed_event_and_a_second_reversal`, `db/tests/001_integrity.sql`). Another tenant's order or line ID: 403 (route sweep, count 56). Guests hear `line.reverted` as `{id, type}`.

**Files:**
- Create: `db/migrations/019_line_progress_undo.sql`, `tests/test_undo.py`
- Modify: `api/staff.py`, `api/floor_views.py`, `api/serializers.py`, `api/streams.py`, `dinebridge/urls.py`, `db/tests/001_integrity.sql`, `tests/test_route_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_undo.py`:

```python
"""The kitchen's ticket button, and undoing a mis-tapped move on the append-only ledger."""
import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import staff, streams
from api.db import all_rows, execute, one
from tests.factory import event_types, member, order_body, patch, post, scan_and_order, set_ctx, staff_client


def progress(client, line_id, to_state, revision, quantity=2, **extra):
    return patch(client, f"/api/v1/staff/lines/{line_id}/progress",
                 {"to_state": to_state, "quantity": quantity, "expected_revision": revision, **extra})


def undo(client, line_id, revision, reason=None):
    body = {"expected_revision": revision, **({"reason": reason} if reason is not None else {})}
    return post(client, f"/api/v1/staff/lines/{line_id}/undo", body)


def line_row(restaurant, line_id):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return one("""SELECT queued_qty, preparing_qty, ready_qty, served_qty, revision, ready_at, served_at
                  FROM order_line WHERE id = %s""", [line_id])


def ledger(restaurant, line_id):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return all_rows("""SELECT id, from_state, to_state, quantity, line_revision, reason, reverses_id
                       FROM line_progress_event WHERE line_id = %s ORDER BY id""", [line_id])


@pytest.fixture
def kitchen(alpha):
    """An order of two units and a signed-in cook. Returns (line id, cook client, cook id)."""
    line_id = scan_and_order(Client(), alpha)["lines"][0]["id"]
    cook_id, cook = member(alpha, "KITCHEN", "cook")
    return line_id, cook, cook_id


def test_a_cook_undoes_their_own_tap_and_the_ledger_keeps_both_rows(alpha, kitchen):
    line_id, cook, _ = kitchen
    assert progress(cook, line_id, "PREPARING", 1).status_code == 200
    assert progress(cook, line_id, "READY", 2).status_code == 200
    ready = line_row(alpha, line_id)
    assert ready["ready_qty"] == 2 and ready["ready_at"] is not None
    assert one("SELECT status FROM delivery_task")["status"] == "OPEN"

    undone = undo(cook, line_id, 3)
    assert undone.status_code == 200 and undone.json() == {
        "queued_qty": 0, "preparing_qty": 2, "ready_qty": 0, "served_qty": 0, "cancelled_qty": 0, "revision": 4}
    assert line_row(alpha, line_id)["ready_at"] is None  # nothing is ready any more
    rows = ledger(alpha, line_id)
    assert [(row["from_state"], row["to_state"], row["line_revision"], row["reverses_id"]) for row in rows] == [
        ("QUEUED", "PREPARING", 2, None), ("PREPARING", "READY", 3, None), ("READY", "PREPARING", 4, rows[1]["id"])]
    assert rows[2]["reason"] == "Undo" and rows[2]["quantity"] == 2
    # The emptied delivery task is closed as cancelled, not as done.
    assert one("SELECT status FROM delivery_task")["status"] == "CANCELLED"
    assert event_types(alpha)[-2:] == ["line.reverted", "delivery.cancelled"]
    payload = one("SELECT payload FROM domain_event WHERE event_type = 'line.reverted'")["payload"]
    assert payload == {"line_id": line_id, "from_state": "READY", "to_state": "PREPARING", "quantity": 2}
    audit = one("SELECT before_state, after_state FROM audit_event WHERE action = 'line.progress_undone'")
    assert (audit["before_state"]["ready_qty"], audit["after_state"]["ready_qty"]) == (2, 0)


def test_an_undo_cannot_be_undone_and_only_the_latest_move_can(alpha, kitchen):
    line_id, cook, _ = kitchen
    progress(cook, line_id, "PREPARING", 1)
    assert undo(cook, line_id, 2).status_code == 200
    again = undo(cook, line_id, 3)
    assert again.status_code == 409 and again.json()["code"] == "UNDO_NOT_LATEST"
    stale = undo(cook, line_id, 2)
    assert stale.status_code == 409 and stale.json()["code"] == "REVISION_CONFLICT"
    assert len(ledger(alpha, line_id)) == 2
    untouched = scan_and_order(Client(), alpha, key="an-untouched-order")["lines"][0]["id"]
    assert undo(cook, untouched, 1).json()["code"] == "UNDO_NOT_LATEST"  # nobody has moved it: nothing to undo


def test_a_cancellation_cannot_be_undone(alpha, kitchen):
    line_id, _, _ = kitchen
    owner = staff_client(alpha.owner_email)
    assert progress(owner, line_id, "CANCELLED", 1, quantity=1, from_state="QUEUED", reason="Out of stock").status_code == 200
    refused = undo(owner, line_id, 2, "changed my mind")
    assert refused.status_code == 409 and refused.json()["code"] == "UNDO_NOT_ALLOWED"


def test_the_time_to_undo_your_own_tap_runs_out(alpha, kitchen, settings):
    line_id, cook, _ = kitchen
    progress(cook, line_id, "PREPARING", 1)
    # Every row of a test is written at the same instant, so the window is closed by shrinking it.
    settings.SERVICE_TIMINGS = {**settings.SERVICE_TIMINGS, "UNDO_OWN_SECONDS": -1}
    late = undo(cook, line_id, 2)
    assert late.status_code == 409 and late.json()["code"] == "UNDO_EXPIRED"
    assert line_row(alpha, line_id)["revision"] == 2


def test_a_manager_undoes_anyones_move_with_a_reason_within_fifteen_minutes(alpha, kitchen, settings):
    line_id, cook, _ = kitchen
    owner = staff_client(alpha.owner_email)
    progress(cook, line_id, "PREPARING", 1)
    missing = undo(owner, line_id, 2)
    assert missing.status_code == 422 and missing.json()["code"] == "REASON_REQUIRED"
    assert undo(owner, line_id, 2, "Wrong table").status_code == 200
    assert ledger(alpha, line_id)[-1]["reason"] == "Wrong table"
    progress(cook, line_id, "PREPARING", 3)
    settings.SERVICE_TIMINGS = {**settings.SERVICE_TIMINGS, "UNDO_MANAGER_SECONDS": -1}
    assert undo(owner, line_id, 4, "Too late").json()["code"] == "UNDO_EXPIRED"


def test_someone_else_cannot_undo_and_the_undoer_needs_the_role_for_the_move(alpha, kitchen):
    line_id, cook, _ = kitchen
    _, other_cook = member(alpha, "KITCHEN", "second")
    _, waiter = member(alpha, "WAITER", "ravi")
    _, cashier = member(alpha, "CASHIER", "cashier")
    progress(cook, line_id, "PREPARING", 1)
    assert undo(other_cook, line_id, 2).status_code == 403   # not their tap, not a manager
    assert undo(waiter, line_id, 2).status_code == 403       # a waiter may not move lines to preparing
    assert undo(cashier, line_id, 2).status_code == 403      # the route itself is closed to cashiers
    progress(cook, line_id, "READY", 2)
    assert progress(waiter, line_id, "SERVED", 3).status_code == 200
    assert undo(cook, line_id, 4).status_code == 403         # the kitchen cannot touch a served move
    assert undo(waiter, line_id, 4).status_code == 200
    assert line_row(alpha, line_id)["revision"] == 5


def test_undoing_served_puts_the_food_back_at_the_pass_even_during_checkout(alpha, kitchen):
    line_id, cook, _ = kitchen
    _, waiter = member(alpha, "WAITER", "ravi")
    progress(cook, line_id, "PREPARING", 1)
    progress(cook, line_id, "READY", 2)
    progress(waiter, line_id, "SERVED", 3)
    served = line_row(alpha, line_id)
    assert served["served_at"] is not None
    assert one("SELECT status FROM delivery_task")["status"] == "DONE"
    visit_id = one("SELECT o.visit_id FROM orders o JOIN order_line ol ON ol.order_id = o.id WHERE ol.id = %s",
                   [line_id])["visit_id"]
    staff.start_checkout(visit_id, alpha.owner_id)

    assert undo(waiter, line_id, 4).status_code == 200
    back = line_row(alpha, line_id)
    assert (back["ready_qty"], back["served_qty"], back["served_at"]) == (2, 0, None)
    assert back["ready_at"] == served["ready_at"]  # it is ready again, since when it first was
    statuses = sorted(row["status"] for row in all_rows("SELECT status FROM delivery_task"))
    assert statuses == ["DONE", "OPEN"]  # a new task: someone has to carry it again
    assert staff.reconciliation(visit_id)["outstanding_units"] == 2  # and billing waits for it


def test_the_database_rejects_a_reverse_pair_without_a_reversed_event_and_a_second_reversal(alpha, kitchen):
    line_id, cook, cook_id = kitchen
    progress(cook, line_id, "PREPARING", 1)
    first = ledger(alpha, line_id)[0]["id"]
    insert = """INSERT INTO line_progress_event(tenant_id, outlet_id, line_id, from_state, to_state, quantity,
                                                line_revision, actor_id, reason, reverses_id)
                VALUES (%s, %s, %s, %s, %s, 1, 3, %s, %s, %s)"""
    scope = [alpha.tenant_id, alpha.outlet_id, line_id]
    for row in (["PREPARING", "QUEUED", cook_id, "Undo", None],     # a reverse pair that reverses nothing
                ["QUEUED", "PREPARING", cook_id, "Undo", first],    # a forward pair claiming to be an undo
                ["PREPARING", "QUEUED", cook_id, None, first],      # an undo without a reason
                ["PREPARING", "QUEUED", cook_id, "Undo", 999999]):  # an event that does not exist
        with pytest.raises(DatabaseError), transaction.atomic():
            execute(insert, [*scope, *row])
    execute(insert, [*scope, "PREPARING", "QUEUED", cook_id, "Undo", first])
    with pytest.raises(DatabaseError), transaction.atomic():        # an event is reversed at most once
        execute(insert, [*scope, "PREPARING", "QUEUED", cook_id, "Undo", first])


def test_guests_hear_that_a_line_went_back():
    mine = "11111111-1111-1111-1111-111111111111"
    frame = streams.guest_frame({"id": 8, "type": "line.reverted", "visit_id": mine, "payload": {"line_id": "x"}}, mine)
    assert frame == 'id: 8\ndata: {"id":8,"type":"line.reverted"}\n\n'


# --- the ticket button --------------------------------------------------------------------------

def bulk(client, order_id, to_state):
    return post(client, f"/api/v1/staff/orders/{order_id}/progress", {"to_state": to_state})


def test_the_ticket_button_moves_every_line_of_the_order_in_one_step(alpha):
    guest = Client()
    order = scan_and_order(guest, alpha)
    body = order_body(alpha)
    body["lines"].append({**body["lines"][0], "notes": "Extra spicy", "quantity": 1})
    two_lines = post(guest, "/api/v1/orders", body, HTTP_IDEMPOTENCY_KEY="two-line-order").json()
    cook_id, cook = member(alpha, "KITCHEN", "cook")

    started = bulk(cook, two_lines["id"], "PREPARING")
    assert started.status_code == 200, started.content
    assert sorted(move["quantity"] for move in started.json()["moved"]) == [1, 2]
    assert {move["revision"] for move in started.json()["moved"]} == {2}
    set_ctx(alpha.tenant_id, alpha.owner_id)
    lines = all_rows("SELECT queued_qty, preparing_qty FROM order_line WHERE order_id = %s", [two_lines["id"]])
    assert sorted((line["queued_qty"], line["preparing_qty"]) for line in lines) == [(0, 1), (0, 2)]
    assert one("SELECT queued_qty FROM order_line WHERE order_id = %s", [order["id"]])["queued_qty"] == 2  # another order
    assert one("SELECT count(*) AS n FROM line_progress_event WHERE actor_id = %s", [cook_id])["n"] == 2
    assert one("SELECT seen_by_id FROM orders WHERE id = %s", [two_lines["id"]])["seen_by_id"] == cook_id
    assert event_types(alpha)[-2:] == ["line.progress", "line.progress"]

    assert bulk(cook, two_lines["id"], "READY").status_code == 200
    assert event_types(alpha)[-3:] == ["line.progress", "line.progress", "delivery.opened"]
    nothing = bulk(cook, two_lines["id"], "READY")
    assert nothing.status_code == 409 and nothing.json()["code"] == "INVALID_PROGRESS"
    # Each line of the ticket can still be undone by itself.
    line_id = started.json()["moved"][0]["line_id"]
    assert undo(cook, line_id, 3).status_code == 200


def test_the_ticket_button_is_for_the_kitchen_and_never_serves(alpha):
    order = scan_and_order(Client(), alpha)
    _, waiter = member(alpha, "WAITER", "ravi")
    _, cook = member(alpha, "KITCHEN", "cook")
    assert bulk(waiter, order["id"], "PREPARING").status_code == 403
    assert bulk(cook, order["id"], "SERVED").status_code == 400
    assert bulk(cook, order["id"], "PREPARING").status_code == 200
```

In `tests/test_route_isolation.py`, change `assert checked == 54` to `assert checked == 56`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_undo.py tests/test_route_isolation.py -q`
Expected: 404 for both new routes, `column "reverses_id" of relation "line_progress_event" does not exist`, `assert 54 == 56`.

- [ ] **Step 3: Write `db/migrations/019_line_progress_undo.sql`**

Adding a nullable column and constraints is DDL: the append-only trigger, which fires on `UPDATE` and `DELETE` of rows, is not involved. The three CHECK names dropped here were read from the catalog.

```sql
BEGIN;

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
```

- [ ] **Step 4: `api/staff.py`**

1. Add `from django.conf import settings` as the first line of the file (above `from django.db import transaction`).

2. Directly below the import block add:

```python
KITCHEN_MOVES = frozenset({"OWNER", "MANAGER", "KITCHEN"})


SERVING_MOVES = frozenset({"OWNER", "MANAGER", "WAITER"})


# Who may make, and so undo, a move into each state.
MAY_MOVE_TO = {"PREPARING": KITCHEN_MOVES, "READY": KITCHEN_MOVES, "SERVED": SERVING_MOVES}
```

3. Add directly below `progress_line`:

```python
def progress_order(order_id, actor_id, to_state):
    """The kitchen's ticket button: every queued unit of the order to preparing ("Start all"), or
    every unit being prepared to ready ("All ready"). One ledger row and one event per line."""
    target = one(
        """SELECT o.tenant_id, o.outlet_id, o.visit_id, dv.table_id
           FROM orders o JOIN dining_visit dv ON dv.id = o.visit_id WHERE o.id = %s""",
        [order_id],
    )
    if not target:
        raise DomainError("ORDER_NOT_FOUND", "Order not found.", 404)
    source = lines.FORWARD[to_state]
    column = lines.COLUMN[source]  # a fixed name, never from the request
    with transaction.atomic():
        _lock_table_of(target)
        rows = all_rows(f"SELECT * FROM order_line WHERE order_id = %s AND {column} > 0 ORDER BY id FOR UPDATE",
                        [order_id])
        if not rows:
            raise DomainError("INVALID_PROGRESS", "Nothing on this order is waiting for that step.", 409)
        lines.see_order(order_id, actor_id)
        moved, events = [], []
        for line in rows:
            revision = lines.apply_move(line, actor_id, source, to_state, line[column])
            moved.append({"line_id": line["id"], "quantity": line[column], "revision": revision})
            events.append(lines.progress_event(line["id"], to_state, line[column]))
        events += dispatch.sync_delivery(target["visit_id"], actor_id, to_state)
        emit(target["tenant_id"], target["outlet_id"], events, target["visit_id"])
    return {"order_id": order_id, "to_state": to_state, "moved": moved}


def undo_line(line_id, actor_id, roles, expected_revision, reason):
    """Take back the latest move of a line. Nothing is updated or deleted in the ledger: the undo is
    a new line_progress_event row that points at the one it reverses."""
    target = _line_target(line_id)
    timings = settings.SERVICE_TIMINGS
    with transaction.atomic():
        _lock_table_of(target)
        line = _locked_line(line_id, expected_revision)
        last = one(
            """SELECT id, from_state, to_state, quantity, line_revision, actor_id, reverses_id,
                      extract(epoch FROM now() - occurred_at) AS age_seconds
               FROM line_progress_event WHERE line_id = %s ORDER BY id DESC LIMIT 1""",
            [line_id],
        )
        if not last or last["line_revision"] != line["revision"] or last["reverses_id"] is not None:
            raise DomainError("UNDO_NOT_LATEST", "Only the latest move of a line can be undone, and only once.", 409)
        if last["to_state"] == "CANCELLED":
            raise DomainError("UNDO_NOT_ALLOWED", "A cancellation cannot be undone. Order the dish again.", 409)
        if not roles & MAY_MOVE_TO[last["to_state"]]:
            raise DomainError("FORBIDDEN", "No permitted role for this outlet.", 403)
        own = last["actor_id"] == actor_id
        manager = bool(roles & MANAGERS)
        if own and last["age_seconds"] <= timings["UNDO_OWN_SECONDS"]:
            reason = "Undo"
        elif manager and last["age_seconds"] <= timings["UNDO_MANAGER_SECONDS"]:
            reason = (reason or "").strip()
            if not reason:
                raise DomainError("REASON_REQUIRED", "Say why this move is being undone.", 422)
        elif own or manager:
            raise DomainError("UNDO_EXPIRED", "It is too late to undo this move.", 409)
        else:
            raise DomainError("FORBIDDEN", "Only the person who made this move, or a manager, can undo it.", 403)
        lines.apply_move(line, actor_id, last["to_state"], last["from_state"], last["quantity"], reason,
                         reverses_id=last["id"])
        reverted = ("line.reverted", {"line_id": str(line_id), "from_state": last["to_state"],
                                      "to_state": last["from_state"], "quantity": last["quantity"]})
        events = [reverted] + dispatch.sync_delivery(target["visit_id"], actor_id, "UNDO")
        emit(target["tenant_id"], target["outlet_id"], events, target["visit_id"])
    return _line_buckets(line_id)
```

`undo_line` passes `reverses_id` to `lines.apply_move`, which then names the new column in its `INSERT`, takes back `ready_at` or `served_at` when the undo emptied what they describe, and audits the move as `line.progress_undone` with the buckets before and after. `sync_delivery` does the rest: an undone `READY` closes an emptied delivery task as `CANCELLED`; an undone `SERVED` puts units back at the pass and so opens a task again.

- [ ] **Step 5: Routes**

Append to `api/serializers.py`:

```python
class OrderProgressInput(serializers.Serializer):
    to_state = serializers.ChoiceField(choices=["PREPARING", "READY"])


class UndoInput(serializers.Serializer):
    expected_revision = serializers.IntegerField(min_value=1)
    reason = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")
```

In `api/floor_views.py`, replace the import block with:

```python
from rest_framework.response import Response

from api import dispatch, staff, visits
from api.errors import DomainError
from api.security.policy import MANAGERS, AccessPolicy, staff_route
from api.serializers import AssignInput, DutyInput, OrderProgressInput, UndoInput, VoidInput
```

and append:

```python
@staff_route(["POST"], entity="order", roles=staff.KITCHEN_MOVES)
def order_progress(request, principal, target, order_id):
    serializer = OrderProgressInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(staff.progress_order(order_id, principal.id, serializer.validated_data["to_state"]))


@staff_route(["POST"], entity="line", roles={"OWNER", "MANAGER", "KITCHEN", "WAITER"})
def line_undo(request, principal, target, line_id):
    serializer = UndoInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    return Response(staff.undo_line(line_id, principal.id, target.roles, data["expected_revision"], data["reason"]))
```

In `dinebridge/urls.py`, add after the `floor_views.delivery_served` line:

```python
    path("api/v1/staff/orders/<uuid:order_id>/progress", floor_views.order_progress),
    path("api/v1/staff/lines/<uuid:line_id>/undo", floor_views.line_undo),
```

In `api/streams.py`, add to `GUEST_VISIT_EVENTS` after the line added in Task 5:

```python
    "line.reverted",
```

- [ ] **Step 6: SQL integrity check**

In `db/tests/001_integrity.sql`, add `  moved_a bigint;` after the declaration `  staff_a uuid;`, and directly above the comment `  -- A pending visit is unconfirmed` (added in Task 2) add:

```sql
  -- Undo (migration 019): a reverse pair must name the event it reverses, and an event is reversed once.
  INSERT INTO line_progress_event(tenant_id, outlet_id, line_id, from_state, to_state,
                                  quantity, line_revision, actor_id)
    VALUES (tenant_a, outlet_a, line_a, 'QUEUED', 'PREPARING', 1, 2, staff_a) RETURNING id INTO moved_a;
  BEGIN
    INSERT INTO line_progress_event(tenant_id, outlet_id, line_id, from_state, to_state,
                                    quantity, line_revision, actor_id, reason)
      VALUES (tenant_a, outlet_a, line_a, 'PREPARING', 'QUEUED', 1, 3, staff_a, 'Undo');
    RAISE EXCEPTION 'reverse pair without reverses_id accepted';
  EXCEPTION WHEN check_violation THEN NULL;
  END;
  INSERT INTO line_progress_event(tenant_id, outlet_id, line_id, from_state, to_state,
                                  quantity, line_revision, actor_id, reason, reverses_id)
    VALUES (tenant_a, outlet_a, line_a, 'PREPARING', 'QUEUED', 1, 3, staff_a, 'Undo', moved_a);
  BEGIN
    INSERT INTO line_progress_event(tenant_id, outlet_id, line_id, from_state, to_state,
                                    quantity, line_revision, actor_id, reason, reverses_id)
      VALUES (tenant_a, outlet_a, line_a, 'PREPARING', 'QUEUED', 1, 4, staff_a, 'Undo', moved_a);
    RAISE EXCEPTION 'second reversal of one event accepted';
  EXCEPTION WHEN unique_violation THEN NULL;
  END;
```

- [ ] **Step 7: Run**

Run: `uv run pytest tests/test_undo.py tests/test_route_isolation.py tests/test_lines.py -q`
Expected: `16 passed`.

Run: `uv run pytest -q`
Expected: every test passes.

Run: `uv run python db/migrate.py && docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/tests/001_integrity.sql`
Expected: migrations 016 to 019 are applied (or reported as already applied) and the integrity script ends without error. **Unverified:** first real run of migrations 016 to 019. A failure naming a constraint or index means its name differs on your database: check with `\d service_request` or `\d line_progress_event` and correct the `DROP` line.

- [ ] **Step 8: Commit**

```bash
git add db/migrations/019_line_progress_undo.sql db/tests/001_integrity.sql api/staff.py api/floor_views.py api/serializers.py api/streams.py dinebridge/urls.py tests/test_undo.py tests/test_route_isolation.py
git commit -m "feat(kitchen): move a whole ticket in one tap; undo a mis-tap on the append-only ledger"
```

---

### Task 9: Staff place an order for a guest

**Rules and the tests that prove them.** Owner, manager and waiter only; another tenant's table: 403 and no order (`test_only_the_people_at_the_tables_enter_orders`, route sweep, count 57). The idempotency key is shared with guest orders per outlet: a guest cannot reuse a staff member's key, nor one staff member another's (`test_a_repeated_key_returns_the_first_order_and_a_reused_key_is_a_conflict`). 30 orders a minute per staff user (`test_a_staff_member_enters_at_most_thirty_orders_a_minute`). The guests see the order marked as the team's, without any staff identifier (`test_a_waiter_enters_an_order_and_that_opens_the_table_under_any_gate`).

**Files:**
- Create: `tests/test_staff_orders.py`
- Modify: `api/services.py`, `api/floor_views.py`, `api/security/limits.py`, `dinebridge/urls.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_staff_orders.py`:

```python
"""Orders that staff enter for the guests at a table."""
import pytest
from django.test import Client

from api.db import execute, one
from tests.factory import event_types, member, order_body, post, scan, scan_and_order, set_ctx, set_gate, staff_client


def place(client, table_id, body, key="staff-order-one"):
    return post(client, f"/api/v1/staff/tables/{table_id}/orders", body, HTTP_IDEMPOTENCY_KEY=key)


def test_a_waiter_enters_an_order_and_that_opens_the_table_under_any_gate(alpha):
    set_gate(alpha, "STAFF_OPENS")
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    created = place(ravi, alpha.table_id, order_body(alpha))
    assert created.status_code == 201, created.content
    order = created.json()
    assert (order["source"], order["held"], order["display_ref"]) == ("STAFF", False, "T1-1-1")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    saved = one("SELECT browser_access_id, created_by_staff_id, visit_id FROM orders WHERE id = %s", [order["id"]])
    assert saved["browser_access_id"] is None and saved["created_by_staff_id"] == ravi_id
    visit = one("SELECT status, confirmed_by_id FROM dining_visit WHERE id = %s", [saved["visit_id"]])
    assert visit == {"status": "OPEN", "confirmed_by_id": ravi_id}
    assert event_types(alpha) == ["visit.opened", "order.placed"]
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'order.placed_by_staff'")["n"] == 1

    # The guests see it in their table view, marked as entered by the team.
    guest = Client()
    scan(guest, alpha)
    seen = guest.get("/api/v1/table").json()["orders"]
    assert [(entry["id"], entry["source"], entry["placed_from_this_phone"]) for entry in seen] == [
        (order["id"], "STAFF", False)]
    assert str(ravi_id) not in guest.get("/api/v1/table").content.decode()


def test_a_repeated_key_returns_the_first_order_and_a_reused_key_is_a_conflict(alpha):
    _, ravi = member(alpha, "WAITER", "ravi")
    _, asha = member(alpha, "WAITER", "asha")
    first = place(ravi, alpha.table_id, order_body(alpha))
    retry = place(ravi, alpha.table_id, order_body(alpha))
    assert (first.status_code, retry.status_code) == (201, 200) and retry.json()["id"] == first.json()["id"]
    for client, body in ((ravi, order_body(alpha, quantity=1)), (asha, order_body(alpha))):
        conflict = place(client, alpha.table_id, body)
        assert conflict.status_code == 409 and conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    guest = Client()
    csrf = scan(guest, alpha)  # a guest cannot ride on a staff member's key either
    stolen = post(guest, "/api/v1/orders", order_body(alpha), csrf, HTTP_IDEMPOTENCY_KEY="staff-order-one")
    assert stolen.status_code == 409 and stolen.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert place(ravi, alpha.table_id, order_body(alpha), key="short").status_code == 400
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM orders")["n"] == 1


def test_staff_orders_ignore_the_ordering_pause_but_not_the_menu(alpha):
    owner = staff_client(alpha.owner_email)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet SET ordering_enabled = false WHERE id = %s", [alpha.outlet_id])
    assert place(owner, alpha.table_id, order_body(alpha)).status_code == 201
    stale = {"lines": [{**order_body(alpha)["lines"][0], "expected_price_paise": 100}]}
    changed = place(owner, alpha.table_id, stale, key="stale-price-order")
    assert changed.status_code == 409 and changed.json()["code"] == "PRICE_CHANGED"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet_offering SET available = false WHERE id = %s", [alpha.offering_id])
    gone = place(owner, alpha.table_id, order_body(alpha), key="unavailable-order")
    assert gone.status_code == 409 and gone.json()["code"] == "ITEM_UNAVAILABLE"


def test_staff_orders_wait_for_a_pending_table_to_be_decided_and_stop_at_checkout(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    held = scan_and_order(Client(), alpha)
    owner = staff_client(alpha.owner_email)
    pending = place(owner, alpha.table_id, order_body(alpha))
    assert pending.status_code == 409 and pending.json()["code"] == "VISIT_PENDING"
    assert pending.json()["details"] == {"visit_id": held["visit_id"]}
    assert post(owner, f"/api/v1/staff/visits/{held['visit_id']}/accept", {}).status_code == 200
    joined = place(owner, alpha.table_id, order_body(alpha))
    assert joined.status_code == 201 and joined.json()["visit_id"] == held["visit_id"]
    assert joined.json()["display_ref"] == "T1-1-2"
    assert post(owner, f"/api/v1/staff/visits/{held['visit_id']}/checkout", {}).status_code == 200
    late = place(owner, alpha.table_id, order_body(alpha), key="after-checkout")
    assert late.status_code == 409 and late.json()["code"] == "VISIT_IN_CHECKOUT"


@pytest.mark.parametrize("role, status", [("MANAGER", 201), ("WAITER", 201), ("KITCHEN", 403), ("CASHIER", 403)])
def test_only_the_people_at_the_tables_enter_orders(alpha, beta, role, status):
    _, person = member(alpha, role, "person")
    assert place(person, alpha.table_id, order_body(alpha)).status_code == status
    assert place(person, beta.table_id, order_body(beta), key="another-restaurant").status_code == 403
    set_ctx(beta.tenant_id)
    assert one("SELECT count(*) AS n FROM orders")["n"] == 0


def test_a_staff_member_enters_at_most_thirty_orders_a_minute(alpha, frozen_limit_clock):
    _, ravi = member(alpha, "WAITER", "ravi")
    for index in range(30):
        assert place(ravi, alpha.table_id, order_body(alpha, quantity=1), key=f"staff-order-{index:03d}").status_code == 201
    limited = place(ravi, alpha.table_id, order_body(alpha, quantity=1), key="staff-order-030")
    assert limited.status_code == 429 and limited.json()["code"] == "RATE_LIMITED"
```

In `tests/test_route_isolation.py`, change `assert checked == 56` to `assert checked == 57`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_staff_orders.py tests/test_route_isolation.py -q`
Expected: 404 for the new route in every test; `assert 56 == 57`.

- [ ] **Step 3: `api/services.py`**

Add directly below `place_order`. The existing CHECK on `orders` requires exactly what `_insert_order` writes for staff: `source = 'STAFF'`, `created_by_staff_id` set, `browser_access_id` null.

```python
def place_staff_order(table_id, actor_id, payload, idempotency_key):
    """An order entered by staff for the guests at a table. Neither the ordering pause nor the visit
    gate applies: the pause stops guest phones, and staff are standing at the table."""
    _check_key(idempotency_key)
    request_hash = _canonical_hash(payload)
    with transaction.atomic():
        table = one(TABLE_FOR_UPDATE, [table_id])
        if not table or not serving(table):
            raise DomainError("TABLE_NOT_FOUND", "Table not found.", 404)
        current = one(
            "SELECT id, request_hash, created_by_staff_id FROM orders WHERE outlet_id = %s AND idempotency_key = %s",
            [table["outlet_id"], idempotency_key],
        )
        if current:
            if current["created_by_staff_id"] != actor_id or bytes(current["request_hash"]) != request_hash:
                raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to a different order.", 409)
            return current["id"], False
        visit = active_visit(table["id"])
        if visit and visit["status"] == "PENDING":
            raise DomainError("VISIT_PENDING", "Accept or reject the guests waiting at this table first.", 409,
                              {"visit_id": str(visit["id"])})
        if visit and visit["status"] == "CHECKOUT":
            raise DomainError("VISIT_IN_CHECKOUT", "Billing has started for this table.", 409)
        validated, subtotal = _validate_lines(table["outlet_id"], payload["lines"])

        events = []
        if not visit:
            visit = start_visit(table, "OPEN", actor_id)
            audit(table["tenant_id"], table["outlet_id"], actor_id, "visit.opened_by_staff", "dining_visit", visit["id"])
            events.append(("visit.opened", {"visit_id": str(visit["id"]), "table_id": str(table["id"])}))
        order_id, display_ref = _insert_order(table, visit, validated, subtotal, idempotency_key, request_hash,
                                              staff_id=actor_id)
        audit(table["tenant_id"], table["outlet_id"], actor_id, "order.placed_by_staff", "order", order_id)
        events.append(("order.placed", {"order_id": str(order_id), "display_ref": display_ref,
                                        "table_id": str(table["id"])}))
        emit(table["tenant_id"], table["outlet_id"], events, visit["id"])
        return order_id, True
```

- [ ] **Step 4: Limit and route**

In `api/security/limits.py`, add after the `SERVICE_REQUEST = …` line:

```python
STAFF_ORDER = Limit("staff_order", 30, 60)  # orders a staff member enters for guests; keyed on the staff user
```

In `api/floor_views.py`, replace the import block with:

```python
from rest_framework.response import Response

from api import dispatch, services, staff, visits
from api.errors import DomainError
from api.security import limits
from api.security.policy import MANAGERS, AccessPolicy, staff_route
from api.serializers import (AssignInput, DutyInput, OrderInput, OrderProgressInput, UndoInput,
                             VoidInput)
```

and append:

```python
@staff_route(["POST"], entity="table", roles=FLOOR, limit=limits.STAFF_ORDER)
def table_orders(request, principal, target, table_id):
    serializer = OrderInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    order_id, created = services.place_staff_order(table_id, principal.id, serializer.validated_data,
                                                   request.headers.get("Idempotency-Key", ""))
    return Response(services.order_snapshot(order_id), status=201 if created else 200)
```

In `dinebridge/urls.py`, add after the `floor_views.line_undo` line:

```python
    path("api/v1/staff/tables/<uuid:table_id>/orders", floor_views.table_orders),
```

- [ ] **Step 5: Run**

Run: `uv run pytest tests/test_staff_orders.py tests/test_route_isolation.py -q`
Expected: `10 passed`.

Run: `uv run pytest -q`
Expected: every test passes.

- [ ] **Step 6: Commit**

```bash
git add api/services.py api/floor_views.py api/security/limits.py dinebridge/urls.py tests/test_staff_orders.py tests/test_route_isolation.py
git commit -m "feat(orders): staff enter an order for the guests at a table"
```

---

### Task 10: Move a visit to another table

**Rules and the tests that prove them.** Owners and managers only (`test_only_managers_move_and_only_before_checkout`). The target must be an active, free table of the same outlet: another tenant's table and a sibling outlet's table answer 404 `TABLE_NOT_FOUND` and nothing moves (`test_an_occupied_or_unknown_target_is_refused_and_nothing_moves`); another tenant's visit ID answers 403 (route sweep, count 58). The guests' accesses follow the visit, including a phone that had scanned but not ordered; an access that had already ended does not (`test_a_moved_party_keeps_ordering_without_scanning_again`, `test_a_phone_whose_access_had_ended_is_not_carried_along`).

One consequence to know: a phone that scanned the free target table before the move holds that table's current generation, so after the move it sees the moved party's visit. That is the same as scanning a table during a visit, which the spec accepts.

**Files:**
- Create: `db/migrations/020_visit_move_cascades.sql`, `tests/test_move.py`
- Modify: `api/visits.py`, `api/floor_views.py`, `api/serializers.py`, `api/streams.py`, `dinebridge/urls.py`, `tests/test_route_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_move.py`:

```python
"""Moving a party to another table: their phones, orders and unanswered tasks follow."""
from django.test import Client

from api import dispatch, staff
from api.db import all_rows, execute, one
from tests.factory import (event_types, go_on_duty, make_table, member, order_body, post, put, scan,
                           scan_and_order, set_ctx, set_gate, staff_client)

BILL = {"external_bill_ref": "B-1", "external_total_paise": 119600, "payment_method_label": "cash"}


def move(client, visit_id, to_table_id):
    return post(client, f"/api/v1/staff/visits/{visit_id}/move", {"to_table_id": str(to_table_id)})


def test_a_moved_party_keeps_ordering_without_scanning_again(alpha):
    second_table, second_qr = make_table(alpha, "T2")
    orderer, watcher = Client(), Client()
    scan(watcher, alpha)  # scanned, never ordered: bound to no visit
    order = scan_and_order(orderer, alpha)
    owner = staff_client(alpha.owner_email)

    moved = move(owner, order["visit_id"], second_table)
    assert moved.status_code == 200 and moved.json()["table_label"] == "T2", moved.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visit = one("SELECT table_id, visit_number FROM dining_visit WHERE id = %s", [order["visit_id"]])
    assert visit == {"table_id": second_table, "visit_number": 1}
    accesses = all_rows("SELECT table_id, visit_id, expected_visit_number, revoked_at FROM browser_access")
    assert [(row["table_id"], str(row["visit_id"]), row["expected_visit_number"], row["revoked_at"])
            for row in accesses] == [(second_table, order["visit_id"], 1, None)] * 2
    # The old table moved on a generation: nothing can be left on, or reuse, the old one.
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [second_table])["next_visit_number"] == 1
    assert event_types(alpha)[-1] == "visit.moved"
    payload = one("SELECT payload FROM domain_event WHERE event_type = 'visit.moved'")["payload"]
    assert payload == {"visit_id": order["visit_id"], "from_table_id": str(alpha.table_id),
                       "to_table_id": str(second_table)}
    assert one("SELECT before_state, after_state FROM audit_event WHERE action = 'visit.moved'") == {
        "before_state": {"table_id": str(alpha.table_id)}, "after_state": {"table_id": str(second_table)}}

    for phone in (orderer, watcher):
        view = phone.get("/api/v1/table").json()
        assert view["table_label"] == "T2" and [entry["id"] for entry in view["orders"]] == [order["id"]]
        assert phone.get("/api/v1/access").json()["table_label"] == "T2"
    again = post(watcher, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="after-the-move")
    assert again.status_code == 201 and again.json()["visit_id"] == order["visit_id"], again.content
    assert again.json()["display_ref"] == "T2-1-2" and order["display_ref"] == "T1-1-1"
    assert [line["table_label"] for line in staff_lines(alpha)] == ["T2", "T2"]

    # The old table is free for new guests, who start their own visit.
    newcomer = scan_and_order(Client(), alpha, key="new-guests-at-the-old-table")
    assert newcomer["visit_id"] != order["visit_id"] and newcomer["display_ref"] == "T1-2-1"
    # And the moved visit closes normally at its new table.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for line in all_rows("SELECT ol.id FROM order_line ol JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = %s",
                         [order["visit_id"]]):
        for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
            staff.progress_line(line["id"], alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    staff.complete_billing(order["visit_id"], alpha.owner_id, BILL)
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [second_table])["next_visit_number"] == 2
    assert orderer.get("/api/v1/table").status_code == 401


def staff_lines(restaurant):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return staff.kitchen_queue(restaurant.outlet_id)


def test_an_occupied_or_unknown_target_is_refused_and_nothing_moves(alpha, beta):
    second_table, second_qr = make_table(alpha, "T2")
    order = scan_and_order(Client(), alpha)
    scan_and_order(Client(), alpha, key="the-other-table", qr_raw=second_qr)
    owner = staff_client(alpha.owner_email)
    for target in (second_table, alpha.table_id):  # in use; and the table it is already at
        refused = move(owner, order["visit_id"], target)
        assert refused.status_code == 409 and refused.json()["code"] == "TABLE_OCCUPIED"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    sibling = one("""INSERT INTO outlet(tenant_id, brand_id, slug, name) VALUES (%s, %s, 'two', 'Two') RETURNING id""",
                  [alpha.tenant_id, alpha.brand_id])["id"]
    elsewhere = one("""INSERT INTO dining_table(tenant_id, outlet_id, label, qr_token_hash)
                       VALUES (%s, %s, 'S1', sha256('sibling-table'::bytea)) RETURNING id""",
                    [alpha.tenant_id, sibling])["id"]
    for target in (beta.table_id, elsewhere):  # another restaurant's table; a sibling outlet's table
        refused = move(owner, order["visit_id"], target)
        assert refused.status_code == 404 and refused.json()["code"] == "TABLE_NOT_FOUND"
    assert post(owner, f"/api/v1/staff/visits/{order['visit_id']}/move", {}).status_code == 400
    set_ctx(alpha.tenant_id)
    assert one("SELECT table_id FROM dining_visit WHERE id = %s", [order["visit_id"]])["table_id"] == alpha.table_id
    assert "visit.moved" not in event_types(alpha)


def test_only_managers_move_and_only_before_checkout(alpha):
    second_table, _ = make_table(alpha, "T2")
    order = scan_and_order(Client(), alpha)
    _, waiter = member(alpha, "WAITER", "ravi")
    assert move(waiter, order["visit_id"], second_table).status_code == 403
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    owner = staff_client(alpha.owner_email)
    in_checkout = move(owner, order["visit_id"], second_table)
    assert in_checkout.status_code == 409 and in_checkout.json()["code"] == "INVALID_VISIT_STATE"


def test_a_pending_visit_can_be_moved_and_accepted_at_its_new_table(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    second_table, _ = make_table(alpha, "T2")
    guest = Client()
    order = scan_and_order(guest, alpha)
    owner = staff_client(alpha.owner_email)
    assert move(owner, order["visit_id"], second_table).status_code == 200
    assert post(owner, f"/api/v1/staff/visits/{order['visit_id']}/accept", {}).status_code == 200
    assert guest.get("/api/v1/table").json()["visit"]["status"] == "OPEN"
    assert staff_lines(alpha)[0]["table_label"] == "T2"


def test_unanswered_tasks_follow_the_new_tables_section_and_answered_ones_stay(alpha):
    second_table, _ = make_table(alpha, "T2")
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    for user_id, client, table_id in ((ravi_id, ravi, alpha.table_id), (asha_id, asha, second_table)):
        go_on_duty(client, alpha)
        assert put(client, f"/api/v1/staff/tables/{table_id}/waiter", {"user_id": str(user_id)}).status_code == 200
    guest = Client()
    order = scan_and_order(guest, alpha)
    waiter_call = post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    bill_call = post(guest, "/api/v1/service-requests", {"kind": "BILL"}).json()["id"]
    assert post(ravi, f"/api/v1/staff/service-requests/{bill_call}/claim", {}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "READY", 2, 2, "")
    assert one("SELECT assigned_to_id FROM delivery_task")["assigned_to_id"] == ravi_id

    assert move(staff_client(alpha.owner_email), order["visit_id"], second_table).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    calls = {str(row["id"]): (row["status"], row["assigned_to_id"], row["assigned_by_id"]) for row in all_rows(
        "SELECT id, status, assigned_to_id, assigned_by_id FROM service_request")}
    assert calls == {waiter_call: ("OPEN", asha_id, None), bill_call: ("ACKNOWLEDGED", ravi_id, None)}
    assert one("SELECT assigned_to_id FROM delivery_task")["assigned_to_id"] == asha_id
    assert dispatch.tasks_snapshot(alpha.outlet_id)["deliveries"][0]["table_label"] == "T2"


def test_a_phone_whose_access_had_ended_is_not_carried_along(alpha):
    second_table, _ = make_table(alpha, "T2")
    stale, orderer = Client(), Client()
    scan(stale, alpha)  # scanned, never ordered
    order = scan_and_order(orderer, alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE browser_access SET revoked_at = now() WHERE visit_id IS NULL")
    assert move(staff_client(alpha.owner_email), order["visit_id"], second_table).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    left = one("SELECT table_id, visit_id, expected_visit_number FROM browser_access WHERE revoked_at IS NOT NULL")
    assert left == {"table_id": alpha.table_id, "visit_id": None, "expected_visit_number": 1}
    assert stale.get("/api/v1/table").status_code == 401
    assert orderer.get("/api/v1/table").json()["table_label"] == "T2"
```

In `tests/test_route_isolation.py`, change `assert checked == 57` to `assert checked == 58`.

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_move.py tests/test_route_isolation.py -q`
Expected: 404 for the new route in every test; `assert 57 == 58`.

- [ ] **Step 3: Write `db/migrations/020_visit_move_cascades.sql`**

`browser_access` references `dining_visit(tenant_id, outlet_id, table_id, id)` and `dining_visit(tenant_id, outlet_id, id, visit_number)`; a plain `UPDATE dining_visit SET table_id` fails on both. The rewrite of the two definitions was checked on the development database: both come back as `… ON UPDATE CASCADE ON DELETE RESTRICT`. The block refuses to run if it does not find exactly these two keys as it expects them.

```sql
BEGIN;

-- Moving a visit to another table changes dining_visit.table_id and visit_number. browser_access
-- references both through two composite foreign keys; with ON UPDATE CASCADE the guests' accesses
-- follow the visit and they keep their cookie. The keys are found by what they reference, not by
-- name: one of the generated names is truncated.
DO $$ DECLARE fk record; found integer := 0; BEGIN
  FOR fk IN
    SELECT conname, pg_get_constraintdef(oid) AS definition FROM pg_constraint
    WHERE conrelid = 'browser_access'::regclass AND confrelid = 'dining_visit'::regclass AND contype = 'f'
  LOOP
    IF position('ON DELETE RESTRICT' IN fk.definition) = 0 OR position('ON UPDATE' IN fk.definition) > 0 THEN
      RAISE EXCEPTION 'unexpected definition of %: %', fk.conname, fk.definition;
    END IF;
    EXECUTE format('ALTER TABLE browser_access DROP CONSTRAINT %I', fk.conname);
    EXECUTE format('ALTER TABLE browser_access ADD CONSTRAINT %I %s', fk.conname,
                   replace(fk.definition, 'ON DELETE RESTRICT', 'ON UPDATE CASCADE ON DELETE RESTRICT'));
    found := found + 1;
  END LOOP;
  IF found <> 2 THEN
    RAISE EXCEPTION 'expected 2 foreign keys from browser_access to dining_visit, found %', found;
  END IF;
END $$;

INSERT INTO schema_migration(version) VALUES ('020_visit_move_cascades');
COMMIT;
```

- [ ] **Step 4: `api/visits.py`**

Replace the import line `from api import lines, services` with `from api import dispatch, lines, services`, and append:

```python
def move_visit(visit_id, actor_id, to_table_id):
    """Move a party to a free table of the same outlet. Their phones follow without scanning again:
    migration 020 makes browser_access follow dining_visit.table_id and visit_number."""
    source = one("SELECT tenant_id, outlet_id, table_id FROM dining_visit WHERE id = %s", [visit_id])
    if not source:
        raise DomainError("VISIT_NOT_FOUND", "Visit not found.", 404)
    with transaction.atomic():
        # Both table rows, in ascending ID order: the same order any other two-table lock would use.
        tables = {row["id"]: row for row in all_rows(
            """SELECT id, tenant_id, outlet_id, label, active, next_visit_number FROM dining_table
               WHERE id = ANY(%s) ORDER BY id FOR UPDATE""",
            [[source["table_id"], to_table_id]])}
        destination = tables.get(to_table_id)
        if not destination or not destination["active"] or destination["outlet_id"] != source["outlet_id"]:
            raise DomainError("TABLE_NOT_FOUND", "Table not found.", 404)
        visit = one("SELECT * FROM dining_visit WHERE id = %s FOR UPDATE", [visit_id])
        if visit["table_id"] != source["table_id"]:
            raise DomainError("REVISION_CONFLICT", "This visit has just moved to another table. Refresh and try again.", 409)
        if visit["status"] == "CHECKOUT":
            raise DomainError("INVALID_VISIT_STATE", "Billing has started. Return the table to ordering first.", 409)
        if visit["status"] not in ("PENDING", "OPEN"):
            raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
        if to_table_id == source["table_id"] or services.active_visit(to_table_id):
            raise DomainError("TABLE_OCCUPIED", "That table is in use. Choose a free table.", 409)
        # Guests who scanned but have not ordered or called are not bound to the visit yet. Bind
        # them, so they move with their party.
        execute("""UPDATE browser_access SET visit_id = %s
                   WHERE table_id = %s AND expected_visit_number = %s AND visit_id IS NULL
                     AND revoked_at IS NULL AND expires_at > now()""",
                [visit_id, source["table_id"], visit["visit_number"]])
        # The cascades carry table_id and the visit number to every bound access.
        execute("UPDATE dining_visit SET table_id = %s, visit_number = %s, revision = revision + 1 WHERE id = %s",
                [to_table_id, destination["next_visit_number"], visit_id])
        # No access is left on the old generation, and a later visit there cannot reuse this one's
        # display references.
        execute("UPDATE dining_table SET next_visit_number = next_visit_number + 1, updated_at = now() WHERE id = %s",
                [source["table_id"]])
        # Tasks nobody has answered follow the new table's section; answered ones stay with their waiter.
        waiter_id = dispatch.route(to_table_id)
        for kind in dispatch.KINDS.values():
            execute(f"""UPDATE {kind.table} SET assigned_to_id = %s, assigned_by_id = NULL,
                               assigned_at = CASE WHEN %s::uuid IS NULL THEN NULL ELSE now() END
                        WHERE visit_id = %s AND status = 'OPEN'""", [waiter_id, waiter_id, visit_id])
        audit(source["tenant_id"], source["outlet_id"], actor_id, "visit.moved", "dining_visit", visit_id,
              before={"table_id": str(source["table_id"])}, after={"table_id": str(to_table_id)})
        append_event(source["tenant_id"], source["outlet_id"], "visit.moved",
                     {"visit_id": str(visit_id), "from_table_id": str(source["table_id"]),
                      "to_table_id": str(to_table_id)}, visit_id)
    return {"visit_id": visit_id, "table_id": to_table_id, "table_label": destination["label"]}
```

Why each step is there: binding the unbound accesses first makes them part of what the cascades carry. The visit takes the target table's current generation number, which is what every later order checks (`table.next_visit_number == access.expected_visit_number`) and what `complete_billing` uses to revoke the accesses when the visit closes at its new table. The source table moves on one generation, so nothing is left on the old one and a later visit there cannot reuse display references such as `T1-1-1`. Orders keep the references they were given.

- [ ] **Step 5: Route and guest allow-list**

Append to `api/serializers.py`:

```python
class MoveInput(serializers.Serializer):
    to_table_id = serializers.UUIDField()
```

In `api/floor_views.py`, replace the import block with:

```python
from rest_framework.response import Response

from api import dispatch, services, staff, visits
from api.errors import DomainError
from api.security import limits
from api.security.policy import MANAGERS, AccessPolicy, staff_route
from api.serializers import (AssignInput, DutyInput, MoveInput, OrderInput, OrderProgressInput,
                             UndoInput, VoidInput)
```

and add directly below `visit_void`:

```python
@staff_route(["POST"], entity="visit", roles=MANAGERS)
def visit_move(request, principal, target, visit_id):
    serializer = MoveInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(visits.move_visit(visit_id, principal.id, serializer.validated_data["to_table_id"]))
```

In `dinebridge/urls.py`, add after the `floor_views.table_orders` line:

```python
    path("api/v1/staff/visits/<uuid:visit_id>/move", floor_views.visit_move),
```

In `api/streams.py`, add to `GUEST_VISIT_EVENTS` after `"line.reverted",`:

```python
    "visit.moved",
```

The visit's ID does not change in a move, so a guest's open stream keeps delivering its events.

- [ ] **Step 6: Run**

Run: `uv run pytest tests/test_move.py tests/test_route_isolation.py -q`
Expected: `7 passed`.

Run: `uv run pytest -q`
Expected: every test passes.

Run: `uv run python db/migrate.py`
Expected: `Applied: 020_visit_move_cascades`. **Unverified:** first real run. If it raises `expected 2 foreign keys …` or `unexpected definition …`, print the keys with `SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'browser_access'::regclass AND contype = 'f';` and adjust the block; do not drop anything by hand.

- [ ] **Step 7: Commit**

```bash
git add db/migrations/020_visit_move_cascades.sql api/visits.py api/floor_views.py api/serializers.py api/streams.py dinebridge/urls.py tests/test_move.py tests/test_route_isolation.py
git commit -m "feat(visits): move a party to a free table; their phones follow"
```

---

### Task 11: Races, on real connections

The state rules above were tested one request at a time. This task runs the pairs that can collide on real threads, each with its own database connection and its own context, and checks that the table lock decides them. Nothing in `api/` changes unless a test here fails.

**Files:**
- Create: `tests/test_service_concurrency.py`

- [ ] **Step 1: Write the tests**

`tests/test_service_concurrency.py`:

```python
"""Races of the service flow, on real concurrent connections. Every test commits, so each uses a
restaurant with a slug no other test uses and the `committed` fixture."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connections

from api import dispatch, services, staff, visits
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.principals import StaffPrincipal
from tests.factory import make_restaurant, make_staff, make_table, set_ctx

pytestmark = [pytest.mark.concurrency, pytest.mark.django_db(transaction=True)]
WAITER = frozenset({"WAITER"})


def restaurant():
    return make_restaurant(f"flow-{uuid.uuid4().hex[:8]}")


def race(*jobs):
    """Run every (context, work) job on its own thread, and so its own connection, releasing them
    together. context: the arguments of set_ctx for that connection. Returns one result per job:
    "ok", or the code of the DomainError it raised."""
    barrier = Barrier(len(jobs))

    def run(job):
        context, work = job
        try:
            set_ctx(*context)
            barrier.wait()
            work()
            return "ok"
        except DomainError as error:
            return error.code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return list(pool.map(run, jobs))


def accesses(r, count, table_id=None):
    """count guest accesses at a table, as the rows authenticate_guest would hand to a view."""
    table_id = table_id or r.table_id
    set_ctx(r.tenant_id)
    for _ in range(count):
        execute("""INSERT INTO browser_access(tenant_id, outlet_id, table_id, expected_visit_number,
                                              token_hash, expires_at)
                   SELECT tenant_id, outlet_id, id, next_visit_number, sha256(%s::bytea), now() + interval '12 hours'
                   FROM dining_table WHERE id = %s""", [uuid.uuid4().hex.encode(), table_id])
    return all_rows("""SELECT id, tenant_id, outlet_id, table_id, visit_id, expected_visit_number,
                              expires_at, revoked_at FROM browser_access WHERE table_id = %s ORDER BY id""", [table_id])


def payload(r):
    return {"lines": [{"offering_id": r.offering_id, "quantity": 2, "expected_version": 1,
                       "expected_price_paise": 29900, "option_ids": [], "notes": ""}]}


def waiter_on_duty(r, name):
    """A waiter on duty, as the principal a route would act for."""
    email = f"{name}-{uuid.uuid4().hex[:8]}@flow.invalid"
    user_id, _ = make_staff(r, "WAITER", email, full_name=f"{name.title()} Tester")
    set_ctx(r.tenant_id, r.owner_id)
    execute("""INSERT INTO floor_duty(tenant_id, outlet_id, user_id, on_duty_until)
               VALUES (%s, %s, %s, now() + interval '1 hour')""", [r.tenant_id, r.outlet_id, user_id])
    return StaffPrincipal(id=user_id, email=email, full_name=f"{name.title()} Tester", session_id=uuid.uuid4())


def staff_ctx(r):
    set_ctx(r.tenant_id, r.owner_id)


def test_two_waiters_claiming_one_call_leave_exactly_one_holder(committed):
    r = restaurant()
    ravi, asha = waiter_on_duty(r, "ravi"), waiter_on_duty(r, "asha")
    set_ctx(r.tenant_id)
    request, _ = dispatch.request_service(accesses(r, 1)[0], "WAITER", [], "")
    results = race(*[((r.tenant_id, waiter.id), lambda waiter=waiter: dispatch.claim("request", request["id"], waiter, WAITER))
                     for waiter in (ravi, asha)])
    assert sorted(results) == ["TASK_TAKEN", "ok"]
    staff_ctx(r)
    row = one("SELECT status, assigned_to_id, acknowledged_name FROM service_request WHERE id = %s", [request["id"]])
    winner = (ravi, asha)[results.index("ok")]
    assert row == {"status": "ACKNOWLEDGED", "assigned_to_id": winner.id, "acknowledged_name": winner.full_name.split()[0]}
    assert one("SELECT count(*) AS n FROM domain_event WHERE outlet_id = %s AND event_type = 'service_request.acknowledged'",
               [r.outlet_id])["n"] == 1


def test_two_guests_calling_at_once_at_an_empty_table_share_one_visit_and_one_call(committed):
    r = restaurant()
    first, second = accesses(r, 2)
    results = race(*[((r.tenant_id,), lambda access=access: dispatch.request_service(access, "WAITER", [], ""))
                     for access in (first, second)])
    assert results == ["ok", "ok"]
    staff_ctx(r)
    assert one("SELECT count(*) AS n FROM dining_visit WHERE table_id = %s", [r.table_id])["n"] == 1
    assert one("SELECT count(*) AS n FROM service_request WHERE outlet_id = %s", [r.outlet_id])["n"] == 1
    assert one("SELECT count(*) AS n FROM browser_access WHERE table_id = %s AND visit_id IS NOT NULL", [r.table_id])["n"] == 2
    assert one("SELECT count(*) AS n FROM domain_event WHERE outlet_id = %s AND event_type = 'service_request.opened'",
               [r.outlet_id])["n"] == 1


def test_two_lines_of_one_visit_becoming_ready_at_once_open_one_delivery_task(committed):
    r = restaurant()
    first, second = accesses(r, 2)
    line_ids = []
    for index, access in enumerate((first, second)):
        set_ctx(r.tenant_id)
        order_id, _ = services.place_order(access, payload(r), f"ready-race-{uuid.uuid4().hex}")
        staff_ctx(r)
        line_ids.append(one("SELECT id FROM order_line WHERE order_id = %s", [order_id])["id"])
        staff.progress_line(line_ids[index], r.owner_id, "PREPARING", 2, 1, "")
    results = race(*[((r.tenant_id, r.owner_id), lambda line_id=line_id: staff.progress_line(line_id, r.owner_id, "READY", 2, 2, ""))
                     for line_id in line_ids])
    assert results == ["ok", "ok"]
    staff_ctx(r)
    assert [row["status"] for row in all_rows("SELECT status FROM delivery_task WHERE outlet_id = %s", [r.outlet_id])] == ["OPEN"]
    assert one("SELECT count(*) AS n FROM domain_event WHERE outlet_id = %s AND event_type = 'delivery.opened'",
               [r.outlet_id])["n"] == 1


def test_an_order_racing_the_acceptance_of_its_table_is_neither_lost_nor_announced_twice(committed):
    r = restaurant()
    staff_ctx(r)
    execute("UPDATE outlet SET visit_gate = 'ACCEPT_FIRST_ORDER' WHERE id = %s", [r.outlet_id])
    first, second = accesses(r, 2)
    set_ctx(r.tenant_id)
    services.place_order(first, payload(r), f"accept-race-{uuid.uuid4().hex}")
    visit_id = one("SELECT id FROM dining_visit WHERE table_id = %s", [r.table_id])["id"]
    second_key = f"accept-race-{uuid.uuid4().hex}"
    results = race(((r.tenant_id, r.owner_id), lambda: visits.accept_visit(visit_id, r.owner_id)),
                   ((r.tenant_id,), lambda: services.place_order(second, payload(r), second_key)))
    assert results == ["ok", "ok"]
    staff_ctx(r)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"] == "OPEN"
    assert one("SELECT count(*) AS n FROM orders WHERE visit_id = %s", [visit_id])["n"] == 2
    placed = all_rows("""SELECT payload->>'order_id' AS order_id FROM domain_event
                         WHERE outlet_id = %s AND event_type = 'order.placed'""", [r.outlet_id])
    assert len(placed) == 2 and len({row["order_id"] for row in placed}) == 2  # each order announced exactly once
    assert len(staff.kitchen_queue(r.outlet_id)) == 2


def test_two_staff_deciding_one_pending_table_agree_on_the_outcome(committed):
    r = restaurant()
    staff_ctx(r)
    execute("UPDATE outlet SET visit_gate = 'ACCEPT_FIRST_ORDER' WHERE id = %s", [r.outlet_id])
    set_ctx(r.tenant_id)
    order_id, _ = services.place_order(accesses(r, 1)[0], payload(r), f"decide-race-{uuid.uuid4().hex}")
    visit_id = one("SELECT visit_id FROM orders WHERE id = %s", [order_id])["visit_id"]
    accept, reject = race(((r.tenant_id, r.owner_id), lambda: visits.accept_visit(visit_id, r.owner_id)),
                          ((r.tenant_id, r.owner_id), lambda: visits.void_visit(visit_id, r.owner_id, "Nobody at the table")))
    staff_ctx(r)
    status = one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"]
    line = one("SELECT queued_qty, cancelled_qty FROM order_line WHERE order_id = %s", [order_id])
    # Whoever got the table lock first decided; the other was told so.
    assert (accept, reject, status, line) in [
        ("ok", "VISIT_HAS_ORDERS", "OPEN", {"queued_qty": 2, "cancelled_qty": 0}),
        ("VISIT_CLOSED", "ok", "VOID", {"queued_qty": 0, "cancelled_qty": 2})]


def test_two_moves_into_the_same_free_table_let_one_party_in(committed):
    r = restaurant()
    second_table, _ = make_table(r, "T2")
    free_table, _ = make_table(r, "T3")
    visit_ids = []
    for table_id in (r.table_id, second_table):
        access = accesses(r, 1, table_id)[0]
        order_id, _ = services.place_order(access, payload(r), f"move-race-{uuid.uuid4().hex}")
        visit_ids.append(one("SELECT visit_id FROM orders WHERE id = %s", [order_id])["visit_id"])
    results = race(*[((r.tenant_id, r.owner_id), lambda visit_id=visit_id: visits.move_visit(visit_id, r.owner_id, free_table))
                     for visit_id in visit_ids])
    assert sorted(results) == ["TABLE_OCCUPIED", "ok"]
    staff_ctx(r)
    moved = visit_ids[results.index("ok")]
    assert [row["id"] for row in all_rows("SELECT id FROM dining_visit WHERE table_id = %s", [free_table])] == [moved]
    assert one("SELECT count(*) AS n FROM dining_visit WHERE outlet_id = %s AND status = 'OPEN'", [r.outlet_id])["n"] == 2


def test_a_claim_racing_served_on_one_delivery_ends_in_one_consistent_state(committed):
    r = restaurant()
    ravi, asha = waiter_on_duty(r, "ravi"), waiter_on_duty(r, "asha")
    set_ctx(r.tenant_id)
    order_id, _ = services.place_order(accesses(r, 1)[0], payload(r), f"serve-race-{uuid.uuid4().hex}")
    staff_ctx(r)
    line_id = one("SELECT id FROM order_line WHERE order_id = %s", [order_id])["id"]
    staff.progress_line(line_id, r.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(line_id, r.owner_id, "READY", 2, 2, "")
    task_id = one("SELECT id FROM delivery_task WHERE outlet_id = %s", [r.outlet_id])["id"]
    claimed, served = race(((r.tenant_id, ravi.id), lambda: dispatch.claim("delivery", task_id, ravi, WAITER)),
                           ((r.tenant_id, asha.id), lambda: dispatch.serve_delivery(task_id, asha.id, WAITER)))
    staff_ctx(r)
    task = one("SELECT status, assigned_to_id FROM delivery_task WHERE id = %s", [task_id])
    line = one("SELECT ready_qty, served_qty FROM order_line WHERE id = %s", [line_id])
    assert (claimed, served, task, line) in [
        # Ravi answered first: the food is his, and still at the pass.
        ("ok", "TASK_TAKEN", {"status": "ACKNOWLEDGED", "assigned_to_id": ravi.id}, {"ready_qty": 2, "served_qty": 0}),
        # Asha served first: the task is finished and there is nothing left to claim.
        ("TASK_CLOSED", "ok", {"status": "DONE", "assigned_to_id": asha.id}, {"ready_qty": 0, "served_qty": 2})]
```

- [ ] **Step 2: Run**

Run: `uv run pytest tests/test_service_concurrency.py -q`
Expected: `7 passed`. Run it five times in a row (`for i in 1 2 3 4 5; do uv run pytest tests/test_service_concurrency.py -q || break; done`): a race that only sometimes fails is still a failure.

**Unverified:** these tests have not been run. What a failure means:

| Symptom | Cause to look for |
|---|---|
| `deadlock detected` | A function takes a task, line or visit lock before the table lock, or appends an event before its last lock. Compare with the lock order in the ground rules |
| Two `ok` where one refusal is expected | A state check reads before the lock and is not repeated after it (`dispatch._locked`, `locked_visit` and `move_visit` re-read after locking) |
| `UniqueViolation` instead of a clean answer | Two transactions inserted the same "one active per visit" row: the insert is not under the table lock |
| A test hangs | A thread is waiting on a lock held by the main thread: the main thread must not be inside a transaction (these tests are `django_db(transaction=True)`) |

Run: `uv run pytest -q`
Expected: every test passes. The suite now covers every row of the spec's Tests table except Frontend.

- [ ] **Step 3: Commit**

```bash
git add tests/test_service_concurrency.py
git commit -m "test(flow): races between waiters, guests, kitchen and managers on real connections"
```

---

### Task 12: A committed browser test suite

The API is complete; the screens come next, and the API tests cannot see a screen. Phase 2's content-negotiation bug passed every automated test and failed in every real browser. From here on, each task that builds a screen adds Playwright cases for it and names them in its verification step.

Decisions:

- **Where:** `frontend/e2e/`, with its own `package.json`. The frontend's own `npm ci` and its production build stay exactly as they are; Playwright and its browser are installed only by someone who runs the suite.
- **Data:** each spec file seeds its own restaurant with a new management command, `seed_e2e_tenant` (DEBUG only): a fresh tenant, six tables, three dishes and one account per role, with new email addresses every time. No spec depends on leftovers, and no account meets an earlier run's login limit (10 per email and address in 15 minutes).
- **Rate limits:** sign-in also allows 20 attempts a minute per address. `staffPage()` signs in once per person per spec file and the page is kept; the suite runs on one worker. A guest browser may place 10 orders and 6 calls a minute; no spec comes near.
- **Not in CI yet.** A reliable job needs PostgreSQL, Redis, the API under gunicorn with uvicorn workers (streams need ASGI), the outbox worker, the Vite server and a Chromium download, and several assertions are about seconds. Until such a job has been built and watched for flakiness by itself, a red browser suite would block unrelated work. The suite is run by hand before a pull request and its result is written into the pull request; `frontend/e2e/README.md` says so.

**Files:**
- Create: `api/management/commands/seed_e2e_tenant.py`, `frontend/e2e/package.json`, `frontend/e2e/playwright.config.ts`, `frontend/e2e/tsconfig.json`, `frontend/e2e/.gitignore`, `frontend/e2e/README.md`, `frontend/e2e/support/world.ts`, `frontend/e2e/specs/01-baseline.spec.ts`
- Modify: `README.md`

- [ ] **Step 1: The seed command**

`api/management/commands/seed_e2e_tenant.py`:

```python
"""Create a fresh restaurant for one run of the browser tests in frontend/e2e (DEBUG only).

Every run gets a tenant, staff accounts and tables of its own, so the suite never depends on what
an earlier run or a person left behind, and never meets yesterday's rate limits.
"""
import hashlib
import json
import secrets
import uuid

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.db import execute, one
from api.table_qr import table_qr_token

DISHES = [  # (category, name, dietary type, price in paise, minutes)
    ("Mains", "Paneer Tikka", "VEGETARIAN", 32000, 20),
    ("Mains", "Veg Biryani", "VEGETARIAN", 28000, 25),
    ("Drinks", "Lime Soda", "VEGAN", 9000, 5),
]
# role key -> (membership role, full name, active)
STAFF = {
    "owner": ("OWNER", "Olive Owner", True),
    "manager": ("MANAGER", "Meera Manager", True),
    "waiter": ("WAITER", "Ravi Kumar", True),
    "waiter2": ("WAITER", "Asha Rao", True),
    "kitchen": ("KITCHEN", "Kiran Cook", True),
    "cashier": ("CASHIER", "Chitra Cash", True),
    "former": ("WAITER", "Farid Former", False),  # can still sign in, has no restaurant access
}
TABLES = ("T1", "T2", "T3", "T4", "T5", "T6")


class Command(BaseCommand):
    help = "Seed a throwaway restaurant for the Playwright suite and print its details as JSON (DEBUG only)"

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("End-to-end seeding is disabled when DJANGO_DEBUG=0.")
        suffix = uuid.uuid4().hex[:8]
        password = secrets.token_urlsafe(18)
        hashed = make_password(password)
        with transaction.atomic():
            tenant = one("INSERT INTO tenant(slug, legal_name) VALUES (%s, %s) RETURNING id",
                         [f"e2e-{suffix}", f"E2E {suffix}"])["id"]
            brand = one("""INSERT INTO brand(tenant_id, slug, display_name) VALUES (%s, %s, 'E2E Kitchen')
                           RETURNING id""", [tenant, f"e2e-{suffix}"])["id"]
            # visit_gate NONE: the suite switches the gate itself where a test needs one.
            outlet = one("""INSERT INTO outlet(tenant_id, brand_id, slug, name, ordering_enabled, visit_gate)
                            VALUES (%s, %s, 'main', 'Main Room', true, 'NONE') RETURNING id""", [tenant, brand])["id"]
            staff = {}
            for key, (role, full_name, active) in STAFF.items():
                email = f"{key}-{suffix}@e2e.invalid"
                user = one("INSERT INTO staff_user(email, password, full_name) VALUES (%s, %s, %s) RETURNING id",
                           [email, hashed, full_name])["id"]
                execute("""INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role, active)
                           VALUES (%s, %s, %s, %s, %s)""",
                        [user, tenant, None if role == "OWNER" else outlet, role, active])
                staff[key] = {"email": email, "full_name": full_name, "id": str(user)}
            categories = {}
            for order, name in enumerate(dict.fromkeys(dish[0] for dish in DISHES)):
                categories[name] = one("""INSERT INTO menu_category(tenant_id, brand_id, name, display_order)
                                          VALUES (%s, %s, %s, %s) RETURNING id""", [tenant, brand, name, order])["id"]
            for category, name, diet, price, minutes in DISHES:
                item = one("""INSERT INTO menu_item(tenant_id, brand_id, category_id, name, description, dietary_type)
                              VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                           [tenant, brand, categories[category], name, f"{name}, made for the browser tests.", diet])["id"]
                variant = one("""INSERT INTO item_variant(tenant_id, brand_id, item_id, name)
                                 VALUES (%s, %s, %s, 'Regular') RETURNING id""", [tenant, brand, item])["id"]
                execute("""INSERT INTO outlet_offering(tenant_id, brand_id, outlet_id, variant_id, price_paise,
                                                       estimate_max_minutes)
                           VALUES (%s, %s, %s, %s, %s, %s)""", [tenant, brand, outlet, variant, price, minutes])
            tables = []
            for label in TABLES:
                table_id, nonce = uuid.uuid4(), secrets.token_bytes(32)
                raw = table_qr_token(table_id, nonce)
                execute("""INSERT INTO dining_table(id, tenant_id, outlet_id, label, qr_token_hash, qr_nonce)
                           VALUES (%s, %s, %s, %s, %s, %s)""",
                        [table_id, tenant, outlet, label, hashlib.sha256(raw.encode()).digest(), nonce])
                tables.append({"label": label, "id": str(table_id), "qr_path": f"/q/{raw}"})
        return json.dumps({"tenant_slug": f"e2e-{suffix}", "outlet_id": str(outlet), "password": password,
                           "staff": staff, "tables": tables, "dishes": [dish[1] for dish in DISHES]}, indent=2)
```

It runs as the database owner, like every management command (`manage.py` sets owner mode), so it needs no tenant context. On the Compose stack that means the `ops` service.

- [ ] **Step 2: The package**

`frontend/e2e/package.json`:

```json
{
  "name": "dinebridge-e2e",
  "private": true,
  "version": "0.1.0",
  "description": "Browser tests of the guest menu and the staff portal against a local stack",
  "scripts": {
    "test": "playwright test",
    "test:slow": "playwright test --grep @slow",
    "report": "playwright show-report"
  },
  "devDependencies": {
    "@playwright/test": "1.65.1",
    "@types/node": "^22.20.5"
  }
}
```

`frontend/e2e/playwright.config.ts`:

```ts
import { defineConfig, devices } from '@playwright/test'

// Runs against a stack that is already up: the Compose services (db, redis, api, worker) and the
// Vite dev server. See README.md. One worker and no retries: the specs share a real database and
// real rate limits, and a test that passes only on its second try is a bug to look at.
export default defineConfig({
  testDir: './specs',
  timeout: 60_000,
  expect: { timeout: 8_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: !!process.env.CI,
  // The escalation spec waits out the real 60 and 120 second timers; run it with `npm run test:slow`.
  grepInvert: process.env.E2E_SLOW ? undefined : /@slow/,
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL: process.env.E2E_BASE_URL || 'http://127.0.0.1:5173',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
```

`frontend/e2e/tsconfig.json` (for editors; Playwright compiles the files itself):

```json
{
  "compilerOptions": {
    "target": "ES2022", "module": "CommonJS", "moduleResolution": "Node", "strict": true, "noEmit": true,
    "skipLibCheck": true, "esModuleInterop": true, "lib": ["ES2022", "DOM", "DOM.Iterable"], "types": ["node"]
  },
  "include": ["**/*.ts"]
}
```

`frontend/e2e/.gitignore`:

```text
node_modules/
test-results/
playwright-report/
```

- [ ] **Step 3: Shared helpers**

`frontend/e2e/support/world.ts`. The selectors, the timing technique (wait for the screen, never sleep) and the tone counter are ported from the scripts of the phase 2 browser run. `tickets()` matches the kitchen cards both before and after Task 14 replaces them, so the baseline spec survives that task unchanged.

```ts
import { execSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import path from 'node:path'
import { expect, type Browser, type BrowserContext, type Locator, type Page } from '@playwright/test'

// What `manage.py seed_e2e_tenant` prints: a fresh restaurant for one spec file.
export type Tenant = {
  tenant_slug: string; outlet_id: string; password: string
  staff: Record<'owner' | 'manager' | 'waiter' | 'waiter2' | 'kitchen' | 'cashier' | 'former', { email: string; full_name: string; id: string }>
  tables: { label: string; id: string; qr_path: string }[]
  dishes: string[]
}
export type Role = keyof Tenant['staff']

export const PHONE = { width: 390, height: 844 }
export const DESKTOP = { width: 1280, height: 800 }
const REPO = path.resolve(__dirname, '../../..')
const BASE_URL = process.env.E2E_BASE_URL || 'http://127.0.0.1:5173'

// Every context is made here, so each one has the base URL whatever the runner's defaults are.
export function newContext(browser: Browser, viewport = DESKTOP): Promise<BrowserContext> {
  const phone = viewport.width < 600
  return browser.newContext({ baseURL: BASE_URL, viewport, isMobile: phone, hasTouch: phone })
}

// Each spec file seeds its own restaurant in beforeAll, so no spec depends on another's leftovers
// and no account meets an earlier run's login limit.
export function seedTenant(): Tenant {
  const command = process.env.E2E_SEED_COMMAND || 'docker compose run --rm -T ops python manage.py seed_e2e_tenant'
  const output = execSync(command, { cwd: REPO, encoding: 'utf8', stdio: ['ignore', 'pipe', 'inherit'] })
  return JSON.parse(output.slice(output.indexOf('{'))) as Tenant
}

export const tableOf = (tenant: Tenant, label: string) => tenant.tables.find(table => table.label === label)!

// Page errors and server errors seen by any page of the running test. Each spec asserts in
// afterEach that there were none: a refused request (401, 403, 409, 429) is not a problem, a 500 is.
export const problems: string[] = []
function watch(page: Page) {
  page.on('pageerror', error => problems.push(`pageerror: ${error.message}`))
  page.on('response', response => { if (response.status() >= 500) problems.push(`${response.status()} ${response.request().method()} ${new URL(response.url()).pathname.replace(/\/q\/.+/, '/q/<token>')}`) })
}
// Counts the tones the page plays (each alert is two oscillators), as the phase 2 browser run did.
const countBeeps = () => {
  const w = window as unknown as { __beeps: number }
  w.__beeps = 0
  const Context = window.AudioContext
  if (!Context) return
  const original = Context.prototype.createOscillator
  Context.prototype.createOscillator = function () { w.__beeps += 1; return original.apply(this) }
}
export const beeps = (page: Page) => page.evaluate(() => (window as unknown as { __beeps: number }).__beeps)

async function csrf(page: Page) {
  return (await (await page.request.get('/api/v1/csrf')).json()).csrf_token as string
}

// A signed-in staff browser on the portal. Signs in through the API: one login per call, and the
// API allows 20 a minute per address, so call it once per person per spec file and keep the page.
export async function staffPage(browser: Browser, tenant: Tenant, role: Role, viewport = DESKTOP): Promise<Page> {
  const context = await newContext(browser, viewport)
  await context.addInitScript(countBeeps)
  const page = await context.newPage()
  watch(page)
  const login = await page.request.post('/api/v1/staff/login', {
    data: { email: tenant.staff[role].email, password: tenant.password }, headers: { 'X-CSRFToken': await csrf(page) },
  })
  expect(login.status(), `sign-in of ${role}`).toBe(200)
  await page.goto('/staff')
  return page
}

// A guest's phone that has scanned the table's QR code and sees the menu.
export async function guestPage(browser: Browser, tenant: Tenant, label: string): Promise<Page> {
  const context = await newContext(browser, PHONE)
  await context.addInitScript(outlet => sessionStorage.setItem(`dinebridge:intro:${outlet}`, '1'), tenant.outlet_id)  // no welcome animation
  const page = await context.newPage()
  watch(page)
  await page.goto(tableOf(tenant, label).qr_path)  // /q/<token> answers 302 to /menu?outlet=...
  await page.waitForSelector('.dish-card')
  return page
}

// Any API call as the person or guest of `page`. Returns the response; the caller checks the status.
export async function call(page: Page, method: 'GET' | 'POST' | 'PUT' | 'PATCH', url: string, data?: unknown, headers: Record<string, string> = {}) {
  if (method === 'GET') return page.request.get(url)
  return page.request.fetch(url, { method, data: data ?? {}, headers: { 'X-CSRFToken': await csrf(page), ...headers } })
}

// A guest's order without the UI (the UI path is tested once, in 01-baseline). Returns the order.
export async function orderByApi(guest: Page, tenant: Tenant, options: { dish?: string; quantity?: number; notes?: string; expectStatus?: number } = {}) {
  const menu = await (await guest.request.get(`/api/v1/outlets/${tenant.outlet_id}/menu`)).json()
  const items = menu.categories.flatMap((category: { items: { name: string; variants: { offering_id: string; version: number; price_paise: number }[] }[] }) => category.items)
  const variant = items.find((item: { name: string }) => item.name === (options.dish || tenant.dishes[0])).variants[0]
  const response = await call(guest, 'POST', '/api/v1/orders', {
    lines: [{ offering_id: variant.offering_id, quantity: options.quantity ?? 1, expected_version: variant.version, expected_price_paise: variant.price_paise, option_ids: [], notes: options.notes ?? '' }],
  }, { 'Idempotency-Key': randomUUID() })
  expect(response.status(), 'guest order').toBe(options.expectStatus ?? 201)
  return response.json()
}

// The kitchen makes every line of an order ready, as `staff` (an owner, manager or kitchen page).
export async function makeReady(staff: Page, order: { id: string }) {
  for (const to_state of ['PREPARING', 'READY']) {
    expect((await call(staff, 'POST', `/api/v1/staff/orders/${order.id}/progress`, { to_state })).status()).toBe(200)
  }
}

export async function setGate(manager: Page, tenant: Tenant, visit_gate: 'NONE' | 'ACCEPT_FIRST_ORDER' | 'STAFF_OPENS') {
  expect((await call(manager, 'PATCH', `/api/v1/staff/outlets/${tenant.outlet_id}/ordering`, { visit_gate })).status()).toBe(200)
}

export async function goOnDuty(staff: Page, tenant: Tenant, tables: string[] = []) {
  expect((await call(staff, 'PUT', `/api/v1/staff/outlets/${tenant.outlet_id}/duty`, { on_duty: true })).status()).toBe(200)
  const me = (await (await staff.request.get('/api/v1/staff/me')).json()).id
  for (const label of tables) {
    expect((await call(staff, 'PUT', `/api/v1/staff/tables/${tableOf(tenant, label).id}/waiter`, { user_id: me })).status()).toBe(200)
  }
}

// Open a staff view from whichever navigation is on screen: the sidebar, or the phone's bottom bar
// (and its "More" menu when the view is in there).
export async function openView(page: Page, label: string) {
  const inNav = page.locator('.staff-sidebar nav button:visible, .staff-mobile-nav button:visible').filter({ hasText: new RegExp(`^${label}`) })
  if (!await inNav.count()) await page.getByTestId('bar-more').click()
  await page.locator('.staff-sidebar nav button:visible, .staff-mobile-nav button:visible, .staff-more button:visible').filter({ hasText: new RegExp(`^${label}`) }).first().click()
}

// Kitchen tickets, before and after the kitchen display of Task 14 replaced the old cards.
export const tickets = (page: Page) => page.locator('[data-testid="ticket"], .kitchen-card')

// Primary actions must be comfortable to hit with a thumb: at least 44 by 44 CSS pixels.
export async function expectTapTarget(control: Locator, min = 44) {
  await expect(control).toBeVisible()
  const box = (await control.boundingBox())!
  expect(Math.min(box.width, box.height), `tap target of ${await control.evaluate(node => node.outerHTML.slice(0, 80))}`).toBeGreaterThanOrEqual(min)
}

export async function expectNoSidewaysScroll(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0)
}
```

- [ ] **Step 4: The baseline spec**

`frontend/e2e/specs/01-baseline.spec.ts`:

```ts
import { expect, test } from '@playwright/test'
import { beeps, guestPage, newContext, openView, problems, seedTenant, staffPage, tickets, type Tenant } from '../support/world'

// What already worked before the service flow: sign-in through the form, a guest's order through
// the real menu, and the kitchen hearing about it at once. Later tasks must keep this green.
let tenant: Tenant
test.beforeAll(() => { tenant = seedTenant() })
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

test('a staff member signs in through the form and signs out again', async ({ browser }) => {
  const page = await (await newContext(browser)).newPage()
  await page.goto('/staff')
  await page.fill('.staff-login-form input[type=email]', tenant.staff.owner.email)
  await page.fill('.staff-login-form input[type=password]', tenant.password)
  await page.click('.staff-login-form button.staff-primary')
  await expect(page.locator('.staff-app')).toBeVisible()
  await expect(page.locator('.staff-outlet-identity')).toContainText('E2E Kitchen')
  await page.locator('.staff-sidebar-bottom button[aria-label="Sign out"]').click()
  await expect(page.locator('.staff-login-form')).toBeVisible()
})

test('a guest orders from the menu and the kitchen sees and hears it within seconds', async ({ browser }) => {
  const kitchen = await staffPage(browser, tenant, 'kitchen')
  await openView(kitchen, 'Kitchen')
  await kitchen.locator('.staff-topbar h1').click()  // any tap: browsers allow sound only after one
  await expect(tickets(kitchen)).toHaveCount(0)

  const guest = await guestPage(browser, tenant, 'T1')
  await expect(guest.locator('.table-pill')).toContainText('T1')
  await guest.locator('.dish-card', { hasText: 'Paneer Tikka' }).locator('.dish-bottom button').click()
  await guest.locator('.item-sheet .sheet-action .primary-button').click()
  await guest.locator('.floating-cart button').click()
  const placed = guest.waitForResponse(response => response.url().endsWith('/api/v1/orders') && response.request().method() === 'POST')
  await guest.locator('.cart-sheet .checkout-button').click()
  expect((await placed).status()).toBe(201)
  await expect(guest.locator('.order-card')).toHaveCount(1)
  await expect(guest.locator('.order-card')).toContainText('Paneer Tikka')

  await expect(tickets(kitchen)).toHaveCount(1, { timeout: 5_000 })  // pushed, not polled: polling is every 10 s
  await expect(tickets(kitchen)).toContainText('Paneer Tikka')
  await expect.poll(() => beeps(kitchen)).toBeGreaterThanOrEqual(2)  // one alert is two tones
})
```

- [ ] **Step 5: How to run it**

`frontend/e2e/README.md`:

````markdown
# Browser tests

Playwright tests of the guest menu and the staff portal, run in Chromium against a stack on this
machine. They are not part of CI yet (see "Why not in CI" below): run them before opening a pull
request that touches `frontend/` or a route the screens call, and say in the pull request that you did.

## Run

```sh
# 1. The stack, from the repository root (DJANGO_DEBUG=1 in .env: seeding is refused otherwise)
docker compose up -d --build db redis api worker
docker compose run --rm ops python db/migrate.py

# 2. The frontend dev server, in another terminal
cd frontend && npm ci && npm run dev

# 3. The tests
cd frontend/e2e
npm ci
npx playwright install chromium     # once per machine
npm test                            # about three minutes
npm run test:slow                   # the escalation timers: waits out the real 60 and 120 seconds
npm run report                      # the HTML report of the last run, with traces of failures
```

Run one file with `npx playwright test specs/03-waiter.spec.ts`, and watch it with `--headed`.

## How they stay independent

- **Each spec file seeds its own restaurant** in `beforeAll` with
  `docker compose run --rm -T ops python manage.py seed_e2e_tenant`: a new tenant, six free tables
  (T1 to T6), three dishes, and one account per role with fresh email addresses. Nothing depends on
  data left by a person or by another spec. The restaurants stay in the local database; they are
  small, and `docker compose down -v` removes everything.
- If the API runs outside Compose (`uv run python manage.py runserver`), seed with
  `E2E_SEED_COMMAND="uv run python manage.py seed_e2e_tenant" npm test`.
- **Rate limits are real.** Sign-in allows 20 attempts a minute per address, so `staffPage()` is
  called once per person per spec file and the page is kept; a guest's browser may place 10 orders
  and 6 calls a minute. One worker, no retries.
- Setup that is not the subject of a test goes through the API (`orderByApi`, `makeReady`,
  `goOnDuty`, `setGate` in `support/world.ts`); the thing under test goes through the screen.
- Every spec fails on a page error or a 5xx response from any page it opened.
- New controls of the staff screens are checked with `expectTapTarget` (at least 44 by 44 CSS
  pixels) on a 390 by 844 phone.

## Why not in CI

A reliable job needs PostgreSQL, Redis, the API under gunicorn with uvicorn workers (streams need
ASGI), the outbox worker, the Vite server and a Chromium download, and several assertions here are
about seconds. Until that job has been built and watched for flakiness on its own, a red suite
would block unrelated work. The API suites and `npm run build` stay the gate; this suite is run by
hand and recorded in the pull request.
````

In the repository's `README.md`, add at the end of the "Staff portal" section:

```markdown
Browser tests of both apps live in `frontend/e2e` (Playwright, Chromium). They run against the local stack and are not part of CI; see `frontend/e2e/README.md`.
```

- [ ] **Step 6: Run**

```bash
docker compose up -d --build db redis api worker
docker compose run --rm ops python db/migrate.py
docker compose run --rm -T ops python manage.py seed_e2e_tenant
```

Expected: the last command prints one JSON object with `outlet_id`, `password`, seven `staff` entries, six `tables` each with a `qr_path`, and three `dishes`. Run it again: a different `tenant_slug`.

In a second terminal: `cd frontend && npm run dev`. Then:

```bash
cd frontend/e2e
npm install            # writes package-lock.json; commit it
npx playwright install chromium
npm test
```

Expected: `2 passed`. **Unverified:** the suite has been type-checked against Playwright 1.65.1, not run. Things to check if it fails before reaching an assertion: that contexts made by `newContext()` resolve relative URLs (they are given `baseURL` explicitly); that `/q/<token>` redirects to `http://127.0.0.1:5173/menu?outlet=…` (`FRONTEND_URL` of the `api` service); that the kitchen page reports "Live" (the `worker` service is up).

Also run `uv run pytest -q` (the seed command is not imported by any test, but the suite must stay green) and `cd frontend && npm run build`.

- [ ] **Step 7: Commit**

```bash
git add api/management/commands/seed_e2e_tenant.py frontend/e2e/package.json frontend/e2e/package-lock.json frontend/e2e/playwright.config.ts frontend/e2e/tsconfig.json frontend/e2e/.gitignore frontend/e2e/README.md frontend/e2e/support/world.ts frontend/e2e/specs/01-baseline.spec.ts README.md
git commit -m "test(e2e): Playwright suite against the local stack, seeded per spec file"
```

---

### Task 13: Frontend groundwork: types, `PUT`, and the menu as a shared component

No screen changes for anyone. The guest's menu list, item sheet and basket sheet move out of `App.tsx` into `MenuBrowser.tsx` so that staff order entry (Task 17) uses the same pieces; `api.ts` learns `PUT` and `GET /table`; `types.ts` learns the new shapes. The baseline spec of Task 12 guards the refactor.

There is no frontend unit-test runner in this repository. Verification of every frontend task is `npm run build` (TypeScript is strict, with `noUnusedLocals`), the Playwright cases named in the task, and its manual checks.

**Files:**
- Create: `frontend/src/MenuBrowser.tsx`
- Modify: `frontend/src/App.tsx`, `frontend/src/api.ts`, `frontend/src/types.ts`

- [ ] **Step 1: `frontend/src/api.ts`**

1. Find (occurs once):

```ts
import type { Config, Menu, Order } from './types'
```

Replace with:

```ts
import type { Config, Menu, Order, TableView } from './types'
```

2. Find (occurs once):

```ts
  order: (id: string) => request<Order>(`/api/v1/orders/${id}`),
```

Replace with:

```ts
  order: (id: string) => request<Order>(`/api/v1/orders/${id}`),
  table: () => request<TableView>(`/api/v1/table`),
```

3. Find (occurs once):

```ts
async mutate<T>(method: 'POST' | 'PATCH', path
```

Replace with:

```ts
async mutate<T>(method: 'POST' | 'PATCH' | 'PUT', path
```

4. Find (occurs once):

```ts
  patch: <T>(path: string, body: unknown) => api.mutate<T>('PATCH', path, body),
```

Replace with:

```ts
  patch: <T>(path: string, body: unknown) => api.mutate<T>('PATCH', path, body),
  put: <T>(path: string, body: unknown) => api.mutate<T>('PUT', path, body),
```

- [ ] **Step 2: `frontend/src/types.ts`**

1. Find (occurs once):

```ts
  avg_unit_minutes?: number | null
```

Replace with:

```ts
  avg_unit_minutes?: number | null
  visit_gate?: VisitGate
```

2. Find (occurs once):

```ts
export type DietaryType = 'UNSPECIFIED' | 'VEGETARIAN' | 'VEGAN' | 'NON_VEGETARIAN'
```

Replace with:

```ts
export type DietaryType = 'UNSPECIFIED' | 'VEGETARIAN' | 'VEGAN' | 'NON_VEGETARIAN'
// How a table's visit may start: see docs/api.md, "Starting a visit".
export type VisitGate = 'NONE' | 'ACCEPT_FIRST_ORDER' | 'STAFF_OPENS'
```

3. Find (occurs once):

```ts
  cancelled_qty: number
  expected_ready_at?: string | null
}
```

Replace with:

```ts
  cancelled_qty: number
  expected_ready_at?: string | null
  notes?: string
  revision?: number
  modifiers?: { group_name: string; option_name: string }[]
}
```

4. Find (occurs once):

```ts
  subtotal_paise: number
  expected_ready_at?: string | null
  lines: OrderLine[]
}
```

Replace with:

```ts
  subtotal_paise: number
  expected_ready_at?: string | null
  source?: 'CUSTOMER' | 'STAFF'
  held?: boolean
  placed_from_this_phone?: boolean
  lines: OrderLine[]
}
export interface GuestRequest {
  id: string
  kind: 'WAITER' | 'BILL'
  status: 'OPEN' | 'ACKNOWLEDGED'
  reasons: string[]
  note: string
  acknowledged_name: string | null
}
// GET /api/v1/table: everything a guest's screen shows about their table.
export interface TableView {
  table_label: string
  visit_gate: VisitGate
  visit: { id: string; status: 'PENDING' | 'OPEN' | 'CHECKOUT'; started_at: string } | null
  orders: Order[]
  requests: GuestRequest[]
  table_subtotal_paise: number
}
```

- [ ] **Step 3: Create `frontend/src/MenuBrowser.tsx`**

The seven functions from `formatMoney` to `CartSheet` are moved from `App.tsx` character for character; the only change to them is the word `export` in front of `formatMoney`, `ItemSheet` and `CartSheet`. `addToCart` is the body of `App.tsx`'s `addItem` as a pure function, `orderPayload` is the payload expression of `submitOrder`, and `MenuList` is the search box, diet switch, category tabs and dish grid of `App.tsx` (its three long JSX lines, with `setSelectedItem(item)` replaced by `onSelect(item)`) together with the three pieces of state and the `filtered` memo they use.

```tsx
import { useMemo, useState } from 'react'
import { ArrowRight, Check, Clock3, Flame, Leaf, Minus, Plus, Search, ShoppingBag, UtensilsCrossed, X } from 'lucide-react'
import type { CartLine, Menu, MenuItem, ModifierGroup, Variant } from './types'
import './gallery.css'

// The menu as guests browse it, shared by the guest app (App.tsx) and by staff entering an order
// for a table (staff/StaffOrder.tsx). The basket itself belongs to whoever uses these pieces.

export function formatMoney(paise: number, currency: string) {
  return new Intl.NumberFormat('en-IN', { style: 'currency', currency, maximumFractionDigits: 0 }).format(paise / 100)
}

function dietaryLabel(type: MenuItem['dietary_type']) {
  if (type === 'VEGAN') return 'Vegan'
  if (type === 'VEGETARIAN') return 'Vegetarian'
  if (type === 'NON_VEGETARIAN') return 'Non-veg'
  return ''
}

function itemPrice(item: MenuItem) {
  return Math.min(...item.variants.map(variant => variant.price_paise))
}

function optionGroupValid(group: ModifierGroup, selected: string[]) {
  const count = group.options.filter(option => selected.includes(option.id)).length
  return count >= group.min_choices && count <= group.max_choices
}

function FoodImage({ item, className = '', url }: { item: MenuItem; className?: string; url?: string | null }) {
  const [failed, setFailed] = useState(false)
  const source = url === undefined ? item.image_url : url
  return source && !failed
    ? <img className={className} src={source} alt={item.name} loading="lazy" onError={() => setFailed(true)} />
    : <div className={`image-fallback ${className}`} aria-label={item.name}><UtensilsCrossed size={33} strokeWidth={1.2} /></div>
}

export function ItemSheet({ item, currency, onClose, onAdd }: { item: MenuItem; currency: string; onClose: () => void; onAdd: (item: MenuItem, variant: Variant, options: string[], notes: string, quantity: number) => void }) {
  const [variant, setVariant] = useState(item.variants[0])
  const [photoIndex, setPhotoIndex] = useState(0)
  const [options, setOptions] = useState<string[]>([])
  const [notes, setNotes] = useState('')
  const [quantity, setQuantity] = useState(1)
  const valid = variant.modifier_groups.every(group => optionGroupValid(group, options))
  const optionCost = variant.modifier_groups.flatMap(group => group.options).filter(option => options.includes(option.id)).reduce((sum, option) => sum + option.price_delta_paise, 0)

  function toggleOption(group: ModifierGroup, id: string) {
    if (options.includes(id)) { setOptions(options.filter(option => option !== id)); return }
    const groupIds = group.options.map(option => option.id)
    const selectedGroup = options.filter(option => groupIds.includes(option))
    if (group.max_choices === 1) setOptions([...options.filter(option => !groupIds.includes(option)), id])
    else if (selectedGroup.length < group.max_choices) setOptions([...options, id])
  }

  return <div className="sheet-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onClose() }}>
    <section className="sheet item-sheet" role="dialog" aria-modal="true" aria-label={item.name}>
      <div className="sheet-handle" />
      <button className="sheet-close" onClick={onClose} aria-label="Close item"><X size={20} /></button>
      <div className="detail-image-wrap"><FoodImage key={(item.image_urls || [item.image_url])[photoIndex] || 'fallback'} item={item} url={(item.image_urls || [item.image_url])[photoIndex]} className="detail-image" /></div>
      {(item.image_urls?.length || 0) > 1 && <div className="detail-photo-strip" aria-label="Dish photos">{item.image_urls!.map((url, index) => <button key={url} className={photoIndex === index ? 'selected' : ''} onClick={() => setPhotoIndex(index)} aria-label={`Show photo ${index + 1}`}><img src={url} alt="" /></button>)}</div>}
      <div className="sheet-body">
        <div className="detail-topline"><span className="eyebrow">MADE FOR YOU</span><span className="dietary-detail"><span className={`diet-dot ${item.dietary_type.toLowerCase()}`} />{dietaryLabel(item.dietary_type)}</span></div>
        <h2>{item.name}</h2>
        <p className="detail-description">{item.description}</p>
        {!!item.allergens.length && <p className="allergen-note">Contains: {item.allergens.join(', ')}</p>}
        {item.variants.length > 1 && <div className="choice-section"><div className="choice-heading"><h3>Choose your size</h3><span>Pick one</span></div><div className="variant-list">{item.variants.map(option => <button key={option.id} className={`variant-choice ${variant.id === option.id ? 'selected' : ''}`} onClick={() => { setVariant(option); setOptions([]) }}><span>{option.name}</span><span>{formatMoney(option.price_paise, currency)} {variant.id === option.id && <Check size={17} />}</span></button>)}</div></div>}
        {variant.modifier_groups.map(group => <div className="choice-section" key={group.id}><div className="choice-heading"><h3>{group.name}</h3><span>{group.min_choices ? `Choose ${group.min_choices}${group.max_choices > group.min_choices ? `–${group.max_choices}` : ''}` : 'Optional'}</span></div><div className="variant-list">{group.options.map(option => <button key={option.id} className={`variant-choice ${options.includes(option.id) ? 'selected' : ''}`} onClick={() => toggleOption(group, option.id)}><span>{option.name}</span><span>{option.price_delta_paise ? `+${formatMoney(option.price_delta_paise, currency)}` : 'Included'} {options.includes(option.id) && <Check size={17} />}</span></button>)}</div></div>)}
        <label className="notes-label" htmlFor="item-notes">Any special requests?</label>
        <textarea id="item-notes" maxLength={300} placeholder="Let us know how you like it..." value={notes} onChange={event => setNotes(event.target.value)} />
      </div>
      <div className="sheet-action"><div className="quantity"><button onClick={() => setQuantity(Math.max(1, quantity - 1))} aria-label="Decrease quantity"><Minus size={18} /></button><span>{quantity}</span><button onClick={() => setQuantity(Math.min(20, quantity + 1))} aria-label="Increase quantity"><Plus size={18} /></button></div><button className="primary-button flex-button" disabled={!valid} onClick={() => { onAdd(item, variant, options, notes.trim(), quantity); onClose() }}>Add to order <span>{formatMoney((variant.price_paise + optionCost) * quantity, currency)}</span></button></div>
    </section>
  </div>
}

export function CartSheet({ cart, currency, orderingEnabled, onClose, onQuantity, onSubmit, busy, error, hasAccess, demoMode }: { cart: CartLine[]; currency: string; orderingEnabled: boolean; onClose: () => void; onQuantity: (key: string, change: number) => void; onSubmit: () => void; busy: boolean; error: string; hasAccess: boolean; demoMode: boolean }) {
  const subtotal = cart.reduce((sum, line) => sum + line.unitPrice * line.quantity, 0)
  return <div className="sheet-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onClose() }}>
    <section className="sheet cart-sheet" role="dialog" aria-modal="true" aria-label="Your order">
      <div className="sheet-handle" />
      <div className="cart-header"><div><span className="eyebrow">ALMOST THERE</span><h2>Your order</h2></div><button className="icon-button" onClick={onClose} aria-label="Close cart"><X size={21} /></button></div>
      <div className="cart-body">{cart.length ? cart.map(line => <div className="cart-line" key={line.key}><div className="cart-line-image">{line.itemImage ? <img src={line.itemImage} alt="" /> : <UtensilsCrossed size={24} />}</div><div className="cart-line-main"><h3>{line.itemName}</h3><p>{line.variantName}{line.optionNames.length ? ` · ${line.optionNames.join(', ')}` : ''}</p>{line.notes && <small>“{line.notes}”</small>}<div className="cart-line-bottom"><strong>{formatMoney(line.unitPrice * line.quantity, currency)}</strong><div className="quantity small"><button onClick={() => onQuantity(line.key, -1)} aria-label={`Remove one ${line.itemName}`}><Minus size={15} /></button><span>{line.quantity}</span><button onClick={() => onQuantity(line.key, 1)} aria-label={`Add one ${line.itemName}`}><Plus size={15} /></button></div></div></div></div>) : <div className="empty-cart"><ShoppingBag size={38} strokeWidth={1.3} /><h3>Nothing in your basket yet</h3><p>Let's find something delicious.</p><button className="secondary-button" onClick={onClose}>Browse the menu</button></div>}</div>
      {!!cart.length && <div className="cart-footer"><div className="bill-row"><span>Subtotal</span><strong>{formatMoney(subtotal, currency)}</strong></div><p className="bill-note">Taxes and any service charges are handled by the restaurant at billing.</p>{error && <p className="inline-error" role="alert">{error}</p>}{!hasAccess && !demoMode && <p className="inline-error">Scan your table's QR code to place this order.</p>}{demoMode && <p className="demo-note">Preview mode · orders are disabled.</p>}<button className="primary-button checkout-button" disabled={!orderingEnabled || !hasAccess || demoMode || busy} onClick={onSubmit}>{busy ? 'Placing your order…' : !orderingEnabled ? 'Ordering paused' : 'Place order'} <ArrowRight size={18} /></button></div>}
    </section>
  </div>
}

// A basket with one more selection in it. The same dish with the same options and note is one
// line. Returns the basket it was given, unchanged, when a 21st different line would be needed.
export function addToCart(cart: CartLine[], item: MenuItem, variant: Variant, optionIds: string[], notes: string, quantity: number): CartLine[] {
  const sorted = [...optionIds].sort()
  const key = JSON.stringify([variant.offering_id, sorted, notes])
  if (cart.some(line => line.key === key)) return cart.map(line => line.key === key ? { ...line, quantity: Math.min(20, line.quantity + quantity) } : line)
  if (cart.length >= 20) return cart
  const selected = variant.modifier_groups.flatMap(group => group.options).filter(option => sorted.includes(option.id))
  const unitPrice = variant.price_paise + selected.reduce((sum, option) => sum + option.price_delta_paise, 0)
  return [...cart, { key, itemId: item.id, itemName: item.name, itemImage: item.image_url, variantName: variant.name, offeringId: variant.offering_id, expectedVersion: variant.version, basePrice: variant.price_paise, unitPrice, optionIds: sorted, optionNames: selected.map(option => option.name), notes, quantity }]
}

// The body of POST /api/v1/orders and of POST /api/v1/staff/tables/{id}/orders.
export function orderPayload(cart: CartLine[]) {
  return { lines: cart.map(line => ({ offering_id: line.offeringId, quantity: line.quantity, expected_version: line.expectedVersion, expected_price_paise: line.basePrice, option_ids: line.optionIds, notes: line.notes })) }
}

// Search, the veg / non-veg switch, the category tabs and the dishes. It keeps its own filters.
export function MenuList({ menu, currency, onSelect }: { menu: Menu; currency: string; onSelect: (item: MenuItem) => void }) {
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState('all')
  const [diet, setDiet] = useState<'veg' | 'nonveg'>('veg')
  const filtered = useMemo(() => menu.categories.map(group => ({ ...group, items: group.items.filter(item => (category === 'all' || category === group.id) && (item.dietary_type === 'UNSPECIFIED' || (diet === 'veg' ? item.dietary_type === 'VEGETARIAN' || item.dietary_type === 'VEGAN' : item.dietary_type === 'NON_VEGETARIAN')) && `${item.name} ${item.description}`.toLowerCase().includes(search.toLowerCase().trim())) })).filter(group => group.items.length), [menu, category, diet, search])
  return <>
    <div className="menu-controls"><label className="search-box"><Search size={20} /><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search menu" aria-label="Search the menu" />{search && <button onClick={() => setSearch('')} aria-label="Clear search"><X size={16} /></button>}</label><div className="diet-control"><span className={`diet-label ${diet === 'veg' ? 'active veg' : ''}`}>Veg</span><button className={`diet-switch ${diet === 'nonveg' ? 'nonveg' : ''}`} role="switch" aria-checked={diet === 'nonveg'} aria-label="Show non-vegetarian dishes" onClick={() => setDiet(diet === 'veg' ? 'nonveg' : 'veg')}><span className="switch-track-icon left"><Leaf size={16} strokeWidth={2} /></span><span className="switch-track-icon right"><Flame size={16} strokeWidth={2} /></span><span className="diet-switch-knob"><Leaf className="knob-icon veg" size={20} strokeWidth={2.3} /><Flame className="knob-icon nonveg" size={20} strokeWidth={2.3} /></span></button><span className={`diet-label ${diet === 'nonveg' ? 'active nonveg' : ''}`}>Non-veg</span></div></div>
    <div className="categories" role="tablist" aria-label="Menu categories"><button className={category === 'all' ? 'active' : ''} role="tab" aria-selected={category === 'all'} onClick={() => setCategory('all')}>All dishes</button>{menu.categories.map(group => <button key={group.id} role="tab" aria-selected={category === group.id} className={category === group.id ? 'active' : ''} onClick={() => setCategory(group.id)}>{group.name}</button>)}</div>
    {filtered.length ? filtered.map(group => <section className="category-block" key={group.id}><div className="category-heading"><div><span className="category-accent" /><h3>{group.name}</h3></div><span>{group.items.length} {group.items.length === 1 ? 'dish' : 'dishes'}</span></div><div className="dish-grid">{group.items.map((item, index) => <article className="dish-card" key={item.id} style={{ animationDelay: `${Math.min(index, 5) * 60}ms` }}><button className="dish-image-button" onClick={() => onSelect(item)} aria-label={`View ${item.name}`}><FoodImage item={item} className="dish-image" /><span className="image-gloss" /></button><div className="dish-content"><div className="dish-topline"><span className={`diet-badge ${item.dietary_type.toLowerCase()}`}><span className="diet-dot" />{dietaryLabel(item.dietary_type) || 'Chef’s pick'}</span><span className="time-label"><Clock3 size={13} />{item.variants[0]?.estimate_max_minutes} min</span></div><h4>{item.name}</h4><p>{item.description}</p><div className="dish-bottom"><div><span>FROM</span><strong>{formatMoney(itemPrice(item), currency)}</strong></div><button onClick={() => onSelect(item)} aria-label={`Add ${item.name}`}><Plus size={19} strokeWidth={2.1} /></button></div></div></article>)}</div></section>) : <div className="empty-results"><Search size={27} /><h3>No dishes found</h3><p>Try another search or category.</p><button onClick={() => { setSearch(''); setCategory('all') }}>Clear search</button></div>}
  </>
}
```

- [ ] **Step 4: Edit `frontend/src/App.tsx`**

Small edits first:

1. Find (occurs once):

```tsx
import { useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
```

Replace with:

```tsx
import { useEffect, useRef, useState, type CSSProperties } from 'react'
```

2. Find (occurs once):

```tsx
import { ArrowLeft, ArrowRight, Check, Clock3, Coffee, Flame, Heart, Leaf, MapPin, Menu as MenuIcon, Minus, Plus, Search, ShoppingBag, Sparkles, UtensilsCrossed, X } from 'lucide-react'
```

Replace with:

```tsx
import { ArrowLeft, ArrowRight, Clock3, Coffee, Heart, Leaf, MapPin, Menu as MenuIcon, ShoppingBag, Sparkles, UtensilsCrossed } from 'lucide-react'
```

3. Find (occurs once):

```tsx
import type { CartLine, Config, Menu, MenuItem, ModifierGroup, Order, Variant } from './types'
import './gallery.css'
```

Replace with:

```tsx
import type { CartLine, Config, Menu, MenuItem, Order, Variant } from './types'
import { CartSheet, ItemSheet, MenuList, addToCart, formatMoney, orderPayload } from './MenuBrowser'
```

4. Delete (occurs once):

```tsx
function formatMoney(paise: number, currency: string) {
  return new Intl.NumberFormat('en-IN', { style: 'currency', currency, maximumFractionDigits: 0 }).format(paise / 100)
}

function dietaryLabel(type: MenuItem['dietary_type']) {
  if (type === 'VEGAN') return 'Vegan'
  if (type === 'VEGETARIAN') return 'Vegetarian'
  if (type === 'NON_VEGETARIAN') return 'Non-veg'
  return ''
}

function itemPrice(item: MenuItem) {
  return Math.min(...item.variants.map(variant => variant.price_paise))
}

function optionGroupValid(group: ModifierGroup, selected: string[]) {
  const count = group.options.filter(option => selected.includes(option.id)).length
  return count >= group.min_choices && count <= group.max_choices
}
```

5. Delete (occurs once):

```tsx
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState('all')
  const [diet, setDiet] = useState<'veg' | 'nonveg'>('veg')
```

6. Find (occurs once):

```tsx
    const payload = { lines: cart.map(line => ({ offering_id: line.offeringId, quantity: line.quantity, expected_version: line.expectedVersion, expected_price_paise: line.basePrice, option_ids: line.optionIds, notes: line.notes })) }
```

Replace with:

```tsx
    const payload = orderPayload(cart)
```

7. Delete (occurs once):

```tsx
  const filtered = useMemo(() => (menu?.categories || []).map(group => ({ ...group, items: group.items.filter(item => (category === 'all' || category === group.id) && (item.dietary_type === 'UNSPECIFIED' || (diet === 'veg' ? item.dietary_type === 'VEGETARIAN' || item.dietary_type === 'VEGAN' : item.dietary_type === 'NON_VEGETARIAN')) && `${item.name} ${item.description}`.toLowerCase().includes(search.toLowerCase().trim())) })).filter(group => group.items.length), [menu, category, diet, search])
```

Then three larger ones:

A. Delete the three functions `FoodImage`, `ItemSheet` and `CartSheet` whole (from the line `function FoodImage({ item, className = '', url }` through the closing `}` of `CartSheet`, directly above `export default function App() {`). They now live in `MenuBrowser.tsx`.

B. Replace the whole function `addItem` (from `  function addItem(item: MenuItem, variant: Variant, optionIds: string[], notes: string, quantity: number) {` through its closing `  }`, directly above `function changeQuantity`) with:

```tsx
  function addItem(item: MenuItem, variant: Variant, optionIds: string[], notes: string, quantity: number) {
    setCart(current => {
      const next = addToCart(current, item, variant, optionIds, notes, quantity)
      if (next === current) setSubmitError('Your order can contain up to 20 different items.')
      return next
    })
    setSubmitError('')
  }
```

C. Inside `<section id="menu-section" …>`, replace the three consecutive lines that start with `<div className="menu-controls">`, `<div className="categories" role="tablist"` and `{filtered.length ? filtered.map(group =>` (each is one very long line; together they are everything between the `notice` line and `</section>`) with the single line:

```tsx
          <MenuList menu={menu} currency={currency} onSelect={setSelectedItem} />
```

- [ ] **Step 5: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors. "is declared but its value is never read" names something Step 4 should have removed (an icon import, `useMemo`, `ModifierGroup`, the `search`, `category` or `diet` state); "Cannot find name" names something that should have been imported from `./MenuBrowser`.

- [ ] **Step 6: Browser check**

Run: `cd frontend/e2e && npm test`
Expected: `2 passed`: a guest still browses, opens a dish, fills the basket and orders exactly as before.

By hand at `http://127.0.0.1:5173/demo`: search, the veg / non-veg switch and the category tabs work; a dish opens; the basket adds up.

- [ ] **Step 7: Commit**

```bash
git add frontend/src/MenuBrowser.tsx frontend/src/App.tsx frontend/src/api.ts frontend/src/types.ts
git commit -m "refactor(frontend): the menu as a shared component; PUT and the table snapshot in the API client"
```

---

### Task 14: Kitchen display

Replaces the flat card-per-line kitchen section with one ticket per order, readable from the stove. The section keeps its place in the navigation; who is offered which view changes in Task 18.

**Files:**
- Create: `frontend/src/staff/types.ts`, `frontend/src/staff/time.ts`, `frontend/src/staff/KitchenView.tsx`, `frontend/src/staff/floor.css`, `frontend/e2e/specs/02-kitchen.spec.ts`
- Modify: `frontend/src/StaffApp.tsx`

- [ ] **Step 1: Shared shapes and the server clock**

`frontend/src/staff/types.ts`:

```ts
// Shapes of the staff API that more than one staff screen uses.
export type StaffUser = { id: string; email: string; full_name: string }
export type Outlet = { id: string; brand_id: string; tenant_id: string; name: string; brand_name: string; ordering_enabled: boolean; can_edit_brand: boolean; roles: string[] }
export type View = 'floor' | 'kitchen' | 'waiter' | 'tables' | 'menu' | 'settings' | 'account'

// GET /staff/outlets/{id}/tables
export type FloorTable = {
  id: string; label: string; seating_capacity: number; active: boolean; waiter_id: string | null
  visit_id: string | null; status: 'PENDING' | 'OPEN' | 'CHECKOUT' | null
  started_at: string | null; confirmed_at: string | null; checkout_at: string | null
  order_count: number; unseen_orders: number; open_requests: number; bill_requests: number
  ready_units: number; waiting_since: string | null
}

// GET /staff/outlets/{id}/queue: one row per order line that still has units to make or carry.
export type QueueLine = {
  line_id: string; order_id: string; visit_id: string; table_id: string; table_label: string
  display_ref: string; placed_at: string; released_at: string; source: 'CUSTOMER' | 'STAFF'; seen_at: string | null
  item_name: string; variant_name: string; notes: string; quantity: number
  queued_qty: number; preparing_qty: number; ready_qty: number; revision: number
  estimate_max_minutes: number; expected_ready_at: string | null
  modifiers: { group_name: string; option_name: string }[]
}

// GET /staff/outlets/{id}/tasks
type Task = {
  id: string; visit_id: string; table_id: string; table_label: string; status: 'OPEN' | 'ACKNOWLEDGED'
  created_at: string; assigned_to_id: string | null; assigned_to_name: string | null
  assigned_by_id: string | null; assigned_at: string | null; acknowledged_at: string | null
  assignee_on_duty: boolean
}
export type CallTask = Task & { kind: 'WAITER' | 'BILL'; reasons: string[]; note: string }
export type ReadyLine = { line_id: string; order_id: string; item_name: string; variant_name: string; ready_qty: number; revision: number }
export type DeliveryTask = Task & { lines: ReadyLine[] }
export type AnyTask = CallTask | DeliveryTask
export type PendingVisit = {
  visit_id: string; table_id: string; table_label: string; waiter_id: string | null; started_at: string
  lines: { order_id: string; display_ref: string; item_name: string; variant_name: string; quantity: number; notes: string }[]
}
export type DutyEntry = { user_id: string; full_name: string; on_duty_until: string; table_ids: string[] }
export type Timings = {
  CALL_WARN_SECONDS: number; CALL_ESCALATE_SECONDS: number
  DELIVERY_WARN_SECONDS: number; DELIVERY_ESCALATE_SECONDS: number; PENDING_WARN_SECONDS: number
  UNDO_OWN_SECONDS: number; UNDO_MANAGER_SECONDS: number; DUTY_HOURS: number; MAX_HELD_ORDERS: number
}
export type Tasks = {
  requests: CallTask[]; deliveries: DeliveryTask[]; pending_visits: PendingVisit[]
  duty: DutyEntry[]; timings: Timings; now: string
}

// Runs one request for a screen: shows the busy state, a success or error toast, and refetches the
// snapshots either way. Resolves to the response, or null when the request failed.
export type Act = <T>(work: () => Promise<T>, success?: string) => Promise<T | null>
```

`frontend/src/staff/time.ts`:

```ts
import { useEffect, useRef, useState } from 'react'

// A clock that ticks every second and agrees with the server: `serverNow` is the `now` of the
// latest tasks snapshot, so ages and colours do not depend on the device's own clock.
export function useServerClock(serverNow?: string) {
  const offset = useRef(0)
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (serverNow) { offset.current = Date.parse(serverNow) - Date.now(); setNow(Date.now() + offset.current) }
  }, [serverNow])
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now() + offset.current), 1000)
    return () => window.clearInterval(timer)
  }, [])
  return now
}

export function ageSeconds(since: string | null | undefined, now: number) {
  return since ? Math.max(0, Math.floor((now - Date.parse(since)) / 1000)) : 0
}

export function ageLabel(seconds: number) {
  if (seconds < 60) return `${seconds}s`
  return `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, '0')}s`
}

export type Urgency = 'calm' | 'warn' | 'late'
export function urgency(seconds: number, warn: number, late: number): Urgency {
  return seconds >= late ? 'late' : seconds >= warn ? 'warn' : 'calm'
}

export const firstName = (fullName: string | null | undefined) => (fullName || '').trim().split(/\s+/)[0] || 'Someone'
```

- [ ] **Step 2: `frontend/src/staff/KitchenView.tsx`**

What it implements from the spec: one ticket per order in release order; table label at 40 px, quantity at 28 px bold, dish at 22 px, each modifier on its own line, notes in a highlighted block that is never cut off; the age colour from the longest estimate among what is still cooking; a tap moves a line one step, the ticket button moves the whole order, the stepper moves part of a line (by long press, and by a visible button, since nothing may be reachable by long press alone); a 10-second undo after every tap; "At the pass" with the runner's first name or "No runner"; a screen wake lock where the browser has one; the "New" tag disappears when the ticket is opened (the existing `seen` route) or worked on. The kitchen has no button to cancel, serve or assign.

```tsx
import { useEffect, useRef, useState } from 'react'
import { Bell, BellOff, ChefHat, MoreHorizontal, Undo2 } from 'lucide-react'
import { api } from '../api'
import StaffModal from '../StaffModal'
import type { Act, QueueLine, Tasks } from './types'
import { ageSeconds, firstName, type Urgency } from './time'

type Ticket = {
  orderId: string; tableLabel: string; displayRef: string; releasedAt: string; staffOrder: boolean
  seen: boolean; dueAt: string | null; lines: QueueLine[]
}
type Moved = { line_id: string; revision: number }

const cooking = (line: QueueLine) => line.queued_qty + line.preparing_qty

// One ticket per order. The queue is already first in, first out by release time, and a Map keeps
// that order. An order with nothing left to cook leaves the board: it is at the pass.
function ticketsOf(queue: QueueLine[]): Ticket[] {
  const byOrder = new Map<string, Ticket>()
  for (const line of queue) {
    const ticket = byOrder.get(line.order_id) || {
      orderId: line.order_id, tableLabel: line.table_label, displayRef: line.display_ref, releasedAt: line.released_at,
      staffOrder: line.source === 'STAFF', seen: !!line.seen_at, dueAt: null, lines: [],
    }
    ticket.lines.push(line)
    if (cooking(line) > 0 && line.expected_ready_at && (!ticket.dueAt || line.expected_ready_at > ticket.dueAt)) ticket.dueAt = line.expected_ready_at
    byOrder.set(line.order_id, ticket)
  }
  return [...byOrder.values()].filter(ticket => ticket.lines.some(line => cooking(line) > 0))
}

// Minutes since the kitchen could first see the ticket, against the longest estimate among what
// is still cooking: amber from 75% of it, red once past it. Without estimates: 10 and 20 minutes.
// Not the "due" time: that slides later whenever the kitchen stalls, so it can never be overdue.
function ticketUrgency(ticket: Ticket, now: number): Urgency {
  const minutes = ageSeconds(ticket.releasedAt, now) / 60
  const limit = Math.max(0, ...ticket.lines.filter(line => cooking(line) > 0).map(line => line.estimate_max_minutes))
  const [warn, late] = limit ? [limit * 0.75, limit] : [10, 20]
  return minutes > late ? 'late' : minutes >= warn ? 'warn' : 'calm'
}

const clock = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })

export default function KitchenView({ queue, tasks, now, busy, streamLive, alert, act }: {
  queue: QueueLine[]; tasks: Tasks | null; now: number; busy: boolean; streamLive: boolean
  alert: { muted: boolean; toggle: () => void }; act: Act
}) {
  const [undoable, setUndoable] = useState<{ label: string; moves: Moved[] } | null>(null)
  const [partial, setPartial] = useState<QueueLine | null>(null)
  const [amount, setAmount] = useState(1)
  const undoTimer = useRef(0)
  const pressTimer = useRef(0)
  const longPressed = useRef(false)

  // A wall screen must not go dark. The lock is lost whenever the tab is hidden, so ask again.
  useEffect(() => {
    let lock: WakeLockSentinel | null = null
    const keepAwake = () => {
      if (!document.hidden) navigator.wakeLock?.request('screen').then(sentinel => { lock = sentinel }).catch(() => {})
    }
    keepAwake()
    document.addEventListener('visibilitychange', keepAwake)
    return () => { document.removeEventListener('visibilitychange', keepAwake); void lock?.release().catch(() => {}) }
  }, [])
  useEffect(() => () => { window.clearTimeout(undoTimer.current); window.clearTimeout(pressTimer.current) }, [])

  function offerUndo(label: string, moves: Moved[]) {
    setUndoable({ label, moves })
    window.clearTimeout(undoTimer.current)
    undoTimer.current = window.setTimeout(() => setUndoable(null), 10000)
  }
  const nextState = (line: QueueLine) => line.queued_qty > 0 ? 'PREPARING' as const : 'READY' as const
  const unitsToMove = (line: QueueLine) => line.queued_qty > 0 ? line.queued_qty : line.preparing_qty

  async function moveLine(line: QueueLine, quantity = unitsToMove(line)) {
    const to_state = nextState(line)
    const result = await act(() => api.patch<{ revision: number }>(`/api/v1/staff/lines/${line.line_id}/progress`, { to_state, quantity, expected_revision: line.revision }))
    if (result) offerUndo(`${quantity} × ${line.item_name} ${to_state === 'PREPARING' ? 'started' : 'ready'}`, [{ line_id: line.line_id, revision: result.revision }])
  }
  async function moveTicket(ticket: Ticket, to_state: 'PREPARING' | 'READY') {
    const result = await act(() => api.post<{ moved: Moved[] }>(`/api/v1/staff/orders/${ticket.orderId}/progress`, { to_state }))
    if (result) offerUndo(`${ticket.tableLabel}: ${to_state === 'PREPARING' ? 'all started' : 'all ready'}`, result.moved)
  }
  async function undo() {
    const pending = undoable
    if (!pending) return
    setUndoable(null)
    for (const move of pending.moves) {
      if (!await act(() => api.post(`/api/v1/staff/lines/${move.line_id}/undo`, { expected_revision: move.revision }))) break
    }
  }
  function openPartial(line: QueueLine) { setAmount(1); setPartial(line) }
  // A long press opens the stepper for part of a line; the "more" button beside it does the same.
  function pressStart(line: QueueLine) {
    longPressed.current = false
    pressTimer.current = window.setTimeout(() => { longPressed.current = true; openPartial(line) }, 550)
  }
  function tapLine(line: QueueLine) {
    if (longPressed.current) { longPressed.current = false; return }
    void moveLine(line)
  }

  const tickets = ticketsOf(queue)
  const warnAfter = tasks?.timings.DELIVERY_WARN_SECONDS ?? 120
  return <section className="kds" data-testid="kitchen-view">
    <header className="kds-head">
      <div><span className="staff-kicker">KITCHEN DISPLAY</span><h2>{tickets.length} {tickets.length === 1 ? 'ticket' : 'tickets'}</h2></div>
      <div className="kds-head-actions">
        <span className="staff-muted" data-testid="stream-status">{streamLive ? 'Live' : 'Updates every 10 seconds'}</span>
        <button className="tap" onClick={alert.toggle} aria-pressed={!alert.muted} aria-label={alert.muted ? 'Turn the new-order sound on' : 'Turn the new-order sound off'}>{alert.muted ? <BellOff size={20} /> : <Bell size={20} />}</button>
      </div>
    </header>
    {tickets.length ? <div className="kds-grid">{tickets.map(ticket => {
      const startable = ticket.lines.some(line => line.queued_qty > 0)
      return <article className={`kds-ticket ${ticketUrgency(ticket, now)}`} data-testid="ticket" key={ticket.orderId}>
        <button className="kds-ticket-head" onClick={() => { if (!ticket.seen) void act(() => api.post(`/api/v1/staff/orders/${ticket.orderId}/seen`, {})) }}>
          <strong className="kds-table">{ticket.tableLabel}</strong>
          <span className="kds-ref">Order {ticket.displayRef}{!ticket.seen && <b className="kds-tag new">New</b>}{ticket.staffOrder && <b className="kds-tag">Staff order</b>}</span>
          <span className="kds-age">{Math.floor(ageSeconds(ticket.releasedAt, now) / 60)} min{ticket.dueAt ? ` · due ${clock(ticket.dueAt)}` : ''}</span>
        </button>
        <ul className="kds-lines">{ticket.lines.map(line => <li key={line.line_id} className={cooking(line) ? '' : 'done'}>
          <div className="kds-line-row">
            <button className="kds-line" data-testid="ticket-line" disabled={busy || !cooking(line)} onClick={() => tapLine(line)} onPointerDown={() => pressStart(line)} onPointerUp={() => window.clearTimeout(pressTimer.current)} onPointerLeave={() => window.clearTimeout(pressTimer.current)}>
              <span className="kds-qty">{cooking(line) || line.ready_qty}</span>
              <span className="kds-item">{line.item_name}<small>{line.variant_name}</small>{line.modifiers.map(modifier => <small key={modifier.group_name + modifier.option_name}>+ {modifier.option_name}</small>)}</span>
              <span className="kds-stage">{line.queued_qty > 0 ? `${line.queued_qty} to start` : line.preparing_qty > 0 ? `${line.preparing_qty} cooking` : 'At the pass'}</span>
            </button>
            {unitsToMove(line) > 1 && <button className="tap" disabled={busy} onClick={() => openPartial(line)} aria-label={`Move only some of ${line.item_name}`}><MoreHorizontal size={20} /></button>}
          </div>
          {line.notes && <p className="kds-note">{line.notes}</p>}
        </li>)}</ul>
        <button className="kds-all" data-testid="ticket-all" disabled={busy} onClick={() => void moveTicket(ticket, startable ? 'PREPARING' : 'READY')}>{startable ? 'Start all' : 'All ready'}</button>
      </article>
    })}</div> : <div className="staff-empty"><ChefHat size={32} /><h3>All clear in the kitchen</h3><p>New orders show up here on their own.</p></div>}

    <section className="kds-pass" data-testid="pass">
      <h3>At the pass</h3>
      {tasks?.deliveries.length ? <ul>{tasks.deliveries.map(task => {
        const waited = ageSeconds(task.created_at, now)
        return <li key={task.id} className={!task.assigned_to_id && waited >= warnAfter ? 'late' : ''}>
          <strong>{task.table_label}</strong>
          <span>{task.lines.map(line => `${line.ready_qty} × ${line.item_name}`).join(', ')}</span>
          <em>{task.assigned_to_id ? `${firstName(task.assigned_to_name)}${task.status === 'ACKNOWLEDGED' ? ' is coming' : ''}` : 'No runner'}</em>
        </li>
      })}</ul> : <p className="staff-muted">Nothing is waiting to be carried.</p>}
    </section>

    {undoable && <div className="kds-undo" role="status" data-testid="undo-bar"><span>{undoable.label}</span><button onClick={() => void undo()}><Undo2 size={18} /> Undo</button></div>}
    {partial && <StaffModal title={`${partial.item_name}: how many?`} onClose={() => setPartial(null)}>
      <div className="kds-stepper">
        <button className="tap" onClick={() => setAmount(Math.max(1, amount - 1))} aria-label="One fewer">−</button>
        <strong data-testid="partial-amount">{amount}</strong>
        <button className="tap" onClick={() => setAmount(Math.min(unitsToMove(partial), amount + 1))} aria-label="One more">+</button>
      </div>
      <button className="staff-primary sf-wide" disabled={busy} onClick={() => { const line = partial; setPartial(null); void moveLine(line, amount) }}>{nextState(partial) === 'PREPARING' ? `Start ${amount}` : `${amount} ready`}</button>
    </StaffModal>}
  </section>
}
```

- [ ] **Step 3: `frontend/src/staff/floor.css`**

One stylesheet for the service screens; Tasks 15 to 18 append to it.

```css
/* Service-flow screens (kitchen, waiter, floor). Every control here is at least 48px high and
   every text at least 16px: they are used one-handed, at arm's length, in a hurry. */
.tap{min-width:48px;min-height:48px;display:inline-grid;place-items:center;border:1px solid #d5dfd4;background:#fff;color:#344b39;border-radius:12px;font-size:22px;font-weight:700}
.tap:disabled{opacity:.45}
.staff-primary.sf-wide,.staff-secondary.sf-wide{width:100%;min-height:52px;font-size:16px;margin-top:0}

.kds{font-size:16px}
.kds-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:16px}
.kds-head h2{font-family:'Fraunces',serif;font-size:26px;margin:4px 0 0}
.kds-head-actions{display:flex;align-items:center;gap:12px}
.kds-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:16px;align-items:start}
.kds-ticket{background:#fffefa;border:2px solid #e1e8df;border-radius:16px;overflow:hidden;display:flex;flex-direction:column}
.kds-ticket.warn{border-color:#e0a23a;background:#fffaf0}
.kds-ticket.late{border-color:#c8442f;background:#fff4f1}
.kds-ticket-head{display:grid;grid-template-columns:auto 1fr;gap:2px 14px;align-items:center;text-align:left;border:0;background:none;padding:14px 16px;min-height:72px;color:inherit;width:100%}
.kds-table{grid-row:span 2;font-size:40px;line-height:1;font-weight:800}
.kds-ref{font-size:16px;font-weight:700;display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.kds-age{font-size:16px;color:#5d6f61}
.kds-tag{font-size:16px;border-radius:99px;padding:2px 8px;background:#e8f0e7;color:#2d553a}
.kds-tag.new{background:#d97a55;color:#fff}
.kds-lines{list-style:none;margin:0;padding:0;border-top:1px solid #e6ebe2}
.kds-lines li{border-bottom:1px solid #e6ebe2}
.kds-lines li.done{opacity:.55}
.kds-line-row{display:flex;align-items:center;gap:8px;padding-right:8px}
.kds-line{flex:1;min-width:0;display:grid;grid-template-columns:52px 1fr auto;gap:10px;align-items:center;text-align:left;border:0;background:none;padding:12px 8px 12px 16px;min-height:64px;color:inherit}
.kds-qty{font-size:28px;font-weight:800}
.kds-item{font-size:22px;font-weight:600;line-height:1.2;overflow-wrap:anywhere}
.kds-item small{display:block;font-size:16px;font-weight:500;color:#5d6f61}
.kds-stage{font-size:16px;color:#5d6f61;white-space:nowrap}
.kds-note{margin:0;padding:10px 16px;background:#fff1b8;color:#4c3b00;font-size:18px;font-weight:700;white-space:pre-wrap;overflow-wrap:anywhere}
.kds-all{margin:12px;min-height:56px;border:0;border-radius:12px;background:#263b32;color:#fff;font-size:18px;font-weight:800}
.kds-all:disabled{opacity:.5}
.kds-pass{margin-top:22px;background:#fffefa;border:1px solid #e6ebe2;border-radius:16px;padding:16px}
.kds-pass h3{margin:0 0 10px;font-size:18px}
.kds-pass ul{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.kds-pass li{display:grid;grid-template-columns:auto 1fr auto;gap:12px;align-items:center;padding:10px 12px;border-radius:10px;background:#f3f6f1;font-size:16px}
.kds-pass li strong{font-size:22px}
.kds-pass li em{font-style:normal;font-weight:700}
.kds-pass li.late{background:#fff0ec}
.kds-pass li.late em{color:#c8442f}
.kds-undo{position:fixed;left:50%;transform:translateX(-50%);bottom:calc(84px + env(safe-area-inset-bottom));z-index:40;display:flex;align-items:center;gap:14px;background:#1f2f27;color:#fff;border-radius:14px;padding:8px 8px 8px 18px;font-size:16px;max-width:calc(100vw - 24px);box-shadow:0 12px 30px #0003}
.kds-undo button{min-height:48px;min-width:96px;border:0;border-radius:10px;background:#fff;color:#1f2f27;font-size:16px;font-weight:800;display:inline-flex;align-items:center;justify-content:center;gap:6px}
.kds-stepper{display:flex;align-items:center;justify-content:center;gap:24px;margin:8px 0 18px}
.kds-stepper strong{font-size:40px;min-width:64px;text-align:center}
@media(max-width:600px){.kds-grid{grid-template-columns:1fr}.kds-table{font-size:36px}}
```

- [ ] **Step 4: Edit `frontend/src/StaffApp.tsx`**

The shell now fetches the tasks snapshot with the other snapshots, keeps a clock that agrees with the server, and gives the service screens `act`: one request, then fresh snapshots whether it worked or not.

1. Find (occurs once):

```tsx
import { ArrowRight, Bell, BellOff, ChefHat, Check, ClipboardList,
```

Replace with:

```tsx
import { ArrowRight, Bell, ChefHat, ClipboardList,
```

2. Find (occurs once):

```tsx
import { useKitchenAlert } from './useKitchenAlert'
import './staff.css'
```

Replace with:

```tsx
import { useKitchenAlert } from './useKitchenAlert'
import KitchenView from './staff/KitchenView'
import { useServerClock } from './staff/time'
import type { Act, QueueLine, Tasks } from './staff/types'
import './staff.css'
import './staff/floor.css'
```

3. Delete the whole line that starts with:

```tsx
type QueueLine = { line_id: string;
```

4. Find (occurs once):

```tsx
  const [requests, setRequests] = useState<ServiceRequest[]>([])
```

Replace with:

```tsx
  const [requests, setRequests] = useState<ServiceRequest[]>([])
  const [tasks, setTasks] = useState<Tasks | null>(null)
```

5. Find (occurs once):

```tsx
  const kitchenAlert = useKitchenAlert()
```

Replace with:

```tsx
  const kitchenAlert = useKitchenAlert()
  // Server time, ticking: ages and colours on the service screens never depend on this device's clock.
  const now = useServerClock(tasks?.now)
```

6. Find (occurs once):

```tsx
      const [tableData, queueData, requestData, outletConfig] = await Promise.all([
```

Replace with:

```tsx
      const [tableData, queueData, requestData, outletConfig, taskData] = await Promise.all([
```

7. Find (occurs once):

```tsx
        api.config(id),
      ])
```

Replace with:

```tsx
        api.config(id),
        api.get<Tasks>(`/api/v1/staff/outlets/${id}/tasks`),
      ])
```

8. Find (occurs once):

```tsx
setRequests(requestData.requests); setConfig(outletConfig)
```

Replace with:

```tsx
setRequests(requestData.requests); setConfig(outletConfig); setTasks(taskData)
```

9. Find (occurs once):

```tsx
  async function openTable(table: Table) {
```

Replace with:

```tsx
  // For the service screens: one request, then the fresh snapshots whether it worked or not
  // (a 409 means someone else got there first, and the screen must show what is true now).
  const act: Act = async (work, success = '') => {
    setBusy(true); setError(''); setNotice('')
    try { const result = await work(); if (success) setNotice(success); await refresh(outletId, true); return result }
    catch (failure) { await refresh(outletId, true); setError((failure as Error).message); return null }
    finally { setBusy(false) }
  }
  async function openTable(table: Table) {
```

10. Delete (occurs once):

```tsx
  async function progress(line: QueueLine, to_state: 'PREPARING' | 'READY' | 'SERVED', quantity: number) {
    await action(() => api.patch(`/api/v1/staff/lines/${line.line_id}/progress`, { to_state, quantity, expected_revision: line.revision }), `${quantity} ${quantity === 1 ? 'item' : 'items'} moved to ${to_state.toLowerCase()}.`)
  }
```

11. Replace the **whole line** (it is one very long line) that starts with:

```tsx
{section === 'kitchen' && <section className="staff-panel">
```

with:

```tsx
{section === 'kitchen' && <KitchenView queue={queue} tasks={tasks} now={now} busy={busy} streamLive={streamLive} alert={kitchenAlert} act={act} />}
```

- [ ] **Step 5: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors.

- [ ] **Step 6: Browser tests**

`frontend/e2e/specs/02-kitchen.spec.ts`:

```ts
import { expect, test, type Page } from '@playwright/test'
import { PHONE, beeps, expectNoSidewaysScroll, expectTapTarget, guestPage, openView, orderByApi, problems, seedTenant, staffPage, type Tenant } from '../support/world'

let tenant: Tenant
let kitchen: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  kitchen = await staffPage(browser, tenant, 'kitchen')
  await openView(kitchen, 'Kitchen')
})
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

const ticket = (label: string) => kitchen.getByTestId('ticket').filter({ has: kitchen.locator('.kds-table', { hasText: label }) })

test('a ticket shows the table, quantity, dish and note large enough to read from the stove', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T1')
  await orderByApi(guest, tenant, { quantity: 2, notes: 'No onion, allergy' })
  await expect(ticket('T1')).toBeVisible({ timeout: 5_000 })
  await expect(ticket('T1').locator('.kds-qty')).toHaveText('2')
  await expect(ticket('T1').locator('.kds-item')).toContainText('Paneer Tikka')
  await expect(ticket('T1').locator('.kds-note')).toHaveText('No onion, allergy')
  await expect(ticket('T1').locator('.kds-table')).toHaveCSS('font-size', '40px')
  await expect(ticket('T1').locator('.kds-qty')).toHaveCSS('font-size', '28px')
  await expect(ticket('T1').locator('.kds-item')).toHaveCSS('font-size', '22px')
  await expect(kitchen.getByTestId('stream-status')).toHaveText('Live')
})

test('a mis-tap is undone from the snackbar, and the ticket buttons move the whole order', async () => {
  const line = ticket('T1').getByTestId('ticket-line')
  await line.click()
  await expect(line.locator('.kds-stage')).toHaveText('2 cooking')
  await kitchen.getByTestId('undo-bar').getByRole('button', { name: 'Undo' }).click()
  await expect(line.locator('.kds-stage')).toHaveText('2 to start')

  await ticket('T1').getByTestId('ticket-all').click()   // Start all
  await expect(ticket('T1').getByTestId('ticket-all')).toHaveText('All ready')
  await ticket('T1').getByTestId('ticket-all').click()
  await expect(ticket('T1')).toHaveCount(0)               // nothing left to cook: it is at the pass
  await expect(kitchen.getByTestId('pass')).toContainText('T1')
  await expect(kitchen.getByTestId('pass')).toContainText('No runner')
})

test('part of a line can be moved with the stepper', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T2')
  await orderByApi(guest, tenant, { quantity: 3 })
  await ticket('T2').getByRole('button', { name: /Move only some of/ }).click()
  await kitchen.getByRole('button', { name: 'One more' }).click()
  await expect(kitchen.getByTestId('partial-amount')).toHaveText('2')
  await kitchen.getByRole('button', { name: 'Start 2' }).click()
  await expect(ticket('T2').locator('.kds-stage')).toHaveText('1 to start')
})

test('a new order sounds once, and the display works on a phone with thumb-sized controls', async ({ browser }) => {
  await kitchen.locator('.kds-head h2').click()  // a tap unlocks sound
  const before = await beeps(kitchen)
  const guest = await guestPage(browser, tenant, 'T3')
  await orderByApi(guest, tenant)
  await expect(ticket('T3')).toBeVisible({ timeout: 5_000 })
  await expect.poll(() => beeps(kitchen)).toBe(before + 2)

  await kitchen.setViewportSize(PHONE)
  await expectTapTarget(ticket('T3').getByTestId('ticket-line'))
  await expectTapTarget(ticket('T3').getByTestId('ticket-all'))
  await expectTapTarget(kitchen.getByRole('button', { name: /new-order sound/ }))
  await expectNoSidewaysScroll(kitchen)
})
```

Run: `cd frontend/e2e && npm test`
Expected: `6 passed` (the two baseline cases and four here). **Unverified:** written against the component above, not run. The font-size assertions are exact (`40px`, `28px`, `22px`) on the 1280-wide page.

- [ ] **Step 7: Manual checks**

Sign in as a manager on a 360 × 640 window and open Kitchen: tickets stack in one column, nothing scrolls sideways, a long note wraps inside its yellow block. Widen to 1280: tickets flow into columns at least 320 px wide. Leave a ticket alone: with a dish whose estimate is 20 minutes it turns amber after 15 minutes and red after 20; with no estimate, after 10 and 20. Stop the `worker` service: the header says "Updates every 10 seconds" and tickets still arrive.

- [ ] **Step 8: Commit**

```bash
git add frontend/src/staff/types.ts frontend/src/staff/time.ts frontend/src/staff/KitchenView.tsx frontend/src/staff/floor.css frontend/src/StaffApp.tsx frontend/e2e/specs/02-kitchen.spec.ts
git commit -m "feat(staff): kitchen display with tickets, ticket buttons and undo"
```

---

### Task 15: Waiter view, task cards and the table sheet

A phone-first screen: the duty switch, my tables, what is mine to do now, and what anyone may take. It is added to the navigation as "Waiter" for everyone until Task 18 makes navigation follow roles; the API already refuses what a role may not do.

**Files:**
- Create: `frontend/src/staff/useTaskAlert.ts`, `frontend/src/staff/TaskCard.tsx`, `frontend/src/staff/TableSheet.tsx`, `frontend/src/staff/WaiterView.tsx`, `frontend/e2e/specs/03-waiter.spec.ts`
- Modify: `frontend/src/staff/floor.css`, `frontend/src/StaffApp.tsx`, `frontend/src/DiningTables.tsx`

- [ ] **Step 1: `frontend/src/staff/useTaskAlert.ts`**

```ts
import { useEffect, useRef } from 'react'

// A short sound and a vibration when a task appears among `ids` (the tasks waiting for this
// person). Only while the portal is open in a tab: there are no push notifications.
export function useTaskAlert(ids: string[], play: () => void) {
  const known = useRef<Set<string> | null>(null)
  const key = ids.join(',')
  useEffect(() => {
    // Not for the first snapshot: those tasks were already there when the screen opened.
    if (known.current && ids.some(id => !known.current!.has(id))) {
      play()
      if ('vibrate' in navigator) navigator.vibrate([200, 100, 200])
    }
    known.current = new Set(ids)
  }, [key])
}
```

- [ ] **Step 2: `frontend/src/staff/TaskCard.tsx`**

`canTake` is the same rule as `dispatch.claim` on the server, computed with the server's timings and clock, so "Take" is enabled exactly when the claim will succeed. A card's main button is at least 56 px high. "Can't do it" is a visible button, not a long press.

```tsx
import { useState } from 'react'
import { Bell, Check, ReceiptText, UtensilsCrossed } from 'lucide-react'
import StaffModal from '../StaffModal'
import type { AnyTask, CallTask, DeliveryTask, PendingVisit, ReadyLine, Timings } from './types'
import { ageLabel, ageSeconds, firstName, urgency } from './time'

export type TaskKind = 'call' | 'delivery'
const REASONS: Record<string, string> = { WATER: 'Water', CUTLERY: 'Cutlery', OTHER: 'Something else' }

export const taskPath = (kind: TaskKind, id: string, action: 'claim' | 'release' | 'assign' | 'resolve' | 'served') =>
  `/api/v1/staff/${kind === 'call' ? 'service-requests' : 'deliveries'}/${id}/${action}`

export const escalateAfter = (kind: TaskKind, timings: Timings) => kind === 'call' ? timings.CALL_ESCALATE_SECONDS : timings.DELIVERY_ESCALATE_SECONDS
const warnAfter = (kind: TaskKind, timings: Timings) => kind === 'call' ? timings.CALL_WARN_SECONDS : timings.DELIVERY_WARN_SECONDS

// The server's take-over rule (api/dispatch.py::claim), so "Take" is offered exactly when it will work.
export function canTake(kind: TaskKind, task: AnyTask, me: string, now: number, timings: Timings) {
  if (task.status !== 'OPEN') return false
  if (!task.assigned_to_id || task.assigned_to_id === me || !task.assignee_on_duty) return true
  return ageSeconds(task.assigned_at, now) >= escalateAfter(kind, timings)
}

export function taskTitle(kind: TaskKind, task: AnyTask) {
  if (kind === 'delivery') return 'Deliver'
  const call = task as CallTask
  if (call.kind === 'BILL') return 'Bill requested'
  return call.reasons.length ? `Call: ${call.reasons.map(reason => REASONS[reason] || reason).join(', ')}` : 'Call'
}

// One call or one delivery, for the person who holds it ("mine") or for anyone who may take it.
// Button sequence for the holder: "On my way" / "Got it", then "Done" / "Served".
export function TaskCard({ kind, task, me, now, timings, busy, onClaim, onDone, onRelease, onServeLine }: {
  kind: TaskKind; task: AnyTask; me: string; now: number; timings: Timings; busy: boolean
  onClaim: () => void; onDone: () => void; onRelease: () => void; onServeLine?: (line: ReadyLine) => void
}) {
  const mine = task.assigned_to_id === me
  const answered = task.status === 'ACKNOWLEDGED'
  const waited = ageSeconds(task.created_at, now)
  const level = answered ? 'calm' : urgency(waited, warnAfter(kind, timings), escalateAfter(kind, timings))
  const call = kind === 'call' ? task as CallTask : null
  const delivery = kind === 'delivery' ? task as DeliveryTask : null
  const Icon = delivery ? UtensilsCrossed : call?.kind === 'BILL' ? ReceiptText : Bell
  return <article className={`task-card ${level}`} data-testid={`task-${kind}`} data-status={task.status}>
    <div className="task-card-top">
      <strong className="task-table">{task.table_label}</strong>
      <div className="task-what"><span><Icon size={18} /> {taskTitle(kind, task)}</span>
        {call?.note && <q>{call.note}</q>}
        {delivery && <ul>{delivery.lines.map(line => <li key={line.line_id}>{line.ready_qty} × {line.item_name}{line.variant_name !== 'Regular' ? ` (${line.variant_name})` : ''}</li>)}</ul>}
        {!mine && task.assigned_to_id && <small>{answered ? `${firstName(task.assigned_to_name)} is on it` : `Given to ${firstName(task.assigned_to_name)}${task.assignee_on_duty ? '' : ', who is off duty'}`}</small>}
      </div>
      <span className="task-age" data-testid="task-age">{ageLabel(waited)}</span>
    </div>
    {mine && answered && <button className="task-main" data-testid="task-done" disabled={busy} onClick={onDone}><Check size={20} /> {delivery ? 'Served' : 'Done'}</button>}
    {mine && !answered && <button className="task-main" data-testid="task-claim" disabled={busy} onClick={onClaim}>{delivery ? 'Got it' : 'On my way'}</button>}
    {!mine && <button className="task-main take" data-testid="task-take" disabled={busy || !canTake(kind, task, me, now, timings)} onClick={onClaim}>Take</button>}
    {mine && answered && delivery && onServeLine && delivery.lines.length > 1 && <details className="task-lines"><summary>Carrying only part of it?</summary>
      {delivery.lines.map(line => <div key={line.line_id}><span>{line.ready_qty} × {line.item_name}</span><button className="task-minor" disabled={busy} onClick={() => onServeLine(line)}>Served</button></div>)}
    </details>}
    {mine && <button className="task-minor" data-testid="task-release" disabled={busy} onClick={onRelease}>Can't do it</button>}
  </article>
}

// A table whose guests are waiting for staff to confirm that they are really there.
export function PendingCard({ visit, now, timings, busy, onAccept, onReject }: {
  visit: PendingVisit; now: number; timings: Timings; busy: boolean; onAccept: () => void; onReject: (reason: string) => void
}) {
  const [asking, setAsking] = useState(false)
  const [other, setOther] = useState('')
  const waited = ageSeconds(visit.started_at, now)
  return <article className={`task-card ${waited >= timings.PENDING_WARN_SECONDS ? 'warn' : 'calm'}`} data-testid="pending-visit">
    <div className="task-card-top">
      <strong className="task-table">{visit.table_label}</strong>
      <div className="task-what"><span>Waiting for you to confirm</span>
        {visit.lines.length ? <ul>{visit.lines.map((line, index) => <li key={index}>{line.quantity} × {line.item_name}{line.notes && <q>{line.notes}</q>}</li>)}</ul> : <small>They called, and have not ordered yet.</small>}
      </div>
      <span className="task-age">{ageLabel(waited)}</span>
    </div>
    <button className="task-main" data-testid="pending-accept" disabled={busy} onClick={onAccept}><Check size={20} /> Accept</button>
    <button className="task-minor" data-testid="pending-reject" disabled={busy} onClick={() => setAsking(true)}>Not our guest</button>
    {asking && <StaffModal title={`Reject ${visit.table_label}?`} onClose={() => setAsking(false)}>
      <p className="sf-hint">Their order is cancelled and their phones must scan again.</p>
      <button className="staff-secondary sf-wide" disabled={busy} onClick={() => { setAsking(false); onReject('Nobody at the table') }}>Nobody at the table</button>
      <label className="sf-field">Other reason<input value={other} maxLength={300} onChange={event => setOther(event.target.value)} placeholder="What happened?" /></label>
      <button className="staff-primary sf-wide" disabled={busy || !other.trim()} onClick={() => { setAsking(false); onReject(other.trim()) }}>Reject with this reason</button>
    </StaffModal>}
  </article>
}
```

- [ ] **Step 3: `frontend/src/staff/TableSheet.tsx`**

One sheet for one table, shared by the waiter and floor screens. "Add order" appears when the shell passes `onAddOrder` (Task 17); the QR actions when it passes theirs and the person is a manager.

```tsx
import { useEffect, useState } from 'react'
import { api } from '../api'
import type { Order } from '../types'
import StaffModal from '../StaffModal'
import { PendingCard } from './TaskCard'
import type { Act, FloorTable, StaffUser, Tasks } from './types'
import { firstName } from './time'

export function tableState(table: FloorTable) {
  if (table.status === 'PENDING') return 'Waiting for confirmation'
  if (table.status === 'CHECKOUT') return 'Checkout'
  if (table.open_requests > table.bill_requests) return 'Calling'
  if (table.ready_units > 0) return 'Food ready'
  if (table.bill_requests > 0) return 'Bill requested'
  if (table.status === 'OPEN') return table.order_count ? 'Dining' : 'Seated'
  return 'Free'
}

// Everything staff do with one table. Waiters and managers share it; what a role may not do is
// not shown, and the API refuses it anyway.
export default function TableSheet({ table, tables, tasks, me, canManage, now, busy, act, onClose, onAddOrder, onViewQr, onRotateQr }: {
  table: FloorTable; tables: FloorTable[]; tasks: Tasks | null; me: StaffUser; canManage: boolean; now: number; busy: boolean
  act: Act; onClose: () => void; onAddOrder?: (table: FloorTable) => void
  onViewQr?: (table: FloorTable) => void; onRotateQr?: (table: FloorTable) => void
}) {
  const [orders, setOrders] = useState<Order[]>([])
  const [moveTo, setMoveTo] = useState('')
  useEffect(() => {
    let live = true
    if (!table.visit_id) { setOrders([]); return }
    api.get<{ orders: Order[] }>(`/api/v1/staff/visits/${table.visit_id}/orders`).then(result => { if (live) setOrders(result.orders) }).catch(() => {})
    return () => { live = false }
  }, [table.visit_id, table.order_count, table.status, table.ready_units])

  const duty = tasks?.duty || []
  const onDuty = duty.some(entry => entry.user_id === me.id)
  const waiter = duty.find(entry => entry.user_id === table.waiter_id)
  const pending = tasks?.pending_visits.find(visit => visit.visit_id === table.visit_id)
  const freeTables = tables.filter(other => other.id !== table.id && !other.visit_id)
  const setWaiter = (userId: string | null, done: string) => act(() => api.put(`/api/v1/staff/tables/${table.id}/waiter`, { user_id: userId }), done)

  return <StaffModal title={table.label} onClose={onClose} wide>
    <div className="sheet-body-staff" data-testid="table-sheet">
      <p className="sheet-state" data-testid="table-state">{tableState(table)} · {table.seating_capacity} seats · {waiter ? `${firstName(waiter.full_name)}'s table` : 'No waiter'}</p>

      {pending && tasks && <PendingCard visit={pending} now={now} timings={tasks.timings} busy={busy}
        onAccept={() => void act(() => api.post(`/api/v1/staff/visits/${pending.visit_id}/accept`, {}), `${table.label} accepted.`)}
        onReject={reason => void act(() => api.post(`/api/v1/staff/visits/${pending.visit_id}/void`, { reason }), `${table.label} rejected.`).then(done => { if (done) onClose() })} />}

      {orders.map(order => <div className="sheet-order" key={order.id}>
        <strong>Order {order.display_ref}{order.source === 'STAFF' && <em>Added by the team</em>}{order.held && <em>Held</em>}</strong>
        {order.lines.map(line => <p key={line.id}>{line.quantity} × {line.item_name}{line.cancelled_qty ? ` (${line.cancelled_qty} cancelled)` : ''}{line.notes && <q>{line.notes}</q>}</p>)}
      </div>)}
      {table.status === 'OPEN' && !orders.length && <p className="sf-hint">Seated. Nothing ordered yet.</p>}
      {table.status === 'CHECKOUT' && <p className="sf-hint">Billing has started. Finish or cancel it under Tables.</p>}

      <div className="sheet-actions">
        {!table.visit_id && <button className="staff-primary sf-wide" data-testid="open-table" disabled={busy} onClick={() => void act(() => api.post(`/api/v1/staff/tables/${table.id}/open`, {}), `${table.label} is open.`)}>Open table</button>}
        {onAddOrder && (!table.visit_id || table.status === 'OPEN') && <button className="staff-primary sf-wide" data-testid="add-order" disabled={busy} onClick={() => onAddOrder(table)}>Add order</button>}
        {table.status === 'OPEN' && <button className="staff-secondary sf-wide" data-testid="release-table" disabled={busy} onClick={() => {
          if (window.confirm(`Release ${table.label}? Only possible while nothing is on order. Guests will have to scan again.`)) void act(() => api.post(`/api/v1/staff/visits/${table.visit_id}/void`, { reason: 'Table released' }), `${table.label} released.`).then(done => { if (done) onClose() })
        }}>Release table</button>}
      </div>

      <h3 className="sheet-heading">Waiter</h3>
      {canManage ? <label className="sf-field">Whose table is this?
        <select data-testid="assign-waiter" value={waiter ? waiter.user_id : ''} disabled={busy} onChange={event => void setWaiter(event.target.value || null, 'Table assigned.')}>
          <option value="">Nobody</option>
          {duty.map(entry => <option key={entry.user_id} value={entry.user_id}>{entry.full_name} ({entry.table_ids.length} tables)</option>)}
        </select></label>
        : table.waiter_id === me.id ? <button className="staff-secondary sf-wide" data-testid="drop-table" disabled={busy} onClick={() => void setWaiter(null, 'Table dropped.')}>Drop this table</button>
        : <button className="staff-secondary sf-wide" data-testid="take-table" disabled={busy || !onDuty || !!waiter} onClick={() => void setWaiter(me.id, `${table.label} is yours.`)}>{waiter ? `${firstName(waiter.full_name)} has this table` : onDuty ? 'Take this table' : 'Go on duty to take tables'}</button>}

      {canManage && (table.status === 'OPEN' || table.status === 'PENDING') && <>
        <h3 className="sheet-heading">Move the party</h3>
        <div className="sheet-move"><select data-testid="move-target" value={moveTo} onChange={event => setMoveTo(event.target.value)} aria-label="Move to table">
          <option value="">Choose a free table</option>
          {freeTables.map(other => <option key={other.id} value={other.id}>{other.label} ({other.seating_capacity} seats)</option>)}
        </select>
        <button className="staff-primary" data-testid="move-table" disabled={busy || !moveTo} onClick={() => void act(() => api.post(`/api/v1/staff/visits/${table.visit_id}/move`, { to_table_id: moveTo }), 'Party moved. Their phones follow.').then(done => { if (done) onClose() })}>Move</button></div>
      </>}

      {canManage && onViewQr && onRotateQr && <div className="sheet-actions quiet"><button className="staff-secondary" disabled={busy} onClick={() => onViewQr(table)}>View / print QR</button><button className="staff-secondary" disabled={busy} onClick={() => onRotateQr(table)}>Regenerate QR</button></div>}
    </div>
  </StaffModal>
}
```

- [ ] **Step 4: `frontend/src/staff/WaiterView.tsx`**

```tsx
import { useState } from 'react'
import { api } from '../api'
import StaffModal from '../StaffModal'
import { PendingCard, TaskCard, canTake, taskPath, type TaskKind } from './TaskCard'
import { tableState } from './TableSheet'
import type { Act, AnyTask, FloorTable, Outlet, ReadyLine, StaffUser, Tasks } from './types'
import { firstName } from './time'
import { useTaskAlert } from './useTaskAlert'

type Entry = { kind: TaskKind; task: AnyTask }
const oldestFirst = (a: Entry, b: Entry) => a.task.created_at.localeCompare(b.task.created_at)

// The waiter's phone: what is mine to do now, what anyone may take, and my tables.
export default function WaiterView({ outlet, me, tables, tasks, now, busy, act, playAlert, onOpenTable }: {
  outlet: Outlet; me: StaffUser; tables: FloorTable[]; tasks: Tasks | null; now: number; busy: boolean
  act: Act; playAlert: () => void; onOpenTable: (table: FloorTable) => void
}) {
  const [tab, setTab] = useState<'tasks' | 'tables'>('tasks')
  const [editing, setEditing] = useState(false)
  const duty = tasks?.duty || []
  const onDuty = duty.some(entry => entry.user_id === me.id)
  const all: Entry[] = tasks ? [...tasks.requests.map(task => ({ kind: 'call' as const, task })), ...tasks.deliveries.map(task => ({ kind: 'delivery' as const, task }))] : []
  const mine = all.filter(entry => entry.task.assigned_to_id === me.id)
  // Unanswered calls, then unanswered deliveries, then what I have already answered; oldest first in each.
  const waiting = [...mine.filter(entry => entry.task.status === 'OPEN' && entry.kind === 'call').sort(oldestFirst), ...mine.filter(entry => entry.task.status === 'OPEN' && entry.kind === 'delivery').sort(oldestFirst)]
  const answered = mine.filter(entry => entry.task.status === 'ACKNOWLEDGED').sort(oldestFirst)
  const grabs = tasks ? all.filter(entry => entry.task.assigned_to_id !== me.id && canTake(entry.kind, entry.task, me.id, now, tasks.timings)).sort(oldestFirst) : []
  const myTables = tables.filter(table => table.waiter_id === me.id)
  const pendingMine = tasks?.pending_visits.filter(visit => visit.waiter_id === me.id) || []
  // A table to confirm whose waiter is nobody, or nobody on duty, is anyone's to confirm.
  const pendingOpen = tasks?.pending_visits.filter(visit => visit.waiter_id !== me.id && !duty.some(entry => entry.user_id === visit.waiter_id)) || []
  useTaskAlert(onDuty ? [...waiting.map(entry => entry.task.id), ...pendingMine.map(visit => visit.visit_id)] : [], playAlert)

  const card = ({ kind, task }: Entry) => tasks && <TaskCard key={task.id} kind={kind} task={task} me={me.id} now={now} timings={tasks.timings} busy={busy}
    onClaim={() => void act(() => api.post(taskPath(kind, task.id, 'claim'), {}))}
    onDone={() => void act(() => api.post(taskPath(kind, task.id, kind === 'call' ? 'resolve' : 'served'), {}))}
    onRelease={() => void act(() => api.post(taskPath(kind, task.id, 'release'), {}), 'Back in the pool.')}
    onServeLine={(line: ReadyLine) => void act(() => api.patch(`/api/v1/staff/lines/${line.line_id}/progress`, { to_state: 'SERVED', quantity: line.ready_qty, expected_revision: line.revision }))} />
  const pendingCard = (visit: Tasks['pending_visits'][number]) => tasks && <PendingCard key={visit.visit_id} visit={visit} now={now} timings={tasks.timings} busy={busy}
    onAccept={() => void act(() => api.post(`/api/v1/staff/visits/${visit.visit_id}/accept`, {}), `${visit.table_label} accepted.`)}
    onReject={reason => void act(() => api.post(`/api/v1/staff/visits/${visit.visit_id}/void`, { reason }), `${visit.table_label} rejected.`)} />

  return <section className="waiter" data-testid="waiter-view">
    <header className="waiter-head">
      <div><span className="staff-kicker">{outlet.brand_name}</span><h2>{outlet.name}</h2></div>
      <label className="duty-switch"><span>{onDuty ? 'On duty' : 'Off duty'}</span>
        <button className={`staff-setting-toggle big ${onDuty ? 'on' : ''}`} role="switch" aria-checked={onDuty} aria-label="On duty" data-testid="duty-switch" disabled={busy || !tasks}
          onClick={() => void act(() => api.put(`/api/v1/staff/outlets/${outlet.id}/duty`, { on_duty: !onDuty }), onDuty ? 'You are off duty.' : 'You are on duty.')}><span /></button></label>
    </header>
    {!onDuty ? <div className="staff-empty waiter-off" data-testid="off-duty">Go on duty to receive tasks.</div> : <>
      <div className="waiter-tabs" role="tablist"><button role="tab" aria-selected={tab === 'tasks'} className={tab === 'tasks' ? 'active' : ''} onClick={() => setTab('tasks')}>Tasks{waiting.length + pendingMine.length > 0 && <b>{waiting.length + pendingMine.length}</b>}</button><button role="tab" aria-selected={tab === 'tables'} className={tab === 'tables' ? 'active' : ''} onClick={() => setTab('tables')}>Tables</button></div>
      {tab === 'tasks' ? <>
        <div className="waiter-section-head"><h3>My tables</h3><button className="task-minor" data-testid="edit-tables" onClick={() => setEditing(true)}>Edit</button></div>
        <div className="waiter-chips">{myTables.length ? myTables.map(table => <button key={table.id} onClick={() => onOpenTable(table)}>{table.label}</button>) : <span className="sf-hint">No tables yet. Tap Edit to take some.</span>}</div>
        <h3 className="waiter-title">Now</h3>
        <div className="task-list" data-testid="now-list">{pendingMine.map(pendingCard)}{waiting.map(card)}{answered.map(card)}{!pendingMine.length && !mine.length && <div className="staff-empty compact">Nothing waiting for you.</div>}</div>
        <h3 className="waiter-title">Up for grabs</h3>
        <div className="task-list" data-testid="grab-list">{pendingOpen.map(pendingCard)}{grabs.map(card)}{!pendingOpen.length && !grabs.length && <div className="staff-empty compact">Nothing unassigned.</div>}</div>
      </> : <div className="task-list" data-testid="my-tables">{myTables.length ? myTables.map(table => <button className="waiter-table" key={table.id} onClick={() => onOpenTable(table)}><strong>{table.label}</strong><span>{tableState(table)}</span></button>) : <div className="staff-empty compact">You have no tables. Take some under Tasks → Edit.</div>}</div>}
    </>}
    {editing && <StaffModal title="My tables" onClose={() => setEditing(false)}>
      <div className="table-checklist">{tables.map(table => {
        const holder = duty.find(entry => entry.user_id === table.waiter_id && entry.user_id !== me.id)
        const checked = table.waiter_id === me.id
        return <label key={table.id} className={holder ? 'held' : ''}><input type="checkbox" checked={checked} disabled={busy || !!holder}
          onChange={() => void act(() => api.put(`/api/v1/staff/tables/${table.id}/waiter`, { user_id: checked ? null : me.id }))} />
          <span>{table.label}</span><small>{holder ? firstName(holder.full_name) : checked ? 'Yours' : 'Free'}</small></label>
      })}</div>
      <button className="staff-primary sf-wide" onClick={() => setEditing(false)}>Done</button>
    </StaffModal>}
  </section>
}
```

- [ ] **Step 5: Append to `frontend/src/staff/floor.css`**

```css

/* Waiter view, task cards and the table sheet */
.staff-setting-toggle.big{width:64px;height:48px;border-radius:48px;padding:5px}
.staff-setting-toggle.big span{display:block;width:38px;height:38px;border-radius:50%;background:#fff;transition:transform .15s}
.staff-setting-toggle.big.on{background:#2d553a}
.staff-setting-toggle.big.on span{transform:translateX(16px)}
.sf-hint{font-size:16px;color:#5d6f61;margin:0 0 12px}
.sf-field{display:grid;gap:6px;font-size:16px;font-weight:600;margin:12px 0}
.sf-field input,.sf-field select,.sheet-move select{min-height:48px;border:1px solid #d5dfd4;border-radius:10px;padding:0 12px;font-size:16px;background:#fff;width:100%}

.waiter{max-width:640px;margin:0 auto;font-size:16px}
.waiter-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:16px}
.waiter-head h2{font-family:'Fraunces',serif;font-size:24px;margin:2px 0 0}
.duty-switch{display:flex;align-items:center;gap:10px;font-size:16px;font-weight:700}
.waiter-off{font-size:18px;padding:60px 16px}
.waiter-tabs{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:16px}
.waiter-tabs button{min-height:48px;border:1px solid #d5dfd4;border-radius:12px;background:#fff;font-size:16px;font-weight:700;color:#344b39}
.waiter-tabs button.active{background:#263b32;color:#fff;border-color:#263b32}
.waiter-tabs b{margin-left:8px;background:#d97a55;color:#fff;border-radius:99px;padding:1px 9px;font-size:16px}
.waiter-section-head{display:flex;align-items:center;justify-content:space-between}
.waiter-section-head h3,.waiter-title{font-size:18px;margin:18px 0 8px}
.waiter-chips{display:flex;flex-wrap:wrap;gap:8px}
.waiter-chips button{min-height:48px;min-width:64px;border:0;border-radius:12px;background:#e8f0e7;color:#2d553a;font-size:16px;font-weight:800;padding:0 16px}
.waiter-table{display:flex;align-items:center;justify-content:space-between;gap:12px;min-height:64px;padding:0 16px;border:1px solid #e1e8df;border-radius:14px;background:#fffefa;font-size:16px;text-align:left;color:inherit}
.waiter-table strong{font-size:24px}
.task-list{display:grid;gap:12px}
.task-list .staff-empty.compact{padding:22px 12px;font-size:16px}

.task-card{background:#fffefa;border:2px solid #e1e8df;border-radius:16px;padding:14px;display:grid;gap:10px}
.task-card.warn{border-color:#e0a23a;background:#fffaf0}
.task-card.late{border-color:#c8442f;background:#fff4f1}
.task-card-top{display:grid;grid-template-columns:auto 1fr auto;gap:12px;align-items:start}
.task-table{font-size:32px;line-height:1.1;font-weight:800;min-width:56px}
.task-what{font-size:18px;font-weight:700;min-width:0}
.task-what>span{display:flex;align-items:center;gap:6px}
.task-what q,.sheet-order q{display:block;font-weight:600;font-size:16px;background:#fff1b8;color:#4c3b00;border-radius:8px;padding:4px 8px;margin-top:4px;quotes:none;overflow-wrap:anywhere}
.task-what ul{list-style:none;margin:4px 0 0;padding:0;font-size:16px;font-weight:600}
.task-what small{display:block;font-size:16px;font-weight:500;color:#5d6f61;margin-top:2px}
.task-age{font-size:16px;font-weight:800;font-variant-numeric:tabular-nums;white-space:nowrap}
.task-card.warn .task-age{color:#9a6a12}
.task-card.late .task-age{color:#c8442f}
.task-main{min-height:56px;width:100%;border:0;border-radius:12px;background:#263b32;color:#fff;font-size:18px;font-weight:800;display:inline-flex;align-items:center;justify-content:center;gap:8px}
.task-main.take{background:#d97a55}
.task-main:disabled{opacity:.45}
.task-minor{min-height:48px;padding:0 16px;border:1px solid #d5dfd4;border-radius:12px;background:#fff;color:#344b39;font-size:16px;font-weight:700}
.task-minor:disabled{opacity:.45}
.task-lines summary{min-height:48px;display:flex;align-items:center;font-size:16px;font-weight:700;cursor:pointer}
.task-lines>div{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:6px 0;font-size:16px}

.sheet-body-staff{font-size:16px;display:grid;gap:10px}
.sheet-state{margin:0;font-weight:700;color:#5d6f61}
.sheet-order{border:1px solid #e6ebe2;border-radius:12px;padding:10px 12px}
.sheet-order strong{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.sheet-order em{font-style:normal;font-size:16px;background:#e8f0e7;color:#2d553a;border-radius:99px;padding:2px 8px}
.sheet-order p{margin:6px 0 0}
.sheet-actions{display:grid;gap:10px}
.sheet-actions.quiet{grid-template-columns:1fr 1fr}
.sheet-actions.quiet .staff-secondary{min-height:48px;font-size:16px}
.sheet-heading{font-size:18px;margin:12px 0 0}
.sheet-move{display:grid;grid-template-columns:1fr auto;gap:10px;align-items:center}
.sheet-move .staff-primary{min-height:48px;margin:0;font-size:16px;width:auto}
.table-checklist{display:grid;gap:4px;margin-bottom:16px}
.table-checklist label{display:grid;grid-template-columns:auto 1fr auto;gap:12px;align-items:center;min-height:52px;padding:0 8px;border-radius:10px;font-size:18px;font-weight:700}
.table-checklist label.held{opacity:.5}
.table-checklist input{width:26px;height:26px}
.table-checklist small{font-size:16px;font-weight:500;color:#5d6f61}

/* The bottom bar holds however many views the person has, never a fixed six. */
@media(max-width:600px){
  .staff-mobile-nav{grid-template-columns:none;grid-auto-flow:column;grid-auto-columns:1fr}
  .staff-mobile-nav button{font-size:11px;min-width:0}
}
```

- [ ] **Step 6: Edit `frontend/src/DiningTables.tsx`**

The cashier's table grid now receives the richer table rows and must say when a table is waiting to be confirmed.

1. Find (occurs once):

```tsx
{table.status === 'CHECKOUT' ? 'Billing' : table.visit_id ? 'Dining' : 'Available'}
```

Replace with:

```tsx
{table.status === 'CHECKOUT' ? 'Billing' : table.status === 'PENDING' ? 'To confirm' : table.visit_id ? 'Dining' : 'Available'}
```

2. Find (occurs once):

```tsx
import StaffModal from './StaffModal'
```

Replace with:

```tsx
import StaffModal from './StaffModal'
import type { FloorTable } from './staff/types'
```

3. Replace the **whole line** (it is one very long line) that starts with:

```tsx
export type DiningTable = { id: string; label: string;
```

with:

```tsx
export type DiningTable = FloorTable
```

- [ ] **Step 7: Edit `frontend/src/StaffApp.tsx`**

1. Find (occurs once):

```tsx
import { ArrowRight, Bell, ChefHat, ClipboardList,
```

Replace with:

```tsx
import { ArrowRight, Bell, ChefHat, ClipboardList, ConciergeBell,
```

2. Find (occurs once):

```tsx
import DiningTables, { type DiningTable } from './DiningTables'
```

Replace with:

```tsx
import DiningTables from './DiningTables'
```

3. Find (occurs once):

```tsx
import KitchenView from './staff/KitchenView'
import { useServerClock } from './staff/time'
import type { Act, QueueLine, Tasks } from './staff/types'
```

Replace with:

```tsx
import KitchenView from './staff/KitchenView'
import TableSheet from './staff/TableSheet'
import WaiterView from './staff/WaiterView'
import { useServerClock } from './staff/time'
import type { Act, FloorTable, Outlet, QueueLine, StaffUser, Tasks } from './staff/types'
```

4. Find (occurs once):

```tsx
type Section = 'overview' | 'kitchen' | 'tables' | 'menu' | 'settings' | 'account'
```

Replace with:

```tsx
type Section = 'overview' | 'kitchen' | 'waiter' | 'tables' | 'menu' | 'settings' | 'account'
```

5. Delete the whole line that starts with:

```tsx
type StaffUser = { id: string; email: string; full_name: string }
```

6. Delete the whole line that starts with:

```tsx
type Outlet = { id: string; brand_id: string;
```

7. Find (occurs once):

```tsx
type Table = DiningTable
```

Replace with:

```tsx
type Table = FloorTable
```

8. Find (occurs once):

```tsx
  const [selectedTable, setSelectedTable] = useState<Table | null>(null)
```

Replace with:

```tsx
  const [selectedTable, setSelectedTable] = useState<Table | null>(null)
  // The table whose sheet is open on the waiter and floor screens. Kept as an ID so the sheet always shows the latest snapshot.
  const [sheetTableId, setSheetTableId] = useState('')
```

9. Find (occurs once):

```tsx
  const activeTables = tables.filter(table => table.visit_id)
```

Replace with:

```tsx
  const activeTables = tables.filter(table => table.visit_id)
  const sheetTable = tables.find(table => table.id === sheetTableId)
```

10. Find (occurs once):

```tsx
{ id: 'kitchen', label: 'Kitchen', icon: ChefHat },
```

Replace with:

```tsx
{ id: 'kitchen', label: 'Kitchen', icon: ChefHat }, { id: 'waiter', label: 'Waiter', icon: ConciergeBell },
```

11. Find (occurs once):

```tsx
{section === 'kitchen' && <KitchenView queue={queue} tasks={tasks} now={now} busy={busy} streamLive={streamLive} alert={kitchenAlert} act={act} />}
```

Replace with:

```tsx
{section === 'kitchen' && <KitchenView queue={queue} tasks={tasks} now={now} busy={busy} streamLive={streamLive} alert={kitchenAlert} act={act} />}
        {section === 'waiter' && <WaiterView outlet={outlet} me={user} tables={tables} tasks={tasks} now={now} busy={busy} act={act} playAlert={kitchenAlert.play} onOpenTable={table => setSheetTableId(table.id)} />}
```

12. Find (occurs once):

```tsx
    {switchOutletOpen && <StaffModal title="Choose outlet"
```

Replace with:

```tsx
    {sheetTable && <TableSheet table={sheetTable} tables={tables} tasks={tasks} me={user} canManage={canManage} now={now} busy={busy} act={act} onClose={() => setSheetTableId('')} onViewQr={table => { setSheetTableId(''); void viewQr(table) }} onRotateQr={table => { setSheetTableId(''); void rotateQr(table) }} />}
    {switchOutletOpen && <StaffModal title="Choose outlet"
```

- [ ] **Step 8: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors.

- [ ] **Step 9: Browser tests**

`frontend/e2e/specs/03-waiter.spec.ts`. It runs the waiter on a 390 × 844 phone and asserts the tap targets of the duty switch and of each card's main button, the button sequence of a call ("On my way" → "Done") and of a delivery ("Got it" → "Served"), and that the guest is told "Ravi" and never "Kumar".

```ts
import { expect, test, type Page } from '@playwright/test'
import { PHONE, beeps, call, expectNoSidewaysScroll, expectTapTarget, guestPage, makeReady, openView, orderByApi, problems, seedTenant, setGate, staffPage, tableOf, type Tenant } from '../support/world'

let tenant: Tenant
let waiter: Page   // Ravi, on a phone
let owner: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  waiter = await staffPage(browser, tenant, 'waiter', PHONE)
  owner = await staffPage(browser, tenant, 'owner')
  await openView(waiter, 'Waiter')
})
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

const now = () => waiter.getByTestId('now-list')
const grabs = () => waiter.getByTestId('grab-list')

test('off duty the waiter sees only the switch; on duty they take their tables', async () => {
  await expect(waiter.getByTestId('off-duty')).toHaveText('Go on duty to receive tasks.')
  await expectTapTarget(waiter.getByTestId('duty-switch'))
  await waiter.getByTestId('duty-switch').click()
  await expect(waiter.getByTestId('duty-switch')).toHaveAttribute('aria-checked', 'true')
  await waiter.getByTestId('edit-tables').click()
  await waiter.locator('.table-checklist label', { hasText: 'T1' }).click()
  await expect(waiter.locator('.table-checklist label', { hasText: 'T1' })).toContainText('Yours')
  await waiter.getByRole('button', { name: 'Done' }).click()
  await expect(waiter.locator('.waiter-chips')).toContainText('T1')
  await expectNoSidewaysScroll(waiter)
})

test('a call from the waiter\'s table: On my way, then Done, and the guest is told a first name only', async ({ browser }) => {
  await waiter.locator('.waiter-head h2').click()  // a tap unlocks sound
  const before = await beeps(waiter)
  const guest = await guestPage(browser, tenant, 'T1')
  expect((await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER', reasons: ['WATER'] })).status()).toBe(201)

  const card = now().getByTestId('task-call')
  await expect(card).toBeVisible({ timeout: 5_000 })
  await expect(card).toContainText('T1')
  await expect(card).toContainText('Call: Water')
  await expect.poll(() => beeps(waiter)).toBe(before + 2)
  await expectTapTarget(card.getByTestId('task-claim'), 48)
  await expect(card.getByTestId('task-claim')).toHaveText('On my way')
  await card.getByTestId('task-claim').click()

  await expect(card.getByTestId('task-done')).toHaveText('Done')
  const told = await (await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER' })).json()
  expect(told.acknowledged_name).toBe('Ravi')
  expect(JSON.stringify(told)).not.toContain('Kumar')
  await card.getByTestId('task-done').click()
  await expect(now().getByTestId('task-call')).toHaveCount(0)
})

test('a call from a table with no waiter is up for grabs, and Can\'t do it hands it back', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T2')
  await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER' })
  const open = grabs().getByTestId('task-call')
  await expect(open).toContainText('T2', { timeout: 5_000 })
  await open.getByTestId('task-take').click()
  const mine = now().getByTestId('task-call')
  await expect(mine.getByTestId('task-done')).toBeVisible()
  await mine.getByTestId('task-release').click()
  await expect(grabs().getByTestId('task-call')).toContainText('T2')
  await grabs().getByTestId('task-take').click()
  await now().getByTestId('task-done').click()
  await expect(now().getByTestId('task-call')).toHaveCount(0)
})

test('ready food becomes one delivery: Got it, then Served', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T1')
  const order = await orderByApi(guest, tenant, { quantity: 2 })
  await makeReady(owner, order)
  const card = now().getByTestId('task-delivery')
  await expect(card).toContainText('Deliver', { timeout: 5_000 })
  await expect(card).toContainText('2 × Paneer Tikka')
  await expect(card.getByTestId('task-claim')).toHaveText('Got it')
  await card.getByTestId('task-claim').click()
  await expect(card.getByTestId('task-done')).toHaveText('Served')
  await card.getByTestId('task-done').click()
  await expect(now().getByTestId('task-delivery')).toHaveCount(0)
  const table = (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tables`)).json()).tables.find((entry: { label: string }) => entry.label === 'T1')
  expect(table.ready_units).toBe(0)
})

test('a table waiting to be confirmed is accepted from the waiter\'s phone, or rejected with a reason', async ({ browser }) => {
  await setGate(owner, tenant, 'ACCEPT_FIRST_ORDER')
  const first = await guestPage(browser, tenant, 'T3')
  await orderByApi(first, tenant, { notes: 'Window seat' })
  const pending = grabs().getByTestId('pending-visit')   // nobody's table: anyone on duty may confirm it
  await expect(pending).toContainText('T3', { timeout: 5_000 })
  await expect(pending).toContainText('Window seat')
  await expectTapTarget(pending.getByTestId('pending-accept'), 48)
  await pending.getByTestId('pending-accept').click()
  await expect(grabs().getByTestId('pending-visit')).toHaveCount(0)

  const second = await guestPage(browser, tenant, 'T4')
  await orderByApi(second, tenant)
  await grabs().getByTestId('pending-reject').click()
  await waiter.getByRole('button', { name: 'Nobody at the table' }).click()
  await expect(grabs().getByTestId('pending-visit')).toHaveCount(0)
  expect((await second.request.get('/api/v1/table')).status()).toBe(401)   // their phone must scan again
  await setGate(owner, tenant, 'NONE')
})

test('the table sheet opens, seats and releases a table', async () => {
  await waiter.getByTestId('edit-tables').click()
  await waiter.locator('.table-checklist label', { hasText: 'T5' }).click()
  await waiter.getByRole('button', { name: 'Done' }).click()
  await waiter.locator('.waiter-chips button', { hasText: 'T5' }).click()
  const sheet = waiter.getByTestId('table-sheet')
  await expect(sheet.getByTestId('table-state')).toContainText('Free')
  await expectTapTarget(sheet.getByTestId('open-table'), 48)
  await sheet.getByTestId('open-table').click()
  await expect(sheet.getByTestId('table-state')).toContainText('Seated')
  waiter.once('dialog', dialog => void dialog.accept())
  await sheet.getByTestId('release-table').click()
  await expect(waiter.getByTestId('table-sheet')).toHaveCount(0)
  const tables = (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tables`)).json()).tables
  expect(tables.find((entry: { id: string }) => entry.id === tableOf(tenant, 'T5').id).visit_id).toBeNull()
})
```

Run: `cd frontend/e2e && npm test`
Expected: `12 passed`. **Unverified:** not run. The sound assertion expects exactly two tones for the new call; if it reports four, the new-order alert and the task alert both fired for one event.

- [ ] **Step 10: Manual checks**

On a real phone, or a 360 × 640 window: every button of the waiter view can be hit with a thumb; nothing scrolls sideways; the duty switch, the cards' main buttons and the tabs are in reach of one hand. Lock and unlock the phone with a call waiting: the card is still there and its age has moved on. With sound on and the tab open, a new call for your table beeps and (on Android) vibrates once.

- [ ] **Step 11: Commit**

```bash
git add frontend/src/staff/useTaskAlert.ts frontend/src/staff/TaskCard.tsx frontend/src/staff/TableSheet.tsx frontend/src/staff/WaiterView.tsx frontend/src/staff/floor.css frontend/src/StaffApp.tsx frontend/src/DiningTables.tsx frontend/e2e/specs/03-waiter.spec.ts
git commit -m "feat(staff): waiter view with duty, sections, calls, deliveries and the table sheet"
```

---

### Task 16: Floor view, and the gate setting

The manager's and host's screen replaces "Overview": exceptions first, every table at a glance, then the team. Settings gains the choice of how a table's visit starts.

**Files:**
- Create: `frontend/src/staff/FloorView.tsx`, `frontend/src/staff/GateSetting.tsx`, `frontend/e2e/specs/04-floor.spec.ts`, `frontend/e2e/specs/90-escalation.spec.ts`
- Modify: `frontend/src/staff/floor.css`, `frontend/src/StaffApp.tsx`

- [ ] **Step 1: `frontend/src/staff/FloorView.tsx`**

A tile shows one state, chosen in the spec's order by `tableState` (Task 15): waiting for confirmation, calling, food ready, bill requested or checkout, dining, seated, free. "Needs attention" lists tables to confirm, tasks nobody holds, tasks whose waiter went off duty, and tasks not answered within the escalation time; the alert sounds once when a task becomes late.

```tsx
import { useState } from 'react'
import { api } from '../api'
import type { Config } from '../types'
import StaffModal from '../StaffModal'
import { escalateAfter, taskPath, taskTitle, type TaskKind } from './TaskCard'
import { tableState } from './TableSheet'
import type { Act, AnyTask, FloorTable, Outlet, StaffUser, Tasks } from './types'
import { ageLabel, ageSeconds, firstName } from './time'
import { useTaskAlert } from './useTaskAlert'

type Entry = { kind: TaskKind; task: AnyTask; why: string }
const initials = (name: string) => name.trim().split(/\s+/).map(word => word[0]).join('').slice(0, 2).toUpperCase()
const stateClass = (state: string) => state.toLowerCase().replace(/[^a-z]+/g, '-')

// The manager's and host's screen: exceptions first, then every table at a glance, then the team.
export default function FloorView({ outlet, me, tables, tasks, config, now, busy, act, playAlert, onOpenTable }: {
  outlet: Outlet; me: StaffUser; tables: FloorTable[]; tasks: Tasks | null; config: Config | null; now: number; busy: boolean
  act: Act; playAlert: () => void; onOpenTable: (table: FloorTable) => void
}) {
  const [assigning, setAssigning] = useState<Entry | null>(null)
  const duty = tasks?.duty || []
  const all: { kind: TaskKind; task: AnyTask }[] = tasks ? [...tasks.requests.map(task => ({ kind: 'call' as const, task })), ...tasks.deliveries.map(task => ({ kind: 'delivery' as const, task }))] : []
  // What needs a manager: nobody has it, nobody answered in time, or its waiter has left.
  const attention: Entry[] = tasks ? all.flatMap(({ kind, task }): Entry[] => {
    if (!task.assigned_to_id) return [{ kind, task, why: 'Unassigned' }]
    if (!task.assignee_on_duty) return [{ kind, task, why: `${firstName(task.assigned_to_name)} went off duty` }]
    if (task.status === 'OPEN' && ageSeconds(task.created_at, now) >= escalateAfter(kind, tasks.timings)) return [{ kind, task, why: `${firstName(task.assigned_to_name)} has not answered` }]
    return []
  }).sort((a, b) => a.task.created_at.localeCompare(b.task.created_at)) : []
  const pending = tasks?.pending_visits || []
  const oldest = [...all.map(entry => entry.task.created_at), ...pending.map(visit => visit.started_at)].sort()[0]
  // Once per task: the sound that says "this one is now late".
  useTaskAlert(tasks ? all.filter(({ kind, task }) => task.status === 'OPEN' && ageSeconds(task.created_at, now) >= escalateAfter(kind, tasks.timings)).map(entry => entry.task.id) : [], playAlert)

  const openTasksOf = (userId: string) => all.filter(entry => entry.task.assigned_to_id === userId).length
  const assign = (entry: Entry, userId: string | null) => { setAssigning(null); void act(() => api.post(taskPath(entry.kind, entry.task.id, 'assign'), { user_id: userId }), userId ? 'Assigned.' : 'Back in the pool.') }
  function toggleOrdering() {
    const next = !config?.ordering_enabled
    if (window.confirm(next ? 'Let guests order from their phones again?' : 'Pause ordering from guests\' phones? They can still browse and call a waiter; staff can still enter orders.')) {
      void act(() => api.patch(`/api/v1/staff/outlets/${outlet.id}/ordering`, { ordering_enabled: next }), `Ordering ${next ? 'enabled' : 'paused'}.`)
    }
  }

  return <section className="floor" data-testid="floor-view">
    <header className="floor-head">
      <div className="floor-counts">
        <div><strong data-testid="count-occupied">{tables.filter(table => table.visit_id).length}</strong><span>tables in use</span></div>
        <div><strong data-testid="count-pending">{pending.length}</strong><span>to confirm</span></div>
        <div><strong data-testid="count-unassigned">{all.filter(entry => !entry.task.assigned_to_id).length}</strong><span>unassigned</span></div>
        <div><strong>{oldest ? ageLabel(ageSeconds(oldest, now)) : '–'}</strong><span>longest wait</span></div>
      </div>
      <label className="duty-switch"><span>Accept new orders</span><button className={`staff-setting-toggle big ${config?.ordering_enabled ? 'on' : ''}`} role="switch" aria-checked={!!config?.ordering_enabled} aria-label="Accept new orders" data-testid="ordering-switch" disabled={busy || !config} onClick={toggleOrdering}><span /></button></label>
    </header>

    <h3 className="waiter-title">Needs attention</h3>
    <div className="task-list" data-testid="attention-list">
      {pending.map(visit => { const table = tables.find(entry => entry.id === visit.table_id); return <div className={`attention-row ${tasks && ageSeconds(visit.started_at, now) >= tasks.timings.PENDING_WARN_SECONDS ? 'warn' : ''}`} key={visit.visit_id}>
        <strong>{visit.table_label}</strong><span>Waiting for confirmation<small>{ageLabel(ageSeconds(visit.started_at, now))}</small></span>
        <button className="task-minor" disabled={!table} onClick={() => table && onOpenTable(table)}>Review</button></div> })}
      {attention.map(entry => <div className="attention-row late" key={entry.task.id} data-testid="attention-task">
        <strong>{entry.task.table_label}</strong><span>{taskTitle(entry.kind, entry.task)}<small>{entry.why} · {ageLabel(ageSeconds(entry.task.created_at, now))}</small></span>
        <button className="task-minor" data-testid="assign-task" disabled={busy} onClick={() => setAssigning(entry)}>{entry.task.assigned_to_id ? 'Reassign' : 'Assign'}</button></div>)}
      {!pending.length && !attention.length && <div className="staff-empty compact">Nothing needs you right now.</div>}
    </div>

    <h3 className="waiter-title">Tables</h3>
    <div className="floor-grid" data-testid="floor-grid">{tables.map(table => {
      const state = tableState(table)
      const waiter = duty.find(entry => entry.user_id === table.waiter_id)
      const since = table.status === 'PENDING' ? table.started_at : table.waiting_since
      return <button className={`floor-tile ${stateClass(state)}`} key={table.id} data-testid="floor-tile" data-state={state} onClick={() => onOpenTable(table)}>
        <strong>{table.label}</strong><em>{state}</em>
        <span>{table.seating_capacity} seats{waiter ? ` · ${initials(waiter.full_name)}` : ''}{since ? ` · ${ageLabel(ageSeconds(since, now))}` : ''}</span>
      </button>
    })}</div>

    <h3 className="waiter-title">Team on duty</h3>
    <div className="task-list" data-testid="duty-list">{duty.length ? duty.map(entry => <div className="attention-row" key={entry.user_id}>
      <strong>{initials(entry.full_name)}</strong>
      <span>{entry.full_name}{entry.user_id === me.id ? ' (you)' : ''}<small>{entry.table_ids.length ? tables.filter(table => entry.table_ids.includes(table.id)).map(table => table.label).join(', ') : 'No tables'} · {openTasksOf(entry.user_id)} open tasks</small></span>
      <button className="task-minor" disabled={busy} onClick={() => { if (window.confirm(`Switch ${firstName(entry.full_name)} off duty? Their tables lose their waiter and their unanswered tasks return to the pool.`)) void act(() => api.put(`/api/v1/staff/outlets/${outlet.id}/duty`, { on_duty: false, user_id: entry.user_id }), `${firstName(entry.full_name)} is off duty.`) }}>Switch off</button>
    </div>) : <div className="staff-empty compact">Nobody is on duty. Calls and ready food stay unassigned until someone is.</div>}</div>

    {assigning && <StaffModal title={`${assigning.task.table_label}: ${taskTitle(assigning.kind, assigning.task)}`} onClose={() => setAssigning(null)}>
      <div className="task-list" data-testid="assign-dialog">
        {duty.map(entry => { const table = tables.find(candidate => candidate.id === assigning.task.table_id); return <button className="assign-option" key={entry.user_id} disabled={busy} onClick={() => assign(assigning, entry.user_id)}>
          <strong>{entry.full_name}</strong><small>{openTasksOf(entry.user_id)} open tasks{table && entry.table_ids.includes(table.id) ? ' · their table' : ''}</small></button> })}
        {!duty.length && <p className="sf-hint">Nobody is on duty to give this to.</p>}
        {assigning.task.assigned_to_id && <button className="staff-secondary sf-wide" disabled={busy} onClick={() => assign(assigning, null)}>Unassign</button>}
      </div>
    </StaffModal>}
  </section>
}
```

- [ ] **Step 2: `frontend/src/staff/GateSetting.tsx`**

```tsx
import { useEffect, useState } from 'react'
import type { VisitGate } from '../types'

const CHOICES: { value: VisitGate; label: string; detail: string }[] = [
  { value: 'NONE', label: 'No check', detail: 'A table\'s first order goes straight to the kitchen.' },
  { value: 'ACCEPT_FIRST_ORDER', label: 'Confirm the first order', detail: 'The first order of a table waits until a team member accepts the table with one tap.' },
  { value: 'STAFF_OPENS', label: 'Team opens the table', detail: 'Guests can order only after a team member has opened their table.' },
]

// How the restaurant makes sure an order comes from guests who are really at the table.
export default function GateSetting({ gate, busy, onSave }: { gate: VisitGate; busy: boolean; onSave: (gate: VisitGate) => void }) {
  const [choice, setChoice] = useState<VisitGate>(gate)
  useEffect(() => setChoice(gate), [gate])
  return <div className="staff-form" data-testid="gate-setting">
    <div className="setting-row"><span><strong>Starting a table</strong><small>Takes effect for the next visit that starts.</small></span></div>
    <div className="gate-choices" role="radiogroup" aria-label="Starting a table">{CHOICES.map(option => <label key={option.value} className={choice === option.value ? 'chosen' : ''}>
      <input type="radio" name="visit-gate" value={option.value} checked={choice === option.value} onChange={() => setChoice(option.value)} />
      <span><strong>{option.label}</strong><small>{option.detail}</small></span>
    </label>)}</div>
    <button className="staff-primary" disabled={busy || choice === gate} onClick={() => onSave(choice)}>Save</button>
  </div>
}
```

- [ ] **Step 3: Append to `frontend/src/staff/floor.css`**

```css

/* Floor view */
.floor{font-size:16px}
.floor-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:16px;margin-bottom:8px}
.floor-counts{display:grid;grid-template-columns:repeat(2,1fr);gap:10px;flex:1;min-width:280px}
.floor-counts div{background:#fffefa;border:1px solid #e6ebe2;border-radius:14px;padding:10px 12px}
.floor-counts strong{display:block;font-size:26px;line-height:1.1}
.floor-counts span{font-size:16px;color:#5d6f61}
.attention-row{display:grid;grid-template-columns:auto 1fr auto;gap:12px;align-items:center;min-height:64px;padding:8px 12px;border:2px solid #e1e8df;border-radius:14px;background:#fffefa}
.attention-row.warn{border-color:#e0a23a;background:#fffaf0}
.attention-row.late{border-color:#c8442f;background:#fff4f1}
.attention-row>strong{font-size:24px;min-width:48px}
.attention-row span{font-weight:700;min-width:0}
.attention-row small{display:block;font-size:16px;font-weight:500;color:#5d6f61}
.floor-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}
.floor-tile{min-height:104px;border:2px solid #e1e8df;border-radius:14px;background:#fffefa;padding:10px 12px;text-align:left;display:grid;gap:2px;align-content:start;color:inherit}
.floor-tile strong{font-size:26px;line-height:1.1}
.floor-tile em{font-style:normal;font-size:16px;font-weight:800}
.floor-tile span{font-size:16px;color:#5d6f61}
.floor-tile.free{background:#f5f6f2;color:#7d8a7f}
.floor-tile.seated,.floor-tile.dining{border-color:#9dbba2}
.floor-tile.waiting-for-confirmation{border-color:#e0a23a;background:#fffaf0}
.floor-tile.calling{border-color:#c8442f;background:#fff4f1}
.floor-tile.food-ready{border-color:#d97a55;background:#fff6ef}
.floor-tile.bill-requested,.floor-tile.checkout{border-color:#4a6fa5;background:#f1f5fb}
.assign-option{min-height:56px;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:0 14px;border:1px solid #d5dfd4;border-radius:12px;background:#fff;font-size:16px;text-align:left;color:inherit}
.assign-option small{font-size:16px;color:#5d6f61}
.gate-choices{display:grid;gap:8px;margin:10px 0 14px}
.gate-choices label{display:grid;grid-template-columns:auto 1fr;gap:10px;align-items:start;padding:10px 12px;border:1px solid #dce3d8;border-radius:10px;min-height:48px}
.gate-choices label.chosen{border-color:#2d553a;background:#f3f8f2}
.gate-choices small{display:block;font-size:12px;color:#6d7b70}
@media(min-width:768px){.floor-grid{grid-template-columns:repeat(auto-fill,minmax(170px,1fr))}.floor-counts{grid-template-columns:repeat(4,1fr)}}
```

- [ ] **Step 4: Edit `frontend/src/StaffApp.tsx`**

The "Overview" section becomes "Floor"; what only the overview used is removed.

1. Find (occurs once):

```tsx
import { ArrowRight, Bell, ChefHat, ClipboardList, ConciergeBell, CreditCard, LogOut, Menu as MenuIcon, RefreshCw, Settings2, ShoppingBag, Store,
```

Replace with:

```tsx
import { ArrowRight, ChefHat, ClipboardList, ConciergeBell, CreditCard, LogOut, Menu as MenuIcon, RefreshCw, Settings2, Store,
```

2. Find (occurs once):

```tsx
import KitchenView from './staff/KitchenView'
```

Replace with:

```tsx
import FloorView from './staff/FloorView'
import GateSetting from './staff/GateSetting'
import KitchenView from './staff/KitchenView'
```

3. Find (occurs once):

```tsx
type Section = 'overview' | 'kitchen' |
```

Replace with:

```tsx
type Section = 'floor' | 'kitchen' |
```

4. Find (occurs once):

```tsx
useState<Section>('overview')
```

Replace with:

```tsx
useState<Section>('floor')
```

5. Delete the whole line that starts with:

```tsx
const [lastUpdated, setLastUpdated] = useState<Date | null>(null)
```

6. Delete the whole line that starts with:

```tsx
const activeTables = tables.filter(table => table.visit_id)
```

7. Delete the whole line that starts with:

```tsx
const unseenCount = tables.reduce(
```

8. Find (occurs once):

```tsx
      setLastUpdated(new Date()); setError('')
```

Replace with:

```tsx
      setError('')
```

9. Find (occurs once):

```tsx
{ id: 'overview', label: 'Overview', icon: Store },
```

Replace with:

```tsx
{ id: 'floor', label: 'Floor', icon: Store },
```

10. Find (occurs once):

```tsx
<h1>{section === 'overview' ? 'Good service starts here.' : nav.find(entry => entry.id === section)?.label}</h1>
```

Replace with:

```tsx
<h1>{nav.find(entry => entry.id === section)?.label}</h1>
```

11. Replace the **whole line** (it is one very long line) that starts with:

```tsx
{section === 'overview' && <><div className="staff-overview-head">
```

with:

```tsx
{section === 'floor' && <FloorView outlet={outlet} me={user} tables={tables} tasks={tasks} config={config} now={now} busy={busy} act={act} playAlert={kitchenAlert.play} onOpenTable={table => setSheetTableId(table.id)} />}
```

12. Find (occurs once):

```tsx
'Kitchen pace saved.')} /></section>
```

Replace with:

```tsx
'Kitchen pace saved.')} /><GateSetting gate={config?.visit_gate || 'NONE'} busy={busy} onSave={gate => void action(() => api.patch(`/api/v1/staff/outlets/${outletId}/ordering`, { visit_gate: gate }), 'Saved. It applies to the next visit that starts.')} /></section>
```

- [ ] **Step 5: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors. An "is declared but its value is never read" error names something only the old overview used (`lastUpdated`, `activeTables`, `unseenCount`, the `Bell` or `ShoppingBag` icon): one of the deletions above was skipped.

- [ ] **Step 6: Browser tests**

`frontend/e2e/specs/04-floor.spec.ts`:

```ts
import { expect, test, type Page } from '@playwright/test'
import { PHONE, call, expectNoSidewaysScroll, expectTapTarget, goOnDuty, guestPage, openView, problems, seedTenant, staffPage, type Tenant } from '../support/world'

let tenant: Tenant
let manager: Page
let waiter: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  manager = await staffPage(browser, tenant, 'manager')
  waiter = await staffPage(browser, tenant, 'waiter', PHONE)
  await openView(manager, 'Floor')
})
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

const tile = (label: string) => manager.getByTestId('floor-tile').filter({ has: manager.locator('strong', { hasText: new RegExp(`^${label}$`) }) })
const config = async () => (await manager.request.get(`/api/v1/outlets/${tenant.outlet_id}/config`)).json()

test('an unassigned call shows on the tile and in Needs attention, and the manager gives it to someone on duty', async ({ browser }) => {
  await expect(tile('T1')).toHaveAttribute('data-state', 'Free')
  await goOnDuty(waiter, tenant)
  const guest = await guestPage(browser, tenant, 'T1')
  await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER' })
  await expect(tile('T1')).toHaveAttribute('data-state', 'Calling', { timeout: 5_000 })
  await expect(manager.getByTestId('count-unassigned')).toHaveText('1')
  const row = manager.getByTestId('attention-task')
  await expect(row).toContainText('Unassigned')
  await row.getByTestId('assign-task').click()
  await manager.getByTestId('assign-dialog').getByRole('button', { name: /Ravi Kumar/ }).click()
  await expect(manager.getByTestId('attention-task')).toHaveCount(0)
  await expect(manager.getByTestId('count-unassigned')).toHaveText('0')
  await openView(waiter, 'Waiter')
  await expect(waiter.getByTestId('now-list').getByTestId('task-claim')).toBeVisible()   // it arrived on Ravi's phone
})

test('the manager sees who is on duty and can switch them off', async () => {
  await expect(manager.getByTestId('duty-list')).toContainText('Ravi Kumar')
  manager.once('dialog', dialog => void dialog.accept())
  await manager.getByTestId('duty-list').getByRole('button', { name: 'Switch off' }).click()
  await expect(manager.getByTestId('duty-list')).toContainText('Nobody is on duty')
  await expect(manager.getByTestId('attention-task')).toContainText('Unassigned')   // Ravi's unanswered call is back in the pool
  await expect(waiter.getByTestId('off-duty')).toBeVisible({ timeout: 5_000 })
})

test('a party is seated, moved to a free table and the table released, all from the table sheet', async () => {
  await tile('T2').click()
  const sheet = manager.getByTestId('table-sheet')
  await sheet.getByTestId('open-table').click()
  await expect(sheet.getByTestId('table-state')).toContainText('Seated')
  await sheet.getByTestId('move-target').selectOption({ label: 'T6 (4 seats)' })
  await sheet.getByTestId('move-table').click()
  await expect(manager.getByTestId('table-sheet')).toHaveCount(0)
  await expect(tile('T6')).toHaveAttribute('data-state', 'Seated')
  await expect(tile('T2')).toHaveAttribute('data-state', 'Free')
  await tile('T6').click()
  manager.once('dialog', dialog => void dialog.accept())
  await manager.getByTestId('release-table').click()
  await expect(tile('T6')).toHaveAttribute('data-state', 'Free')
})

test('pausing guest ordering asks first, and the gate is chosen in Settings', async () => {
  manager.once('dialog', dialog => void dialog.accept())
  await manager.getByTestId('ordering-switch').click()
  await expect(manager.getByTestId('ordering-switch')).toHaveAttribute('aria-checked', 'false')
  expect((await config()).ordering_enabled).toBe(false)
  manager.once('dialog', dialog => void dialog.accept())
  await manager.getByTestId('ordering-switch').click()
  await expect(manager.getByTestId('ordering-switch')).toHaveAttribute('aria-checked', 'true')

  await openView(manager, 'Settings')
  await manager.getByTestId('gate-setting').getByText('Confirm the first order').click()
  await manager.getByTestId('gate-setting').getByRole('button', { name: 'Save' }).click()
  await expect.poll(async () => (await config()).visit_gate).toBe('ACCEPT_FIRST_ORDER')
  await manager.getByTestId('gate-setting').getByText('No check').click()
  await manager.getByTestId('gate-setting').getByRole('button', { name: 'Save' }).click()
  await expect.poll(async () => (await config()).visit_gate).toBe('NONE')
})

test('the floor fits a phone: two columns of tiles, thumb-sized controls, no sideways scroll', async () => {
  await manager.setViewportSize(PHONE)
  await openView(manager, 'Floor')
  await expectTapTarget(tile('T1'))
  await expectTapTarget(manager.getByTestId('ordering-switch'))
  await expectTapTarget(manager.getByTestId('assign-task').first())
  const columns = await manager.getByTestId('floor-grid').evaluate(grid => getComputedStyle(grid).gridTemplateColumns.split(' ').length)
  expect(columns).toBe(2)
  await expectNoSidewaysScroll(manager)
})
```

`frontend/e2e/specs/90-escalation.spec.ts` waits out the real timers and is left out of the normal run:

```ts
import { expect, test } from '@playwright/test'
import { PHONE, call, goOnDuty, guestPage, openView, problems, seedTenant, staffPage, type Tenant } from '../support/world'

// @slow: waits out the real timers (60 s amber, 120 s red and take-over). Run with `npm run test:slow`.
let tenant: Tenant
test.beforeAll(() => { tenant = seedTenant() })
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

test('an unanswered call turns amber, then red; only then may another waiter take it, and the manager is told @slow', async ({ browser }) => {
  test.setTimeout(200_000)
  const ravi = await staffPage(browser, tenant, 'waiter', PHONE)
  const asha = await staffPage(browser, tenant, 'waiter2', PHONE)
  const manager = await staffPage(browser, tenant, 'manager')
  await goOnDuty(ravi, tenant, ['T1'])
  await goOnDuty(asha, tenant)
  await openView(ravi, 'Waiter')
  await openView(asha, 'Waiter')
  await openView(manager, 'Floor')
  const guest = await guestPage(browser, tenant, 'T1')
  await call(guest, 'POST', '/api/v1/service-requests', { kind: 'WAITER' })

  const card = ravi.getByTestId('now-list').getByTestId('task-call')
  await expect(card).toHaveClass(/calm/, { timeout: 5_000 })
  await expect(asha.getByTestId('grab-list').getByTestId('task-call')).toHaveCount(0)   // it is Ravi's: not up for grabs
  await expect(manager.getByTestId('attention-task')).toHaveCount(0)
  await expect(card).toHaveClass(/warn/, { timeout: 70_000 })
  await expect(card).toHaveClass(/late/, { timeout: 70_000 })
  await expect(manager.getByTestId('attention-task')).toContainText('Ravi has not answered')
  const take = asha.getByTestId('grab-list').getByTestId('task-take')
  await expect(take).toBeEnabled()
  await take.click()
  await expect(asha.getByTestId('now-list').getByTestId('task-done')).toBeVisible()
  await expect(ravi.getByTestId('now-list').getByTestId('task-call')).toHaveCount(0)
})
```

Run: `cd frontend/e2e && npm test`
Expected: `17 passed`.

Run: `cd frontend/e2e && npm run test:slow`
Expected: `1 passed` after about two and a half minutes. **Unverified:** neither file has been run. The slow test is the only automated proof of "amber at 60 seconds, red at 120, and only then may another waiter take it" in a browser; the API side is `test_an_unanswered_call_can_be_taken_over_after_the_escalation_time_and_not_before`.

- [ ] **Step 7: Manual checks**

At 360 × 640: the table grid has two columns; from 768 px it has more. Each tile state has its own colour and the state is also written out (colour is never the only signal). Settings → "Starting a table": choose "Confirm the first order", save; scan a table in a private window and order: the Floor shows the tile as "Waiting for confirmation" and a row under "Needs attention"; "Review" opens the sheet with Accept and "Not our guest".

- [ ] **Step 8: Commit**

```bash
git add frontend/src/staff/FloorView.tsx frontend/src/staff/GateSetting.tsx frontend/src/staff/floor.css frontend/src/StaffApp.tsx frontend/e2e/specs/04-floor.spec.ts frontend/e2e/specs/90-escalation.spec.ts
git commit -m "feat(staff): floor view for managers; the visit gate in Settings"
```

---

### Task 17: Order entry for staff

"Add order" on the table sheet opens the guest menu full screen under an "Ordering for T5" bar. The basket is in memory only, so two tables can never be mixed up.

**Files:**
- Create: `frontend/src/staff/StaffOrder.tsx`, `frontend/e2e/specs/05-staff-order.spec.ts`
- Modify: `frontend/src/staff/floor.css`, `frontend/src/StaffApp.tsx`

- [ ] **Step 1: `frontend/src/staff/StaffOrder.tsx`**

```tsx
import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { ArrowLeft, ShoppingBag } from 'lucide-react'
import { api, ApiError } from '../api'
import { CartSheet, ItemSheet, MenuList, addToCart, formatMoney, orderPayload } from '../MenuBrowser'
import type { CartLine, Config, Menu, MenuItem, Order, Variant } from '../types'
import type { FloorTable } from './types'

// A staff member enters an order for the guests at one table, with the same menu the guests see.
// The basket lives in memory only, never in localStorage: two tables cannot be mixed up.
export default function StaffOrder({ outletId, table, config, onClose, onPlaced }: {
  outletId: string; table: FloorTable; config: Config | null; onClose: () => void; onPlaced: (order: Order) => void
}) {
  const [menu, setMenu] = useState<Menu | null>(null)
  const [cart, setCart] = useState<CartLine[]>([])
  const [selected, setSelected] = useState<MenuItem | null>(null)
  const [cartOpen, setCartOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  // The same basket sent twice (a retry after a lost answer) must stay one order.
  const attempt = useRef<{ signature: string; key: string } | null>(null)

  useEffect(() => {
    let live = true
    api.menu(outletId).then(loaded => { if (live) setMenu(loaded) }).catch((failure: Error) => { if (live) setError(failure.message) })
    return () => { live = false }
  }, [outletId])

  function add(item: MenuItem, variant: Variant, optionIds: string[], notes: string, quantity: number) {
    setCart(current => addToCart(current, item, variant, optionIds, notes, quantity))
  }
  function changeQuantity(key: string, change: number) {
    setCart(current => current.map(line => line.key === key ? { ...line, quantity: Math.min(20, line.quantity + change) } : line).filter(line => line.quantity > 0))
  }
  function close() {
    if (!cart.length || window.confirm(`Leave without sending the order for ${table.label}?`)) onClose()
  }
  async function submit() {
    const payload = orderPayload(cart)
    const signature = JSON.stringify(payload)
    if (attempt.current?.signature !== signature) attempt.current = { signature, key: crypto.randomUUID() }
    setBusy(true); setError('')
    try {
      onPlaced(await api.post<Order>(`/api/v1/staff/tables/${table.id}/orders`, payload, attempt.current.key))
    } catch (failure) {
      const problem = failure as ApiError
      if (problem.status && problem.status < 500) attempt.current = null
      if (problem.code === 'PRICE_CHANGED' || problem.code === 'ITEM_UNAVAILABLE') {
        setCart([]); setCartOpen(false)
        setError('The menu has just changed. Please enter the order again.')
        api.menu(outletId).then(setMenu).catch(() => {})
      } else setError(problem.message)
    } finally { setBusy(false) }
  }

  const currency = config?.currency || 'INR'
  const theme = { '--brand': config?.primary_color || '#263b32', '--accent': config?.accent_color || '#d97a55' } as CSSProperties
  const count = cart.reduce((sum, line) => sum + line.quantity, 0)
  const subtotal = cart.reduce((sum, line) => sum + line.unitPrice * line.quantity, 0)
  return <div className="app staff-order" style={theme} role="dialog" aria-label={`Ordering for ${table.label}`} data-testid="staff-order">
    <header className="staff-order-bar">
      <button className="tap" onClick={close} aria-label="Back to the table"><ArrowLeft size={22} /></button>
      <strong>Ordering for {table.label}</strong>
      <button className="staff-order-basket" data-testid="staff-basket" disabled={!count} onClick={() => setCartOpen(true)}><ShoppingBag size={20} /> {count} · {formatMoney(subtotal, currency)}</button>
    </header>
    {error && !cartOpen && <p className="inline-error" role="alert">{error}</p>}
    <main className="main-shell">{menu ? <section className="menu-section"><MenuList menu={menu} currency={currency} onSelect={setSelected} /></section> : <p className="sf-hint">Loading the menu…</p>}</main>
    {selected && <ItemSheet key={selected.id} item={selected} currency={currency} onClose={() => setSelected(null)} onAdd={add} />}
    {cartOpen && <CartSheet cart={cart} currency={currency} orderingEnabled hasAccess demoMode={false} onClose={() => setCartOpen(false)} onQuantity={changeQuantity} onSubmit={() => void submit()} busy={busy} error={error} />}
  </div>
}
```

- [ ] **Step 2: Append to `frontend/src/staff/floor.css`**

The guest menu's "+" button is 29 px wide; here it is a primary control used one-handed, so it is given 48 px. The selector `.app.staff-order` is deliberate: `styles.css` is loaded after this file, and its `.app` rule would otherwise win.

```css

/* Staff order entry: the guest menu, full screen, above the portal and below its dialogs and toasts */
.app.staff-order{position:fixed;inset:0;z-index:55;overflow:auto;min-height:0}
.staff-order-bar{position:sticky;top:0;z-index:6;display:flex;align-items:center;justify-content:space-between;gap:12px;background:#263b32;color:#fff;padding:8px 12px;font-size:18px}
.staff-order-basket{min-height:48px;border:0;border-radius:12px;background:#fff;color:#263b32;font-size:16px;font-weight:800;padding:0 14px;display:inline-flex;align-items:center;gap:8px}
.staff-order-basket:disabled{opacity:.6}
.staff-order .main-shell{padding-top:14px}
.staff-order>.inline-error{margin:12px}
.staff-order .dish-bottom button{min-width:48px;min-height:48px}
.staff-order .sheet-close,.staff-order .quantity button{min-width:44px;min-height:44px}
```

- [ ] **Step 3: Edit `frontend/src/StaffApp.tsx`**

1. Find (occurs once):

```tsx
import KitchenView from './staff/KitchenView'
```

Replace with:

```tsx
import KitchenView from './staff/KitchenView'
import StaffOrder from './staff/StaffOrder'
```

2. Find (occurs once):

```tsx
  const [sheetTableId, setSheetTableId] = useState('')
```

Replace with:

```tsx
  const [sheetTableId, setSheetTableId] = useState('')
  const [orderTableId, setOrderTableId] = useState('')
```

3. Find (occurs once):

```tsx
  const sheetTable = tables.find(table => table.id === sheetTableId)
```

Replace with:

```tsx
  const sheetTable = tables.find(table => table.id === sheetTableId)
  const orderTable = tables.find(table => table.id === orderTableId)
```

4. Find (occurs once):

```tsx
act={act} onClose={() => setSheetTableId('')} onViewQr=
```

Replace with:

```tsx
act={act} onClose={() => setSheetTableId('')} onAddOrder={table => { setSheetTableId(''); setOrderTableId(table.id) }} onViewQr=
```

5. Find (occurs once):

```tsx
    {switchOutletOpen && <StaffModal title="Choose outlet"
```

Replace with:

```tsx
    {orderTable && <StaffOrder outletId={outletId} table={orderTable} config={config} onClose={() => setOrderTableId('')} onPlaced={order => { setOrderTableId(''); setNotice(`Order ${order.display_ref} is with the kitchen.`); void refresh(outletId, true) }} />}
    {switchOutletOpen && <StaffModal title="Choose outlet"
```

- [ ] **Step 4: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors.

- [ ] **Step 5: Browser tests**

`frontend/e2e/specs/05-staff-order.spec.ts`:

```ts
import { expect, test, type Page } from '@playwright/test'
import { PHONE, expectTapTarget, goOnDuty, guestPage, openView, problems, seedTenant, staffPage, tickets, type Tenant } from '../support/world'

let tenant: Tenant
let waiter: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  waiter = await staffPage(browser, tenant, 'waiter', PHONE)
  await goOnDuty(waiter, tenant, ['T1'])
  await openView(waiter, 'Waiter')
})
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

test('a waiter enters an order for a table from their phone and it reaches the kitchen and the guests', async ({ browser }) => {
  await waiter.locator('.waiter-chips button', { hasText: 'T1' }).click()
  await waiter.getByTestId('add-order').click()
  const entry = waiter.getByTestId('staff-order')
  await expect(entry.locator('.staff-order-bar')).toContainText('Ordering for T1')
  await expectTapTarget(entry.locator('.dish-card', { hasText: 'Veg Biryani' }).locator('.dish-bottom button'))
  await entry.locator('.dish-card', { hasText: 'Veg Biryani' }).locator('.dish-bottom button').click()
  await entry.locator('.item-sheet textarea').fill('Less spicy')
  await entry.locator('.item-sheet .sheet-action .primary-button').click()
  await expectTapTarget(entry.getByTestId('staff-basket'))
  await entry.getByTestId('staff-basket').click()
  await entry.locator('.cart-sheet .checkout-button').click()
  await expect(waiter.getByTestId('staff-order')).toHaveCount(0)
  await expect(waiter.locator('.staff-toast.success')).toContainText('Order T1-1-1 is with the kitchen.')

  const kitchen = await staffPage(browser, tenant, 'kitchen')
  await openView(kitchen, 'Kitchen')
  await expect(tickets(kitchen)).toContainText('Veg Biryani')
  await expect(tickets(kitchen)).toContainText('Staff order')
  await expect(tickets(kitchen)).toContainText('Less spicy')

  const guest = await guestPage(browser, tenant, 'T1')
  const view = await (await guest.request.get('/api/v1/table')).json()
  expect(view.orders.map((order: { source: string; placed_from_this_phone: boolean }) => [order.source, order.placed_from_this_phone])).toEqual([['STAFF', false]])
})

test('leaving with an unsent basket asks first, and nothing is kept for the next table', async () => {
  await waiter.locator('.waiter-chips button', { hasText: 'T1' }).click()
  await waiter.getByTestId('add-order').click()
  const entry = waiter.getByTestId('staff-order')
  await entry.locator('.dish-card', { hasText: 'Lime Soda' }).locator('.dish-bottom button').click()
  await entry.locator('.item-sheet .sheet-action .primary-button').click()
  await expect(entry.getByTestId('staff-basket')).toContainText('1 ·')
  waiter.once('dialog', dialog => void dialog.accept())
  await entry.getByRole('button', { name: 'Back to the table' }).click()
  await expect(waiter.getByTestId('staff-order')).toHaveCount(0)
  await waiter.locator('.waiter-chips button', { hasText: 'T1' }).click()
  await waiter.getByTestId('add-order').click()
  await expect(waiter.getByTestId('staff-basket')).toBeDisabled()   // a new, empty basket
  await waiter.getByRole('button', { name: 'Back to the table' }).click()
})
```

Run: `cd frontend/e2e && npm test`
Expected: `19 passed`. **Unverified:** not run.

- [ ] **Step 6: Manual checks**

On a phone: the bar stays at the top while the menu scrolls; the item sheet and the basket sheet open above the menu and below any toast; "Place order" sends once even when tapped twice (the second tap is disabled while the first is in flight, and a retry reuses the same idempotency key). Pause guest ordering on the Floor: a guest's basket says "Ordering paused", and a staff order still goes through.

- [ ] **Step 7: Commit**

```bash
git add frontend/src/staff/StaffOrder.tsx frontend/src/staff/floor.css frontend/src/StaffApp.tsx frontend/e2e/specs/05-staff-order.spec.ts
git commit -m "feat(staff): enter an order for a table from the table sheet"
```

---

### Task 18: The portal follows the person's roles

Until now every signed-in person saw every section. From this task the navigation offers only the views of the roles held at the outlet, the view is in the address bar, the phone's bottom bar never holds more than five buttons, and an account with no restaurant sees one clear screen. Hiding a view is presentation only: every route already enforces its roles.

| Roles held at the outlet | Views offered | Lands on |
|---|---|---|
| `KITCHEN` | Kitchen, Account | Kitchen |
| `WAITER` | Waiter, Account | Waiter |
| `CASHIER` | Tables, Account | Tables |
| `OWNER`, `MANAGER` | Floor, Kitchen, Waiter, Tables, Menu, Settings, Team | Floor |

Several roles give the union. Account (own password, sessions, sign-out) is offered to everyone because it holds the only sign-out on a phone; for owners and managers it is labelled "Team".

**The no-role state.** A member who has been deactivated can still sign in (the account is active; the membership is not) and until now landed on an empty portal with full navigation. `GET /staff/outlets` returns an empty list for such an account; the shell then renders `NoAccess` and nothing else.

**Files:**
- Create: `frontend/src/staff/roles.ts`, `frontend/src/staff/NoAccess.tsx`, `frontend/e2e/specs/06-roles.spec.ts`
- Modify: `frontend/src/staff/floor.css`, `frontend/src/StaffApp.tsx`

- [ ] **Step 1: `frontend/src/staff/roles.ts`**

```ts
import type { View } from './types'

// Which screens a person is offered, from the roles they hold at the outlet. This is presentation
// only: every API route checks roles itself.
export const VIEW_LABEL: Record<View, string> = {
  floor: 'Floor', kitchen: 'Kitchen', waiter: 'Waiter', tables: 'Tables', menu: 'Menu', settings: 'Settings', account: 'Account',
}
const NAV_ORDER: View[] = ['floor', 'kitchen', 'waiter', 'tables', 'menu', 'settings', 'account']
// Where a person lands: the first of these they are offered.
const LANDING_ORDER: View[] = ['floor', 'waiter', 'kitchen', 'tables', 'account']

export function viewsFor(roles: string[]): View[] {
  const offered = new Set<View>(['account'])  // own password, sessions and sign-out: everyone
  if (roles.includes('OWNER') || roles.includes('MANAGER')) NAV_ORDER.forEach(view => offered.add(view))
  if (roles.includes('KITCHEN')) offered.add('kitchen')
  if (roles.includes('WAITER')) offered.add('waiter')
  if (roles.includes('CASHIER')) offered.add('tables')
  return NAV_ORDER.filter(view => offered.has(view))
}

export const landingView = (views: View[]): View => LANDING_ORDER.find(view => views.includes(view)) || 'account'

const isView = (name: string | null): name is View => !!name && (NAV_ORDER as string[]).includes(name)

// /staff/kitchen -> 'kitchen'; /staff or anything unknown -> null
export function viewFromPath(pathname: string): View | null {
  const name = pathname.replace(/^\/staff\/?/, '').split('/')[0]
  return isView(name) ? name : null
}
export const pathOfView = (view: View) => `/staff/${view}`

const storageKey = (outletId: string) => `dinebridge:staff-view:${outletId}`
export function rememberView(outletId: string, view: View) {
  try { localStorage.setItem(storageKey(outletId), view) } catch { /* private browsing: not remembered */ }
}
function rememberedView(outletId: string): View | null {
  try { const stored = localStorage.getItem(storageKey(outletId)); return isView(stored) ? stored : null } catch { return null }
}

// The view to show: the one in the address bar if this person may see it, otherwise the one they
// last used at this outlet, otherwise their landing view.
export function resolveView(views: View[], wanted: View | null, outletId: string): View {
  if (wanted && views.includes(wanted)) return wanted
  const last = rememberedView(outletId)
  return last && views.includes(last) ? last : landingView(views)
}

// The phone's bottom bar shows at most five buttons: with more views, four and "More".
export function splitForBar<T>(entries: T[]): { bar: T[]; more: T[] } {
  return entries.length > 5 ? { bar: entries.slice(0, 4), more: entries.slice(4) } : { bar: entries, more: [] }
}
```

- [ ] **Step 2: `frontend/src/staff/NoAccess.tsx`**

```tsx
import { UtensilsCrossed } from 'lucide-react'
import type { StaffUser } from './types'

// Signed in, but active at no restaurant (removed from the team, or never added). Nothing else of
// the portal is shown: no navigation, no empty screens.
export default function NoAccess({ user, onSignOut }: { user: StaffUser; onSignOut: () => void }) {
  return <div className="staff-no-access" data-testid="no-access">
    <div>
      <UtensilsCrossed size={30} />
      <h1>No restaurant access</h1>
      <p><strong>{user.email}</strong> is signed in, but this account is not active at any restaurant. Ask your owner or manager to add you to the team again.</p>
      <button className="staff-primary sf-wide" data-testid="no-access-sign-out" onClick={onSignOut}>Sign out</button>
    </div>
  </div>
}
```

- [ ] **Step 3: Append to `frontend/src/staff/floor.css`**

```css

/* Role switcher on phones, and the screen for an account with no restaurant */
.staff-more{position:fixed;left:8px;right:8px;bottom:calc(73px + env(safe-area-inset-bottom));z-index:21;display:grid;gap:6px;background:#fffefa;border:1px solid #e1e8df;border-radius:16px;padding:8px;box-shadow:0 14px 38px #1b352333}
.staff-more button{min-height:52px;display:flex;align-items:center;gap:12px;padding:0 14px;border:0;border-radius:12px;background:none;color:#263b32;font-size:16px;font-weight:700;text-align:left}
.staff-more button.active{background:#e8f0e7}
.staff-no-access{min-height:100vh;display:grid;place-items:center;padding:24px;background:#f5f6f2;font-family:'DM Sans',sans-serif;color:#263b32}
.staff-no-access>div{max-width:420px;display:grid;gap:14px;justify-items:start;background:#fffefa;border:1px solid #e6ebe2;border-radius:18px;padding:28px}
.staff-no-access h1{font-family:'Fraunces',serif;font-size:28px;margin:0}
.staff-no-access p{font-size:16px;line-height:1.5;margin:0;overflow-wrap:anywhere}
```

- [ ] **Step 4: Edit `frontend/src/StaffApp.tsx`**

`section` is now what the address bar or the last choice asked for; `shown` is what is rendered, and it is never a view the person is not offered. The new-order sound is the kitchen's: accounts that are not offered the Kitchen view no longer hear it.

1. Find (occurs once):

```tsx
LogOut, Menu as MenuIcon, RefreshCw,
```

Replace with:

```tsx
LogOut, Menu as MenuIcon, MoreHorizontal, RefreshCw,
```

2. Find (occurs once):

```tsx
import KitchenView from './staff/KitchenView'
```

Replace with:

```tsx
import KitchenView from './staff/KitchenView'
import NoAccess from './staff/NoAccess'
import { VIEW_LABEL, landingView, pathOfView, rememberView, resolveView, splitForBar, viewFromPath, viewsFor } from './staff/roles'
```

3. Find (occurs once):

```tsx
import type { Act, FloorTable, Outlet, QueueLine, StaffUser, Tasks } from './staff/types'
```

Replace with:

```tsx
import type { Act, FloorTable, Outlet, QueueLine, StaffUser, Tasks, View } from './staff/types'
```

4. Delete the whole line that starts with:

```tsx
type Section = 'floor' | 'kitchen' | 'waiter' |
```

5. Find (occurs once):

```tsx
  const [section, setSection] = useState<Section>('floor')
```

Replace with:

```tsx
  const [section, setSectionState] = useState<View>(() => viewFromPath(window.location.pathname) || 'floor')
  const [moreOpen, setMoreOpen] = useState(false)
```

6. Find (occurs once):

```tsx
  const canBill = !!outlet?.roles.some(role => role === 'OWNER' || role === 'MANAGER' || role === 'CASHIER')
```

Replace with:

```tsx
  const canBill = !!outlet?.roles.some(role => role === 'OWNER' || role === 'MANAGER' || role === 'CASHIER')
  // The views this person is offered here, and the one on screen: never one they are not offered,
  // whatever the address bar says.
  const roleKey = outlet?.roles.join(',') || ''
  const views = viewsFor(outlet?.roles || [])
  const shown = views.includes(section) ? section : landingView(views)
  const hearsKitchen = views.includes('kitchen')
```

7. Find (occurs once):

```tsx
  useEffect(() => { document.title = 'DineBridge · Staff Portal' }, [])
```

Replace with:

```tsx
  useEffect(() => { document.title = 'DineBridge · Staff Portal' }, [])
  useEffect(() => {
    // After sign-in, an outlet switch, a role change, or Back / Forward: settle on a view this
    // person may see and make the address bar say so.
    if (!outlet) return
    const settle = () => {
      const view = resolveView(viewsFor(outlet.roles), viewFromPath(window.location.pathname), outlet.id)
      setSectionState(view); setMoreOpen(false)
      if (window.location.pathname !== pathOfView(view)) window.history.replaceState(null, '', pathOfView(view))
    }
    settle()
    window.addEventListener('popstate', settle)
    return () => window.removeEventListener('popstate', settle)
  }, [outlet?.id, roleKey])
```

8. Find (occurs once):

```tsx
unseen > before.count && Date.now() > streamAlertUntil.current) kitchenAlert.play()
```

Replace with:

```tsx
unseen > before.count && Date.now() > streamAlertUntil.current && hearsKitchen) kitchenAlert.play()
```

9. Find (occurs once):

```tsx
    if (event.type === 'order.placed') { kitchenAlert.play(); streamAlertUntil.current = Date.now() + 5000 }
```

Replace with:

```tsx
    // The new-order sound is the kitchen's: a waiter-only or cashier-only account does not hear it.
    if (event.type === 'order.placed' && hearsKitchen) { kitchenAlert.play(); streamAlertUntil.current = Date.now() + 5000 }
```

10. Find (occurs once):

```tsx
  async function openTable(table: Table) {
```

Replace with:

```tsx
  function setSection(view: View) {
    setSectionState(view); setMoreOpen(false)
    if (outletId) rememberView(outletId, view)
    if (window.location.pathname !== pathOfView(view)) window.history.pushState(null, '', pathOfView(view))
  }
  async function openTable(table: Table) {
```

11. Find (occurs once):

```tsx
  if (!user) return <StaffLogin onLogin={() => void bootstrap()} />
```

Replace with:

```tsx
  if (!user) return <StaffLogin onLogin={() => void bootstrap()} />
  if (!outlets.length) return <NoAccess user={user} onSignOut={() => void logout()} />
```

12. Find (occurs once):

```tsx
  const nav: { id: Section; label: string; icon: typeof Store }[] = [
    { id: 'floor', label: 'Floor', icon: Store }, { id: 'kitchen', label: 'Kitchen', icon: ChefHat }, { id: 'waiter', label: 'Waiter', icon: ConciergeBell },
    { id: 'tables', label: 'Tables', icon: ClipboardList }, { id: 'menu', label: 'Menu', icon: MenuIcon },
    { id: 'settings', label: 'Settings', icon: Settings2 }, { id: 'account', label: canManage ? 'Team' : 'Account', icon: Users },
  ]
```

Replace with:

```tsx
  const icons: Record<View, typeof Store> = { floor: Store, kitchen: ChefHat, waiter: ConciergeBell, tables: ClipboardList, menu: MenuIcon, settings: Settings2, account: Users }
  const nav = views.map(view => ({ id: view, label: view === 'account' && canManage ? 'Team' : VIEW_LABEL[view], icon: icons[view] }))
  const { bar, more } = splitForBar(nav)
```

13. Find (occurs 7 times; replace every one):

```tsx
section === '
```

Replace with:

```tsx
shown === '
```

14. Find (occurs once):

```tsx
<button key={entry.id} className={section === entry.id ? 'active' : ''} onClick={() => setSection(entry.id)}><entry.icon size={18} />
```

Replace with:

```tsx
<button key={entry.id} data-testid={`nav-${entry.id}`} className={shown === entry.id ? 'active' : ''} onClick={() => setSection(entry.id)}><entry.icon size={18} />
```

15. Find (occurs once):

```tsx
<h1>{nav.find(entry => entry.id === section)?.label}</h1>
```

Replace with:

```tsx
<h1>{nav.find(entry => entry.id === shown)?.label}</h1>
```

16. Replace the **whole line** (it is one very long line) that starts with:

```tsx
<nav className="staff-mobile-nav">{nav.map(entry =>
```

with:

```tsx
<nav className="staff-mobile-nav" data-testid="bottom-bar">{bar.map(entry => <button key={entry.id} data-testid={`bar-${entry.id}`} className={shown === entry.id ? 'active' : ''} onClick={() => setSection(entry.id)}><entry.icon size={19} /><span>{entry.label}</span></button>)}{more.length > 0 && <button data-testid="bar-more" className={more.some(entry => entry.id === shown) ? 'active' : ''} aria-expanded={moreOpen} onClick={() => setMoreOpen(!moreOpen)}><MoreHorizontal size={19} /><span>More</span></button>}</nav>
{moreOpen && <div className="staff-more" data-testid="more-menu">{more.map(entry => <button key={entry.id} className={shown === entry.id ? 'active' : ''} onClick={() => setSection(entry.id)}><entry.icon size={20} />{entry.label}</button>)}</div>}
```

- [ ] **Step 5: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors.

- [ ] **Step 6: Browser tests**

`frontend/e2e/specs/06-roles.spec.ts`. This file signs in five different people; it is the reason the suite runs on one worker.

```ts
import { expect, test } from '@playwright/test'
import { PHONE, call, newContext, openView, problems, seedTenant, staffPage, tableOf, type Tenant } from '../support/world'

let tenant: Tenant
test.beforeAll(() => { tenant = seedTenant() })
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

const navLabels = (page: import('@playwright/test').Page) => page.locator('.staff-sidebar nav button span').allTextContents()

test('a kitchen account lands on the kitchen display and cannot reach the floor or waiter views or their routes', async ({ browser }) => {
  const kitchen = await staffPage(browser, tenant, 'kitchen')
  await expect(kitchen).toHaveURL(/\/staff\/kitchen$/)
  await expect(kitchen.getByTestId('kitchen-view')).toBeVisible()
  expect(await navLabels(kitchen)).toEqual(['Kitchen', 'Account'])
  for (const view of ['floor', 'waiter', 'tables', 'settings']) {
    await kitchen.goto(`/staff/${view}`)
    await expect(kitchen).toHaveURL(/\/staff\/kitchen$/)
    await expect(kitchen.getByTestId('kitchen-view')).toBeVisible()
  }
  expect((await call(kitchen, 'POST', `/api/v1/staff/tables/${tableOf(tenant, 'T1').id}/open`)).status()).toBe(403)
  expect((await call(kitchen, 'PUT', `/api/v1/staff/outlets/${tenant.outlet_id}/duty`, { on_duty: true })).status()).toBe(403)
})

test('a waiter lands on the waiter view and a cashier on the billing tables', async ({ browser }) => {
  const waiter = await staffPage(browser, tenant, 'waiter', PHONE)
  await expect(waiter).toHaveURL(/\/staff\/waiter$/)
  await expect(waiter.getByTestId('waiter-view')).toBeVisible()
  await expect(waiter.getByTestId('bottom-bar').locator('button')).toHaveText(['Waiter', 'Account'])
  const cashier = await staffPage(browser, tenant, 'cashier')
  await expect(cashier).toHaveURL(/\/staff\/tables$/)
  expect(await navLabels(cashier)).toEqual(['Tables', 'Account'])
  await expect(cashier.locator('.table-grid')).toBeVisible()
})

test('a manager lands on the floor, switches between every view, and the choice survives a reload', async ({ browser }) => {
  const manager = await staffPage(browser, tenant, 'manager')
  await expect(manager).toHaveURL(/\/staff\/floor$/)
  expect(await navLabels(manager)).toEqual(['Floor', 'Kitchen', 'Waiter', 'Tables', 'Menu', 'Settings', 'Team'])
  await openView(manager, 'Kitchen')
  await expect(manager).toHaveURL(/\/staff\/kitchen$/)
  await manager.goBack()
  await expect(manager.getByTestId('floor-view')).toBeVisible()
  await openView(manager, 'Waiter')
  await manager.goto('/staff')                     // no view in the address: the last one used here
  await expect(manager).toHaveURL(/\/staff\/waiter$/)

  await manager.setViewportSize(PHONE)             // five buttons at most: four views and More
  await expect(manager.getByTestId('bottom-bar').locator('button')).toHaveText(['Floor', 'Kitchen', 'Waiter', 'Tables', 'More'])
  await manager.getByTestId('bar-more').click()
  await expect(manager.getByTestId('more-menu').locator('button')).toHaveText(['Menu', 'Settings', 'Team'])
  await manager.getByTestId('more-menu').getByText('Team').click()
  await expect(manager).toHaveURL(/\/staff\/account$/)
  const bar = await manager.getByTestId('bar-more').boundingBox()
  expect(Math.min(bar!.width, bar!.height)).toBeGreaterThanOrEqual(44)
})

test('someone removed from the team can sign in but sees only that they have no access, and can sign out', async ({ browser }) => {
  const page = await (await newContext(browser, PHONE)).newPage()
  await page.goto('/staff')
  await page.fill('.staff-login-form input[type=email]', tenant.staff.former.email)
  await page.fill('.staff-login-form input[type=password]', tenant.password)
  await page.click('.staff-login-form button.staff-primary')
  await expect(page.getByTestId('no-access')).toContainText('No restaurant access')
  await expect(page.getByTestId('no-access')).toContainText(tenant.staff.former.email)
  await expect(page.locator('.staff-sidebar, .staff-mobile-nav, .staff-topbar')).toHaveCount(0)
  const signOut = await page.getByTestId('no-access-sign-out').boundingBox()
  expect(signOut!.height).toBeGreaterThanOrEqual(44)
  await page.getByTestId('no-access-sign-out').click()
  await expect(page.locator('.staff-login-form')).toBeVisible()
})
```

Run: `cd frontend/e2e && npm test`
Expected: `23 passed`. **Unverified:** not run. Specs 02 to 05 open views through `openView`, which reads whichever navigation is on screen, so they need no change; if one of them fails here, the view it opens is no longer offered to the role it signs in as, which would be a bug in `viewsFor`.

- [ ] **Step 7: Manual checks**

Production serves `index.html` for every path under `/staff/` already (`vercel.json` rewrites everything; the Caddyfile uses `try_files`), so a reload on `/staff/kitchen` works: check it on the Vite server and, before release, behind Caddy. Switch outlet as a person who is a manager at one outlet and a waiter at another: the navigation changes and the view falls back to one that is offered. Deactivate a signed-in waiter from the Team screen: within seconds their screen returns to sign-in (their sessions are revoked); signing in again shows "No restaurant access".

- [ ] **Step 8: Commit**

```bash
git add frontend/src/staff/roles.ts frontend/src/staff/NoAccess.tsx frontend/src/staff/floor.css frontend/src/StaffApp.tsx frontend/e2e/specs/06-roles.spec.ts
git commit -m "feat(staff): navigation by role, views in the address bar, a screen for accounts without access"
```

---

### Task 19: The guest app: call with one tap, see the whole table

**Files:**
- Create: `frontend/src/CallWaiter.tsx`, `frontend/src/TableOrders.tsx`, `frontend/src/guest-table.css`, `frontend/e2e/specs/07-guest-table.spec.ts`
- Modify: `frontend/src/App.tsx`, `frontend/src/MenuBrowser.tsx`

- [ ] **Step 1: `frontend/src/CallWaiter.tsx`**

The button sits in the header on every tab. The first tap sends the call; the reasons are offered afterwards and merged into the same call. The sentence "A team member is on their way" is gone: the pill says who is coming only once that waiter has answered.

```tsx
import { useState } from 'react'
import { BellRing, X } from 'lucide-react'
import type { GuestRequest } from './types'
import './guest-table.css'

const CHIPS: { reason: string; label: string }[] = [
  { reason: 'WATER', label: 'Water' }, { reason: 'CUTLERY', label: 'Cutlery' }, { reason: 'OTHER', label: 'Something else' },
]

// The guest's one-tap call, in the header on every tab. The first tap sends the call at once;
// what it is about is offered afterwards and added to the same call. What the pill says comes
// from the table snapshot: a name appears only once that waiter has tapped "On my way".
export default function CallWaiter({ request, sending, disabled, onCall, onBill }: {
  request: GuestRequest | null; sending: boolean; disabled: boolean
  onCall: (reasons?: string[], note?: string) => Promise<boolean>; onBill: () => void
}) {
  const [open, setOpen] = useState(false)
  const [note, setNote] = useState('')
  if (!request) {
    return <button className="call-waiter" data-testid="call-waiter" disabled={disabled || sending}
      onClick={() => void onCall().then(sent => { if (sent) setOpen(true) })}><BellRing size={17} />{sending ? 'Calling…' : 'Call waiter'}</button>
  }
  const answered = request.status === 'ACKNOWLEDGED'
  return <>
    <button className={`call-waiter pill ${answered ? 'answered' : ''}`} data-testid="call-status" onClick={() => setOpen(true)}>
      <BellRing size={17} />{answered ? `${request.acknowledged_name || 'Your waiter'} is on the way` : sending ? 'Calling…' : 'We\'ve told the team'}
    </button>
    {open && <div className="sheet-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) setOpen(false) }}>
      <section className="sheet call-sheet" role="dialog" aria-modal="true" aria-label="Your call" data-testid="call-sheet">
        <div className="sheet-handle" />
        <button className="sheet-close" onClick={() => setOpen(false)} aria-label="Close"><X size={20} /></button>
        <div className="sheet-body">
          <span className="eyebrow">{answered ? 'ON THE WAY' : 'THE TEAM KNOWS'}</span>
          <h2>{answered ? `${request.acknowledged_name || 'Your waiter'} is coming to your table` : 'Someone will be with you shortly'}</h2>
          <p className="detail-description">Want to tell us what it is about? It helps us bring the right thing.</p>
          <div className="call-chips">
            {CHIPS.map(chip => <button key={chip.reason} className={request.reasons.includes(chip.reason) ? 'selected' : ''} disabled={sending || request.reasons.includes(chip.reason)} onClick={() => void onCall([chip.reason])}>{chip.label}</button>)}
            <button disabled={sending} onClick={() => { setOpen(false); onBill() }}>Bill</button>
          </div>
          {request.note ? <p className="call-note">“{request.note}”</p> : <>
            <label className="notes-label" htmlFor="call-note">Anything else?</label>
            <textarea id="call-note" maxLength={120} value={note} onChange={event => setNote(event.target.value)} placeholder="A short note for the team" />
            <button className="secondary-button" disabled={sending || !note.trim()} onClick={() => void onCall([], note.trim())}>Add note</button>
          </>}
        </div>
      </section>
    </div>}
  </>
}
```

- [ ] **Step 2: `frontend/src/TableOrders.tsx`**

```tsx
import { ArrowLeft, Menu as MenuIcon, ShoppingBag, UtensilsCrossed } from 'lucide-react'
import { formatMoney } from './MenuBrowser'
import type { Order, TableView } from './types'
import './guest-table.css'

function readyLabel(order: Order) {
  // Only while something is still being made; a finished order keeps its normal heading.
  if (!order.expected_ready_at || order.lines.every(line => line.queued_qty + line.preparing_qty === 0)) return ''
  return `Ready around ${new Date(order.expected_ready_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`
}

function statusOf(order: Order) {
  if (order.held) return 'Waiting'
  if (order.lines.every(line => line.served_qty + line.cancelled_qty === line.quantity)) return 'Completed'
  if (order.lines.some(line => line.ready_qty > 0)) return 'Ready soon'
  return order.lines.some(line => line.preparing_qty > 0) ? 'Being prepared' : 'Received'
}

// "Your table": every order of the table's visit, whichever phone or team member placed it.
// A table is one bill, so everyone at it sees everything ordered at it, notes included.
export default function TableOrders({ view, currency, loading, error, message, canCall, onBack, onCall, onBill }: {
  view: TableView | null; currency: string; loading: boolean; error: string; message: string; canCall: boolean
  onBack: () => void; onCall: () => void; onBill: () => void
}) {
  const orders = view?.orders || []
  const pending = view?.visit?.status === 'PENDING'
  return <section className="orders-page" data-testid="table-orders">
    <button className="back-link" onClick={onBack}><ArrowLeft size={18} /> Back to menu</button>
    <span className="eyebrow">{view?.table_label ? `TABLE ${view.table_label}` : 'YOUR TABLE'}</span><h1>Your table</h1>
    <p className="orders-intro">Everything ordered at this table, from any phone. This page updates on its own.</p>
    {pending && <div className="notice" data-testid="pending-banner"><UtensilsCrossed size={18} /><span>Waiting for the team to confirm your table. Your order goes to the kitchen as soon as they do.</span></div>}
    {loading && !orders.length && <div className="orders-loading">Loading your table…</div>}
    {error && <p className="inline-error">{error}</p>}
    {!orders.length && !loading && <div className="orders-empty"><ShoppingBag size={38} strokeWidth={1.3} /><h3>No orders yet</h3><p>Whatever your table orders will appear here.</p><button className="secondary-button" onClick={onBack}>Explore the menu</button></div>}
    {orders.map(order => <article className="order-card" key={order.id} data-testid="order-card">
      <div className="order-card-head"><div>
        <span className="eyebrow">ORDER {order.display_ref || order.id.slice(0, 8)}</span>
        <h3>{order.held ? 'Waiting for the team' : readyLabel(order) || 'Made with care'}</h3>
        <span className="order-tags">{order.placed_from_this_phone && <b data-testid="tag-this-phone">From this phone</b>}{order.source === 'STAFF' && <b data-testid="tag-team">Added by the team</b>}</span>
      </div><span className="order-status">{statusOf(order)}</span></div>
      {order.lines.map(line => <div className="order-item" key={line.id}><span>{line.quantity} × {line.item_name}{line.notes ? <small> · “{line.notes}”</small> : null}</span><span>{formatMoney((line.base_unit_paise + line.modifier_unit_paise) * line.quantity, currency)}</span></div>)}
      <div className="order-total"><span>Total</span><strong>{formatMoney(order.subtotal_paise, currency)}</strong></div>
    </article>)}
    {!!orders.length && <div className="order-total table-total" data-testid="table-subtotal"><span>Table subtotal</span><strong>{formatMoney(view?.table_subtotal_paise || 0, currency)}</strong></div>}
    {!!orders.length && <p className="bill-note">Taxes and any service charges are handled by the restaurant at billing.</p>}
    <div className="order-actions"><button disabled={!canCall} onClick={onCall}><UtensilsCrossed size={17} /> Call a waiter</button>{!!orders.length && !pending && <button disabled={!canCall} onClick={onBill}><MenuIcon size={17} /> Ask for the bill</button>}</div>
    {message && <p className="service-message" role="status">{message}</p>}
  </section>
}
```

- [ ] **Step 3: `frontend/src/guest-table.css`**

```css
/* The guest's call button and status pill, the call sheet, and the table-wide order list. */
.call-waiter{min-height:44px;display:inline-flex;align-items:center;gap:7px;border:1px solid var(--brand);background:var(--brand);color:#fff;border-radius:100px;padding:0 14px;font:inherit;font-size:13px;font-weight:700;white-space:nowrap}
.call-waiter:disabled{opacity:.6}
.call-waiter.pill{background:#fff2e7;border-color:#f5d8bd;color:#975f42}
.call-waiter.pill.answered{background:#e9f0e8;border-color:#ccdfcb;color:#3f6b44}
.call-sheet .sheet-body{padding-top:48px}
.call-chips{display:flex;flex-wrap:wrap;gap:10px;margin:16px 0}
.call-chips button{min-height:44px;padding:0 16px;border:1px solid #d9e2d7;border-radius:100px;background:#fffefa;color:var(--brand);font:inherit;font-size:14px;font-weight:700}
.call-chips button.selected{background:var(--brand);color:#fff;border-color:var(--brand);opacity:1}
.call-note{background:#f3f1eb;border-radius:10px;padding:12px 14px;font-size:14px}
.order-tags{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}
.order-tags b{font-size:11px;font-weight:700;border-radius:100px;padding:3px 9px;background:#f3f1eb;color:#526159}
.order-item small{color:#7b867d}
.order-total.table-total{margin-top:18px;padding-top:16px;border-top:2px solid #e3e6dc;font-size:16px}
@media(max-width:600px){
  .call-waiter{padding:0 11px;font-size:12px}
  .call-waiter.pill{max-width:46vw;overflow:hidden;text-overflow:ellipsis}
}
```

- [ ] **Step 4: Edit `frontend/src/MenuBrowser.tsx`**

1. Find (occurs once):

```tsx
busy, error, hasAccess, demoMode }: { cart: CartLine[];
```

Replace with:

```tsx
busy, error, hasAccess, demoMode, submitLabel }: { cart: CartLine[];
```

2. Find (occurs once):

```tsx
hasAccess: boolean; demoMode: boolean }) {
```

Replace with:

```tsx
hasAccess: boolean; demoMode: boolean; submitLabel?: string }) {
```

3. Find (occurs once):

```tsx
!orderingEnabled ? 'Ordering paused' : 'Place order'}
```

Replace with:

```tsx
!orderingEnabled ? 'Ordering paused' : submitLabel || 'Place order'}
```

4. Find (occurs once):

```tsx
placeholder="Let us know how you like it..."
```

Replace with:

```tsx
placeholder="Visible to your table and the kitchen"
```

- [ ] **Step 5: Edit `frontend/src/App.tsx`**

The app now keeps one snapshot, `GET /api/v1/table`, and refetches it on every visit event, every 15 seconds while the table has no visit or the stream is down, and once a minute otherwise. The stream is reopened when a visit appears (`restartKey` is the visit ID), because the server reads the table's visit once per stream.

1. Find (occurs once):

```tsx
import { ArrowLeft, ArrowRight, Clock3, Coffee, Heart, Leaf, MapPin, Menu as MenuIcon, ShoppingBag, Sparkles, UtensilsCrossed } from 'lucide-react'
```

Replace with:

```tsx
import { ArrowRight, Clock3, Coffee, Heart, Leaf, MapPin, ShoppingBag, Sparkles, UtensilsCrossed } from 'lucide-react'
```

2. Find (occurs once):

```tsx
import type { CartLine, Config, Menu, MenuItem, Order, Variant } from './types'
```

Replace with:

```tsx
import type { CartLine, Config, Menu, MenuItem, TableView, Variant } from './types'
import CallWaiter from './CallWaiter'
import TableOrders from './TableOrders'
```

3. Delete (occurs once):

```tsx
function readyLabel(order: Order) {
  // Only while something is still being made; a finished order keeps its normal heading.
  if (!order.expected_ready_at || order.lines.every(line => line.queued_qty + line.preparing_qty === 0)) return ''
  return `Ready around ${new Date(order.expected_ready_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`
}
```

4. Find (occurs once):

```tsx
  const [orders, setOrders] = useState<Order[]>([])
```

Replace with:

```tsx
  // The one snapshot of this table: its visit, every order of it, and its calls.
  const [tableView, setTableView] = useState<TableView | null>(null)
  const [calling, setCalling] = useState(false)
  const [accessEnded, setAccessEnded] = useState('')
  const lastVisitStatus = useRef('')
  // The table label the guest was last shown; a ref, because polls run from older renders.
  const knownLabel = useRef('')
```

5. Find (occurs once):

```tsx
  // restartKey: a browser that had not ordered is bound to no visit, so its stream carries only
  // menu changes. Reopening after the first order makes the server read the visit again.
  const streamStatus = useEventStream(hasAccess && !demo ? '/api/v1/events/stream' : null, onStreamEvent, { restartKey: orders.length ? 1 : 0, pauseWhenHidden: true })
```

Replace with:

```tsx
  // restartKey: the server reads the table's visit once, when the stream opens. While the table has
  // no visit the stream carries only menu changes, so it is reopened as soon as a visit appears.
  const visitId = tableView?.visit?.id || ''
  const streamStatus = useEventStream(hasAccess && !demo ? '/api/v1/events/stream' : null, onStreamEvent, { restartKey: visitId, pauseWhenHidden: true })
```

6. Find (occurs once):

```tsx
  useEffect(() => {
    if (activeTab !== 'orders' || demo || !hasAccess) return
    refreshOrders()
    const timer = window.setInterval(refreshOrders, streamLive ? 60000 : 15000)
    return () => window.clearInterval(timer)
  }, [activeTab, hasAccess, streamLive])
```

Replace with:

```tsx
  useEffect(() => {
    if (demo || !hasAccess) return
    void refreshTable()
    // Every 15 seconds until the table has a visit (another phone, or the team, may start it) and
    // whenever the stream is down; once a minute as a safety net while it is live.
    const timer = window.setInterval(() => void refreshTable(), streamLive && visitId ? 60000 : 15000)
    return () => window.clearInterval(timer)
  }, [hasAccess, streamLive, visitId])
```

7. Find (occurs once):

```tsx
  async function refreshOrders() {
    setOrderLoading(true)
    try { const result = await api.orders(); setOrders(result.orders); setOrderError('') }
    catch (error) { setOrderError((error as Error).message) }
    finally { setOrderLoading(false) }
  }
```

Replace with:

```tsx
  async function refreshTable() {
    setOrderLoading(true)
    try {
      const view = await api.table()
      // The party was moved: the table in the header changes without a new scan.
      if (knownLabel.current && view.table_label !== knownLabel.current) setServiceMessage(`You are now at ${view.table_label}.`)
      knownLabel.current = view.table_label
      setTableLabel(view.table_label); setTableView(view); setOrderError('')
      lastVisitStatus.current = view.visit?.status || ''
    } catch (error) {
      if ((error as ApiError).status === 401) {
        // The access ended: the bill was settled, or the team could not confirm the table.
        setAccessEnded(lastVisitStatus.current === 'PENDING'
          ? 'The team could not confirm this table. Please ask a team member, then scan the code again.'
          : 'This visit has ended. Scan the table code again to order.')
        setHasAccess(false); setTableView(null)
      } else setOrderError((error as Error).message)
    } finally { setOrderLoading(false) }
  }
```

8. Find (occurs once):

```tsx
    if (event.type !== 'menu.changed' && (activeTab === 'orders' || orders.length)) work.orders = true
```

Replace with:

```tsx
    if (event.type === 'visit.voided') lastVisitStatus.current = 'PENDING'
    if (event.type !== 'menu.changed') work.orders = true
```

9. Find (occurs once):

```tsx
      if (work.orders) void refreshOrders()
```

Replace with:

```tsx
      if (work.orders) void refreshTable()
```

10. Find (occurs once):

```tsx
      const order = await api.post<Order>('/api/v1/orders', payload, id)
      localStorage.removeItem(pendingKey)
      setCart([]); setCartOpen(false); setOrders(current => [order, ...current.filter(old => old.id !== order.id)]); setActiveTab('orders')
```

Replace with:

```tsx
      await api.post('/api/v1/orders', payload, id)
      localStorage.removeItem(pendingKey)
      setCart([]); setCartOpen(false); setActiveTab('orders')
      await refreshTable()
```

11. Find (occurs once):

```tsx
  async function requestService(kind: 'WAITER' | 'BILL') {
    setServiceMessage('Sending request…')
    try { await api.post('/api/v1/service-requests', { kind }); setServiceMessage(kind === 'WAITER' ? 'A team member is on their way.' : 'We have let the team know you are ready for the bill.') }
    catch (error) { setServiceMessage((error as Error).message) }
  }
```

Replace with:

```tsx
  // One tap calls the team. Nothing here says that someone is coming: the pill in the header says
  // so once a waiter has answered, from the table snapshot.
  async function callTeam(kind: 'WAITER' | 'BILL', reasons: string[] = [], note = '') {
    setCalling(true); setServiceMessage('')
    try {
      await api.post('/api/v1/service-requests', { kind, reasons, note })
      if (kind === 'BILL') setServiceMessage('We have let the team know you are ready for the bill.')
      await refreshTable()
      return true
    } catch (error) { setServiceMessage((error as Error).message); return false }
    finally { setCalling(false) }
  }
  // Under STAFF_OPENS the basket waits on the phone until the team has opened the table.
  async function askToOpen() {
    if (await callTeam('WAITER')) { setCartOpen(false); setServiceMessage('We have asked the team to open your table. Your basket is kept; order as soon as they have.') }
  }
```

12. Find (occurs once):

```tsx
  const cartCount = cart.reduce((sum, line) => sum + line.quantity, 0)
```

Replace with:

```tsx
  const cartCount = cart.reduce((sum, line) => sum + line.quantity, 0)
  const waiterCall = tableView?.requests.find(request => request.kind === 'WAITER') || null
  const mustAskFirst = tableView?.visit_gate === 'STAFF_OPENS' && tableView.visit?.status !== 'OPEN' && tableView.visit?.status !== 'CHECKOUT'
```

13. Find (occurs once):

```tsx
<button className="header-cart" onClick={() => setCartOpen(true)}
```

Replace with:

```tsx
{hasAccess && !demo && <CallWaiter request={waiterCall} sending={calling} disabled={!hasAccess} onCall={(reasons, note) => callTeam('WAITER', reasons, note)} onBill={() => void callTeam('BILL')} />}<button className="header-cart" onClick={() => setCartOpen(true)}
```

14. Find (occurs once):

```tsx
    <main className="main-shell">
```

Replace with:

```tsx
    <main className="main-shell">
      {accessEnded && <div className="notice" role="alert" data-testid="access-ended"><Clock3 size={18} /><span>{accessEnded}</span></div>}
```

15. Find (occurs once):

```tsx
<button onClick={() => requestService('WAITER')} disabled={!hasAccess || demo}>Call a waiter <ArrowRight size={17} /></button>
```

Replace with:

```tsx
<button onClick={() => void callTeam('WAITER')} disabled={!hasAccess || demo || calling || !!waiterCall}>{waiterCall ? 'The team knows' : 'Call a waiter'} <ArrowRight size={17} /></button>
```

16. Replace the **whole line** (it is one very long line) that starts with:

```tsx
</> : <section className="orders-page">
```

with:

```tsx
</> : <TableOrders view={tableView} currency={currency} loading={orderLoading} error={orderError} message={serviceMessage} canCall={hasAccess && !demo && !calling} onBack={() => setActiveTab('menu')} onCall={() => void callTeam('WAITER')} onBill={() => void callTeam('BILL')} />}
```

17. Find (occurs once):

```tsx
<Clock3 size={19} /><span>Orders</span>
```

Replace with:

```tsx
<Clock3 size={19} /><span>Our table</span>
```

18. Find (occurs once):

```tsx
onQuantity={changeQuantity} onSubmit={submitOrder} busy={submitBusy}
```

Replace with:

```tsx
onQuantity={changeQuantity} onSubmit={mustAskFirst ? () => void askToOpen() : submitOrder} submitLabel={mustAskFirst ? 'Ask the team to open your table' : undefined} busy={submitBusy || calling}
```

19. Find (occurs once):

```tsx
{ setHasAccess(true); setTableLabel(access.table_label) }
```

Replace with:

```tsx
{ knownLabel.current = access.table_label; setHasAccess(true); setTableLabel(access.table_label) }
```

- [ ] **Step 6: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors.

- [ ] **Step 7: Browser tests**

`frontend/e2e/specs/07-guest-table.spec.ts`:

```ts
import { expect, test, type Page } from '@playwright/test'
import { call, expectTapTarget, goOnDuty, guestPage, orderByApi, problems, seedTenant, setGate, staffPage, tableOf, type Tenant } from '../support/world'

let tenant: Tenant
let owner: Page
let waiter: Page
test.beforeAll(async ({ browser }) => {
  tenant = seedTenant()
  owner = await staffPage(browser, tenant, 'owner')
  waiter = await staffPage(browser, tenant, 'waiter')
  await goOnDuty(waiter, tenant, ['T1'])
})
test.beforeEach(() => { problems.length = 0 })
test.afterEach(() => { expect(problems).toEqual([]) })

const requests = async () => (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tasks`)).json()).requests
const visitOf = async (label: string) => (await (await owner.request.get(`/api/v1/staff/outlets/${tenant.outlet_id}/tables`)).json()).tables.find((table: { label: string }) => table.label === label).visit_id
const ourTable = (guest: Page) => guest.locator('.mobile-nav button').nth(1).click()

test('one tap calls the waiter; the guest sees the waiter\'s first name once they have answered', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T1')   // has only scanned
  await expectTapTarget(guest.getByTestId('call-waiter'))
  await guest.getByTestId('call-waiter').click()
  await expect(guest.getByTestId('call-status')).toHaveText('We\'ve told the team')
  await guest.getByTestId('call-sheet').getByRole('button', { name: 'Water' }).click()
  await expect.poll(async () => (await requests())[0]?.reasons).toEqual(['WATER'])
  await guest.getByTestId('call-sheet').getByRole('button', { name: 'Close' }).click()
  await expect(guest.locator('body')).not.toContainText('on their way')   // nothing is promised before someone answers

  const request = (await requests())[0]
  expect((await call(waiter, 'POST', `/api/v1/staff/service-requests/${request.id}/claim`)).status()).toBe(200)
  await expect(guest.getByTestId('call-status')).toHaveText('Ravi is on the way', { timeout: 5_000 })
  expect((await call(waiter, 'POST', `/api/v1/staff/service-requests/${request.id}/resolve`)).status()).toBe(200)
  await expect(guest.getByTestId('call-waiter')).toBeVisible({ timeout: 5_000 })
})

test('two phones at one table see the same orders, each marking its own, and the team\'s order is marked too', async ({ browser }) => {
  const first = await guestPage(browser, tenant, 'T2')
  const second = await guestPage(browser, tenant, 'T2')
  await orderByApi(first, tenant, { dish: 'Paneer Tikka', notes: 'Extra chutney' })
  expect((await call(owner, 'POST', `/api/v1/staff/tables/${tableOf(tenant, 'T2').id}/orders`, {
    lines: [{ offering_id: (await offering(first, 'Lime Soda')).offering_id, quantity: 1, expected_version: 1, expected_price_paise: 9000, option_ids: [], notes: '' }],
  }, { 'Idempotency-Key': `team-order-${Date.now()}` })).status()).toBe(201)
  for (const phone of [first, second]) {
    await ourTable(phone)
    await expect(phone.getByTestId('order-card')).toHaveCount(2, { timeout: 5_000 })
    await expect(phone.getByTestId('order-card').first()).toContainText('Extra chutney')   // notes are visible to the table
    await expect(phone.getByTestId('tag-team')).toHaveCount(1)
    await expect(phone.getByTestId('table-subtotal')).toContainText('₹410')
  }
  await expect(first.getByTestId('tag-this-phone')).toHaveCount(1)
  await expect(second.getByTestId('tag-this-phone')).toHaveCount(0)
})

async function offering(guest: Page, dish: string) {
  const menu = await (await guest.request.get(`/api/v1/outlets/${tenant.outlet_id}/menu`)).json()
  return menu.categories.flatMap((category: { items: { name: string; variants: { offering_id: string }[] }[] }) => category.items).find((item: { name: string }) => item.name === dish).variants[0]
}

test('under "confirm the first order" the guest waits, is told when the table is accepted, and when it is rejected', async ({ browser }) => {
  await setGate(owner, tenant, 'ACCEPT_FIRST_ORDER')
  const accepted = await guestPage(browser, tenant, 'T3')
  await orderByApi(accepted, tenant)
  await ourTable(accepted)
  await expect(accepted.getByTestId('pending-banner')).toContainText('Waiting for the team to confirm your table')
  await expect(accepted.getByTestId('order-card').locator('.order-status')).toHaveText('Waiting')
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T3')}/accept`)).status()).toBe(200)
  await expect(accepted.getByTestId('pending-banner')).toHaveCount(0, { timeout: 5_000 })
  await expect(accepted.getByTestId('order-card').locator('.order-status')).toHaveText('Received')

  const rejected = await guestPage(browser, tenant, 'T4')
  await orderByApi(rejected, tenant)
  await ourTable(rejected)
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T4')}/void`, { reason: 'Nobody at the table' })).status()).toBe(200)
  await expect(rejected.getByTestId('access-ended')).toContainText('The team could not confirm this table', { timeout: 20_000 })
  await setGate(owner, tenant, 'NONE')
})

test('under "team opens the table" the basket waits on the phone and the button asks the team', async ({ browser }) => {
  await setGate(owner, tenant, 'STAFF_OPENS')
  const guest = await guestPage(browser, tenant, 'T5')
  await guest.locator('.dish-card', { hasText: 'Paneer Tikka' }).locator('.dish-bottom button').click()
  await guest.locator('.item-sheet .sheet-action .primary-button').click()
  await guest.locator('.floating-cart button').click()
  await expect(guest.locator('.cart-sheet .checkout-button')).toContainText('Ask the team to open your table')
  await guest.locator('.cart-sheet .checkout-button').click()
  await expect(guest.getByTestId('call-status')).toBeVisible()
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T5')}/accept`)).status()).toBe(200)
  await guest.locator('.floating-cart button').click()
  await expect(guest.locator('.cart-sheet .checkout-button')).toContainText('Place order', { timeout: 5_000 })
  await expect(guest.locator('.cart-sheet .cart-line')).toHaveCount(1)   // the basket was kept
  await guest.locator('.cart-sheet .checkout-button').click()
  await expect(guest.getByTestId('order-card')).toHaveCount(1)
  await setGate(owner, tenant, 'NONE')
})

test('a moved party is told its new table and keeps ordering without scanning again', async ({ browser }) => {
  const guest = await guestPage(browser, tenant, 'T6')
  await orderByApi(guest, tenant)
  await expect(guest.locator('.table-pill')).toContainText('T6')
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T6')}/move`, { to_table_id: tableOf(tenant, 'T1').id })).status()).toBe(409)   // T1 is in use
  const free = tableOf(tenant, 'T4')   // its visit was rejected above
  expect((await call(owner, 'POST', `/api/v1/staff/visits/${await visitOf('T6')}/move`, { to_table_id: free.id })).status()).toBe(200)
  await expect(guest.locator('.table-pill')).toContainText('T4', { timeout: 5_000 })
  await expect(guest.locator('.service-message')).toContainText('You are now at T4.')
  const again = await orderByApi(guest, tenant)
  expect(again.display_ref).toMatch(/^T4-/)
})
```

Run: `cd frontend/e2e && npm test`
Expected: `28 passed`. **Unverified:** not run. `01-baseline.spec.ts` must still pass unchanged: it opens the second tab of the bottom bar by position, and `.order-card` is still the class of an order.

- [ ] **Step 8: Manual checks**

On a phone at 390 px: the table pill, the call button and the basket fit in the header in every state of the pill; the long text "Ravi is on the way" is cut with an ellipsis, not wrapped. Background the tab for a minute and return: the stream reopens and the table view is current. With `VITE_EVENT_STREAMS=0 npm run dev` the pill and the table view still update, within 15 seconds. `http://127.0.0.1:5173/demo` shows no call button and makes no request to `/api/v1/table`.

- [ ] **Step 9: Commit**

```bash
git add frontend/src/CallWaiter.tsx frontend/src/TableOrders.tsx frontend/src/guest-table.css frontend/src/App.tsx frontend/src/MenuBrowser.tsx frontend/e2e/specs/07-guest-table.spec.ts
git commit -m "feat(guest): one-tap waiter call with the waiter's name; the whole table's orders"
```

---

### Task 20: Documentation and the upgrade procedure

**Files:**
- Modify: `README.md`, `docs/api.md`, `docs/schema.md`, `docs/deployment.md`, `.claude/napkin.md`

- [ ] **Step 1: `docs/api.md`**

In the "Customer and public routes" table, replace the three rows for `GET /api/v1/orders`, `GET /api/v1/orders/{order_id}` and `POST /api/v1/service-requests`, and add the `/api/v1/table` row after them:

```markdown
| GET | `/api/v1/orders` | Every order of this table's current visit, oldest first, whichever phone or team member placed it. Each has `placed_from_this_phone`, `source` (`CUSTOMER` or `STAFF`) and `held`. |
| GET | `/api/v1/orders/{order_id}` | Any order of this table's current visit. 404 for an order of another table or of an earlier visit. |
| POST | `/api/v1/service-requests` | `{kind, reasons?, note?}`: call the team. Allowed as soon as the table has been scanned and while ordering is paused; starts the visit if the table has none. One active call per visit and kind: a second tap, or a second phone, gets the same call back with 200 and its `reasons` (`WATER`, `CUTLERY`, `OTHER`) merged in. `kind: "BILL"` needs a confirmed visit with an order (409 `NOTHING_TO_BILL`). The answer carries `acknowledged_name`, the waiter's first name, once a waiter has answered. |
| GET | `/api/v1/table` | The one snapshot the guest app refetches: `table_label`, `visit_gate`, `visit` (`id`, `status`, `started_at`, or null), `orders`, `requests` (active calls) and `table_subtotal_paise` (cancelled units left out). It holds no access or staff identifier. |
```

In the `/api/v1/events/stream` row of the same table, replace "refetch `/api/v1/orders` or the menu on receipt" with "refetch `/api/v1/table` or the menu on receipt".

In the "Staff routes" table, replace the row for `POST /api/v1/staff/service-requests/{request_id}/resolve` with the first row below and add the others after it:

```markdown
| POST | `/api/v1/staff/service-requests/{request_id}/resolve` | "Done". Owner, manager, cashier: any call. Waiter: their own, or one nobody on duty holds (they are then recorded as its assignee); otherwise 409 `TASK_TAKEN`. Repeating it changes nothing. |
| POST | `/api/v1/staff/service-requests/{request_id}/assign`, `/api/v1/staff/deliveries/{delivery_id}/assign` | Owner, manager. `{user_id}` gives the task to someone on duty (409 `NOT_ON_DUTY` otherwise); `{user_id: null}` returns it to the pool. An answered task becomes `OPEN` again. |
| POST | `…/service-requests/{request_id}/claim`, `…/deliveries/{delivery_id}/claim` | Owner, manager, waiter, on duty. "On my way" / "Got it". Allowed for the assignee; for anyone when the task is unassigned, its assignee is off duty, or the assignee has not answered within the escalation time; for a manager at any time. Otherwise 409 `TASK_TAKEN` with `details.holder_name`. |
| POST | `…/service-requests/{request_id}/release`, `…/deliveries/{delivery_id}/release` | The person holding the task hands it back to the pool. |
| POST | `/api/v1/staff/deliveries/{delivery_id}/served` | Owner, manager; a waiter for their own task or one nobody on duty holds. Every ready unit of the visit moves to served, one ledger row and one `line.progress` event per line, and the task closes. |
| GET | `/api/v1/staff/outlets/{outlet_id}/tasks` | All staff. `{requests, deliveries, pending_visits, duty, timings, now}`: active calls and deliveries with table, assignee and timestamps (deliveries with their ready lines), tables waiting to be confirmed with what was ordered, who is on duty with their tables, and `SERVICE_TIMINGS`. |
| GET, PUT | `/api/v1/staff/outlets/{outlet_id}/duty` | GET: all staff. PUT `{on_duty}`: owner, manager, waiter for themselves; `{on_duty: false, user_id}`: owner, manager for someone else. Duty lasts 12 hours and ends at sign-out, deactivation or loss of the role. |
| PUT | `/api/v1/staff/tables/{table_id}/waiter` | `{user_id}` or `{user_id: null}`. A waiter takes a table nobody on duty holds (409 `TABLE_TAKEN` otherwise) and drops their own; a manager moves any table to anyone on duty. |
| POST | `/api/v1/staff/tables/{table_id}/open` | Owner, manager, waiter. Start an `OPEN` visit with no orders (201); 200 with the visit if the table is already open; 409 `VISIT_PENDING` with `details.visit_id` if guests are waiting to be confirmed. |
| POST | `/api/v1/staff/visits/{visit_id}/accept` | Owner, manager, waiter. Confirm a `PENDING` visit: its held orders reach the kitchen, each announced as `order.placed`. |
| POST | `/api/v1/staff/visits/{visit_id}/void` | Owner, manager, waiter. `{reason}` (required to reject a `PENDING` visit). Rejects a pending visit, or releases an `OPEN` one with nothing live on it (409 `VISIT_HAS_ORDERS` otherwise). Held lines are cancelled in the ledger, the table moves on one generation and every phone of the visit must scan again. |
| POST | `/api/v1/staff/visits/{visit_id}/move` | Owner, manager. `{to_table_id}`: a free, active table of the same outlet (409 `TABLE_OCCUPIED`, 404 `TABLE_NOT_FOUND`). Only `PENDING` and `OPEN` visits. The guests' phones follow without scanning again. |
| POST | `/api/v1/staff/tables/{table_id}/orders` | Owner, manager, waiter. Same body and `Idempotency-Key` as the guest route. Not stopped by the ordering pause or the visit gate; starts an `OPEN` visit if the table has none; 409 `VISIT_PENDING` or `VISIT_IN_CHECKOUT`. |
| POST | `/api/v1/staff/orders/{order_id}/progress` | Owner, manager, kitchen. `{to_state}`: `PREPARING` moves every queued unit of the order, `READY` every unit being prepared. Answers `{moved: [{line_id, quantity, revision}]}`. |
| POST | `/api/v1/staff/lines/{line_id}/undo` | `{expected_revision, reason?}`. Takes back the latest move of the line: your own within 2 minutes; anyone's by an owner or manager within 15 minutes with a reason. 409 `UNDO_NOT_LATEST`, `UNDO_EXPIRED`, `UNDO_NOT_ALLOWED` (a cancellation). |
```

In the same table, extend three existing rows: `…/tables` now also returns `waiter_id`, `confirmed_at`, `order_count`, `bill_requests`, `ready_units`, `waiting_since` and the status `PENDING`; `…/queue` now also returns `released_at`, `source`, `seen_at` and `estimate_max_minutes`, and is ordered by `released_at`; `…/service-requests` lists every unresolved call with `status`, `reasons`, `note` and `assigned_to_id`. Add to the sentence about `PATCH /staff/outlets/{id}/ordering` that it also accepts `visit_gate`.

Add a section before "Event streams":

````markdown
## Service flow

**Starting a visit.** `outlet.visit_gate` decides what a guest's first action does when staff have not opened the table. Staff can open a table in every mode, and a call is allowed in every cell.

| Visit | `NONE` | `ACCEPT_FIRST_ORDER` | `STAFF_OPENS` |
| --- | --- | --- | --- |
| None | Order starts an `OPEN` visit | Order starts a `PENDING` visit and is held | Order refused, 409 `TABLE_NOT_OPEN` |
| `PENDING` | Order is held | Order is held (at most 5, then 409 `TOO_MANY_PENDING`) | Order refused, 409 `TABLE_NOT_OPEN` |
| `OPEN` | Order goes to the kitchen | Same | Same |

An order is held exactly when its visit is `PENDING`: it is absent from `/queue`, has no estimate, and is announced as `order.held`. Line progress and checkout answer 409 `VISIT_PENDING` until the table is accepted. Existing outlets are `NONE`; outlets created from migration 015 on default to `ACCEPT_FIRST_ORDER`.

**Tasks.** A call (`service_request`) and a delivery (`delivery_task`, one per visit, containing every unit of the visit that is ready) share one lifecycle: `OPEN` (possibly assigned, nobody has answered) → `ACKNOWLEDGED` (one named person) → `RESOLVED` / `DONE` / `CANCELLED`. A new task goes to the table's waiter (`dining_table.waiter_id`) while that person is on duty, otherwise to nobody. A delivery task is opened by the first ready unit of a visit, closed `DONE` when the last ready unit is served and `CANCELLED` when ready units reach zero any other way.

**Timings** (`SERVICE_TIMINGS` in `dinebridge/settings.py`, also returned by `/tasks`): calls turn amber at 60 seconds and red at 120; food at the pass at 120 and 240; a table waiting to be confirmed turns amber at 120. Once red, another waiter on duty may take the task. Ages are computed when a snapshot is read; there is no timer process.

**New error codes** (all 409): `TABLE_NOT_OPEN`, `VISIT_PENDING`, `TOO_MANY_PENDING`, `NOTHING_TO_BILL`, `TABLE_UNAVAILABLE`, `TABLE_OCCUPIED`, `VISIT_HAS_ORDERS`, `TASK_TAKEN`, `TASK_CLOSED`, `NOT_ON_DUTY`, `TABLE_TAKEN`, `UNDO_EXPIRED`, `UNDO_NOT_LATEST`, `UNDO_NOT_ALLOWED`.
````

In "Event streams", replace the **Guests** bullet with:

```markdown
- **Guests** receive, for the current visit of their table (whether or not this phone has ordered): `order.placed`, `order.held`, `line.progress`, `line.reverted`, `visit.pending`, `visit.opened`, `visit.voided`, `visit.moved`, `visit.checkout`, `visit.checkout_cancelled`, `visit.closed`, `service_request.opened`, `.updated`, `.acknowledged`, `.released`, `.resolved`; and `menu.changed` when the menu, prices, availability, branding or outlet settings change. They never receive a payload, another table's events, or `service_request.assigned`, `delivery.*`, `duty.changed`, `table.waiter_changed`. The server reads the table's visit once per stream; the guest app reopens its stream when a visit appears.
```

and add after the bullet list:

```markdown
Event types added by the service flow, with their payloads on the staff stream: `visit.pending`, `visit.opened`, `visit.voided` (`visit_id`, `table_id`); `visit.moved` (`visit_id`, `from_table_id`, `to_table_id`); `order.held` (`order_id`, `table_id`); `line.reverted` (`line_id`, `from_state`, `to_state`, `quantity`); `service_request.updated`, `.acknowledged`, `.released` (`request_id`); `service_request.assigned` (`request_id`, `assigned_to_id`); `delivery.opened`, `delivery.assigned` (`task_id`, `table_id`, `assigned_to_id`); `delivery.acknowledged`, `.released`, `.done`, `.cancelled` (`task_id`, `table_id`); `duty.changed` (`user_id`, `on_duty`); `table.waiter_changed` (`table_id`, `waiter_id`). Payloads hold IDs, state codes and quantities only.
```

In "Rate limits", add a row after "Service request":

```markdown
| Staff order entry | 30 per minute | Staff user |
```

- [ ] **Step 2: `docs/schema.md`**

Change "PostgreSQL currently contains 32 tables" to "PostgreSQL currently contains 34 tables" (check with `SELECT count(*) FROM pg_tables WHERE schemaname = 'public'` after migrating).

In "Visits, orders, and billing", replace the sentence beginning "`service_request` tracks waiter/bill requests and deduplicates" with the first paragraph below, and add the others after it:

```markdown
`service_request` tracks waiter and bill calls: one active call per visit and kind (partial unique index on `(visit_id, kind)` while not `RESOLVED`), with optional `reasons` and a `note`, an assignee (`assigned_to_id`, who gave it and when), and the state `OPEN`, `ACKNOWLEDGED` or `RESOLVED`. `acknowledged_name` is the first word of the answering waiter's name, stored on the row because guests cannot read `staff_user`.

`dining_visit` has the states `PENDING`, `OPEN`, `CHECKOUT`, `CLOSED` and `VOID` (migration 015). A `PENDING` visit was started by a guest under a visit gate and is unconfirmed (`confirmed_at` is null); its orders are held, which is a property of the visit and not a column on `orders`. `VOID` ends a visit without a `closure_record`. A table holds at most one `PENDING`, `OPEN` or `CHECKOUT` visit. `outlet.visit_gate` (`NONE`, `ACCEPT_FIRST_ORDER`, `STAFF_OPENS`) decides how a visit may start.

`floor_duty` (migration 016) has one row per person per outlet, never deleted; `on_duty_until` in the future means on duty. `dining_table.waiter_id` references it and is the table's section. `delivery_task` (migration 018) says who carries a visit's ready food: at most one active task per visit, with no contents of its own (they are the `ready_qty` of the visit's lines). Assignees of calls and deliveries reference `floor_duty` through `(tenant_id, outlet_id, user_id)`, so a task can only be given to someone who has been on duty at that outlet.

`line_progress_event.reverses_id` (migration 019) makes undo possible on the append-only ledger: an undo is a new row that points at the row it reverses, of the same line, and an event is reversed at most once. The two foreign keys from `browser_access` to `dining_visit` are `ON UPDATE CASCADE` (migration 020), so a visit can change table and its guests' accesses follow.
```

In "Tenant isolation (row-level security)", add before the last paragraph:

```markdown
Two tables of the service flow are stricter than the standard policy. `delivery_task` can be read and written only when a signed-in member of the tenant is set (`app_staff_in_tenant()`): no guest request touches it. `floor_duty` can be read with a tenant alone, because a guest's call is routed inside the guest's transaction, but inserted and updated only by a signed-in member. Migration 008 grants the API role full DML on every new table by default; both migrations revoke `DELETE`, and every later migration that creates a table must likewise revoke what the API should not have.
```

- [ ] **Step 3: `docs/deployment.md`**

Add after the section "Known limitations of the phase 2 release":

````markdown
## Upgrading an existing deployment to the phase 3 release

**Requirement: the phase 2 upgrade is finished** (`/readyz` answers `"status":"ok"`, the `worker` service is running).

Do this outside service hours, and do steps 3 to 5 without a pause: migrations 015, 016, 018, 019 and 020 only add things for the old code, but with migration 017 applied the old API answers 500 when a second phone at a table calls a waiter.

1. Take a manual dump and copy it off the server:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db \
     pg_dump --format=custom -U dinebridge dinebridge > ~/dinebridge-before-phase3.dump
   ```

2. See what migration 017 will clean up. It keeps the oldest open call per visit and kind and removes later ones (each removal gets an `audit_event` row):

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db psql -U dinebridge -d dinebridge -c \
     "SELECT visit_id, kind, count(*) FROM service_request WHERE status = 'OPEN' GROUP BY 1, 2 HAVING count(*) > 1"
   ```

3. Update the checkout and build:

   ```sh
   git pull --ff-only origin main
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build
   ```

4. Apply migrations 015 to 020:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/migrate.py
   ```

   It must print `Applied:` for each of the six and nothing about a failure. Each migration is one transaction: a failed one changes nothing, and the old code keeps running on the schema it stopped at.

5. Start the new code and check it:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
   curl -fsS https://YOUR_HOSTNAME/readyz
   ```

6. Smoke test on one table: scan, call a waiter before ordering, order, progress the order in the kitchen display, mark the delivery served, check out.

Nothing changes for the restaurant at this point: `visit_gate` is `NONE` for every existing outlet, nobody is on duty and no table has a waiter, so calls and ready food appear as unassigned work on the new screens. Then, per restaurant, in the portal:

7. Waiters go on duty on the Waiter screen and take their tables; from then on calls and ready food at those tables go to them.
8. When the team is ready, a manager chooses "Confirm the first order" under Settings → "Starting a table". It applies to the next visit that starts.

**Fallback.** Set "Starting a table" back to "No check"; tables already waiting can still be accepted or rejected. A rollback to the phase 2 code keeps the new schema and is safe only when both of these return 0, because the old code treats `PENDING` and `VOID` visits as free tables and cannot resolve an answered call:

```sql
SELECT count(*) FROM dining_visit WHERE status IN ('PENDING', 'VOID') AND closed_at IS NULL;
SELECT count(*) FROM service_request WHERE status = 'ACKNOWLEDGED';
```

Even then, under the old code a second phone calling a waiter at a table that already has an open call gets an error (the per-visit unique index stays). Prefer fixing forward.

## Known limitations of the phase 3 release

- **Alerts are in-app only.** A waiter whose phone is locked hears nothing; that is what the escalation times and the manager's "Needs attention" list are for.
- **The browser tests are not part of CI.** They run against a local stack (`frontend/e2e/README.md`).
- **Anyone who scans a table's QR during a visit sees that table's orders and notes**, and a phone that scanned a free table sees the visit of a party moved to it.
- **A deactivated member can still sign in**; they see "No restaurant access" and nothing else.
- **Merging two tables into one bill is not possible**; move one party, or settle two visits together at the counter.
````

- [ ] **Step 4: `README.md`**

In the "Staff portal" section, replace the sentence that begins "Staff can sign in, select an assigned outlet, view active tables and kitchen work" (up to the first full stop after "ordering") with:

```markdown
Staff sign in and see the views of the roles they hold at the outlet: a kitchen display with one ticket per order (`/staff/kitchen`), a phone-first waiter view with duty, table sections, calls and deliveries (`/staff/waiter`), a floor view for managers with every table, what needs attention and who is on duty (`/staff/floor`), and the billing tables for cashiers (`/staff/tables`). Owners and managers also get Menu, Settings (ordering, kitchen pace, how a table's visit starts, branding) and Team.
```

In the "Customer frontend" section, add after the sentence that lists what the customer UI includes:

```markdown
Guests call a waiter with one tap from the header as soon as they have scanned, see the first name of the waiter who answered, and see every order of their table, from any phone or entered by the team, under "Our table".
```

- [ ] **Step 5: `.claude/napkin.md`**

The file allows ten items per category, and "Domain Behavior Guardrails" has ten. Replace items 4, 6, 7, 9 and 10 with the following (items 9 and 10 are merged into 9; the new 10 is this phase's):

```markdown
4. **[2026-12-01] State changes go through one transaction: table row first, `append_event` last; a visit can change table**
   Do instead: lock the `dining_table` row, then visit or access, lines, then the task row; collect events and `services.emit` them last. After locking, re-check `visit.table_id` (`staff.locked_visit`, `dispatch._locked` do it). Lock two tables in ascending ID order.
```

```markdown
6. **[2026-12-01] New tables need RLS, a policy and REVOKEs in the same migration**
   Do instead: `ENABLE ROW LEVEL SECURITY` + a policy (`app_staff_in_tenant()` for data no guest request touches), and `REVOKE` what the API must not do: migration 008 grants `dinebridge_app` full DML on every new table. Add the table to `TENANT_TABLES` and seed it in `tests/test_isolation.py`.
7. **[2026-12-01] Direct SQL in tests needs context; one test is one instant**
   Do instead: `set_ctx(tenant_id)` before any `one()/execute()` and again after each client request; `set_ctx(tenant_id, owner_id)` for `staff_user`, `staff_membership`, `delivery_task` and for writing `floor_duty`. Each thread needs its own. `now()` is the same for a whole test: move a timestamp back with `UPDATE`, or shrink `settings.SERVICE_TIMINGS`; never sleep.
```

```markdown
9. **[2026-11-30] Events are signals, snapshots are the truth; streams outlive their request and need `Accept: text/event-stream`**
   Do instead: `append_event`/`emit` after a state change and let clients refetch; keep `streams.guest_frame` an allow-list (id and type only) and add a new guest-visible type to `GUEST_VISIT_EVENTS` with a test. Open stream routes in tests with the `sse()` helper and close unread ones with `close(response)` from `tests/test_stream_routes.py`; declare a stream route with `stream=True`.
10. **[2026-12-01] "Occupied" is `services.ACTIVE_VISIT`; held means the visit is `PENDING`; tasks live in `api/dispatch.py`**
   Do instead: never test `status IN ('OPEN','CHECKOUT')` to mean "table in use"; kitchen work and checkout call `staff._require_serving`; anything that moves units calls `dispatch.sync_delivery` before its events; new staff routes with a new URL parameter add tenant B's ID to `_beta_ids` and bump the count in `tests/test_route_isolation.py` (it sweeps GET, POST, PUT, PATCH, DELETE).
```

Under "Shell & Command Reliability" add:

```markdown
6. **[2026-12-01] Browser tests live in `frontend/e2e` and are not in CI**
   Do instead: stack up, `npm run dev`, then `cd frontend/e2e && npm test`; each spec file seeds its own restaurant through `ops` (`seed_e2e_tenant`, DEBUG only). Sign-in allows 20 a minute per address: one `staffPage()` per person per file, one worker. Add cases for every new screen and assert `expectTapTarget` on its primary controls.
```

- [ ] **Step 6: Check the documents against the code**

Run: `grep -c "floor_views\." dinebridge/urls.py`
Expected: `17`. With `views.guest_table` that makes the 18 routes this phase adds; every one of them must appear in `docs/api.md`.

Run: `grep -ho 'DomainError("[A-Z_]*"' api/*.py | sort -u`
Expected: every code printed is either in the "New error codes" list of `docs/api.md` or existed before this phase (`git diff phase2-realtime-ops -- api | grep -o 'DomainError("[A-Z_]*"' | sort -u` lists the ones this phase touched).

- [ ] **Step 7: Commit**

```bash
git add README.md docs/api.md docs/schema.md docs/deployment.md .claude/napkin.md
git commit -m "docs: service flow routes, events, schema and the phase 3 upgrade procedure"
```

---

### Task 21: Final verification

No new code. This task proves the phase against the spec's "Done when", in a real browser, and collects what goes into the pull request.

- [ ] **Step 1: Automated suites, from a clean state**

```bash
uv run pytest -q
for i in 1 2 3 4 5; do uv run pytest tests/test_service_concurrency.py -q || break; done
set -a; . ./.env; set +a; TEST_REDIS_URL=redis://127.0.0.1:$REDIS_PORT/15 uv run pytest -q
uv run python db/migrate.py
docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/tests/001_integrity.sql
cd frontend && npm run build
```

Expected: every test passes in both pytest runs (the second, with the real Redis from `.env`, has two fewer skips); the concurrency file passes five times; the six migrations are applied or already applied; the integrity SQL ends without error; the frontend builds. Never use port 6379 here.

- [ ] **Step 2: Browser suite on a freshly built stack**

```bash
docker compose up -d --build db redis api worker
docker compose run --rm ops python db/migrate.py
(cd frontend && npm run dev) &
cd frontend/e2e && npm ci && npm test && npm run test:slow
```

Expected: `28 passed`, then `1 passed`. Open the report (`npm run report`) and read the trace of anything that failed. Run `npm test` a second time straight away: it must pass again (each run seeds new restaurants, so nothing is left to collide with, and the sign-in limit is per address and per minute).

- [ ] **Step 3: Check each "Done when" item of the spec**

| Spec criterion | Evidence |
|---|---|
| A guest who has only scanned calls once; the table's waiter sees it, taps "On my way", and the guest sees that waiter's first name | `07-guest-table.spec.ts` "one tap calls the waiter…"; `03-waiter.spec.ts` "a call from the waiter's table…"; `test_a_guest_who_has_only_scanned_can_call_and_that_starts_the_visit`, `test_the_guest_sees_a_first_name_only_once_the_waiter_has_answered` |
| An unanswered call turns amber at 60 s and red at 120 s, appears on the manager's list, and only then can be taken by another waiter | `90-escalation.spec.ts`; `test_an_unanswered_call_can_be_taken_over_after_the_escalation_time_and_not_before` |
| Ready food: exactly one delivery task per table, assigned to the section waiter or unassigned; "Served" moves every ready unit and closes it | `tests/test_delivery.py` (first eight tests); `test_two_lines_of_one_visit_becoming_ready_at_once_open_one_delivery_task`; `03-waiter.spec.ts` "ready food becomes one delivery…" |
| Under `ACCEPT_FIRST_ORDER` a fresh scan's order is not on the kitchen display until staff accept, and never if rejected | `test_accept_first_order_holds_the_order_until_staff_confirm_the_table`, `test_accept_releases_the_held_orders_oldest_first_and_tells_the_kitchen`, `test_reject_cancels_the_held_lines_ends_every_access_and_frees_the_table`; `03-waiter.spec.ts` "a table waiting to be confirmed…"; manual check 3 below |
| Two phones at one table show the same orders, each marking its own | `test_two_phones_at_one_table_see_the_same_orders_each_marking_its_own`; `07-guest-table.spec.ts` "two phones at one table…" |
| A kitchen-only account lands on the kitchen display and cannot reach the waiter or floor views or their routes; a manager switches between all | `06-roles.spec.ts`; the role tests of Tasks 3, 4, 5, 7, 9 |
| A cook undoes "Ready" within two minutes; the ledger shows both rows; nothing was updated or deleted | `test_a_cook_undoes_their_own_tap_and_the_ledger_keeps_both_rows`; `02-kitchen.spec.ts` "a mis-tap is undone…"; `test_ledgers_are_insert_only_and_credential_tokens_are_unreachable` (unchanged) |
| A waiter enters an order from their phone; guests see it marked "Added by the team" | `05-staff-order.spec.ts`; `07-guest-table.spec.ts` "two phones…" (`tag-team`); `tests/test_staff_orders.py` |
| A manager moves a party to a free table and the guests keep ordering without scanning again | `test_a_moved_party_keeps_ordering_without_scanning_again`; `07-guest-table.spec.ts` "a moved party…"; `04-floor.spec.ts` "a party is seated, moved…" |
| Isolation, state-rule and concurrency suites pass in CI; an existing restaurant sees no change until it switches duty on or changes the gate | GitHub Actions on the pushed branch; `test_existing_outlets_keep_no_gate_and_new_ones_hold_the_first_order`, `test_without_a_gate_the_first_order_opens_the_visit_and_reaches_the_kitchen`, `test_with_nobody_on_duty_at_the_table_a_call_is_unassigned`, `01-baseline.spec.ts` |

- [ ] **Step 4: Manual pass in a real browser**

With the stack of Step 2, seed a restaurant to click through: `docker compose run --rm -T ops python manage.py seed_e2e_tenant` (use the printed emails, password and `qr_path`s with `http://127.0.0.1:5173`). Use a 360 × 640 window for the staff screens unless stated.

1. **Three views at 360 × 640.** As the kitchen, waiter and manager accounts in turn: one column, no sideways scrolling, every button at least a thumb wide and high, text at least 16 px on the service screens, the bottom bar clear of the home indicator on a real phone.
2. **A whole service, three devices.** Phone A scans T1 and taps "Call waiter". Waiter (on duty, T1 theirs) hears the alert, taps "On my way": phone A shows "Ravi is on the way" within about a second. Phone A orders two dishes; the kitchen display shows one ticket; "Start all", "All ready"; the waiter's phone shows "Deliver" with both dishes; "Got it", "Served". Phone B scans T1 and sees the order without "From this phone". Cashier: checkout and billing as before.
3. **The gate.** Manager: Settings → "Confirm the first order". A private window scans T2 and orders: the kitchen display does not change; Floor shows T2 "Waiting for confirmation"; accept: the ticket appears and the kitchen alert sounds; the guest's banner disappears. Repeat on T3 and reject: the guest sees "The team could not confirm this table".
4. **Undo.** Kitchen: tap a line, then "Undo" in the snackbar within 10 seconds. Wait until the snackbar is gone: there is no undo button any more (a manager can still undo through the API within 15 minutes; there is no screen for it in this phase, which is the spec).
5. **Move.** Manager: open T1's sheet, move the party to T4. Phone A's header changes to T4 and says "You are now at T4"; it orders again without scanning.
6. **Streams off.** Stop the `worker` service: every screen keeps working within its polling interval (10 seconds staff, 15 seconds guests) and says so where it shows a status. Start it again: "Live" returns without a reload.
7. **Tap targets found in the phase 2 run.** The new screens fix their own controls (48 px). The guest menu's "+" button (29 px), the staff mute bell and the cashier table actions outside the new screens are unchanged in this phase; list them in the pull request as still open.

- [ ] **Step 5: Pull request notes**

Write into the pull request description: the result of Step 2 (date, `28 passed`, `1 passed`); every step of this plan that was marked **Unverified** and what its first run showed; anything in Step 4 that did not behave as described; and the limitations listed in `docs/deployment.md`. Do not merge with an Unverified step that was never run.

- [ ] **Step 6: Commit**

Nothing to commit unless a check above led to a fix. A fix gets its own commit with the test that shows it:

```bash
git add <the files of the fix>
git commit -m "fix(<area>): <what was wrong>"
```
