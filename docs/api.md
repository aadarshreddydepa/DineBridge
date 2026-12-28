# API implementation status

Base URL: `http://127.0.0.1:8000`. All business routes use `/api/v1`, except QR bootstrap at `/q/{token}`. The API uses integer paise and UUID IDs. Responses return JSON and errors include a stable `code` and readable `message` for domain conflicts.

## Authentication and request flow

1. `GET /api/v1/csrf` sets a CSRF cookie and returns a token. Send it as `X-CSRFToken` on every POST or PATCH. Browser requests must include cookies.
2. A table QR opens `GET /q/{token}`. The API creates a 12-hour browser capability, sets an HttpOnly `db_access` cookie, and redirects to the configured frontend. Scanning does not create a visit.
3. Customer order submission needs `Idempotency-Key` and the access cookie. It rechecks item availability/version/price and modifier bounds, and returns the committed order. What a table's first order does (start the visit and go to the kitchen, wait for staff, or be refused) depends on the outlet's visit gate; a call to the team can also start the visit. See "Service flow".
4. Staff call `POST /api/v1/staff/login` and receive a 12-hour HttpOnly `db_staff` cookie holding a random session token. Sessions are stored server-side and end immediately on logout, password change or deactivation. Staff authorization is checked against active memberships on each request, and the API sets the tenant and staff member for the database connection so PostgreSQL row-level security filters every query.
5. Screens learn about changes from a server-sent event stream (`/api/v1/events/stream` for guests, `/api/v1/staff/outlets/{outlet_id}/events/stream` for staff). Events are signals only: on any event the client refetches the snapshot routes below, which stay authoritative. Whenever a stream is not connected, clients poll as before.

For production, use HTTPS, `DJANGO_DEBUG=0`, matching frontend/API site domains where possible, and explicit `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS`, `FRONTEND_URL`, and `DATABASE_URL` values. With `DJANGO_DEBUG=0` the API refuses to start unless `REDIS_URL` and `TRUSTED_PROXY_COUNT` are set; see [deployment.md](deployment.md). The frontend receives only its public API base URL.

## Customer and public routes

An outlet needs a legal profile and a default tax category before it can accept orders.
Guests can still browse the menu while `billing_ready` is false. New outlets enter
prices before tax. Request a quote when basket quantities, portions or modifiers
change. Editing a kitchen note leaves the price unchanged.

The quote covers one basket. New orders retain their submitted prices and tax
categories. A shared invoice combines the table's orders and applies any billing
adjustments and rounding across the invoice.

