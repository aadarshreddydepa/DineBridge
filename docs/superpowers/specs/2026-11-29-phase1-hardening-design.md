# Phase 1 design: security hardening and test foundation

Date: 2026-11-29. Status: awaiting review.

## Context

DineBridge will replace the restaurant's POS: it will issue GST bills and take payments (decided 2026-11-29). Before money and tax data enter the system, the platform must guarantee that tenants cannot see each other's data, that staff accounts can be managed and revoked, that abuse is throttled, and that every change is tested automatically.

This phase adds no guest-visible features. It is the base for phases 2–7 (real-time, service flow, billing, payments, analytics, games).

## Goals

1. A missed authorization check in application code cannot leak or change another tenant's data.
2. Staff sessions can be revoked immediately; passwords can be set and reset without a developer.
3. Owners and managers manage their own team in the portal.
4. Login, QR, ordering and upload endpoints are rate limited.
5. An automated test suite and CI gate every change, including a tenant-isolation suite that covers new routes and tables by default.

## Out of scope

- PIN login for shared kitchen tablets, two-factor login, self-service "forgot password" by email (email delivery arrives with receipts in phase 5).
- Staff opening a table before a QR can order (phase 3, service flow).
- Outbox worker and push updates (phase 2). Object storage, backups and monitoring are also phase 2 and must be done before any pilot.
- Restructuring modules other than authentication/authorization. Each module is restructured in the phase that changes it.

## 1. Tenant isolation in the database (row-level security)

### Database roles

| Role | Used by | Rights |
|---|---|---|
| `dinebridge` (existing, owner) | `db/migrate.py`, management commands | Owns all objects; bypasses RLS |
| `dinebridge_app` (new) | The API process | `SELECT/INSERT/UPDATE/DELETE` on business tables, `EXECUTE` on resolver functions; no DDL, no `BYPASSRLS`, no access to `schema_migration` |

The migration creates `dinebridge_app` as `NOLOGIN` with grants. A deploy step (`db/set_app_password.py`, reading `APP_DB_PASSWORD`) enables login, so no password is stored in git. The API connects as the app role (`APP_DB_USER`/`APP_DB_PASSWORD`, or `DATABASE_URL`). `db/migrate.py` and `manage.py` commands connect as the owner (`POSTGRES_USER`, or `OWNER_DATABASE_URL`); `manage.py` sets `DINEBRIDGE_DB_OWNER=1`, which the web process never sets.

### Policies

Two context functions:

```sql
CREATE FUNCTION app_tenant() RETURNS uuid STABLE LANGUAGE sql
  AS $$ SELECT nullif(current_setting('app.tenant_id', true), '')::uuid $$;
CREATE FUNCTION app_staff() RETURNS uuid STABLE LANGUAGE sql
  AS $$ SELECT nullif(current_setting('app.staff_id', true), '')::uuid $$;
```

Every table with a `tenant_id` column gets `ENABLE ROW LEVEL SECURITY` and one policy. `FORCE` is not used: the owner role must stay exempt so migrations and management commands (such as `bootstrap_tenant`) work on managed PostgreSQL, where the owner is not a superuser. The API never connects as the owner.

```sql
CREATE POLICY tenant_isolation ON <table>
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
```

Exceptions:

| Table | Policy |
|---|---|
| `tenant` | `id = app_tenant()` |
| `staff_membership` | `tenant_id = app_tenant() OR user_id = app_staff()` (read); writes require `tenant_id = app_tenant()` |
| `staff_user` | Read: `id = app_staff()` or the user has a membership in `app_tenant()`. Update: own row only. Insert: any tenant context |
| `staff_session` (new) | `user_id = app_staff()` |
| `staff_credential_token` (new) | No policy: reachable only through definer functions |
| `outbox_entry` | Row's `domain_event` belongs to `app_tenant()` |

With no context set, `app_tenant()` is NULL and every query returns zero rows. The system fails closed.

### Resolving a tenant before the context exists

Some requests arrive with only a token or an entity ID. These lookups run through `SECURITY DEFINER` functions owned by `dinebridge`, with `SET search_path = public, pg_temp`, executable only by `dinebridge_app`. Each returns the minimum columns needed:

| Function | Returns |
|---|---|
| `resolve_table_qr(token_hash)` | table, tenant and outlet IDs and active flags |
| `resolve_browser_access(token_hash)` | the access row |
| `resolve_staff_login(email)` | user ID, password hash, active flag |
| `resolve_staff_session(token_hash)` | session row and user |
| `resolve_entity(kind, id)` | `tenant_id`, `outlet_id` for a fixed list of kinds (outlet, brand, visit, order, line, table, item, …) |
| `find_staff_user(email)`, `staff_user_scope(user_id)` | cross-tenant lookups needed by team management |
| `create_credential_token(…)`, `consume_credential_token(hash)`, `revoke_staff_sessions(user_id)` | credential and session writes on behalf of another user |

### Setting the context

`TenantContextMiddleware` clears both settings at the start and end of every request (connections are reused for 60 seconds, so a stale value must never survive). Authorization then sets them with `set_config(..., false)`:

