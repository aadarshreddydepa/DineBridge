# Phase 3 design: service flow

Date: 2026-11-30. Status: awaiting review. Revised 2026-12-01 while writing the implementation plan (`docs/superpowers/plans/2026-12-01-phase3-service-flow.md`): see "Revisions made while planning" at the end.

## Context

Phases 1 and 2 made the platform safe and live: tenants are isolated in the database, staff accounts are managed, and events reach staff and guest screens over server-sent events. The product still behaves like an order pad, not like a restaurant floor. A guest cannot call a waiter until they have ordered, nobody is responsible for a call or for a plate standing at the pass, every staff role shares one screen, and a photo of a table QR is enough to send food orders to the kitchen from anywhere.

This phase builds the service flow the product owner described: one-tap waiter calls that a named waiter answers, food routed from the pass to a waiter, a manager who handles exceptions instead of every instruction, a kitchen display, and a table-wide order view for guests.

What the code does today (checked on `phase1-hardening`, and again on the finished `phase2-realtime-ops` on 2026-12-01; phase 2 changed none of these findings):

| Area | Finding |
|---|---|
| Calling a waiter | `api/views.py::service_requests` raises 409 `NO_ACTIVE_VISIT` when `browser_access.visit_id` is null, and only the first order sets it. `service_request.status` is `OPEN` or `RESOLVED`. The unique index `service_request_open_access_uq` dedupes per `(browser_access_id, kind)`, so four phones at one table create four calls. No assignee column exists. The guest app prints "A team member is on their way" as soon as the POST succeeds, whether or not anyone has seen it. |
| Ready food | `progress_line` moves units to `ready_qty` and stops. Nothing records who should carry them. Any waiter may mark any line `SERVED`. |
| Table QR | `/q/{token}` issues a 12-hour `browser_access` to anyone holding the permanent token; `place_order` creates the `dining_visit` on the first order with no staff involvement. The only defence is rotating the QR. |
| Guest order view | `GET /api/v1/orders` filters on `browser_access_id`; `GET /api/v1/orders/{id}` returns 404 for an order placed from another phone at the same table. |
| Staff screen | `frontend/src/StaffApp.tsx` is one component with six sections shown to every role. The kitchen section is a flat card per line, polled every 10 seconds. |
| Undo | None. `line_progress_event` has a CHECK that allows only forward pairs, and `from_state` cannot be `SERVED`. |
| Staff orders | `orders.source = 'STAFF'` and `created_by_staff_id` exist in the schema; no route or service function writes them. |
| Moving a table | No route. `browser_access` references `dining_visit` through two composite foreign keys that include `table_id` and `visit_number`, so a plain `UPDATE dining_visit SET table_id` fails. |

What this phase takes from phase 2 (`2026-11-30-phase2-realtime-ops-design.md`) and what it changes there:

| Phase 2 behaviour | Effect here |
|---|---|
| The worker publishes every `domain_event`; the staff stream forwards all of the outlet's events with payload | New event types need no server work for staff screens |
| The guest stream sends `{id, type}` only, for an allow-list of types | Section 9 lists the types added to the allow-list. Guests still receive no payload |
| The guest stream filters on the visit the access is **bound** to, read when the stream opens; a guest who has not ordered receives only `menu.changed`, and the app reopens the stream after its own first order | Changed. A visit can now be started by another phone, by a call or by staff, and a guest who has not ordered must see the table's orders. The stream resolves the guest's visit with the table-generation rule of section 4 instead of `browser_access.visit_id`. While the guest app knows of no visit it refetches `GET /table` every 15 seconds and passes the visit ID as the hook's `restartKey`, so the stream reopens when a visit appears |
| `api/eta.py::line_estimates` queues the lines of `OPEN` and `CHECKOUT` visits by `orders.placed_at` | Held orders are outside the queue without any change: they add no load and their `expected_ready_at` is null. Two edits: the queue order and `floor_ready_at` use `greatest(orders.placed_at, dining_visit.confirmed_at)` (called `released_at` below), so an order accepted late is not treated as overdue. `kitchen_queue` uses the same order |
| The kitchen alert sounds on `order.placed` | Unchanged; held orders emit a different event until they are accepted (section 3). The alert also sounds when a poll finds more unseen orders (phase 2 review), so `/tables` does not count held orders as unseen. With role views (section 5) only accounts that are offered the Kitchen view hear it |
| `staff.progress_line` marks the line's order seen (added in phase 2 review) | The bulk order route and "Served" on a delivery task do the same |
| Screens refetch on events through `useEventStream`, with a 60-second safety poll while live and the old interval when the stream is down | The new views follow the same pattern |

## Goals

1. A guest who has scanned can call a waiter with one tap, and sees the name of the waiter once one has accepted the call.
2. Every call and every batch of ready food has one responsible waiter or is visibly unassigned. Table sections make the assignment automatic; the manager handles exceptions.
3. An order from a person who is not in the restaurant does not reach the kitchen.
4. Everyone at a table sees the whole table's orders.
5. Kitchen, waiter and manager each get a screen built for their job; the waiter screen works on a phone held in one hand.
6. A mis-tap can be undone, staff can enter an order for a guest, and a party can be moved to another table.

## Out of scope

- Bills, taxes, payments and receipts (phases 4 and 5). The cashier's checkout panel is unchanged. `BILL` calls are routed like any other call; they do not start checkout.
- Merging two tables into one visit (section 8 explains why; planned with the bill model in phase 4).
- Shift scheduling and rostering. Duty is a toggle; sections are a list of tables per waiter.
- Push notifications. Alerts are in-app only: sound and vibration while the staff portal is open in a browser tab. A waiter whose phone is locked hears nothing; the escalation rules in section 1 exist for that case.
- Printing. Thermal kitchen-order-ticket printing is a later item; the kitchen display replaces paper for now.
- A drag-and-drop floor plan. The floor view is a grid of tables ordered by label.
- Guest-initiated cancellation of an order or a call.
- Analytics on service times (phase 6). The timestamps it will need are recorded now.

## 1. Waiter calls

### Decisions

- A call is allowed as soon as a guest has scanned. If the table has no visit, the call starts one (section 3 defines the state it starts in). `service_request.visit_id` stays `NOT NULL` and its foreign keys are unchanged.
- One active call per visit and kind. A second phone that taps "Call waiter" gets the existing call back with HTTP 200.
- States are `OPEN`, `ACKNOWLEDGED`, `RESOLVED`. Assignment is separate from acknowledgement: a call can be `OPEN` with an assignee who has not yet reacted. The guest is told a name only after that person has tapped.
- Optional reasons are a fixed set of chips: `WATER`, `CUTLERY`, `OTHER`, plus a note of at most 120 characters. The bill chip sends `kind = 'BILL'` (the existing kind). Reasons never delay the call: the first tap sends it, the chips are offered afterwards and are merged into the same row.

### Schema changes to `service_request`

| Column | Type | Rule |
|---|---|---|
| `status` | text | CHECK now `IN ('OPEN','ACKNOWLEDGED','RESOLVED')` |
| `reasons` | text[] NOT NULL DEFAULT '{}' | CHECK `reasons <@ ARRAY['WATER','CUTLERY','OTHER']` |
| `note` | text NOT NULL DEFAULT '' | CHECK `length(note) <= 120` |
| `assigned_to_id` | uuid | Composite FK `(tenant_id, outlet_id, assigned_to_id)` → `floor_duty(tenant_id, outlet_id, user_id)` (section 2) |
| `assigned_by_id` | uuid | `REFERENCES staff_user(id) ON DELETE RESTRICT`; null means routed automatically or self-claimed |
| `assigned_at` | timestamptz | CHECK `(assigned_to_id IS NULL) = (assigned_at IS NULL)` |
| `acknowledged_at` | timestamptz | |
| `acknowledged_name` | text | First word of the waiter's `full_name` (at most 40 characters; leading titles ending in "." are skipped when another word follows, so "Dr. Asha Rao" is "Asha"; "Your waiter" when the account has no name or the word has no letter in it, such as a name made of emoji or invisible characters), copied when they acknowledge and cleared on release or reassignment. Guests cannot read `staff_user` (migration 011), so the name the guest sees is stored on the row. |

The state CHECK (`service_request_check`) is replaced:

