# API implementation status

Base URL: `http://127.0.0.1:8000`. All business routes use `/api/v1`, except QR bootstrap at `/q/{token}`. The API uses integer paise and UUID IDs. Responses return JSON and errors include a stable `code` and readable `message` for domain conflicts.

## Authentication and request flow

1. `GET /api/v1/csrf` sets a CSRF cookie and returns a token. Send it as `X-CSRFToken` on every POST or PATCH. Browser requests must include cookies.
2. A table QR opens `GET /q/{token}`. The API creates a 12-hour browser capability, sets an HttpOnly `db_access` cookie, and redirects to the configured frontend. Scanning does not create a visit.
3. Customer order submission needs `Idempotency-Key` and the access cookie. It creates the visit on the first committed order, rechecks item availability/version/price and modifier bounds, and returns the committed order.
4. Staff call `POST /api/v1/staff/login` and receive a 12-hour HttpOnly `db_staff` cookie holding a random session token. Sessions are stored server-side and end immediately on logout, password change or deactivation. Staff authorization is checked against active memberships on each request, and the API sets the tenant and staff member for the database connection so PostgreSQL row-level security filters every query.
5. Screens learn about changes from a server-sent event stream (`/api/v1/events/stream` for guests, `/api/v1/staff/outlets/{outlet_id}/events/stream` for staff). Events are signals only: on any event the client refetches the snapshot routes below, which stay authoritative. Whenever a stream is not connected, clients poll as before.

For production, use HTTPS, `DJANGO_DEBUG=0`, matching frontend/API site domains where possible, and explicit `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS`, `FRONTEND_URL`, and `DATABASE_URL` values. With `DJANGO_DEBUG=0` the API refuses to start unless `REDIS_URL` and `TRUSTED_PROXY_COUNT` are set; see [deployment.md](deployment.md). The frontend receives only its public API base URL.

## Customer and public routes

| Method | Route | Purpose |
| --- | --- | --- |
| GET | `/healthz` | Database-backed health check. With `DJANGO_DEBUG=0` it returns 503 `{"status":"unsafe_database_role"}` when the API is connected as a database role that can bypass row-level security (a superuser or the table owner), unless `ALLOW_OWNER_DB_ROLE=1`. |
| GET | `/readyz` | For an external monitor, not for container health checks (Compose keeps `/healthz`). No sign-in; counted under the public per-address limit. Reports `database`, `redis` and `outbox` (the number of undelivered entries and the age in seconds of the oldest), nothing else. 200 with `"status":"ok"` or `"degraded"` (oldest entry at least `OUTBOX_LAG_WARN_SECONDS`, default 10); 503 with `"fail"` when the readiness query fails, Redis is unreachable or the oldest entry is at least `OUTBOX_LAG_FAIL_SECONDS` (default 60). When the database cannot be reached at all the answer is a 500 without this body, so a monitor should treat every non-200 answer as not ready. |
| GET | `/api/v1/csrf` | Issue CSRF token. |
| GET | `/api/v1/access` | Read the scanned table label and outlet for this browser capability. |
| GET | `/api/v1/outlets/{outlet_id}/config` | Effective brand/outlet identity, colors and asset URLs. |
| GET | `/api/v1/outlets/{outlet_id}/menu` | Available menu with portions, prices, modifiers and serving estimates. |
| GET | `/q/{token}` | Exchange permanent table QR for browser capability and redirect. |
| POST | `/api/v1/orders` | Place order; exact retry returns 200, new order returns 201. |
| GET | `/api/v1/orders` | List only this browser's submitted orders. |
| GET | `/api/v1/orders/{order_id}` | Read an order submitted from this browser access. |
| POST | `/api/v1/service-requests` | Request waiter or bill; repeat tap returns the open request. |
| GET | `/api/v1/events/stream` | Server-sent events for this table browser: events of its own visit and `menu.changed`. Each `data` is `{"id", "type"}` only; refetch `/api/v1/orders` or the menu on receipt. See "Event streams". |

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

## Staff routes

| Method | Route | Role/purpose |
| --- | --- | --- |
| POST | `/api/v1/staff/login` | Staff credentials. |
| POST | `/api/v1/staff/logout` | End the session and clear the staff cookie. |
| GET | `/api/v1/staff/me` | Active memberships. |
| GET | `/api/v1/staff/outlets/{outlet_id}/tables` | Active visits, unseen counts, requests and event cursor. |
| GET | `/api/v1/staff/outlets` | Active outlets and effective roles for the signed-in user. |
| GET | `/api/v1/staff/outlets/{outlet_id}/catalogue` | Categories, items, variants and all outlet offerings for menu editing. |
| GET | `/api/v1/staff/outlets/{outlet_id}/queue` | Persistent outstanding kitchen lines. |
| GET | `/api/v1/staff/visits/{visit_id}/orders` | Full visit orders and reconciliation summary. |
| GET | `/api/v1/staff/outlets/{outlet_id}/service-requests` | Open service requests. |
| POST | `/api/v1/staff/orders/{order_id}/seen` | Mark alert seen; never gates kitchen work. Moving a line to preparing, ready or served also marks its order seen. |
| PATCH | `/api/v1/staff/lines/{line_id}/progress` | Move quantity with `expected_revision`; manager handles cancellation. |
| POST | `/api/v1/staff/service-requests/{request_id}/resolve` | Resolve a request. |
| POST | `/api/v1/staff/visits/{visit_id}/checkout` | Freeze ordering and return reconciliation summary. |
| POST | `/api/v1/staff/visits/{visit_id}/cancel-checkout` | Restore OPEN state. |
| POST | `/api/v1/staff/visits/{visit_id}/complete-billing` | Attest to external POS bill and close exactly once. |
| GET | `/api/v1/staff/outlets/{outlet_id}/events?after=ID` | Seven-day JSON event replay, 200 events per call. A cursor older than seven days answers 409 `{"resync_required": true}`. |
| GET | `/api/v1/staff/outlets/{outlet_id}/events/stream` | Server-sent events for the outlet, normally within about a second of the change. `data` is `{"id", "type", "visit_id", "payload"}`. A heartbeat event every 15 seconds; the server ends the stream after 5 minutes and the browser reconnects with `Last-Event-ID`. Never answers 409: see "Event streams". |