| Method | Route | Purpose |
| --- | --- | --- |
| GET | `/healthz` | Database-backed health check. With `DJANGO_DEBUG=0` it returns 503 `{"status":"unsafe_database_role"}` when the API is connected as a database role that can bypass row-level security (a superuser or the table owner), unless `ALLOW_OWNER_DB_ROLE=1`. |
| GET | `/readyz` | For an external monitor, not for container health checks (Compose keeps `/healthz`). No sign-in; counted under the public per-address limit. Reports `database`, `redis` and `outbox` (the number of undelivered entries and the age in seconds of the oldest), nothing else. 200 with `"status":"ok"` or `"degraded"` (oldest entry at least `OUTBOX_LAG_WARN_SECONDS`, default 10); 503 with `"fail"` when the readiness query fails, Redis is unreachable or the oldest entry is at least `OUTBOX_LAG_FAIL_SECONDS` (default 60). When the database cannot be reached at all the answer is a 500 without this body, so a monitor should treat every non-200 answer as not ready. |
| GET | `/api/v1/csrf` | Issue CSRF token. |
| GET | `/api/v1/access` | Read the scanned table label and outlet for this browser capability. |
| GET | `/api/v1/outlets/{outlet_id}/config` | Effective brand/outlet identity, colors and asset URLs. |
| GET | `/api/v1/outlets/{outlet_id}/menu` | Available menu with portions, prices, modifiers and serving estimates. |
| GET | `/q/{token}` | Exchange permanent table QR for browser capability and redirect. |
| POST | `/api/v1/basket/quote` | Send the order lines to preview this basket before submission. Returns the item subtotal, split tax, rounding, total in paise and a revision. No visit or order is created. |
| POST | `/api/v1/orders` | Send the preview revision as `quote_revision` with the lines. A stale revision returns 409 `QUOTE_CHANGED` for review. Place order; exact retry returns 200, new order returns 201. |
| GET | `/api/v1/orders` | Every order of this table's current visit, oldest first, whichever phone or team member placed it. Each has `placed_from_this_phone`, `source` (`CUSTOMER` or `STAFF`) and `held`. Empty when the table has no visit. |
| GET | `/api/v1/orders/{order_id}` | Any order of this table's current visit. 404 `ORDER_NOT_FOUND` for an order of another table or of an earlier visit. |
| POST | `/api/v1/service-requests` | `{kind, reasons?, note?}`: call the team. `kind` is `WAITER` or `BILL`; `reasons` are any of `WATER`, `CUTLERY`, `OTHER`; `note` has at most 120 characters. Allowed as soon as the table has been scanned and while ordering is paused. If the table has no visit the call starts one: `OPEN` when the visit gate is `NONE`, otherwise `PENDING`. One active call per visit and kind: the first answers 201; a second tap, or a second phone, gets the same call back with 200, its new `reasons` merged in (a `note` is kept only if the call had none). `kind: "BILL"` needs a confirmed visit with at least one order (409 `NOTHING_TO_BILL`). 409 `TABLE_UNAVAILABLE` when the table, outlet, brand or tenant is inactive; 409 `VISIT_CLOSED` when the visit this phone scanned for has ended. The answer is `{id, kind, status, reasons, note, requested_at, acknowledged_name}`; `acknowledged_name` is null until a waiter has answered. |
| GET | `/api/v1/table` | The one snapshot the guest app refetches: `table_label`, `visit_gate`, `visit` (`id`, `status`, `started_at`, or null), `orders` (as `GET /api/v1/orders`), `requests` (the visit's unresolved calls, in the shape above) and `table_subtotal_paise` (cancelled units left out). It holds no access or staff identifier; the only thing it says about staff is `acknowledged_name`. |
| GET | `/api/v1/events/stream` | Server-sent events for this table browser: events of its table's current visit and `menu.changed`. Each `data` is `{"id", "type"}` only; refetch `/api/v1/table` or the menu on receipt. See "Event streams". |

Order input example:

```json
{
  "lines": [{
    "offering_id": "UUID",
    "quantity": 2,
    "expected_version": 1,
    "expected_price_paise": 29900,
    "option_ids": [],
    "notes": "Mild"
  }]
}
```

**Who can read a table.** The three read routes above answer for the table, not for the phone: a table is one bill. "This table's current visit" is the active visit of the table for the generation the phone scanned; it does not depend on the phone having ordered. So anyone who scans a table's QR code, or holds a photo of it, while that table has an active visit can read that table's orders, the notes on them, its calls and the first name of the waiter who answered, and can call or order as that table. Under the visit gate `NONE` the same person can also order to an empty table, and that order reaches the kitchen. The gate settings protect only a visit's first order: once staff have accepted or opened a table, every phone that scans it orders straight to the kitchen. The only remedy today is for a manager to regenerate the table's QR code (`POST /api/v1/staff/tables/{id}/rotate-qr`), which ends every phone's access to that table and makes the printed code useless. A per-table join code is not implemented.

The waiter's name is reduced before it is stored for guests (`service_request.acknowledged_name`): the first word of `full_name`, skipping leading titles that end in "." when another word follows ("Dr. Asha Rao" is "Asha"), cut to 40 characters, and "Your waiter" when the account has no name or that word contains no letter.

## Staff routes

| Method | Route | Role/purpose |
| --- | --- | --- |
| POST | `/api/v1/staff/login` | Staff credentials. |
| POST | `/api/v1/staff/logout` | End the session and clear the staff cookie. |
| GET | `/api/v1/staff/me` | Active memberships. |
| GET | `/api/v1/staff/outlets/{outlet_id}/tables` | Every active table with its visit in progress, if any (`visit_id`, `status` `PENDING`, `OPEN` or `CHECKOUT`, `started_at`, `confirmed_at`, `checkout_at`), its section (`waiter_id`), `order_count`, `unseen_orders` (held orders are not counted), `open_requests` (every unresolved call), `bill_requests`, `ready_units`, `waiting_since` (the oldest unresolved call), and the event cursor. |
| GET | `/api/v1/staff/outlets` | Active outlets and effective roles for the signed-in user. |
| GET | `/api/v1/staff/outlets/{outlet_id}/catalogue` | Categories, items, variants and all outlet offerings for menu editing. |
| GET | `/api/v1/staff/outlets/{outlet_id}/queue` | Outstanding kitchen lines of `OPEN` and `CHECKOUT` visits, ordered by `released_at`: when the kitchen could first see the order (for a held order, when its table was accepted). Also `source`, `seen_at` and `estimate_max_minutes`. Held orders are absent. |
| GET | `/api/v1/staff/visits/{visit_id}/orders` | Full visit orders and reconciliation summary. |
| GET | `/api/v1/staff/outlets/{outlet_id}/service-requests` | Every unresolved call with `status` (`OPEN` or `ACKNOWLEDGED`), `kind`, `reasons`, `note`, `assigned_to_id` and `table_label`. The service screens read `…/tasks` instead. |
| POST | `/api/v1/staff/orders/{order_id}/seen` | Mark alert seen; never gates kitchen work. Moving a line to preparing, ready or served also marks its order seen. A held order cannot be marked seen (409 `VISIT_PENDING`), and accepting a table clears the seen marks of its orders, so they reach the kitchen as new. |
| PATCH | `/api/v1/staff/lines/{line_id}/progress` | Move quantity with `expected_revision`; manager handles cancellation. 409 `VISIT_PENDING` for a line of a held order. Serving here does not check who holds the table's delivery task. |
| POST | `/api/v1/staff/service-requests/{request_id}/resolve` | "Done". Owner, manager, cashier: any call. Waiter: their own, or, while on duty themselves (409 `NOT_ON_DUTY` otherwise), one that nobody on duty holds; they are then recorded as its assignee. A call held by someone else on duty: 409 `TASK_TAKEN` with `details.holder_name`. Repeating it changes nothing. |
| POST | `/api/v1/staff/service-requests/{request_id}/assign`, `/api/v1/staff/deliveries/{delivery_id}/assign` | Owner, manager. `{user_id}` gives the task to someone on duty at the outlet (409 `NOT_ON_DUTY` otherwise); `{user_id: null}` returns it to the pool. An answered task becomes `OPEN` again and its new holder has to claim it. 409 `TASK_CLOSED` for a finished task. |
| POST | `…/service-requests/{request_id}/claim`, `…/deliveries/{delivery_id}/claim` | Owner, manager, waiter, on duty (409 `NOT_ON_DUTY`). "On my way" / "Got it": the task becomes `ACKNOWLEDGED` with the caller as its one named holder. Allowed for the assignee; for anyone when the task is unassigned, when its assignee is no longer on duty (even one who had answered), or when the assignee has not answered within the escalation time counted from `assigned_at`; for an owner or manager at any time while nobody has answered. A task answered by someone else who is still on duty: 409 `TASK_TAKEN` with `details.holder_name`, for managers too (they use `assign`). Repeating one's own claim changes nothing. |
| POST | `…/service-requests/{request_id}/release`, `…/deliveries/{delivery_id}/release` | Owner, manager, waiter. The person the task is assigned to hands it back to the pool; anyone else gets 403. |
| POST | `/api/v1/staff/deliveries/{delivery_id}/served` | Owner, manager; a waiter for their own task or, while on duty, one nobody on duty holds (409 `TASK_TAKEN`, `NOT_ON_DUTY`). The body is required: `{"lines": {"<line_id>": <quantity>, …}}`, the ready lines and quantities the waiter's screen listed (from `lines` of the task in `…/tasks`); 400 without it. Exactly those units move from ready to served, one ledger row and one `line.progress` event per line. If a listed line is not of this visit or has fewer ready units than stated, nothing moves: 409 `REVISION_CONFLICT`. The task always closes `DONE`; anything else that is ready by then (plated after the screen was read) stays ready and opens a new task, routed like any other. |
| GET | `/api/v1/staff/outlets/{outlet_id}/tasks` | All staff. `{requests, deliveries, pending_visits, duty, timings, now}`: active calls and deliveries with table, assignee (`assigned_to_id`, `assigned_to_name`, `assignee_on_duty`) and timestamps, deliveries with their ready `lines` (`line_id`, `ready_qty`, `revision`, names); tables waiting to be confirmed with what was ordered; who is on duty with their tables; `SERVICE_TIMINGS`; and the server's clock. |
| GET, PUT | `/api/v1/staff/outlets/{outlet_id}/duty` | GET: all staff. PUT `{on_duty}`: owner, manager, waiter, for themselves. PUT `{on_duty: false, user_id}`: owner, manager, to take someone else off duty (nobody puts another person on duty: 403). See "Duty and sections". |
| PUT | `/api/v1/staff/tables/{table_id}/waiter` | Owner, manager, waiter. `{user_id}` or `{user_id: null}`. A waiter takes a table that has no waiter or whose waiter is off duty (409 `TABLE_TAKEN` otherwise) and drops their own; a manager gives any table to anyone. The person named must be on duty (409 `NOT_ON_DUTY`). |
| POST | `/api/v1/staff/tables/{table_id}/open` | Owner, manager, waiter. Start an `OPEN` visit with no orders (201); 200 with the visit if the table is already open or in checkout; 409 `VISIT_PENDING` with `details.visit_id` if guests are waiting to be confirmed. Answers `{visit_id, status}`. |
| POST | `/api/v1/staff/visits/{visit_id}/accept` | Owner, manager, waiter. Confirm a `PENDING` visit: its held orders reach the kitchen, oldest first, each announced as `order.placed`. Accepting a visit that is already `OPEN` or `CHECKOUT` answers 200 and changes nothing. |
| POST | `/api/v1/staff/visits/{visit_id}/void` | Owner, manager, waiter. `{reason?}`. Rejects a `PENDING` visit (reason required, 422 `REASON_REQUIRED`), or releases an `OPEN` one with nothing live on it: no orders, or every unit cancelled (409 `VISIT_HAS_ORDERS` otherwise). 409 `INVALID_VISIT_STATE` during checkout. Held units are cancelled in the ledger, open calls are resolved, the table moves on one generation and every phone of the visit must scan again. |
| POST | `/api/v1/staff/visits/{visit_id}/move` | Owner, manager. `{to_table_id}`: a free, active table of the same outlet (409 `TABLE_OCCUPIED`, 404 `TABLE_NOT_FOUND`). Only `PENDING` and `OPEN` visits (409 `INVALID_VISIT_STATE` during checkout). The guests' phones follow without scanning again, including phones that scanned but had not ordered. Unanswered tasks of the visit go to the new table's waiter; answered ones stay with their holder. |
| POST | `/api/v1/staff/tables/{table_id}/orders` | Owner, manager, waiter. Same body and `Idempotency-Key` as the guest route; 201, or 200 for an exact retry by the same person. Not stopped by the ordering pause or the visit gate; starts an `OPEN` visit if the table has none; 409 `VISIT_PENDING` (with `details.visit_id`) or `VISIT_IN_CHECKOUT`. |
| POST | `/api/v1/staff/orders/{order_id}/progress` | Owner, manager, kitchen. `{to_state}`: `PREPARING` moves every queued unit of the order, `READY` every unit being prepared. Answers `{order_id, to_state, moved: [{line_id, quantity, revision}]}`; 409 `INVALID_PROGRESS` when nothing is waiting for that step. |
| POST | `/api/v1/staff/lines/{line_id}/undo` | Owner, manager, kitchen, waiter. `{expected_revision, reason?}`. Takes back the latest move of the line: your own within 2 minutes; anyone's by an owner or manager within 15 minutes with a reason (422 `REASON_REQUIRED`). The caller must hold a role that may make the move being undone. 409 `UNDO_NOT_LATEST` (something happened to the line since, or it is itself an undo), `UNDO_EXPIRED`, `UNDO_NOT_ALLOWED` (a cancellation). |
| POST | `/api/v1/staff/visits/{visit_id}/checkout` | Freeze ordering and return reconciliation summary. |
| POST | `/api/v1/staff/visits/{visit_id}/cancel-checkout` | Restore OPEN state. |
| POST | `/api/v1/staff/visits/{visit_id}/complete-billing` | Attest to external POS bill and close exactly once. |
| GET | `/api/v1/staff/outlets/{outlet_id}/events?after=ID` | Seven-day JSON event replay, 200 events per call. A cursor older than seven days answers 409 `{"resync_required": true}`. |
| GET | `/api/v1/staff/outlets/{outlet_id}/events/stream` | Server-sent events for the outlet, normally within about a second of the change. `data` is `{"id", "type", "visit_id", "payload"}`. A heartbeat event every 15 seconds; the server ends the stream after 5 minutes and the browser reconnects with `Last-Event-ID`. Never answers 409: see "Event streams". |

Owner/manager configuration routes: `PATCH /staff/brands/{id}`, `PATCH /staff/outlets/{id}/branding`, `PATCH /staff/outlets/{id}/ordering` (which also accepts `visit_gate`: `NONE`, `ACCEPT_FIRST_ORDER` or `STAFF_OPENS`), `POST /staff/brands/{id}/categories`, `POST /staff/brands/{id}/items`, `POST /staff/items/{id}/variants`, `POST /staff/variants/{id}/modifier-groups`, `POST /staff/modifier-groups/{id}/options`, `POST /staff/outlets/{id}/offerings`, `PATCH /staff/outlets/{id}/offerings/{offering_id}`, `POST /staff/outlets/{id}/modifiers`, `POST /staff/outlets/{id}/tables`, `GET /staff/tables/{id}/qr`, and `POST /staff/tables/{id}/rotate-qr`. `POST /staff/outlets/{id}/quick-items` creates an item, Regular variant and outlet offering in one transaction for tenant owners/managers. These routes all have the `/api/v1` prefix. Current QR URLs are derived from the stable server secret and a stored random table nonce; only their hashes are used for guest token lookup. Existing pre-migration tables need one QR regeneration before GET can return a URL.

Menu photo routes for owners/managers: `GET`/`POST /api/v1/staff/items/{id}/images` lists/uploads photos (multipart field `images`; up to 10 JPEG, PNG, WebP, or HEIC photos per dish, 12 MB each), and `DELETE /api/v1/staff/items/{id}/images/{image_id}` removes one. Photos are converted to WebP on the server. `POST /api/v1/staff/outlets/{id}/logo` (multipart field `logo`, the same formats and size) replaces the outlet's logo and `DELETE` on the same path returns to the brand's; both answer with the current `logo_url`. The logo appears on the guest menu and at the top of bills issued from then on.

`PUT /api/v1/staff/outlets/{id}/legal-profile` (owners) also takes the restaurant's own lines and words for its bills: `bill_header`, `bill_footer`, and `bill_words`, an object with any of `table`, `subtotal`, `total` and `paid`, each up to 24 characters. A blank or missing word keeps the usual one. Document titles, GST lines and numbers cannot be changed. Every bill keeps the words, logo and `template_version` it was issued with, and its `seller` object returns them as `bill_words` and `logo_url`.

`POST /api/v1/staff/outlets/{id}/legal-profile/preview?template=A4|THERMAL_80` (owners) takes the same body and answers with a PDF of a made-up bill as that profile would print it, numbered `SAMPLE`. It uses the outlet's logo, default tax rate and rounding. Nothing is saved and no bill number is used.

`POST /api/v1/staff/outlets/{id}/description-draft` returns a reviewable AI suggestion when `GROQ_API_KEY` is configured.

Additional staff menu routes: `PATCH`/`DELETE /api/v1/staff/items/{id}` edits or removes a dish, and `DELETE /api/v1/staff/categories/{id}` removes an empty category. `POST /api/v1/staff/outlets/{id}/tables` requires a name and `seating_capacity` from 1 to 20. `DELETE /api/v1/staff/tables/{id}` retires a table without erasing order history and revokes its QR access; an active visit must be completed first. `POST /api/v1/staff/tables/{id}/rotate-qr` replaces the table QR and immediately invalidates its old printed QR.

## Service flow

**Starting a visit.** `outlet.visit_gate` decides what a guest's first action does when staff have not opened the table. Staff can open a table (or enter its first order) in every mode, and a guest's call is allowed in every cell.

| Visit | `NONE` | `ACCEPT_FIRST_ORDER` | `STAFF_OPENS` |
| --- | --- | --- | --- |
| None | Order starts an `OPEN` visit; a call starts an `OPEN` visit | Order starts a `PENDING` visit and is held; a call starts a `PENDING` visit | Order refused, 409 `TABLE_NOT_OPEN`; a call starts a `PENDING` visit |
| `PENDING` | Order is held | Order is held | Order refused, 409 `TABLE_NOT_OPEN` |
| `OPEN` | Order goes to the kitchen | Same | Same |

A `PENDING` visit takes at most 5 orders (`MAX_HELD_ORDERS`); the next is refused with 409 `TOO_MANY_PENDING`. An order is held exactly when its visit is `PENDING`: it is absent from `/queue`, has no estimate, cannot be marked seen, and is announced as `order.held` instead of `order.placed`. Line progress and checkout answer 409 `VISIT_PENDING` until the table is accepted. The setting is read when an order arrives, so a change applies to tables that have no visit yet. Outlets that existed before migration 015 are `NONE`; outlets created afterwards default to `ACCEPT_FIRST_ORDER`.

**Tasks.** A call (`service_request`) and a delivery (`delivery_task`: who carries a visit's ready food) share one lifecycle: `OPEN` (possibly assigned, nobody has answered) → `ACKNOWLEDGED` (one named person) → `RESOLVED` for a call, `DONE` or `CANCELLED` for a delivery. A new task goes to the table's waiter (`dining_table.waiter_id`) while that person is on duty, otherwise to nobody. A visit has at most one active delivery task and the task has no contents of its own: it stands for the units of the visit that are ready. It is opened by the first ready unit, closed `DONE` by "Served" on the task or when the last ready unit is served line by line, and closed `CANCELLED` when ready units reach zero any other way (a cancellation, an undo). Guests never see delivery tasks.

**Duty and sections.** Owners, managers and waiters go on duty per outlet. Duty lasts 12 hours (`DUTY_HOURS`) and never longer than the session it was switched on from. It ends earlier when the person's last session ends: signing out of one device while another is still signed in changes nothing; signing out of the last one, "sign out of all devices", and a new password (change, setup link or reset link) end it at every outlet. It also ends when the membership is deactivated or the person no longer holds an owner, manager or waiter role at the outlet. Going off duty takes the person's tables out of their section and returns the tasks they had not answered to the pool; tasks they had answered stay with them, and anyone on duty can then claim those. A session that merely runs out leaves the duty to run out by itself: nothing is cleared at that moment, but routing and take-over already treat the person as off duty, and their old section is cleared when they next go on duty.

**Timings** (`SERVICE_TIMINGS` in `dinebridge/settings.py`, also returned by `/tasks`): an unanswered call turns amber at 60 seconds and red at 120; food at the pass at 120 and 240; a table waiting to be confirmed turns amber at 120. At the red time another waiter on duty may take the task from an assignee who has not answered, counted from when it was assigned. Undo: 120 seconds for one's own move, 900 for a manager. The values are fixed in the settings file, one set for every restaurant; there is no environment variable for them. Ages are computed when a snapshot is read and when a claim is checked; there is no timer process.

**Error codes added by the service flow** (all 409): `TABLE_NOT_OPEN`, `VISIT_PENDING`, `TOO_MANY_PENDING`, `NOTHING_TO_BILL`, `TABLE_UNAVAILABLE`, `TABLE_OCCUPIED`, `VISIT_HAS_ORDERS`, `TASK_TAKEN`, `TASK_CLOSED`, `NOT_ON_DUTY`, `TABLE_TAKEN`, `UNDO_EXPIRED`, `UNDO_NOT_LATEST`, `UNDO_NOT_ALLOWED`. A delivery that does not exist answers 404 `DELIVERY_NOT_FOUND`. Every route that finds a visit's table before locking it answers 409 `REVISION_CONFLICT` if the party was moved in between; the client refetches and retries.

## Event streams

Both stream routes answer `text/event-stream`. An event frame is:

```
id: 4812
data: {"id":4812,"type":"order.placed","visit_id":"…","payload":{…}}
```

Event frames have no `event:` line; read the type from `data`. The first frame is `retry: 2000`. Every 15 seconds the server sends a heartbeat as a named event (`event: hb`, `data: 1`), which reaches only a listener registered for `hb`, never `onmessage`. The server ends each stream after 5 minutes and the browser's `EventSource` reconnects by itself, sending `Last-Event-ID`.

- **At-least-once, ordered per outlet.** Ignore any event whose `id` is not greater than the last one handled.
- **Signals, not state.** Payloads are small (`order_id`, `line_id`, `to_state`, …). Always refetch the snapshot route.
- **Where a stream starts.** With a `Last-Event-ID` (or `?after=ID`) that is one of the outlet's newest 500 events, the stream first replays what came after it. With no cursor, or one further back or unknown, it starts at the newest event and replays nothing: load the snapshots whenever a stream opens. The staff stream therefore never answers 409 `resync_required`; only the polling route `…/events?after=ID` does.
- **Guests** receive, for the current visit of their table (whether or not this phone has ordered): `order.placed`, `order.held`, `line.progress`, `line.reverted`, `visit.pending`, `visit.opened`, `visit.voided`, `visit.moved`, `visit.checkout`, `visit.checkout_cancelled`, `visit.closed`, `service_request.opened`, `.updated`, `.acknowledged`, `.released`, `.resolved`; and `menu.changed` when the menu, prices, availability, branding or outlet settings (the ordering switch, the visit gate) change. This is an allow-list (`GUEST_VISIT_EVENTS` in `api/streams.py`): any other type is dropped, so guests never receive `service_request.assigned`, `delivery.*`, `duty.changed` or `table.waiter_changed`, nor a payload, nor another table's events. The server reads the table's visit once, when the stream opens: a phone at a table with no visit receives only `menu.changed` and learns of the visit from its next poll of `/api/v1/table`; the guest app then reopens its stream.
- **Event types added by the service flow**, with their payloads on the staff stream: `visit.pending`, `visit.opened`, `visit.voided` (`visit_id`, `table_id`); `visit.moved` (`visit_id`, `from_table_id`, `to_table_id`); `order.held` (`order_id`, `table_id`); `line.reverted` (`line_id`, `from_state`, `to_state`, `quantity`); `service_request.updated`, `.acknowledged`, `.released` (`request_id`); `service_request.assigned` (`request_id`, `assigned_to_id`); `delivery.opened`, `delivery.assigned` (`task_id`, `table_id`, `assigned_to_id`); `delivery.acknowledged`, `.released`, `.done`, `.cancelled` (`task_id`, `table_id`); `duty.changed` (`user_id`, `on_duty`); `table.waiter_changed` (`table_id`, `waiter_id`). Payloads hold IDs, state codes and quantities only. `order.placed` is now also sent for each held order when its table is accepted and for orders entered by staff; reassigning or unassigning an answered call also sends `service_request.released`, because guests were shown a name and `.assigned` is not on their list.
- **Authorization** is checked when a stream opens and again at each of the stream's own database reads (see Fallbacks: about every 15 seconds, at most 18, and about every 3 seconds while Redis is down). A staff stream ends at the first read that finds the session revoked or expired, the account deactivated, or no active membership with a permitted role for the outlet; a guest stream ends at the first read that finds the table access revoked (as billing does) or expired. So a viewer who loses access stops receiving within one read interval, 18 seconds at most, not immediately: events relayed from Redis before that read are still delivered. The stream ends without `retry: 15000`, so the browser reconnects after the usual 2 seconds and receives 401 or 403.
- **Limits:** 4 open streams per staff session, 3 per table browser and 150 guest streams per client address (all guests on a restaurant's Wi-Fi share one address); one more answers 429 `TOO_MANY_STREAMS`. A slot is given back when its stream ends, and otherwise expires 360 seconds after the stream opened.
- **Fallbacks:** every stream also reads the database itself, about every 15 seconds while its Redis subscription is healthy and about every 3 seconds while it is not (both vary by ±20% so streams do not read in step). So with the outbox worker stopped events arrive within about 15 seconds, and with Redis down within a few seconds. If a database read fails the stream ends with `retry: 15000`.
- **The frontend** (`frontend/packages/api-client/useEventStream.ts`) treats a stream that has delivered nothing, not even a heartbeat, for 45 seconds as stuck and opens a new one. It polls (10 seconds staff, 15 seconds guests) whenever its stream is not live, and every 60 seconds as a safety net when it is. When a stream that had been live is refused on reconnect it refetches at once, so a staff screen signed out from another device returns to sign-in about 2 seconds after its stream ends: within about 21 seconds of the sign-out at worst. Building the frontend with `VITE_EVENT_STREAMS=0` disables streams; the Vercel + Render path needs that (see [deployment.md](deployment.md)).

## Estimated ready time

Every order and order line returned by `/api/v1/orders`, `/api/v1/orders/{id}` and `/api/v1/staff/visits/{id}/orders`, and every line of `/api/v1/staff/outlets/{id}/queue`, carries `expected_ready_at` (ISO timestamp or `null`). For a line with units still queued or preparing it is `now + ceil(units ahead of and in this line / kitchen_parallelism) × avg_unit_minutes`, never earlier than `placed_at` plus the item's minimum estimate; once nothing of the line is queued or preparing it is fixed at the line's recorded ready time. An order's value is the latest of its lines. `PATCH /api/v1/staff/outlets/{id}/ordering` accepts `kitchen_parallelism` (1–20, default 3) and `avg_unit_minutes` (1–120, default 8); `null` restores the default. `/api/v1/outlets/{id}/config` returns both.

## Team, password and session routes

| Method | Route | Role/purpose |
| --- | --- | --- |
| GET, POST | `/api/v1/staff/outlets/{outlet_id}/team` | Owner/manager: list members; add `{email, full_name, role}`. A new account returns a one-time `setup_url` (valid 72 hours). An email whose account belongs only to this restaurant gets the extra membership, `setup_url` is `null` and the person keeps their password. An email whose account has a membership (active or not) at another restaurant, or none here, is refused with 409 `ACCOUNT_EXISTS_ELSEWHERE` and nothing is created. |
| PATCH | `/api/v1/staff/memberships/{membership_id}` | Owner/manager: change `role` or `active`. Deactivating an active membership signs the person out everywhere; repeating it on an inactive one does not. |
| POST | `/api/v1/staff/memberships/{membership_id}/reset-link` | Owner/manager: one-time `reset_url` (valid 1 hour). Refused for people who have a membership, active or not, at another restaurant (the API no longer creates such accounts; older ones may exist). |
| POST | `/api/v1/staff/password/setup` | Public: `{token, password}` from a setup or reset link. |
| POST | `/api/v1/staff/password/change` | Signed-in staff: `{current, new}`. Signs out every device and voids any setup or reset link still outstanding for the account. |
| GET, DELETE | `/api/v1/staff/sessions` | Signed-in staff: list own sessions; sign out everywhere. |

Managers manage cashiers, kitchen staff and waiters; only owners manage managers and owners. Nobody changes their own access, and a restaurant keeps at least one active owner. An account belongs to one restaurant: the setup link goes to whoever adds the person, so an existing account is never attached to a second restaurant. Passwords need 12 or more characters and must not be a common password. Setup and reset links open the frontend page `/staff/setup?token=…`.

## Rate limits

Requests over a limit receive HTTP 429 with code `RATE_LIMITED` and a `Retry-After` header. On the Vercel + Render path the header does not reach the browser: `frontend/api/proxy.ts` passes through only `content-type`, `set-cookie`, `location`, `cache-control` and `referrer-policy`. The wait is still in the response body (`message`, and `details.retry_after` in seconds). Limits are fixed windows defined in `api/security/limits.py` and stored in the Django cache, which is Redis (`REDIS_URL`) whenever `DJANGO_DEBUG=0`.

| Request | Limit | Counted per |
| --- | --- | --- |
| Staff login | 20 per minute | Client address |
| Staff login | 10 per 15 minutes | Email + client address |
| Staff login | 100 per 15 minutes | Email |
| Password setup (setup/reset link) | 10 per minute | Client address |
| Password change | 10 per 15 minutes | Staff user |
| QR scan (`/q/{token}`) | 120 per minute | Client address |
| Place order | 10 per minute | Table browser (access cookie) |
| Service request | 6 per minute | Table browser (access cookie) |
| Service request | 12 per minute | Table (all its browsers together) |
| Staff order entry | 30 per minute | Staff user |
| Photo upload | 30 per hour | Staff user |
| AI description draft | 20 per hour | Staff user |
| Any guest route | 120 per minute | Table browser (access cookie) |
| Any staff route | 600 per minute | Staff session |
| Open event streams | 4 at once | Staff session |
| Open event streams | 3 at once | Table browser (access cookie) |
| Open guest event streams | 150 at once | Client address |
| Any other public route | 1200 per minute | Client address |

The client address is the socket peer, or the `X-Forwarded-For` entry added by the outermost of `TRUSTED_PROXY_COUNT` trusted proxies. IPv6 clients are counted per /64. If the cache is unreachable, the login and password limits answer 503 `LIMITER_UNAVAILABLE`; the other limits let the request through.

Guests on a restaurant's Wi-Fi share the venue's public address with staff devices, so a guest who deliberately fails logins can temporarily block new staff sign-ins from that address; existing staff sessions are unaffected. This is known and accepted.

## Operational notes

A staff tab whose session has ended (logout elsewhere, password change, deactivation or expiry) returns to the sign-in screen on its next refresh: within 10 seconds when it is polling, within 60 seconds when its stream is live. Logs are JSON lines when `DJANGO_DEBUG=0` (`LOG_FORMAT`), with `request_id` (also returned as `X-Request-ID`), `tenant_id` and `staff_id`; the access line records the route pattern rather than the path, and every line has whatever follows `/q/` redacted, because `/q/{token}` is a secret. Do not add a gunicorn or proxy access log: it would record those paths.

`manage.py` commands other than `runserver` and `run_outbox` connect as the database owner; the API connects as the restricted `dinebridge_app` role and the outbox worker as `dinebridge_worker`. In both Compose files only the one-off `ops` service has the owner's password, so run commands there (`docker compose run --rm ops python manage.py …`), not in the `api` container.

## Remaining work before a restaurant pilot

Event delivery, guest event scoping, photo storage in a bucket, backups with restore checks, structured logs and readiness reporting are in place (phase 2), and so are the service flow above and its role-specific screens (phase 3). Before a real pilot the deployment still needs: `MEDIA_STORAGE=s3` with a real bucket, an uptime monitor on `/readyz`, an off-server copy of backups (`BACKUP_S3_URI`), and one rehearsed restore onto a fresh server. Not yet verified: the screens have been driven only by the Playwright suite (`tests/e2e` in Chromium locally and in CI), not by people on real phones during a service, and that suite does not cover the kitchen pace form; the S3 adapter, the bucket copy of backups and Sentry delivery have not been exercised against real services; streams through Caddy have been checked only with `curl` on a local stack (see [deployment.md](deployment.md)). Still open in the API: full catalogue edit/archive routes and broader PostgreSQL concurrency/load tests. The automated test suite (`uv run pytest -q`) is not a live-service reliability gate. The existing POS remains authoritative for payment and invoices.

### Outlet reports

With reports enabled, an outlet owner or manager can request
`GET /api/v1/staff/outlets/{outlet_id}/reports/{overview|sales|payments|tax|items|hours|service|tables|staff|guests|adjustments}`. Use `from` and
`to` to set an inclusive range of up to 400 business dates. Both default to
the outlet's current business date. Sales can be grouped by `day`, `week`
or `month` using `grain`. The response includes integer paise, period rows
and totals. Tax groups frozen bill figures by GST rate and SAC and lists issued
and cancelled document numbers. Credit notes use their own business date. Overview includes daily totals and an equal-length prior period when that comparison has data, with that period's daily sales in `previous`. Items break down quantities and sales by dish. Rush hours groups activity by local hour and business weekday. Kitchen and Service reports preparation, pass, and waiter timing. Tables covers visits and turns. Staff attributes work to the employees who performed it. Guests looks at closed visits: how many ordered again, what a visit spent by number of orders, dishes ordered together and dishes added in later orders. It never links guests between visits. Adjustments breaks down discounts, cancellations, and credits. Adding `/export` downloads the same figures as CSV. Tables and Guests accept up to 92 dates per request.

A tenant-wide owner can use `GET /api/v1/staff/tenants/{tenant_id}/reports/{overview|sales|items|payments|tax}` and the corresponding `/export` endpoints. For omitted dates, the group reports use the latest current business date across active outlets.

### Table games

With games enabled, `GET /api/v1/games` returns the available catalogue and
the caller's table match. `PUT /api/v1/games/me` sets or suggests a nickname.
`POST /api/v1/games/matches` accepts `game` and an optional `again` match ID
for a rematch. Match actions include `join`, `start`, `leave`, `moves`, `tick`,
`pause`, `resume` and `reactions`. Pauses, resumes and board-game moves require the
current match sequence number. Quick Quiz answers send `move: {answer, round}` with a one-based round number and lock once per player per round. Opponents' choices and the correct answer are revealed when the round ends. The separate `GET /api/v1/games/stream`
sends signals to reload the view for the current visit.

Quiz Duel requires both the outlet's table-against-table switch and the Quiz Duel game setting. `GET /api/v1/games/lobby` lists the outlet's active challenges for the current visit. `POST /api/v1/games/challenges` creates an open challenge, and `DELETE /api/v1/games/challenges/mine` withdraws it. `POST /api/v1/games/challenges/{challenge_id}/accept` opens a ready room for both visits. `/hide` at the same path hides that table's challenges for the current visit. Players use the match `join` action to mark themselves ready. During play the other table sees the generated team name and aggregate progress. Individual votes stay within the voter's team, and each team's majority answer is shown in the reveal.

Outlet owners and managers can read games settings at
`GET /api/v1/staff/outlets/{outlet_id}/games` and change them using
`PATCH /api/v1/staff/outlets/{outlet_id}/games/settings`. The outlet read also returns live matches and anonymous counts from the past 30 days. Waiters see only the live count.
Owners and managers can end a live match with `POST /api/v1/staff/outlets/{outlet_id}/games/matches/{match_id}/end` or block games for the current table visit with `POST /api/v1/staff/tables/{table_id}/games/block`. Completed game history excludes nicknames, scores, and moves.

When `STAFF_LINK_DELIVERY=email`, the team setup and reset endpoints return
`delivery` and `email_hint` in place of the one-time URL. The delivery value
is `SENT` after acceptance by the mail server or `FAILED` if it could not be
sent. Managers can request a fresh link after a failed delivery.

### Direct UPI

An outlet can take UPI straight into its own bank account, with no gateway. The owner sets `upi_id` through `PATCH /api/v1/staff/outlets/{outlet_id}/billing-settings`. `GET /api/v1/bill` then adds `upi` to an issued bill: the UPI ID, the payee's name, the amount due, the `upi://pay` link behind the button and the QR code, and `claim`.

DineBridge never holds the money and cannot see it arrive. The guest reports a payment with `POST /api/v1/bill/upi-paid`, which records nothing: it opens one claim per bill, limited to five in ten minutes per table. Owners, managers and cashiers read open claims in `upi_claims` of `GET /api/v1/staff/outlets/{outlet_id}/tasks` and answer with `POST /api/v1/staff/bills/{bill_id}/upi-claim` and `{claim_id, received}`. `received: true` records a `UPI_OFFLINE` payment for the claimed amount. `received: false` leaves the bill open, and the guest reads `claim: "NOT_FOUND"`. While a claim is open the bill cannot be voided and the claimed amount cannot be paid through Razorpay.

### Online payments

An owner can connect a Razorpay account through `POST /api/v1/staff/outlets/{outlet_id}/gateway-accounts`, rotate the webhook secret at the same path with `/webhook-secret` appended, and enable checkout through `PATCH /api/v1/staff/outlets/{outlet_id}/payment-settings`. The key secret is encrypted and the webhook secret is returned only on creation or rotation. Settings writes use `expected_version`.

Owners can read or start a ₹1 merchant check at `/api/v1/staff/outlets/{outlet_id}/gateway-accounts/test-payment` using `GET` or `POST`. Starting uses an `Idempotency-Key`. Submit the Checkout confirmation to `POST /test-payment/{attempt_id}/confirm` under the same account path, or use `/test-payment/{attempt_id}/recheck` to refresh provider status. The attempt records browser confirmation and webhook evidence separately and has no bill or guest access. A live-mode test requires explicit confirmation and automatically queues a full refund on capture.

Guests with table access use `GET /api/v1/bill/pay` to see the available balance. `POST /api/v1/bill/pay/attempts` reserves an amount and optional tip using an `Idempotency-Key`. The returned provider order opens Razorpay Checkout. `GET /api/v1/bill/pay/attempts/{id}` reads the current state. `POST` actions at `/confirm`, `/recheck`, and `/cancel` belong to the browser access that started the attempt. A verified capture settles the bill when the balance reaches zero. A late capture that exceeds the remaining balance is queued for a return.

Razorpay sends signed events to `POST /api/v1/hooks/pay/{hook_slug}`. DineBridge validates the signature against the request body and deduplicates verified events. No raw payment payload is stored. Staff can view, recheck, or cancel an attempt through the outlet's `online-payments` routes. A credit note created with `via: "GATEWAY"` queues the bill's online tenders for return. Send only the offline portion in `refunds`. The note is issued after the online returns clear. Managers can return an online tip at `POST /api/v1/staff/bills/{bill_id}/tips/{tip_id}/refund`. Staff can read their own tip shares at `GET /api/v1/staff/outlets/{outlet_id}/my-tips?date=YYYY-MM-DD`. [Razorpay webhook validation](https://razorpay.com/docs/webhooks/validate-test)

Guest email receipts use `POST /api/v1/bill/receipt` with `email`,
`consent: true`, and the `receipt_email.consent_version` from the paid
guest bill. The same table access can request the copy after checkout
for up to 24 hours after payment, subject to the access expiry. The 202
response acknowledges the request and keeps duplicate and rate-capped
recipients private.

WhatsApp receipts use `POST /api/v1/bill/receipt/whatsapp` with `phone`, `consent: true`, and the `receipt_whatsapp.consent_version` on the paid guest bill. Owners, managers, and cashiers can make the same request for a guest from `POST /api/v1/staff/bills/{bill_id}/receipt/whatsapp`. These routes accept requests for 24 hours after payment. The 202 response acknowledges consent and the request without disclosing recipient or delivery details. Meta callbacks at `GET /api/v1/hooks/whatsapp` verify the webhook challenge and `POST` uses a signed body to record status and honor STOP requests. [Meta webhook documentation](https://developers.facebook.com/docs/graph-api/webhooks/getting-started/)