```sql
CHECK ((status = 'OPEN' AND acknowledged_at IS NULL AND acknowledged_name IS NULL
        AND resolved_at IS NULL AND resolved_by_id IS NULL) OR
       (status = 'ACKNOWLEDGED' AND assigned_to_id IS NOT NULL AND acknowledged_at IS NOT NULL
        AND acknowledged_name IS NOT NULL AND resolved_at IS NULL AND resolved_by_id IS NULL) OR
       (status = 'RESOLVED' AND resolved_at IS NOT NULL AND resolved_by_id IS NOT NULL))
```

Indexes: `service_request_open_access_uq` is dropped and replaced by `service_request_active_visit_uq ON service_request(visit_id, kind) WHERE status <> 'RESOLVED'`. `service_request_open_outlet_idx` is recreated with the same predicate. New `service_request_assignee_idx ON service_request(assigned_to_id) WHERE status <> 'RESOLVED'`.

Three existing queries test `status = 'OPEN'` to mean "not finished" and must change to `status <> 'RESOLVED'`: `staff.reconciliation` (otherwise an acknowledged call would no longer block billing), `staff.tables_snapshot` and `views.staff_requests`.

### State machine

| From | To | Trigger | Who |
|---|---|---|---|
| (none) | `OPEN` | Guest taps; the row is routed to the table's waiter if one is on duty, otherwise unassigned | Guest |
| `OPEN` | `OPEN` | Assign, reassign or unassign | Owner, manager |
| `OPEN` | `ACKNOWLEDGED` | Claim ("On my way") | The assignee; any on-duty waiter if unassigned, if the assignee is no longer on duty (duty can expire without any hook running), or if the assignee has not reacted within the escalation time; an on-duty owner or manager at any time |
| `ACKNOWLEDGED` | `OPEN` | Release by the assignee (assignee cleared), or reassign by a manager (new assignee must claim) | Assignee; owner, manager |
| `ACKNOWLEDGED` | `ACKNOWLEDGED` | Claim of a call whose holder is no longer on duty (went off duty, duty ran out, deactivated): the claimer becomes the holder and the guest is told the new name | Anyone on duty |
| `OPEN`, `ACKNOWLEDGED` | `RESOLVED` | Resolve ("Done") | Assignee; owner, manager; cashier (unchanged from today); any on-duty waiter if unassigned |

A waiter who resolves an unassigned call is recorded as its assignee in the same transaction. A waiter who tries to claim or resolve a call acknowledged by someone else gets 409 `TASK_TAKEN` with the holder's name in `details`.

### Time-outs and escalation

There is no timer process. Ages are computed when a snapshot is read and when a claim is checked. The values live in one settings dictionary, `SERVICE_TIMINGS`, and are returned in the tasks snapshot so the screens and the server agree.

| Setting | Default | Effect |
|---|---|---|
| `CALL_WARN_SECONDS` | 60 | An unacknowledged call turns amber on waiter and manager screens |
| `CALL_ESCALATE_SECONDS` | 120 | It turns red, moves to the manager's "Needs attention" list, and sounds once on manager screens |
| (same value) | 120 after `assigned_at` | Another on-duty waiter may claim it from an assignee who has not reacted |

Colour uses `requested_at` (how long the guest has waited). The take-over rule uses `assigned_at`, so a waiter who has just been given a call by the manager gets the full time.

### Guest request flow

`POST /api/v1/service-requests {kind, reasons?, note?}` in one transaction:

1. Lock the `dining_table` row, then the `browser_access` row.
2. Refuse a revoked or expired access (401 `ACCESS_EXPIRED`), a generation mismatch (`table.next_visit_number <> access.expected_visit_number`, 409 `VISIT_CLOSED`) and an inactive table, outlet, brand or tenant (409 `TABLE_UNAVAILABLE`). `ordering_enabled = false` does not block calls.
3. Find the table's active visit. If there is none, create it (`OPEN` when `visit_gate = 'NONE'`, otherwise `PENDING`; section 3).
4. Bind the access to the visit if `visit_id` is null. This keeps the existing foreign key `(tenant_id, outlet_id, visit_id, browser_access_id)` valid for guests who scanned before the visit existed.
5. `kind = 'BILL'` needs a visit in `OPEN` or `CHECKOUT` with at least one order; otherwise 409 `NOTHING_TO_BILL`.
6. If an active request of this kind exists for the visit: add any new reasons to `reasons`, set `note` only if it is empty, append `service_request.updated` if anything changed, return 200.
7. Otherwise insert the row with routing (section 2), append `service_request.opened`, return 201.

Two guests tapping at the same moment queue on the table lock; the second finds the first one's row at step 6. The unique index is the backstop.

### Guest experience

A "Call waiter" button is fixed in the guest header on every tab (today it sits only in a banner on the menu tab). One tap sends the call. The button is replaced by a status pill:

| Request state | Pill text |
|---|---|
| Sending | "Calling…" |
| `OPEN` | "We've told the team" with a sheet offering the chips Water, Cutlery, Bill, Something else and a note field |
| `ACKNOWLEDGED` | "{acknowledged_name} is on the way" |
| `RESOLVED` | Pill disappears; the button returns |

The text "A team member is on their way" is removed from the POST success handler. The pill is driven by `GET /api/v1/table` (section 4), refetched on `service_request.*` events.

## 2. Dispatching ready food, duty and sections

### Decision: one delivery task per visit, with derived contents

Three models were considered:

| Model | Verdict |
|---|---|
| Assignee column on `order_line` | Rejected. A line holds quantity buckets, so two of three units can be ready while one is still cooking; an assignee per line cannot say which. Every assignment would bump `order_line.revision` and make the kitchen's next tap fail with `REVISION_CONFLICT`. It gives no grouping by table and no timestamps for "how long did the food wait". |
| Task with its own list of lines and quantities | Rejected. The same unit would be counted in `order_line.ready_qty` and in the task; cancelling, undoing or partially serving a line would need both updated, and they would drift. |
| **One active `delivery_task` per visit; its contents are "every unit of this visit currently in `ready_qty`"** | Chosen. The buckets stay the only record of where food is. The task records who is responsible and when. Food that becomes ready while a waiter is already on the way joins the same task, which is what happens at a real pass. |

### New table `delivery_task`

| Column | Type | Rule |
|---|---|---|
| `id` | uuid PK | `DEFAULT gen_random_uuid()` |
| `tenant_id`, `outlet_id`, `visit_id` | uuid NOT NULL | FK `(tenant_id, outlet_id, visit_id)` → `dining_visit(tenant_id, outlet_id, id) ON DELETE RESTRICT` |
| `status` | text NOT NULL DEFAULT 'OPEN' | CHECK `IN ('OPEN','ACKNOWLEDGED','DONE','CANCELLED')` |
| `assigned_to_id` | uuid | FK `(tenant_id, outlet_id, assigned_to_id)` → `floor_duty(tenant_id, outlet_id, user_id)` |
| `assigned_by_id` | uuid | `REFERENCES staff_user(id) ON DELETE RESTRICT` |
| `assigned_at`, `acknowledged_at` | timestamptz | CHECK `(assigned_to_id IS NULL) = (assigned_at IS NULL)` |
| `closed_at` | timestamptz | |
| `closed_by_id` | uuid | `REFERENCES staff_user(id) ON DELETE RESTRICT` |
| `created_at` | timestamptz NOT NULL DEFAULT now() | When the first unit became ready |

Constraints: `UNIQUE (tenant_id, outlet_id, id)`; a state CHECK (`OPEN`: no `acknowledged_at`, no `closed_at`; `ACKNOWLEDGED`: assignee and `acknowledged_at` set, no `closed_at`; `DONE` and `CANCELLED`: `closed_at` and `closed_by_id` set). Indexes: unique `delivery_task_active_visit_uq ON delivery_task(visit_id) WHERE status IN ('OPEN','ACKNOWLEDGED')`; `delivery_task_outlet_active_idx ON delivery_task(outlet_id, created_at)` and `delivery_task_assignee_idx ON delivery_task(assigned_to_id)` with the same predicate. Row-level security, in the same migration: one policy `staff_only` for every command, `tenant_id = app_tenant() AND app_staff_in_tenant()`. It is stricter than the standard `tenant_isolation` policy because no guest transaction reads or writes this table. Migration 008 grants the API role full DML on every new table by default, so the migration also revokes `DELETE` (tasks are closed, never deleted).

### Keeping the task in step with the buckets

One function, `dispatch.sync_delivery(visit_id, actor_id, cause)`, runs inside every transaction that changes a bucket (`progress_line`, the bulk order route, undo, void, and "Served" on a task), after the line update and before `append_event`. The table row is already locked there, so two kitchen taps for one visit cannot both create a task.