Owner/manager configuration routes: `PATCH /staff/brands/{id}`, `PATCH /staff/outlets/{id}/branding`, `PATCH /staff/outlets/{id}/ordering`, `POST /staff/brands/{id}/categories`, `POST /staff/brands/{id}/items`, `POST /staff/items/{id}/variants`, `POST /staff/variants/{id}/modifier-groups`, `POST /staff/modifier-groups/{id}/options`, `POST /staff/outlets/{id}/offerings`, `PATCH /staff/outlets/{id}/offerings/{offering_id}`, `POST /staff/outlets/{id}/modifiers`, `POST /staff/outlets/{id}/tables`, `GET /staff/tables/{id}/qr`, and `POST /staff/tables/{id}/rotate-qr`. `POST /staff/outlets/{id}/quick-items` creates an item, Regular variant and outlet offering in one transaction for tenant owners/managers. These routes all have the `/api/v1` prefix. Current QR URLs are derived from the stable server secret and a stored random table nonce; only their hashes are used for guest token lookup. Existing pre-migration tables need one QR regeneration before GET can return a URL.

Menu photo routes for owners/managers: `GET`/`POST /api/v1/staff/items/{id}/images` lists/uploads photos (multipart field `images`; up to 10 JPEG, PNG, WebP, or HEIC photos per dish, 12 MB each), and `DELETE /api/v1/staff/items/{id}/images/{image_id}` removes one. Photos are converted to WebP on the server. `POST /api/v1/staff/outlets/{id}/description-draft` returns a reviewable AI suggestion when `GROQ_API_KEY` is configured.

Additional staff menu routes: `PATCH`/`DELETE /api/v1/staff/items/{id}` edits or removes a dish, and `DELETE /api/v1/staff/categories/{id}` removes an empty category. `POST /api/v1/staff/outlets/{id}/tables` requires a name and `seating_capacity` from 1 to 20. `DELETE /api/v1/staff/tables/{id}` retires a table without erasing order history and revokes its QR access; an active visit must be completed first. `POST /api/v1/staff/tables/{id}/rotate-qr` replaces the table QR and immediately invalidates its old printed QR.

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
- **Guests** receive `order.placed`, `line.progress`, `visit.checkout`, `visit.checkout_cancelled`, `visit.closed`, `service_request.opened` and `service_request.resolved` for their own visit, and `menu.changed` when the menu, prices, availability, branding or ordering switch change. They never receive a payload or another table's events. A browser that has not ordered yet receives only `menu.changed`; reopen the stream after the first order (the frontend does).
- **Authorization** is checked when a stream opens and again at each of the stream's own database reads (see Fallbacks: about every 15 seconds, at most 18, and about every 3 seconds while Redis is down). A staff stream ends at the first read that finds the session revoked or expired, the account deactivated, or no active membership with a permitted role for the outlet; a guest stream ends at the first read that finds the table access revoked (as billing does) or expired. So a viewer who loses access stops receiving within one read interval, 18 seconds at most, not immediately: events relayed from Redis before that read are still delivered. The stream ends without `retry: 15000`, so the browser reconnects after the usual 2 seconds and receives 401 or 403.
- **Limits:** 4 open streams per staff session, 3 per table browser and 150 guest streams per client address (all guests on a restaurant's Wi-Fi share one address); one more answers 429 `TOO_MANY_STREAMS`. A slot is given back when its stream ends, and otherwise expires 360 seconds after the stream opened.
- **Fallbacks:** every stream also reads the database itself, about every 15 seconds while its Redis subscription is healthy and about every 3 seconds while it is not (both vary by ±20% so streams do not read in step). So with the outbox worker stopped events arrive within about 15 seconds, and with Redis down within a few seconds. If a database read fails the stream ends with `retry: 15000`.
- **The frontend** (`frontend/src/useEventStream.ts`) treats a stream that has delivered nothing, not even a heartbeat, for 45 seconds as stuck and opens a new one. It polls (10 seconds staff, 15 seconds guests) whenever its stream is not live, and every 60 seconds as a safety net when it is. When a stream that had been live is refused on reconnect it refetches at once, so a staff screen signed out from another device returns to sign-in about 2 seconds after its stream ends: within about 21 seconds of the sign-out at worst. Building the frontend with `VITE_EVENT_STREAMS=0` disables streams; the Vercel + Render path needs that (see [deployment.md](deployment.md)).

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

Event delivery, guest event scoping, photo storage in a bucket, backups with restore checks, structured logs and readiness reporting are in place (phase 2). Before a real pilot the deployment still needs: `MEDIA_STORAGE=s3` with a real bucket, an uptime monitor on `/readyz`, an off-server copy of backups (`BACKUP_S3_URI`), and one rehearsed restore onto a fresh server. Not yet verified: nobody has used the stream-driven screens, the kitchen alert or the kitchen pace form in a browser; the S3 adapter, the bucket copy of backups and Sentry delivery have not been exercised against real services; streams through Caddy have been checked only with `curl` on a local stack (see [deployment.md](deployment.md)). Still open in the API: full catalogue edit/archive routes and broader PostgreSQL concurrency/load tests. The automated test suite (`uv run pytest -q`) is not a live-service reliability gate. The existing POS remains authoritative for payment and invoices.