1. Authenticate (staff session or guest access token) through a resolver.
2. Resolve the target entity to a tenant and outlet.
3. Check the staff membership or guest ownership.
4. Set `app.tenant_id` (and `app.staff_id` for staff) and run the view.

`GET /staff/outlets` spans tenants; it reads the user's own memberships (visible under the staff context) and queries each tenant under its own context. The existing SSE stream sets the context before each poll query until phase 2 replaces it.

## 2. Authorization layer

`api/auth.py` is replaced by a package `api/security/`:

| Module | Responsibility |
|---|---|
| `principals.py` | `StaffPrincipal` and `GuestPrincipal` value objects |
| `sessions.py` | `SessionStore`: create, resolve, revoke |
| `context.py` | `TenantContext` and the middleware |
| `policy.py` | `AccessPolicy.authorize(principal, target, roles)` and the route decorators |
| `limits.py` | Cache-backed rate limiter and the limit table |

Every view is declared with exactly one decorator:

```python
@staff_route(entity="line", roles={"OWNER", "MANAGER", "KITCHEN"})
def staff_line_progress(request, principal, target, line_id): ...

@guest_route
def orders(request, principal): ...

@public_route(tenant_from="outlet")   # menu and config
def outlet_menu(request, outlet_id): ...
```

The decorator performs steps 1–4 above and CSRF enforcement for unsafe methods. Views no longer look up entities to find the outlet, and they cannot run without a context. Role sets that depend on the request body (cancelling a line needs a manager) are checked with a second `AccessPolicy.require_role` call inside the view.

A test walks `urlpatterns` and fails if any view lacks one of the three decorators.

## 3. Staff sessions and credentials

### Sessions

New table `staff_session`: `id`, `user_id`, `token_hash` (SHA-256, unique), `created_at`, `last_seen_at`, `expires_at`, `revoked_at`, `user_agent`, `ip`.

- Login creates a row and sets the `db_staff` cookie to a random 32-byte token (HttpOnly, Secure, SameSite=Lax). The signed stateless cookie is removed; all staff sign in once after deploy.
- Lifetime is 12 hours absolute. There is no idle timeout, because kitchen screens poll continuously and would never go idle.
- `last_seen_at` is updated at most once every 5 minutes.
- All of a user's sessions are revoked on password change, password reset and deactivation. Logout revokes the current one.
- New routes: `GET /staff/sessions`, `DELETE /staff/sessions` (sign out everywhere).

### Credentials

New table `staff_credential_token`: `id`, `user_id`, `purpose` (`SETUP` or `RESET`), `token_hash`, `expires_at` (72 hours for setup, 1 hour for reset), `used_at`, `created_by_id`.

- A manager who adds a new staff member receives a one-time setup link to pass on (copy or share from their phone). The API never returns or stores a plain password.
- `POST /staff/password/setup {token, password}` sets the password, marks the token used and revokes sessions.
- `POST /staff/password/change {current, new}` for signed-in staff.
- Anyone who is locked out and cannot be reset from the portal (an owner, or a person who works at several restaurants) is reset by the operator with a new management command, `staff_reset_link`.
- Passwords need at least 12 characters and pass Django's common-password validator.

## 4. Team management

| Route | Purpose |
|---|---|
| `GET /staff/outlets/{id}/team` | Members, roles, status, last sign-in |
| `POST /staff/outlets/{id}/team` | Add `{email, full_name, role}`; creates the user if new and returns a setup link |
| `PATCH /staff/memberships/{id}` | Change role or deactivate (signs the person out only when an active membership becomes inactive) |
| `POST /staff/memberships/{id}/reset-link` | Issue a password reset link |

Rules, enforced in a `TeamService` and tested:

- An owner manages everyone in the tenant. A manager manages only `CASHIER`, `KITCHEN` and `WAITER` in outlets they manage.
- Nobody changes their own role or deactivates themselves.
- A tenant always keeps at least one active owner.
- An account belongs to one tenant. Adding an email whose account has any membership (active or not) in another tenant, or none in this one, is refused with 409 `ACCOUNT_EXISTS_ELSEWHERE` and creates nothing; an account whose memberships are all in this tenant may be given a further membership here (for example at a sibling outlet), with no setup link. Setup links are handed to whoever adds the person, so an existing account proves nothing about who controls it: attaching it would let a restaurant that registered an email first sign in with whatever role another restaurant later gave that email, and sign that person out by deactivating its own membership. The refusal reveals that the email has an account somewhere, which is accepted.
- A reset link is refused if the person also has a membership in another tenant. A manager may issue one only for someone whose every role in the tenant is `CASHIER`, `KITCHEN` or `WAITER`. Otherwise a reset link would let one restaurant take over an account used at another, or a manager take over an owner.
- Every change writes an `audit_event`. `audit_event.outlet_id` becomes nullable so tenant-level changes can be recorded.

Frontend: a Team screen in the staff portal for owners and managers, a public set-password page at `/staff/setup?token=…`, and a "sign out everywhere" action.