| Ready units in the visit | Active task | Action |
|---|---|---|
| > 0 | none | Insert a task, routed to the table's waiter; append `delivery.opened` |
| > 0 | exists | Nothing (the screens refetch on `line.progress`) |
| 0 | exists, cause is a `SERVED` move | Task → `DONE`, `closed_by_id = actor_id`; append `delivery.done` |
| 0 | exists, any other cause (cancel, undo) | Task → `CANCELLED`; append `delivery.cancelled` |

### State machine

| From | To | Trigger | Who |
|---|---|---|---|
| (none) | `OPEN` | First unit of the visit becomes ready | System, inside the kitchen's transaction |
| `OPEN` | `OPEN` | Assign, reassign, unassign | Owner, manager |
| `OPEN` | `ACKNOWLEDGED` | Claim ("Got it") | Same rule as calls, with `DELIVERY_ESCALATE_SECONDS` |
| `ACKNOWLEDGED` | `OPEN` | Release, or reassign by a manager | Assignee; owner, manager |
| `OPEN`, `ACKNOWLEDGED` | `DONE` | "Served": the ready units the waiter's screen listed move to served (see below) | Assignee; owner, manager; any on-duty waiter if unassigned |
| `OPEN`, `ACKNOWLEDGED` | `CANCELLED` | Ready units reach zero without being served | System |

"Served" on a task covers what the waiter was shown, not whatever is ready when the tap arrives. The client sends the lines and quantities its task card listed, `{"lines": {"<line_id>": <ready_qty>, …}}` (taken from the `lines` of the task in `GET /staff/outlets/{id}/tasks`); a body without `lines` is refused. The server locks those lines (in `id` order) and moves exactly those quantities from ready to served through the same internal function as `progress_line`. If a listed line is not a line of this visit or now has fewer ready units than stated (an undo or a cancellation got there first), nothing moves and the answer is 409 `REVISION_CONFLICT`; the screen refetches. Units that became ready after the waiter left the pass (another line, or more units of a listed line) stay ready: the task closes `DONE` and `sync_delivery` opens a new task for what is left, routed like any other, so that food never disappears from the kitchen and the delivery list while it is still at the pass. Each line gets its own `line_progress_event` row and `line.progress` event, so the ledger and the phase 2 streams see nothing new.

A waiter carrying only part of the food uses the per-line "Served" button inside the task card (the existing `PATCH /staff/lines/{id}/progress`). That route keeps its role rule (owner, manager, waiter) and does not check the assignee: recording that food reached the table is never blocked. The task closes when the last ready unit is served.

Delivery timings: `DELIVERY_WARN_SECONDS` 120 (amber), `DELIVERY_ESCALATE_SECONDS` 240 (red, manager attention, take-over allowed), measured from `created_at` for colour and from `assigned_at` for take-over.

### Duty and sections

New table `floor_duty`, one row per person per outlet, created the first time they go on duty and never deleted:

| Column | Type | Rule |
|---|---|---|
| `tenant_id`, `outlet_id` | uuid NOT NULL | FK `(tenant_id, outlet_id)` → `outlet(tenant_id, id) ON DELETE RESTRICT` |
| `user_id` | uuid NOT NULL | `REFERENCES staff_user(id) ON DELETE RESTRICT` |
| `on_duty_until` | timestamptz | Null or in the past means off duty |
| `updated_at` | timestamptz NOT NULL DEFAULT now() | |

`PRIMARY KEY (outlet_id, user_id)`, `UNIQUE (tenant_id, outlet_id, user_id)`. Policies: reading needs only the tenant (`tenant_read`, `FOR SELECT USING (tenant_id = app_tenant())`), because routing runs inside the guest's transaction when a guest calls; the table holds user IDs and a timestamp, no names, and no guest route returns it. Inserting and updating also need a signed-in member of the tenant (`staff_insert`, `staff_update`, with `app_staff_in_tenant()`), so a guest context can never change who is on duty. `DELETE` is revoked from the API role.

New column `dining_table.waiter_id uuid`, with FK `(tenant_id, outlet_id, waiter_id)` → `floor_duty(tenant_id, outlet_id, user_id)`. One waiter per table.

Rules:

- Going on duty sets `on_duty_until` to `now() + 12 hours` (`DUTY_HOURS`) or to the `expires_at` of the session it is switched on from, whichever is earlier: a duty never outlasts the session that started it. A duty whose time runs out without a sign-out leaves `waiter_id` and the person's `OPEN` tasks as they were (routing and take-over already treat them as nobody's, because both read `on_duty_until`); the next time that person goes on duty at the outlet, those tables and tasks are released first, so nobody returns to an earlier shift's section. Going off duty sets it to `now()`, clears `waiter_id` on the person's tables and returns their `OPEN` tasks to the unassigned pool; their `ACKNOWLEDGED` tasks stay with them and show on the manager's attention list.
- Duty ends when the person's last live session ends, and only then: signing out of one device while another session is still live changes nothing; signing out of the last one, "sign out of all devices", and setting a new password (change, setup link, reset link) go off duty in every outlet of the account. Deactivating a membership (`TeamService.update`) goes off duty at that outlet in the same transaction. Guest transactions cannot read `staff_membership`, so routing trusts `floor_duty`; these hooks are what keep it honest.
- Owners, managers and waiters can go on duty. Kitchen and cashier cannot.
- A waiter may take a table that has no waiter or whose waiter is off duty, and may drop their own table. Only a manager moves a table from one on-duty waiter to another; a waiter who tries gets 409 `TABLE_TAKEN`.
- A change of role counts like a deactivation: after any membership change, a person who no longer holds an active owner, manager or waiter role at an outlet goes off duty there.
- Routing, used when a call or a delivery task is created and when a visit moves: `assigned_to_id` = the table's `waiter_id` if that person's `on_duty_until > now()`, else null. `assigned_by_id` is null. The status is `OPEN` either way.

## 3. Starting a visit: confirming that guests are really at the table

### Decision

Per-outlet setting `outlet.visit_gate`:

| Value | Meaning |
|---|---|
| `NONE` | Today's behaviour: the first order starts the visit and goes straight to the kitchen |
| `ACCEPT_FIRST_ORDER` (default for new outlets) | The first order starts the visit in `PENDING`. Its orders are held and invisible to the kitchen until a staff member accepts the table with one tap |
| `STAFF_OPENS` | Guests cannot submit an order until staff have opened the table |

`ACCEPT_FIRST_ORDER` is the default because it never leaves a seated guest unable to act: they browse, build a cart and submit without waiting for anyone, and staff act once per visit, at the moment there is something to look at. Where a host seats guests and opens the table, the first order goes straight through, so the mode behaves like `STAFF_OPENS` for restaurants that work that way. `STAFF_OPENS` is the stricter choice for a venue whose QR codes are being abused, at the price of a blocked guest whenever staff forget to open a table.

Staff can open a table in every mode. The setting only decides what a guest's first action does when nobody has.

### Schema

`outlet.visit_gate text NOT NULL CHECK (visit_gate IN ('NONE','ACCEPT_FIRST_ORDER','STAFF_OPENS'))`, added with `DEFAULT 'NONE'` so existing outlets keep their behaviour, then `ALTER COLUMN visit_gate SET DEFAULT 'ACCEPT_FIRST_ORDER'` in the same migration for outlets created later.

`dining_visit`:

| Change | Detail |
|---|---|
| `status` CHECK | `IN ('PENDING','OPEN','CHECKOUT','CLOSED','VOID')` |
| `confirmed_at timestamptz DEFAULT now()` | Null while `PENDING`. The default keeps code that inserts a visit without naming the column valid during the deploy; new code writes null explicitly for `PENDING`. Backfilled with `started_at`. |
| `confirmed_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT` | Null when the visit was started under `NONE` |
| State CHECK (`dining_visit_check`) replaced | `PENDING`: `confirmed_at`, `checkout_at`, `closed_at` all null. `OPEN`, `CHECKOUT`, `CLOSED`: as today plus `confirmed_at IS NOT NULL`. `VOID`: `checkout_at IS NULL AND closed_at IS NOT NULL`. |
| `dining_visit_active_table_uq` recreated | `WHERE status IN ('PENDING','OPEN','CHECKOUT')` |

