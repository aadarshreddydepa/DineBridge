# API implementation status

Base URL: `http://127.0.0.1:8000`. All business routes use `/api/v1`, except QR bootstrap at `/q/{token}`. The API uses integer paise and UUID IDs. Responses return JSON and errors include a stable `code` and readable `message` for domain conflicts.

## Authentication and request flow

1. `GET /api/v1/csrf` sets a CSRF cookie and returns a token. Send it as `X-CSRFToken` on every POST or PATCH. Browser requests must include cookies.
2. A table QR opens `GET /q/{token}`. The API creates a 12-hour browser capability, sets an HttpOnly `db_access` cookie, and redirects to the configured frontend. Scanning does not create a visit.
3. Customer order submission needs `Idempotency-Key` and the access cookie. It creates the visit on the first committed order, rechecks item availability/version/price and modifier bounds, and returns the committed order.
4. Staff call `POST /api/v1/staff/login` and receive a 12-hour HttpOnly `db_staff` cookie holding a random session token. Sessions are stored server-side and end immediately on logout, password change or deactivation. Staff authorization is checked against active memberships on each request, and the API sets the tenant and staff member for the database connection so PostgreSQL row-level security filters every query.

For production, use HTTPS, `DJANGO_DEBUG=0`, matching frontend/API site domains where possible, and explicit `DJANGO_ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`, `CSRF_TRUSTED_ORIGINS`, `FRONTEND_URL`, and `DATABASE_URL` values. With `DJANGO_DEBUG=0` the API refuses to start unless `REDIS_URL` and `TRUSTED_PROXY_COUNT` are set; see [deployment.md](deployment.md). The frontend receives only its public API base URL.

## Customer and public routes

| Method | Route | Purpose |
| --- | --- | --- |
| GET | `/healthz` | Database-backed health check. With `DJANGO_DEBUG=0` it returns 503 `{"status":"unsafe_database_role"}` when the API is connected as a database role that can bypass row-level security (a superuser or the table owner), unless `ALLOW_OWNER_DB_ROLE=1`. |
| GET | `/api/v1/csrf` | Issue CSRF token. |
| GET | `/api/v1/access` | Read the scanned table label and outlet for this browser capability. |
| GET | `/api/v1/outlets/{outlet_id}/config` | Effective brand/outlet identity, colors and asset URLs. |
| GET | `/api/v1/outlets/{outlet_id}/menu` | Available menu with portions, prices, modifiers and serving estimates. |
| GET | `/q/{token}` | Exchange permanent table QR for browser capability and redirect. |
| POST | `/api/v1/orders` | Place order; exact retry returns 200, new order returns 201. |
| GET | `/api/v1/orders` | List only this browser's submitted orders. |
| GET | `/api/v1/orders/{order_id}` | Read an order submitted from this browser access. |
| POST | `/api/v1/service-requests` | Request waiter or bill; repeat tap returns the open request. |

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
| POST | `/api/v1/staff/orders/{order_id}/seen` | Mark alert seen; never gates kitchen work. |
| PATCH | `/api/v1/staff/lines/{line_id}/progress` | Move quantity with `expected_revision`; manager handles cancellation. |
| POST | `/api/v1/staff/service-requests/{request_id}/resolve` | Resolve a request. |
| POST | `/api/v1/staff/visits/{visit_id}/checkout` | Freeze ordering and return reconciliation summary. |
| POST | `/api/v1/staff/visits/{visit_id}/cancel-checkout` | Restore OPEN state. |
| POST | `/api/v1/staff/visits/{visit_id}/complete-billing` | Attest to external POS bill and close exactly once. |
| GET | `/api/v1/staff/outlets/{outlet_id}/events?after=ID` | Seven-day JSON event replay. |
| GET | `/api/v1/staff/outlets/{outlet_id}/events/stream` | 30-second SSE stream with event IDs and heartbeats; reconnect with `Last-Event-ID`. |

Owner/manager configuration routes: `PATCH /staff/brands/{id}`, `PATCH /staff/outlets/{id}/branding`, `PATCH /staff/outlets/{id}/ordering`, `POST /staff/brands/{id}/categories`, `POST /staff/brands/{id}/items`, `POST /staff/items/{id}/variants`, `POST /staff/variants/{id}/modifier-groups`, `POST /staff/modifier-groups/{id}/options`, `POST /staff/outlets/{id}/offerings`, `PATCH /staff/outlets/{id}/offerings/{offering_id}`, `POST /staff/outlets/{id}/modifiers`, `POST /staff/outlets/{id}/tables`, `GET /staff/tables/{id}/qr`, and `POST /staff/tables/{id}/rotate-qr`. `POST /staff/outlets/{id}/quick-items` creates an item, Regular variant and outlet offering in one transaction for tenant owners/managers. These routes all have the `/api/v1` prefix. Current QR URLs are derived from the stable server secret and a stored random table nonce; only their hashes are used for guest token lookup. Existing pre-migration tables need one QR regeneration before GET can return a URL.

Menu photo routes for owners/managers: `GET`/`POST /api/v1/staff/items/{id}/images` lists/uploads photos (multipart field `images`; up to 10 JPEG, PNG, WebP, or HEIC photos per dish, 12 MB each), and `DELETE /api/v1/staff/items/{id}/images/{image_id}` removes one. Photos are converted to WebP on the server. `POST /api/v1/staff/outlets/{id}/description-draft` returns a reviewable AI suggestion when `GROQ_API_KEY` is configured.

Additional staff menu routes: `PATCH`/`DELETE /api/v1/staff/items/{id}` edits or removes a dish, and `DELETE /api/v1/staff/categories/{id}` removes an empty category. `POST /api/v1/staff/outlets/{id}/tables` requires a name and `seating_capacity` from 1 to 20. `DELETE /api/v1/staff/tables/{id}` retires a table without erasing order history and revokes its QR access; an active visit must be completed first. `POST /api/v1/staff/tables/{id}/rotate-qr` replaces the table QR and immediately invalidates its old printed QR.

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
| Photo upload | 30 per hour | Staff user |
| AI description draft | 20 per hour | Staff user |
| Any guest route | 120 per minute | Table browser (access cookie) |
| Any staff route | 600 per minute | Staff session |
| Any other public route | 1200 per minute | Client address |

The client address is the socket peer, or the `X-Forwarded-For` entry added by the outermost of `TRUSTED_PROXY_COUNT` trusted proxies. IPv6 clients are counted per /64. If the cache is unreachable, the login and password limits answer 503 `LIMITER_UNAVAILABLE`; the other limits let the request through.

Guests on a restaurant's Wi-Fi share the venue's public address with staff devices, so a guest who deliberately fails logins can temporarily block new staff sign-ins from that address; existing staff sessions are unaffected. This is known and accepted.

## Operational notes

A staff tab whose session has ended (logout elsewhere, password change, deactivation or expiry) returns to the sign-in screen on its next 10-second refresh. `manage.py` commands other than `runserver` connect as the database owner; the API itself should connect as the restricted `dinebridge_app` role.

## Remaining work before a restaurant pilot

The staff portal now covers core restaurant operations. Before a real pilot, the API still needs customer order-event scoping, full catalogue edit/archive routes, a durable outbox delivery worker, broader PostgreSQL concurrency/load tests, and deployment monitoring/backups. Menu photos are stored on a local Docker volume; use durable object storage and backups before real service. The portal currently polls every 10 seconds; the event stream is available but not integrated into the UI. The automated test suite (`uv run pytest -q`) includes the scan-to-billing flow and a two-phone first-order race test; passing it is not a live-service reliability gate. The existing POS remains authoritative for payment and invoices.