## 5. Rate limiting

Redis is added to both Compose files as the Django cache; phase 2 reuses it for push delivery. Limits use a small fixed-window counter in the cache, applied by the route decorators after authentication so they can be keyed on the signed-in user.

| Scope | Key | Limit |
|---|---|---|
| Staff login | IP | 20 / minute |
| Staff login | email + IP | 10 / 15 minutes |
| Staff login | email | 100 / 15 minutes |
| Password setup | IP | 10 / minute |
| QR scan | IP | 120 / minute |
| Place order | guest access token | 10 / minute |
| Service request | guest access token | 6 / minute |
| Photo upload | staff user | 30 / hour |
| AI description | staff user | 20 / hour |
| Everything else, guest | access token | 120 / minute |
| Public routes (menu, config, CSRF) | IP | 1200 / minute |
| Everything else, staff | session | 600 / minute |

Guest limits are keyed on the access token, not the IP, because a whole restaurant shares one Wi-Fi address. The client IP is read from `X-Forwarded-For` using a `TRUSTED_PROXY_COUNT` setting. If Redis is unreachable, login and password setup are refused and every other endpoint keeps working; the failure is logged.

The frontend shows a "try again in N seconds" message on HTTP 429.

## 6. Other hardening

- `QR_SIGNING_KEY` replaces `DJANGO_SECRET_KEY` for table QR tokens. It defaults to the current secret, so printed QRs stay valid, and lets the Django secret be rotated independently later.
- HSTS (one year, include subdomains), `X-Frame-Options: DENY`, and a content-security policy on the frontend host (`default-src 'self'`; images also from `ASSET_BASE_URL`).
- Gunicorn worker count comes from `WEB_CONCURRENCY` (default 3).

## 7. Tests and CI

A `tests/` package runs under pytest-django against a real PostgreSQL database built from `db/migrations/` (the `django_db_setup` fixture runs `db/migrate.py` as the owner; tests connect as `dinebridge_app`). Each test rolls back; concurrency tests are marked and run with real commits.

| Suite | Checks |
|---|---|
| Isolation: schema | Every table with a `tenant_id` column has RLS enabled and a policy, and `dinebridge_app` owns no table and lacks `BYPASSRLS`. New tables fail this until covered. |
| Isolation: rows | Under tenant A's context no table returns tenant B's rows; with no context every table returns zero rows; cross-tenant inserts are rejected. |
| Isolation: routes | For two seeded tenants, every staff route called with the other tenant's IDs returns 403 or 404 and changes nothing. Routes are enumerated from `urlpatterns`. |
| Route declarations | Every view carries `staff_route`, `guest_route` or `public_route`. |
| Sessions and credentials | Revocation, expiry, token single use, password rules. |
| Team rules | Each rule in section 4. |
| Throttles | Each scope returns 429 at its limit; Redis-down behaviour. |
| Existing flows | `db/tests/smoke_api.py` and `concurrency_api.py` ported to pytest; `001_integrity.sql` still run with `psql`. |

GitHub Actions workflow on every push and pull request: PostgreSQL 18 and Redis services, `uv sync`, migrations, pytest, the SQL integrity file, then `npm ci && npm run build` in `frontend/`.

## Migrations and rollout

| Migration | Content |
|---|---|
| `006_staff_sessions` | `staff_session`, `staff_credential_token` |
| `007_audit_tenant_level` | `audit_event.outlet_id` nullable |
| `008_app_role_and_functions` | App role, grants, context and resolver functions |
| `009_row_level_security` | Policies; app role loses UPDATE/DELETE on the ledgers and all privileges on `staff_credential_token` |
| `010_staff_scope_all_memberships` | `staff_user_scope` counts inactive memberships too, for the reset-link rules |
| `011_staff_account_policies` | Staff-table policies require a signed-in staff context; app role loses UPDATE/DELETE on `closure_record` |
| `012_staff_policy_membership` | Reading a tenant's staff rows and updating memberships require an active membership in that tenant (`app_staff_in_tenant()`); `void_credential_tokens` voids outstanding links when a password is set |

Deploy order:

1. Apply 006, 007 and 008; deploy the new code while still connecting as the owner role. The code already sets the tenant context; nothing enforces it yet.
2. Apply 009, run `db/set_app_password.py`, set `APP_DB_USER`/`APP_DB_PASSWORD` (or switch `DATABASE_URL`) and restart.
3. Verify with the smoke flow. `db/rollback/009_disable_rls.sql` disables the policies if needed; unsetting `APP_DB_USER` (back to the owner) is the immediate fallback.

## Done when

- The API runs as `dinebridge_app` and the full isolation suite passes.
- A deliberately removed role check in a staff view still cannot read another tenant's row (proved by a test that calls the service function under the wrong context).
- An owner can add a waiter, the waiter sets a password from the link, and deactivating the waiter ends their session on the next request.
- The eleventh login attempt for one email inside 15 minutes returns 429.
- CI is green on `main` and required for merges.