A status was chosen over a flag on an `OPEN` visit because it fails closed. `kitchen_queue` already filters on `dv.status IN ('OPEN','CHECKOUT')`, so a held order cannot reach the kitchen even if a query is missed. The queries that must gain `PENDING` are the ones that ask "is this table occupied": `bootstrap_access`, `place_order`, `tables_snapshot` and `table_delete`. They take the list from one constant, `ACTIVE_VISIT = ('PENDING','OPEN','CHECKOUT')`. `start_checkout` and `progress_line` test for `CLOSED` only; both are changed to require `OPEN` or `CHECKOUT`, so a held line cannot be progressed and a pending visit cannot be checked out.

No column is added to `orders`. An order is held exactly when its visit is `PENDING`.

### Visit state machine

| From | To | Trigger | Who |
|---|---|---|---|
| (none) | `OPEN` | First guest order or call under `NONE`; staff opens the table; staff places the first order | Guest; owner, manager, waiter |
| (none) | `PENDING` | First guest order under `ACCEPT_FIRST_ORDER`; first guest call under either gated mode | Guest |
| `PENDING` | `OPEN` | Accept | Owner, manager, waiter |
| `PENDING` | `VOID` | Reject (reason required) | Owner, manager, waiter |
| `OPEN` | `VOID` | Release a table that has no live units (no orders, or every unit cancelled); otherwise 409 `VISIT_HAS_ORDERS`. No reason is required ("Table released" is recorded) | Owner, manager, waiter |
| `OPEN` ↔ `CHECKOUT` → `CLOSED` | | Unchanged | Owner, manager, cashier |

Accept, in one transaction (table row, then visit row): set `OPEN`, `confirmed_at`, `confirmed_by_id`; audit `visit.accepted`; append `visit.opened`, then one `order.placed` per held order in `placed_at` order. The kitchen alert from phase 2 therefore fires at acceptance and needs no change. Accepting a visit that is already `OPEN` or `CHECKOUT` answers 200 and changes nothing (two staff tapping at once).

Void, in one transaction: cancel every queued unit of the visit (`line_progress_event` rows `QUEUED → CANCELLED` with the reason, which the existing CHECK allows; nothing else can exist, because held lines cannot be progressed and a released table has no live units); resolve open service requests with the actor as `resolved_by_id`; set `VOID` and `closed_at`; increment `dining_table.next_visit_number`; revoke every `browser_access` of that table generation; audit `visit.voided` with the reason; append `visit.voided`. No `closure_record` is written: a void visit has no bill.

### What guests can do, by mode and visit state

| Visit | `NONE` | `ACCEPT_FIRST_ORDER` | `STAFF_OPENS` |
|---|---|---|---|
| None | Order starts an `OPEN` visit | Order starts a `PENDING` visit and is held | Order refused, 409 `TABLE_NOT_OPEN` |
| `PENDING` | Order is held | Order is held (at most 5 held orders per visit, then 409 `TOO_MANY_PENDING`) | Order refused, 409 `TABLE_NOT_OPEN` |
| `OPEN` | Order goes to the kitchen | Same | Same |

Calls are allowed in every cell. Held orders append `order.held` instead of `order.placed`.

### Guest experience

- `ACCEPT_FIRST_ORDER`: the order is submitted and the cart is cleared, as today. The orders tab shows the order under a banner "Waiting for the team to confirm your table" with no expected time and a "Call waiter" button. On `visit.opened` the banner goes and the normal status and expected time appear. On `visit.voided` the next request returns 401 and the app shows "The team could not confirm this table. Please ask a team member, then scan the code again."
- `STAFF_OPENS`: the cart stays on the phone (it is already kept in `localStorage` and cleared only after a successful order). The cart button reads "Ask the team to open your table" and sends a call. On `visit.opened` it becomes "Place order" with the cart intact.

### Staff experience

A pending visit appears at the top of the waiter and manager screens with the table label, its age, and the held items and notes. Buttons: "Accept" and "Not our guest" (asks for a reason, offering "Nobody at the table" and "Other"). It turns amber after `PENDING_WARN_SECONDS` (120). Pending visits never expire on their own.

Opening a table (`POST /staff/tables/{id}/open`) creates an `OPEN` visit with no orders. If the table has a `PENDING` visit it answers 409 `VISIT_PENDING` and the screen shows the accept dialog; this stops a host from accepting, unseen, an order that arrived a second earlier. If the table is already `OPEN` or `CHECKOUT` it returns the visit with 200.

### What this does and does not stop

It stops remote orders reaching the kitchen. It does not stop a person with a photo of the QR from calling a waiter to an empty table or from submitting an order that staff then reject; each attempt costs staff one tap and ends that person's access. The existing limits apply (6 calls and 10 orders per minute per access, 120 scans per minute per address). A manager who sees repeated rejections on one table rotates its QR, which already revokes every access.

## 4. Table-wide view for guests

- `GET /api/v1/orders` returns every order of the guest's current visit, oldest first, each with `placed_from_this_phone` (true when `orders.browser_access_id` is the caller's) and `source` (`CUSTOMER` or `STAFF`). `GET /api/v1/orders/{id}` accepts any order of that visit.
- New `GET /api/v1/table` is the one snapshot the guest app refetches on events:

```json
{
  "table_label": "T5",
  "visit_gate": "ACCEPT_FIRST_ORDER",
  "visit": {"id": "UUID", "status": "OPEN", "started_at": "…"},
  "orders": [{"id": "UUID", "display_ref": "T5-12-1", "placed_from_this_phone": true,
              "source": "CUSTOMER", "held": false, "placed_at": "…",
              "expected_ready_at": "…", "subtotal_paise": 59800, "lines": []}],
  "requests": [{"id": "UUID", "kind": "WAITER", "status": "ACKNOWLEDGED",
                "reasons": ["WATER"], "note": "", "acknowledged_name": "Ravi"}],
  "table_subtotal_paise": 59800
}
```

- "The guest's current visit" is defined in one function used by all three routes: the active visit of `access.table_id` whose `visit_number = access.expected_visit_number`, for an access that is neither revoked nor expired. It does not depend on `browser_access.visit_id`, so a guest who scanned before the first order sees the table's orders without having ordered. Another table's visit can never match, and an access from an earlier visit of the same table has a different generation and is revoked at close.
- Lines include item, portion, modifiers, quantities by state and notes. Each order also carries `held`; each request also carries `requested_at`. The response never contains `browser_access_id`, staff IDs or anything about other tables.
- The orders tab becomes "Your table": one list, orders from this phone tagged "From this phone", staff-entered orders tagged "Added by the team", and a running table subtotal with the existing "taxes are added at billing" note.

Privacy position: a table is one bill, so everything ordered at the table, including notes, is visible to everyone at the table and to the staff. The note field's hint changes to "Visible to your table and the kitchen". There is no personal data in the view: guests have no names or accounts. Anyone who holds the QR and scans it while the visit is active can read the table's items and notes; this is accepted for this phase and raised as an open question.

## 5. Role-specific staff views

### Structure and routing

`StaffApp.tsx` becomes a shell (sign-in, outlet choice, top bar, navigation) and the views move to `frontend/src/staff/`: `KitchenView`, `WaiterView`, `FloorView`, plus the existing Tables (cashier checkout), Menu, Settings and Team sections, which keep their behaviour. The guest menu and cart are extracted from `App.tsx` into a `MenuBrowser` component so staff order entry reuses them.

| Roles held at the outlet | Views offered | Lands on |
|---|---|---|
| `KITCHEN` | Kitchen | Kitchen |
| `WAITER` | Waiter | Waiter |
| `CASHIER` | Tables (billing) | Tables |
| `OWNER`, `MANAGER` | Floor, Kitchen, Waiter, Tables, Menu, Settings, Team | Floor |

A person with several roles gets the union. Every role is also offered **Account** (own password, sessions and sign-out; labelled "Team" for owners and managers, where it also manages the team), because that screen holds the only sign-out on a phone. The landing view is the first held of Floor, Waiter, Kitchen, Tables. A signed-in account with no active membership anywhere (a deactivated member can still sign in) sees a "No restaurant access" screen with a sign-out button and nothing else. The switcher is the sidebar on wide screens and the bottom bar on phones, showing only the views offered (at most five; Menu, Settings and Team collapse into "More"). The view is in the URL (`/staff/kitchen`, `/staff/waiter`, `/staff/floor`, …) and the last choice per outlet is kept in `localStorage`. Hiding a view is presentation only; every route enforces its roles.

All three operational views read `GET /staff/outlets/{id}/tasks` and `GET /staff/outlets/{id}/tables` (or `/queue`), refetch (debounced, as in phase 2) when `useEventStream` delivers an event for the outlet, and poll every 10 seconds when the stream is down. A button shows a pending state while its request runs and the screen then shows the refetched snapshot; a 409 shows a toast and refetches. (Optimistic updates were dropped while planning: with events and a refetch arriving within about a second, they add rollback paths and little speed.)

### Kitchen display

- One ticket per order, built by grouping `/queue` lines on `order_id`, ordered first in, first out by `released_at`. Held orders never appear.
- Ticket header: table label at 40 px, order reference, minutes since release, the phase 2 "due 7:24 pm" time, "Staff order" tag when `source = 'STAFF'`.
- Each line: quantity at 28 px bold, item and portion at 22 px, each modifier on its own line. Notes sit in a full-width highlighted block directly under the line, never truncated.
- Age colour per ticket compares the minutes since release with the largest `estimate_max_minutes_snapshot` among the ticket's unfinished lines: neutral below 75% of it, amber from 75%, red once it is exceeded. A ticket whose estimates are all zero (the column default) uses 10 and 20 minutes. `expected_ready_at` is not used for colour: it is relative to now and slides later when the kitchen stalls, so it can never be overdue.
- Tapping a line moves all its units one step (queued → preparing → ready). A ticket button moves every line: "Start all", then "All ready" (`POST /staff/orders/{id}/progress`). A long press, or the "more" button beside a line with several units, opens a quantity stepper for partial moves (nothing is reachable by long press alone). After every tap a snackbar offers "Undo" for 10 seconds.
- Layout: tickets flow in columns on a tablet or wall screen (minimum column width 320 px) and stack in one column on a phone. A third strip, "At the pass", lists delivery tasks by table with the runner's name, or "No runner" in red after `DELIVERY_WARN_SECONDS`.
- The new-order sound from phase 2 plays on `order.placed`. The view requests a screen wake lock where the browser supports it. Opening a ticket marks the order seen (existing route).
- The kitchen cannot cancel, cannot mark served and cannot assign.

### Waiter view (phone first)

- Header: outlet name and a duty switch. Off duty, the view shows only the switch and "Go on duty to receive tasks".
- "My tables": chips for the tables whose `waiter_id` is this person, with "Edit" opening a checklist of tables (disabled rows for tables held by another on-duty waiter).
- "Now": this waiter's tasks in one list. Order: pending tables to confirm on their tables, unacknowledged calls, unacknowledged deliveries, then acknowledged tasks, each group oldest first. A card shows the table label large, what it is ("Call: water" with the note, or "Deliver" with the ready items and quantities), an age counter in the escalation colour, and one full-width button: "On my way" or "Got it", which then becomes "Done" or "Served". A delivery card expands to per-line "Served" buttons. A visible "Can't do it" button releases the task (a long press alone would be undiscoverable).
- "Up for grabs": unassigned tasks and tasks open to take-over, each with "Take".
- A new or newly assigned task plays a short sound and vibrates (`navigator.vibrate`) while the view is open.
- Tables tab: the waiter's tables with state; tapping one opens a sheet with the visit's orders, "Add order", "Open table" or "Accept / Not our guest", and "Release table".
- Phone rules for every staff view: one column at 360 px with no horizontal scrolling, touch targets at least 48 px high, primary actions within thumb reach in the lower half, no action available only on hover, text at least 16 px, bottom bar clear of the safe-area inset.

### Manager and host view (Floor)

- Header: counts (tables occupied, pending, unassigned tasks, oldest waiting task) and the "Accept new orders" switch, which calls the existing `PATCH /staff/outlets/{id}/ordering` after a confirmation.
- "Needs attention": pending visits, unassigned tasks, escalated tasks, and acknowledged tasks whose waiter went off duty. Each row has the action that clears it.
- Table grid: two columns on a phone, more from 768 px. A tile shows the label, capacity, the waiter's initials, the age of the oldest waiting thing, and one state, chosen in this order:

| State | Condition |
|---|---|
| Waiting for confirmation | Visit `PENDING` |
| Calling | An unresolved call |
| Food ready | An active delivery task |
| Bill requested / Checkout | Unresolved `BILL` call, or visit `CHECKOUT` |
| Dining | Visit `OPEN` with orders |
| Seated | Visit `OPEN` without orders |
| Free | No active visit |

- Table sheet: orders of the visit, "Open table", "Accept / Not our guest", "Add order", "Assign waiter", "Move to another table", "Release table", and the existing QR actions.
- Assigning a task: tap it, pick from the on-duty list (name, number of open tasks, whether the table is in their section). "Unassign" returns it to the pool.
- "Team on duty": who is on duty and their tables; a manager can switch someone off duty.

### Cashier

Unchanged until phase 4: the Tables section with the visit summary, checkout and billing attestation. The cashier keeps the right to resolve a service request.

## 6. Undoing a mis-tapped status

### Rules

- Only the latest progress event of a line can be undone: its `line_revision` must equal the line's current `revision`. Anything that touched the line afterwards blocks the undo (409 `UNDO_NOT_LATEST`).
- Who and how long: the person who made the move, within 120 seconds, with no reason; an owner or manager, for anyone's move, within 15 minutes, with a reason. After that: 409 `UNDO_EXPIRED`. Both values are in `SERVICE_TIMINGS`.
- The person undoing must still hold a role allowed to make the original move.
- Not undoable: a cancellation (409 `UNDO_NOT_ALLOWED`; it needed a manager and a reason, and the dish is ordered again instead), and an undo itself (409 `UNDO_NOT_LATEST`; the forward tap is repeated instead).
- Allowed while the visit is `OPEN` or `CHECKOUT`. Undoing a served unit during checkout makes it outstanding again, which blocks billing until it is served; that is the truthful state.

### Recording it in the append-only ledger

Nothing is updated or deleted. An undo is a new `line_progress_event` row that points at the row it reverses:

| Change to `line_progress_event` | Detail |
|---|---|
| New column `reverses_id bigint` | Composite FK `(line_id, reverses_id)` → `line_progress_event(line_id, id) ON DELETE RESTRICT` (so an undo can only point at an event of its own line; needs the new `UNIQUE (line_id, id)`), with a unique index on `reverses_id`, so an event is reversed at most once |
| `from_state` CHECK | Adds `'SERVED'` |
| `to_state` CHECK | Adds `'QUEUED'` |
| Pair CHECK (`line_progress_event_check`) replaced | `reverses_id IS NULL` and one of today's forward pairs; or `reverses_id IS NOT NULL` and one of `PREPARING → QUEUED`, `READY → PREPARING`, `SERVED → READY` |
| New CHECK | `reverses_id IS NULL OR length(btrim(coalesce(reason, ''))) > 0`. The service writes "Undo" when the actor undoes their own move and the manager's reason otherwise. |

The service copies the reversed event's quantity. The app role still has only `INSERT` on the table. `db/tests/001_integrity.sql` gains cases for a reverse pair without `reverses_id` (rejected) and a second reversal of one event (rejected).

Transaction (table row, visit check, line row `FOR UPDATE`): verify the rules, move the quantity back, `revision + 1`, clear `served_at` if `served_qty` returns to zero and `ready_at` if `ready_qty + served_qty` returns to zero, insert the reversing row, run `sync_delivery` (a reversed `READY` closes an emptied task as `CANCELLED`; a reversed `SERVED` reopens delivery through the normal "ready units exist" rule), audit `line.progress_undone` with before and after buckets, append `line.reverted`.

## 7. Staff placing an order for a guest

`POST /api/v1/staff/tables/{table_id}/orders` with the same body as the guest route and a required `Idempotency-Key`.

- `place_order` is split: `_validate_lines` (availability, version, price and modifier checks under locks) and `_insert_order` are shared; `place_guest_order` and `place_staff_order` differ in who is checked and what is written. A staff order has `source = 'STAFF'`, `created_by_staff_id` set and `browser_access_id` null, which the existing CHECK on `orders` requires.
- Idempotency keys share the per-outlet namespace. A repeated key returns the first order if `created_by_staff_id` and the request hash match, otherwise 409 `IDEMPOTENCY_CONFLICT`.
- No visit: one is created `OPEN`, confirmed by this staff member, in every mode. `PENDING` visit: 409 `VISIT_PENDING` (accept or reject it first). `CHECKOUT`: 409 `VISIT_IN_CHECKOUT`.
- `ordering_enabled = false` does not block staff orders. The pause exists to stop guest phones when the kitchen is overloaded; staff at the table can judge that themselves.
- Lock order, audit (`order.placed_by_staff`) and event (`order.placed`) follow the guest path.
- Entry points: "Add order" on the table sheet in the Waiter and Floor views. It opens `MenuBrowser` full screen with a "Ordering for T5" bar; the cart lives in memory, not in `localStorage`, so two tables cannot be mixed up.

## 8. Moving a visit; merging tables

### Move (in scope)

`POST /api/v1/staff/visits/{visit_id}/move {to_table_id}`, owners and managers.

Preconditions: the visit is `PENDING` or `OPEN` (cancel checkout first otherwise); the target is an active table of the same outlet with no active visit (409 `TABLE_OCCUPIED`).

Why it needs a schema change: `browser_access` references `dining_visit(tenant_id, outlet_id, table_id, id)` and `dining_visit(tenant_id, outlet_id, id, visit_number)`. Moving a visit changes both `table_id` and `visit_number` (the number is per table and is checked against `dining_table.next_visit_number` on every order). Both foreign keys are recreated with `ON UPDATE CASCADE`; the migration finds them in `pg_constraint` by their column lists because one of the generated names is truncated.

Transaction:

1. Lock both table rows in ascending `id` order, then the visit row. Re-read `visit.table_id` after locking and fail with 409 `REVISION_CONFLICT` if it changed. Every other function that finds a visit's table before locking it (`locked_visit`, line progress, task actions, the guest's order and call) makes the same check.
2. Bind every live, unbound access of the source table's generation to the visit, so guests who scanned but have not ordered move with their party.
3. `UPDATE dining_visit SET table_id = target, visit_number = target.next_visit_number, revision = revision + 1`. The cascades carry `table_id` and `expected_visit_number` to the bound accesses. Guests keep their cookie.
4. Increment the source table's `next_visit_number`, so no access is left on the old generation and a later visit there cannot reuse display references such as `T5-12-1`.
5. Re-route the visit's `OPEN` calls and delivery task to the target table's waiter; `ACKNOWLEDGED` ones stay with their waiter.
6. Audit `visit.moved` (before and after table), append `visit.moved`.

Orders keep the display references they were given; new orders use the new table's label. Kitchen tickets and tasks show the current table because they join through the visit. The guest app refetches `/access` on `visit.moved` and shows "You are now at {label}".

### Merge (out of scope)

Merging means two visits become one bill. Orders, accesses, display references and `closure_record` (unique per visit) all hang on the visit, and what a bill is will be defined in phase 4. Building merge now would mean rewriting visit ownership twice. Until then a party across two tables is two visits settled together at the counter, or staff move one party and enter further orders on the remaining table.

## 9. Routes, events and roles

### Routes

All paths are under `/api/v1`. Staff routes use the default staff limit (600 per minute per session) unless stated.

| Method | Path | Decorator | Entity | Roles | Limit |
|---|---|---|---|---|---|
| POST | `/service-requests` (changed) | `guest_route` | | | `SERVICE_REQUEST` 6/min per access |
| GET | `/table` | `guest_route` | | | Guest default 120/min |
| GET | `/orders`, `/orders/{order_id}` (changed) | `guest_route` | | | Guest default; POST keeps `ORDER` |
| POST | `/staff/tables/{table_id}/open` | `staff_route` | `table` | Owner, manager, waiter | |
| POST | `/staff/tables/{table_id}/orders` | `staff_route` | `table` | Owner, manager, waiter | New `STAFF_ORDER` 30/min per staff user |
| PUT | `/staff/tables/{table_id}/waiter` `{user_id \| null}` | `staff_route` | `table` | Owner, manager, waiter (self only) | |
| POST | `/staff/visits/{visit_id}/accept` | `staff_route` | `visit` | Owner, manager, waiter | |
| POST | `/staff/visits/{visit_id}/void` `{reason}` | `staff_route` | `visit` | Owner, manager, waiter | |
| POST | `/staff/visits/{visit_id}/move` `{to_table_id}` | `staff_route` | `visit` | Owner, manager | |
| GET | `/staff/outlets/{outlet_id}/tasks` | `staff_route` | `outlet` | All staff | |
| GET, PUT | `/staff/outlets/{outlet_id}/duty` `{on_duty, user_id?}` | `staff_route` | `outlet` | GET: all staff. PUT: owner, manager, waiter for themselves; owner, manager for another person (off only) | |
| POST | `/staff/service-requests/{request_id}/assign` `{user_id \| null}` | `staff_route` | `request` | Owner, manager | |
| POST | `/staff/service-requests/{request_id}/claim`, `/release` | `staff_route` | `request` | Owner, manager, waiter | |
| POST | `/staff/service-requests/{request_id}/resolve` (changed) | `staff_route` | `request` | Owner, manager, waiter, cashier | |
| POST | `/staff/deliveries/{delivery_id}/assign` `{user_id \| null}` | `staff_route` | `delivery` | Owner, manager | |
| POST | `/staff/deliveries/{delivery_id}/claim`, `/release`, `/served` | `staff_route` | `delivery` | Owner, manager, waiter | |
| POST | `/staff/orders/{order_id}/progress` `{to_state}` | `staff_route` | `order` | Owner, manager, kitchen; `to_state` is `PREPARING` or `READY` | |
| POST | `/staff/lines/{line_id}/undo` `{expected_revision, reason?}` | `staff_route` | `line` | Owner, manager, kitchen, waiter, then the rules of section 6 | |
| PATCH | `/staff/outlets/{outlet_id}/ordering` (changed: accepts `visit_gate`) | `staff_route` | `outlet` | Owner, manager | |
| GET | `/staff/outlets/{outlet_id}/tables`, `/queue`, `/service-requests` (changed) | `staff_route` | `outlet` | All staff | |

`resolve_entity` gains one kind, `delivery` → `delivery_task`, and `LABELS` gains "Delivery task". Everything else resolves through existing kinds.

Snapshot changes: `/tables` adds `waiter_id`, the `PENDING` status, `confirmed_at`, `order_count`, `bill_requests`, `ready_units` and `waiting_since`; `open_requests` counts every unresolved call and `unseen_orders` leaves out held orders. `/queue` adds `released_at`, `source`, `seen_at` and `estimate_max_minutes` (the kitchen display's "New" tag and age colour need them). `/tasks` returns `{requests, deliveries, pending_visits, duty, timings}`; requests and deliveries carry the table label, assignee ID and name, and all timestamps; deliveries carry their ready lines.

New error codes: `TABLE_NOT_OPEN`, `VISIT_PENDING`, `TOO_MANY_PENDING`, `NOTHING_TO_BILL`, `TABLE_OCCUPIED`, `TASK_TAKEN`, `TASK_CLOSED`, `NOT_ON_DUTY`, `UNDO_EXPIRED`, `UNDO_NOT_LATEST`, and, added while planning, `TABLE_UNAVAILABLE`, `VISIT_HAS_ORDERS`, `TABLE_TAKEN`, `UNDO_NOT_ALLOWED` (all 409).

### Events

Payloads hold IDs, state codes and quantities only: no names, notes or prices. The payload column is what staff streams receive. For the types marked "Yes" the type is added to the phase 2 guest allow-list; a guest still receives `{id, type}` and nothing else, and reads details from `GET /table`.

| Event | Payload (staff stream) | Added to guest allow-list |
|---|---|---|
| `visit.pending` | `visit_id`, `table_id` | Yes |
| `visit.opened` | `visit_id`, `table_id`. On accept, when staff open a table, and when a staff order starts the visit | Yes |
| `visit.voided` | `visit_id`, `table_id` | Yes |
| `visit.moved` | `visit_id`, `from_table_id`, `to_table_id` | Yes |
| `order.held` | `order_id`, `table_id` | Yes |
| `order.placed` (existing; now also on acceptance and for staff orders) | `order_id`, `display_ref`, `table_id` | Already listed |
| `line.progress` (existing) | `line_id`, `to_state`, `quantity` | Already listed |
| `line.reverted` | `line_id`, `from_state`, `to_state`, `quantity` | Yes |
| `service_request.opened` (existing) | `request_id`, `kind` | Already listed |
| `service_request.updated` | `request_id` | Yes |
| `service_request.acknowledged` | `request_id` | Yes |
| `service_request.released` | `request_id`. Also appended when a manager reassigns or unassigns an acknowledged call, since guests were shown a name and `.assigned` is not on their list | Yes |
| `service_request.resolved` (existing) | `request_id` | Already listed |
| `service_request.assigned` | `request_id`, `assigned_to_id` (null when unassigned) | No |
| `delivery.opened`, `delivery.assigned` | `task_id`, `table_id`, `assigned_to_id` | No |
| `delivery.acknowledged`, `delivery.released`, `delivery.done`, `delivery.cancelled` | `task_id`, `table_id` | No |
| `duty.changed` | `user_id`, `on_duty` | No |
| `table.waiter_changed` | `table_id`, `waiter_id` | No |

Every event except `duty.changed` and `table.waiter_changed` is written with `visit_id`.

### Writing rules

- Lock order for every state change: `dining_table` row first (two rows in ascending `id` for a move), then `browser_access` or `dining_visit`, then `order_line` rows in `id` order, then the `service_request` or `delivery_task` row, and `append_event` last. Task actions read the task without a lock to find its table, lock the table, then lock the task and check its state again.
- Staff-initiated changes write an `audit_event` and a `domain_event`. Guest-initiated changes (order, call) write a `domain_event` only, as `place_order` does today. Automatic routing is visible on the row (`assigned_by_id` null).
- Task logic lives in a new module `api/dispatch.py` (`route`, `assign`, `claim`, `release`, `sync_delivery`), written once and used for both tables.

### Role matrix

| Action | Owner, manager | Waiter | Kitchen | Cashier |
|---|---|---|---|---|
| Open a table, accept or reject a pending visit, release an empty table | Yes | Yes | No | No |
| Place an order for a guest | Yes | Yes | No | No |
| Move a visit | Yes | No | No | No |
| Change `visit_gate`, pause ordering | Yes | No | No | No |
| Go on or off duty | Self; switch others off | Self | No | No |
| Set a table's waiter | Anyone on duty | Self, on a table with no on-duty waiter; drop own table | No | No |
| Assign or reassign a task to someone | Yes, to anyone on duty | No | No | No |
| Claim a task | Yes, when on duty | When on duty: own, unassigned, or unacknowledged past the escalation time | No | No |
| Release a task | Own; or unassign anyone's | Own | No | No |
| Resolve a call | Yes | Own or unassigned | No | Yes (as today) |
| Mark a delivery task served | Yes | Own or unassigned | No | No |
| Mark a line served | Yes | Yes | No | No |
| Move lines to preparing or ready | Yes | No | Yes | No |
| Cancel units | Yes | No | No | No |
| Undo a move | Own within 2 minutes; anyone's within 15 minutes with a reason | Own within 2 minutes | Own within 2 minutes | No |
| Checkout and billing | Yes | No | No | Yes |

A waiter can never assign a task to another person or take an acknowledged task from another waiter. A task can be assigned only to someone on duty at the outlet (409 `NOT_ON_DUTY`).

## Data migration and rollout

Phase 2 ends at migration 014.

| Migration | Content |
|---|---|
| `015_visit_gate_and_states` | `outlet.visit_gate` (existing rows `NONE`, new default `ACCEPT_FIRST_ORDER`); `dining_visit` `PENDING` and `VOID`, `confirmed_at` (backfilled from `started_at`), `confirmed_by_id`, replaced CHECK and partial unique index |
| `016_floor_duty_and_sections` | `floor_duty` with its policy; `dining_table.waiter_id` |
| `017_service_request_dispatch` | New columns, CHECKs and indexes on `service_request`. Before creating the per-visit unique index it keeps the oldest unresolved request per visit and kind and deletes later duplicates (the table is not a ledger; each removal gets an `audit_event` row `service_request.duplicate_removed` and the count is reported with `RAISE NOTICE`) |
| `018_delivery_task` | Table, indexes, policy; `resolve_entity` replaced to add `delivery`; one task inserted, unassigned, for each active visit that has ready units |
| `019_line_progress_undo` | `UNIQUE (line_id, id)` (replacing the plain index on the same columns), `reverses_id` with its composite FK and unique index, widened state CHECKs, replaced pair CHECK, undo-reason CHECK |
| `020_visit_move_cascades` | The two `browser_access` → `dining_visit` foreign keys recreated with `ON UPDATE CASCADE` |

Existing data: every open visit becomes a confirmed `OPEN` visit and continues. Open calls stay `OPEN` and unassigned. Nobody is on duty and no table has a waiter, so all work lands in the unassigned pool until staff switch duty on.

Nothing changes for a restaurant on deploy: `visit_gate` is `NONE`, calls and deliveries are visible to everyone as unassigned work, and the old screens' functions are all present in the new views.

Deploy order:

1. Apply the migrations and deploy the code in one step outside service hours. The schema changes are additive for the old code except one: with the per-visit unique index in place, old code answers 500 when a second phone at a table calls a waiter. The window must be short.
2. Smoke flow: scan, call, order, progress, serve, checkout.
3. Per restaurant, in the portal: staff go on duty and take their tables; then the manager switches `visit_gate` to `ACCEPT_FIRST_ORDER` in Settings. The setting takes effect for the next visit that starts.
4. Fallback: set `visit_gate` back to `NONE` (pending visits can still be accepted or rejected). A code rollback is safe as long as no `PENDING` or `VOID` visit exists; the old code treats those tables as free.

`tests/factory.py` creates outlets with `visit_gate = 'NONE'` unless a test asks otherwise, so the phase 1 and 2 suites keep their meaning.

## Tests

| Suite | Cases |
|---|---|
| Isolation (existing, automatic) | `delivery_task` and `floor_duty` have row-level security and a policy; every new staff route called with another tenant's IDs returns 403 or 404 and changes nothing; every new view carries a route decorator. The route-isolation factory learns the `delivery` kind. |
| Calls | A call before any order succeeds and starts a visit in the state the mode requires; a second phone gets the same row with 200 and merged reasons; `BILL` without an order is refused; calls work while ordering is paused; the guest snapshot shows a name only after acknowledgement and never a staff ID. |
| Call and delivery state rules | Every row of both state machines and of the role matrix, including: waiter cannot assign; waiter cannot claim another's acknowledged task; take-over refused before the escalation time and allowed after it (clock frozen); kitchen cannot mark served; assignment to an off-duty person refused; cashier can still resolve. |
| Delivery sync | First ready unit creates one task routed to the table's waiter; more ready units reuse it; serving the last ready unit closes it `DONE`; cancelling or undoing the last ready unit closes it `CANCELLED`; "Served" on a task writes one ledger row per line; the bulk order route moves every line in one transaction. |
| Duty and sections | Routing follows `waiter_id` only while on duty; going off duty clears tables and returns open tasks; expiry after 12 hours or with the session it was started from; the last sign-out, sign-out everywhere, a new password and membership deactivation go off duty; a duty that ran out hands no section back. |
| Visit gate | Each cell of the mode table in section 3; held orders are absent from `/queue` and produce no `order.placed`; accept releases them in order and emits the events; reject cancels lines with ledger rows, revokes accesses and advances the generation; opening a table with a pending visit returns `VISIT_PENDING`; checkout and line progress are refused on a pending visit. |
| Table view | Two accesses at one table see the same orders with the right `placed_from_this_phone`; an access that scanned before the visit sees them without ordering; an access at another table, and an access from the table's previous visit, see none; the response has no access or staff identifiers. The guest stream delivers the visit's events to an access that never ordered, emits only `id` and `type` for the newly listed types, and emits nothing for `delivery.*`, `duty.*`, `service_request.assigned` or another table's visit. |
| Undo | Own undo inside the window; refused after it; manager undo needs a reason; only the latest event; not a cancellation; not twice; timestamps cleared; the database rejects a reverse pair without `reverses_id`. |
| Staff orders | Creates the visit when needed; allowed while ordering is paused; refused on pending and checkout visits; idempotent retry; price-change and availability checks still apply. |
| Move | Bound and unbound accesses follow the visit and can order at the new table; the source generation advances; an occupied target is refused; open tasks are re-routed. |
| Concurrency (real commits, marked) | Two waiters claim one task: exactly one 200, one `TASK_TAKEN`, one assignee. Two guests call at once at a table with no visit: one visit, one request. Two kitchen taps make two lines of one visit ready at once: one delivery task. A guest order racing an accept: the order is either held and released or placed normally, never lost and never doubled. Two moves into the same free table: one succeeds. Claim racing "Served" on the same task: no deadlock, consistent final state. |
| Frontend | `npm run build` passes. The repository has no component-test runner, so the role-to-view table and each card's button sequence are covered by a committed Playwright suite (`frontend/e2e`, Chromium, run against the local stack, not yet in CI), which also asserts a 44 px minimum tap target for the new controls on a 390 × 844 phone; plus a manual pass of the three views at 360 × 640. |

## Done when

- A guest who has only scanned taps "Call waiter" once; the table's on-duty waiter sees the call within the stream's delivery time, taps "On my way", and the guest's screen shows that waiter's first name.
- An unacknowledged call turns amber at 60 seconds and red at 120, appears on the manager's attention list, and can then be taken by another waiter but not before.
- When the kitchen marks food ready, exactly one delivery task exists for the table, assigned to the section waiter or shown as unassigned; "Served" moves every ready unit and closes it.
- With `visit_gate = 'ACCEPT_FIRST_ORDER'`, an order placed from a fresh scan does not appear on the kitchen display until a staff member accepts the table, and never appears if it is rejected.
- Two phones at one table show the same list of orders, each marking its own.
- A kitchen-only account lands on the kitchen display and cannot reach the waiter or floor views or their routes; a manager can switch between all of them.
- A cook who taps "Ready" by mistake can undo it within two minutes, the ledger shows both rows, and nothing was updated or deleted.
- A waiter can enter an order for a table from their phone, and it appears in the guests' table view marked "Added by the team".
- A manager moves a party to a free table and the guests keep ordering without scanning again.
- The isolation, state-rule and concurrency suites pass in CI, and an existing restaurant sees no change in behaviour until it switches duty on or changes `visit_gate`.

## Open questions for the product owner

Each has a default that the build will use unless told otherwise.

1. **Default protection for new restaurants.** Should a guest's first order wait for one staff tap (`ACCEPT_FIRST_ORDER`), or should guests be unable to order until staff open the table (`STAFF_OPENS`)? Default: `ACCEPT_FIRST_ORDER`; each restaurant can change it in Settings.
2. **Who may accept a table.** Waiters as well as managers, or managers only? Default: waiters too, since they are the ones standing at the table.
3. **Receptionist permissions.** There is no host role. A receptionist who assigns waiters and moves tables needs the manager role today, which also lets them edit the menu, cancel items and manage the team. Default: use the manager role in this phase; add a restricted `HOST` role later if wanted.
4. **Timings.** Calls: amber at 60 seconds, red at 120. Food at the pass: amber at 2 minutes, red at 4. Undo: 2 minutes for your own tap, 15 minutes for a manager. Default: these values, one set for all restaurants.
5. **Reason chips.** Water, Cutlery, Bill, Something else. Default: this fixed list for every restaurant.
6. **Joining a table's view.** Anyone who scans the QR during a visit sees the table's items and notes. Should a new phone need a short code shown on a phone already at the table? Default: no code; notes are labelled as visible to the table.
7. **Staff orders while guest ordering is paused.** Default: allowed.

## Revisions made while planning (2026-12-01)

Phase 2 was finished after this document was written. Its assumptions were checked against the code on `phase2-realtime-ops`: the migration numbers (phase 2 ends at 014, so this phase uses 015 to 020), the guest stream (`api/streams.py`), the stream routes and their caps, `api/eta.py`, the frontend hooks and the Compose services all match what is described above. The corrections and the details settled while writing the plan are marked in place; in summary:

| Where | Change |
|---|---|
| Context | Findings re-checked on the phase 2 branch. Two phase 2 review changes matter here: a poll also sounds the kitchen alert (so held orders are not counted as unseen), and progressing a line marks its order seen (the new bulk and delivery routes do the same). |
| 1 | `acknowledged_name` is at most 40 characters with a fallback; an inactive table answers `TABLE_UNAVAILABLE`; a task whose assignee is no longer on duty can be claimed; a manager on duty may claim at any time. |
| 2 | `delivery_task` is readable and writable by staff of the tenant only; `floor_duty` is readable with a tenant and writable by staff only; `DELETE` on both is revoked from the API role; `TABLE_TAKEN`; a role change can end duty. |
| 3 | `VISIT_HAS_ORDERS`; releasing needs no reason; accept is idempotent. |
| 4 | `held` on orders and `requested_at` on requests in the guest snapshot. |
| 5 | Account is offered to every role; the no-access screen; pending state instead of optimistic updates; no action by long press alone; `/queue` and `/tables` carry a few more fields. |
| 6 | `UNDO_NOT_ALLOWED`; an undo can only point at an event of its own line. |
| 8 | Every function that looks a table up before locking it re-checks the visit's table. A guest who scanned the (free) target table before a move sees the moved party's visit, exactly as anyone who scans a table during a visit does. |
| 9 | Four more error codes; when `service_request.released` and `visit.opened` are appended. |
| Migrations | 017 audits each removed duplicate; 019 adds `UNIQUE (line_id, id)`. |
| Tests | Frontend behaviour is covered by a Playwright suite instead of component tests. |

## As built

Where the implementation on `phase3-service-flow` differs from the design as first written. Items 1, 2, 4 and 5 were also corrected in place above; the others are recorded only here. `docs/api.md` and `docs/schema.md` describe the result.

| # | Where | As built |
|---|---|---|
| 1 | 2, "Served" on a delivery task | The design moved every ready unit of the visit. The route now requires a body, `{"lines": {"<line_id>": <quantity>}}`, listing what the waiter's screen showed (400 without it), serves exactly those units, answers 409 `REVISION_CONFLICT` if a listed line has fewer ready units or is not of the visit, always closes that task `DONE`, and opens a new task for anything else that is ready. Food plated after the waiter left the pass is never marked served unseen. |
| 2 | 2, duty | Duty ends when the person's last session ends, not at any sign-out: one device signing out while another session lives changes nothing; the last sign-out, "sign out of all devices" and a new password (change, setup link, reset link) end it. `on_duty_until` is capped at the expiry of the session duty was switched on from. A duty that ran out by itself leaves its section in place until that person next goes on duty, when it is cleared first. |
| 3 | 3 and 5, seen marks | A held order cannot be marked seen (409 `VISIT_PENDING`); accepting a table clears the seen marks of its orders, so they arrive in the kitchen as new. |
| 4 | 1 and 2, claims | An answered call or delivery whose holder is no longer on duty can be claimed by anyone on duty (the guest must not keep reading the name of someone who has left). A manager cannot claim a task answered by someone still on duty; they reassign it. |
| 5 | 1, the waiter's name | `acknowledged_name` is the first word of the name that contains a letter, after skipping leading titles ending in "." when another word follows, cut to 40 characters; "Your waiter" otherwise. |
| 6 | 9, limits | Guest calls are limited per phone (6 a minute) and per table (12 a minute, all phones together): one device can obtain a new access with every scan, so the per-phone limit alone bounded nothing. |
| 7 | 3, held orders | The limit of 5 orders on a `PENDING` visit applies under every gate value, not only `ACCEPT_FIRST_ORDER` (a visit stays `PENDING` if the gate is changed while it waits). |
| 8 | 5, Floor tile state | The order is: waiting for confirmation, checkout, calling (a call that is not a bill request), food ready, bill requested, dining, seated, free. Checkout comes before calls, and a bill request after ready food. |
| 9 | 5 and 6, undo on screen | Only the kitchen display offers undo, for 10 seconds after one's own tap. The 2-minute and 15-minute windows, and undoing a "served", exist in the API only. |
| 10 | 5, table sheet | "Release table" is offered only when the table has no live order (the API refuses it otherwise with 409 `VISIT_HAS_ORDERS`). The guest tab is labelled "Our table"; its page heading is "Your table". |
| 11 | 9, `/tasks` | The snapshot also returns `now` (the server's clock) and, per task, `assignee_on_duty`; the screens colour ages against the server's clock, not the device's. |
| 12 | 8, move | A target that is inactive or of another outlet answers 404 `TABLE_NOT_FOUND`; moving to the table the visit is already at answers 409 `TABLE_OCCUPIED`. |
| 13 | Rollout | "Nothing changes for a restaurant on deploy" holds for how a visit starts, not for everything: from the deploy on, a table shows all its orders to every phone at it, a call is possible before ordering, and a waiter must be on duty to answer or finish a call or delivery task. A code rollback is unsafe while a `PENDING` visit or an `ACKNOWLEDGED` call exists (`VOID` visits are harmless: they have ended). The procedure is in `docs/deployment.md`. |
| 14 | Runtime | The API keeps no database connection after a request (`DB_CONN_MAX_AGE = 0`): under ASGI kept connections were never reused and exhausted PostgreSQL during the browser suite. Not part of the design; found while running it. |

The privacy position of section 4 is unchanged and open question 6 is still open: no join code exists, and the visit gate protects only a visit's first order.
