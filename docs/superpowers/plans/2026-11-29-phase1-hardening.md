# Phase 1 Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make DineBridge safe to carry bills and payments: database-enforced tenant isolation, revocable staff sessions, team management, rate limiting, and an automated test suite with CI.

**Architecture:** A new `api/security/` package owns authentication, authorization, tenant context and rate limits. Every view is declared through one of three decorators (`staff_route`, `guest_route`, `public_route`) that authenticate, authorize, and set PostgreSQL session variables; row-level security policies then filter every query by those variables. The API connects as a restricted database role; migrations and management commands connect as the owner.

**Tech Stack:** Django 5.2 + DRF (raw SQL through `api/db.py`, no ORM models), PostgreSQL 18, psycopg 3, Redis (Django cache), pytest + pytest-django, GitHub Actions, React 19 + Vite.

**Spec:** `docs/superpowers/specs/2026-11-29-phase1-hardening-design.md`

## Ground rules for this repository

- **SQL migrations own the schema.** Add numbered files in `db/migrations/`; apply with `python db/migrate.py`. Never run `makemigrations` or `migrate`.
- **Money is integer paise; `audit_event`, `domain_event`, `line_progress_event` are append-only.**
- **Run Python through uv:** `uv run pytest`, `uv run python db/migrate.py`.
- **Local database:** `docker compose up -d db` must be running. `.env` supplies `POSTGRES_*` (this machine uses port 55432).
- **Work on a branch:** `git switch -c phase1-hardening` before Task 1. Commit after every task.
- **Tests need tenant context.** After Task 9 the tests connect as the restricted role. The middleware clears the context after every request, so any direct SQL in a test must be preceded by `set_ctx(tenant_id)` from `tests/factory.py`.

## File structure

| File | Responsibility |
|---|---|
| `db/migrations/006_staff_sessions.sql` | `staff_session`, `staff_credential_token` |
| `db/migrations/007_audit_tenant_level.sql` | `audit_event.outlet_id` nullable |
| `db/migrations/008_app_role_and_functions.sql` | App role, grants, context + resolver functions |
| `db/migrations/009_row_level_security.sql` | RLS policies |
| `db/rollback/009_disable_rls.sql` | Emergency RLS off switch |
| `db/migrate.py` | (modify) owner connection options, reusable `apply_migrations` |
| `db/set_app_password.py` | Enable login for `dinebridge_app` |
| `api/security/context.py` | `TenantContext`, middleware |
| `api/security/principals.py` | `StaffPrincipal`, `GuestPrincipal`, `Target` |
| `api/security/limits.py` | `Limit`, limit table, `client_ip` |
| `api/security/sessions.py` | `SessionStore`, `cookie_options` |
| `api/security/policy.py` | `AccessPolicy`, route decorators |
| `api/security/credentials.py` | `CredentialService` |
| `api/team.py` | `TeamService` |
| `api/team_views.py` | Team, password and session routes |
| `api/auth.py`, `api/csrf.py` | Deleted (replaced by `api/security/`) |
| `api/views.py`, `api/admin_views.py`, `api/media_views.py`, `api/ai_views.py`, `api/services.py` | (modify) use decorators and context |
| `tests/conftest.py`, `tests/factory.py`, `tests/test_*.py` | Test suite |
| `dinebridge/settings_test.py` | Test settings |
| `.github/workflows/ci.yml` | CI |
| `frontend/src/Account.tsx`, `frontend/src/StaffSetup.tsx`, `frontend/src/account.css` | Team/account screen, set-password page |

---

### Task 1: Test harness and smoke-flow baseline

Runs as the owner role for now; Task 9 switches it to the restricted role.

**Files:**
- Modify: `pyproject.toml`, `db/migrate.py`
- Create: `dinebridge/settings_test.py`, `tests/conftest.py`, `tests/factory.py`, `tests/test_smoke_flow.py`
- Delete: `db/tests/smoke_api.py`

- [ ] **Step 1: Point pytest at the test settings**

In `pyproject.toml` replace the `[tool.pytest.ini_options]` block with:

```toml
[tool.pytest.ini_options]
DJANGO_SETTINGS_MODULE = "dinebridge.settings_test"
python_files = ["test_*.py"]
testpaths = ["tests"]
pythonpath = ["."]
django_debug_mode = "keep"
markers = ["concurrency: commits real rows; uses threads"]
```

`django_debug_mode = "keep"` matters: pytest-django otherwise forces `DEBUG=False`, which removes the `/uploads/` route the smoke flow fetches.

- [ ] **Step 2: Create `dinebridge/settings_test.py`**

```python
"""Settings for pytest. The database name must end in _test; conftest rebuilds it."""
import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-secret-key-not-for-production")
os.environ.setdefault("DJANGO_DEBUG", "1")

from dinebridge.settings import *  # noqa: E402,F401,F403
from dinebridge.settings import DATABASES  # noqa: E402

DATABASES["default"]["NAME"] = os.environ.get("TEST_POSTGRES_DB", "dinebridge_test")
DATABASES["default"]["CONN_MAX_AGE"] = 0
```

- [ ] **Step 3: Make `db/migrate.py` reusable**

Replace `connection_options` and `main` in `db/migrate.py` with:

```python
def connection_options(dbname=None):
    """Owner connection. OWNER_DATABASE_URL wins so DATABASE_URL can hold the app role."""
    url = os.environ.get("OWNER_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if url:
        options = {"conninfo": url}
    else:
        options = {
            "host": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
            "port": int(os.environ.get("POSTGRES_PORT", "5432")),
            "dbname": os.environ.get("POSTGRES_DB", "dinebridge"),
            "user": os.environ.get("POSTGRES_USER", "dinebridge"),
            "password": os.environ["POSTGRES_PASSWORD"],
        }
    if dbname:
        options["dbname"] = dbname
    return options


def apply_migrations(conn, log=print):
    migrations = sorted(MIGRATIONS.glob("[0-9][0-9][0-9]_*.sql"))
    if not migrations:
        raise RuntimeError("No SQL migrations found")
    exists = conn.execute("SELECT to_regclass('public.schema_migration') IS NOT NULL").fetchone()[0]
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migration")} if exists else set()
    for migration in migrations:
        if migration.stem in applied:
            log(f"Already applied: {migration.stem}")
            continue
        conn.execute(migration.read_text())
        log(f"Applied: {migration.stem}")


def main() -> int:
    with psycopg.connect(autocommit=True, **connection_options()) as conn:
        apply_migrations(conn)
    return 0
```

- [ ] **Step 4: Create `tests/factory.py`**

```python
"""Seed helpers. Every helper sets the tenant context it needs (required once RLS is on)."""
import hashlib
import json
import uuid
from dataclasses import dataclass

from django.contrib.auth.hashers import make_password

from api.db import execute, one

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


def make_outlet_row(tenant_id, brand_id, slug):
    return one("""INSERT INTO outlet(tenant_id, brand_id, slug, name, ordering_enabled)
                  VALUES (%s, %s, %s, %s, true) RETURNING id""", [tenant_id, brand_id, slug, slug.title()])["id"]


def make_staff(restaurant, role, email, password=PASSWORD):
    """Outlet-scoped member, except OWNER which is tenant-wide. Returns (user_id, membership_id)."""
    user_id = uuid.uuid4()
    set_ctx(restaurant.tenant_id)
    execute("INSERT INTO staff_user(id, email, password, full_name) VALUES (%s, %s, %s, %s)",
            [user_id, email, make_password(password), email.split("@")[0]])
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


def login(client, email, password=PASSWORD):
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    response = post(client, "/api/v1/staff/login", {"email": email, "password": password}, csrf)
    assert response.status_code == 200, response.content
    return csrf


def scan_and_order(client, restaurant, key="order-key-one"):
    assert client.get(f"/q/{restaurant.qr_raw}").status_code == 302
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    body = {"lines": [{"offering_id": str(restaurant.offering_id), "quantity": 2, "expected_version": 1,
                       "expected_price_paise": 29900, "option_ids": [], "notes": "Mild"}]}
    response = post(client, "/api/v1/orders", body, csrf, HTTP_IDEMPOTENCY_KEY=key)
    assert response.status_code == 201, response.content
    return response.json()
```

- [ ] **Step 5: Create `tests/conftest.py`**

```python
import psycopg
import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import Client
from psycopg import sql

from db.migrate import apply_migrations, connection_options
from tests.factory import make_restaurant


@pytest.fixture(scope="session")
def django_db_setup():
    """Rebuild the test database from db/migrations as the owner. Django creates nothing."""
    name = settings.DATABASES["default"]["NAME"]
    if not name.endswith("_test"):
        pytest.exit(f"Refusing to rebuild database {name!r}: name must end in _test")
    with psycopg.connect(autocommit=True, **connection_options(dbname="postgres")) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with psycopg.connect(autocommit=True, **connection_options(dbname=name)) as conn:
        apply_migrations(conn, log=lambda message: None)


@pytest.fixture(autouse=True)
def _database_and_cache(db):
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def client():
    return Client(enforce_csrf_checks=True, SERVER_NAME="localhost")


@pytest.fixture
def alpha():
    return make_restaurant("alpha")


@pytest.fixture
def beta():
    return make_restaurant("beta", display_name="Beta Diner")
```

- [ ] **Step 6: Port the smoke flow to `tests/test_smoke_flow.py`**

Create the file with this header:

```python
"""End-to-end flow: scan, order, staff operations, billing. Ported from db/tests/smoke_api.py."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch as mock_patch
from urllib.parse import urlsplit

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test.utils import override_settings
from PIL import Image
from pillow_heif import register_heif_opener

from api.db import one
from tests.factory import login, make_outlet_row, patch, post, set_ctx


def test_scan_order_serve_bill(client, alpha):
    r = alpha
    tenant, brand, outlet = {"id": r.tenant_id}, {"id": r.brand_id}, {"id": r.outlet_id}
    category, item, variant = {"id": r.category_id}, {"id": r.item_id}, {"id": r.variant_id}
    offering, table, qr_raw = {"id": r.offering_id}, {"id": r.table_id}, r.qr_raw
    set_ctx(r.tenant_id)
    other_outlet = {"id": make_outlet_row(r.tenant_id, r.brand_id, "two")}
```

Then copy lines 73–266 of `db/tests/smoke_api.py` (from `assert client.get("/healthz")…` through the final `assert not any(dish["name"] == "Citrus Soda" …)` statement) into the function body, dedented by four spaces, and make exactly these edits:

1. Replace the two-line `login = post(client, "/api/v1/staff/login", …)` call and its `assert` with `login(client, r.owner_email)`. (The function-local name `login` is no longer assigned, so the imported helper is used.)
2. Insert `set_ctx(r.tenant_id)` on its own line immediately before each statement that calls `one(` directly. There are three such places: the `dining_visit` count after `/api/v1/access`, the `outlet_offering` count after `quick_item`, and the pair of `next_visit_number` / `revoked_at` assertions after `repeated`.
3. End the function with `stream.close()`.

Then delete the old script: `git rm db/tests/smoke_api.py`.

- [ ] **Step 7: Run it**

Run: `uv sync && uv run pytest -q`
Expected: `1 passed`. If it fails with `database "dinebridge_test" …` errors, confirm `docker compose up -d db` is running and `.env` has `POSTGRES_PASSWORD`.

- [ ] **Step 8: Commit**

```bash
git add pyproject.toml db/migrate.py dinebridge/settings_test.py tests/ db/tests/smoke_api.py
git commit -m "test: pytest harness built from SQL migrations; port smoke flow"
```

---

### Task 2: Continuous integration

**Files:**
- Create: `.github/workflows/ci.yml`

- [ ] **Step 1: Write the workflow**

```yaml
name: CI
on:
  push:
    branches: [main]
  pull_request:

jobs:
  api:
    runs-on: ubuntu-latest
    services:
      postgres:
        image: postgres:18
        env:
          POSTGRES_DB: dinebridge
          POSTGRES_USER: dinebridge
          POSTGRES_PASSWORD: ci-owner-password
        ports: ["5432:5432"]
        options: >-
          --health-cmd "pg_isready -U dinebridge" --health-interval 5s
          --health-timeout 3s --health-retries 20
      redis:
        image: redis:8-alpine
        ports: ["6379:6379"]
        options: --health-cmd "redis-cli ping" --health-interval 5s --health-retries 20
    env:
      POSTGRES_HOST: 127.0.0.1
      POSTGRES_PORT: "5432"
      POSTGRES_DB: dinebridge
      POSTGRES_USER: dinebridge
      POSTGRES_PASSWORD: ci-owner-password
      PGPASSWORD: ci-owner-password
      APP_DB_USER: ""
      APP_DB_PASSWORD: ci-app-password-0123456789
      REDIS_URL: redis://127.0.0.1:6379/0
      DJANGO_SECRET_KEY: ci-secret-key
      DJANGO_DEBUG: "1"
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v6
      - run: uv sync
      - run: uv run pytest -q
      - name: SQL integrity checks
        run: |
          uv run python db/migrate.py
          psql -v ON_ERROR_STOP=1 -h 127.0.0.1 -U dinebridge -d dinebridge -f db/tests/001_integrity.sql

  frontend:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: frontend
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 22
          cache: npm
          cache-dependency-path: frontend/package-lock.json
      - run: npm ci
      - run: npm run build
```

`APP_DB_USER` is empty here on purpose; Task 9 sets it to `dinebridge_app`.

- [ ] **Step 2: Verify the frontend job's command locally**

Run: `cd frontend && npm ci && npm run build`
Expected: build completes with no TypeScript errors.

- [ ] **Step 3: Commit**

```bash
git add .github/workflows/ci.yml
git commit -m "ci: run pytest, SQL integrity checks and frontend build"
```

After the branch is pushed, confirm both jobs are green in the GitHub Actions tab. Making CI required for merges is a repository setting (Settings → Branches → branch protection for `main`) that the repository owner turns on.

---

### Task 3: Schema for sessions, credentials, tenant-level audit, app role and functions

No policies yet, so nothing changes behaviour.

**Files:**
- Create: `db/migrations/006_staff_sessions.sql`, `db/migrations/007_audit_tenant_level.sql`, `db/migrations/008_app_role_and_functions.sql`
- Test: `tests/test_schema_functions.py`

- [ ] **Step 1: Write the failing test**

`tests/test_schema_functions.py`:

```python
import hashlib

from api.db import execute, one
from tests.factory import set_ctx


def test_resolve_entity_maps_each_kind(alpha):
    set_ctx(alpha.tenant_id)
    for kind, entity_id, outlet_id in [
        ("outlet", alpha.outlet_id, alpha.outlet_id),
        ("brand", alpha.brand_id, None),
        ("category", alpha.category_id, None),
        ("item", alpha.item_id, None),
        ("variant", alpha.variant_id, None),
        ("table", alpha.table_id, alpha.outlet_id),
    ]:
        row = one("SELECT tenant_id, outlet_id FROM resolve_entity(%s, %s)", [kind, entity_id])
        assert row == {"tenant_id": alpha.tenant_id, "outlet_id": outlet_id}, kind


def test_resolve_entity_unknown_id_returns_nothing(alpha):
    assert one("SELECT tenant_id FROM resolve_entity('outlet', gen_random_uuid())") is None


def test_session_and_credential_functions(alpha):
    token = hashlib.sha256(b"raw-session").digest()
    set_ctx(staff_id=alpha.owner_id)
    execute("""INSERT INTO staff_session(user_id, token_hash, expires_at)
               VALUES (%s, %s, now() + interval '1 hour')""", [alpha.owner_id, token])
    assert one("SELECT user_id FROM resolve_staff_session(%s)", [token])["user_id"] == alpha.owner_id
    execute("SELECT revoke_staff_sessions(%s)", [alpha.owner_id])
    assert one("SELECT user_id FROM resolve_staff_session(%s)", [token]) is None

    link = hashlib.sha256(b"raw-link").digest()
    execute("SELECT create_credential_token(%s, 'RESET', %s, 3600, NULL)", [alpha.owner_id, link])
    assert one("SELECT user_id FROM consume_credential_token(%s)", [link])["user_id"] == alpha.owner_id
    assert one("SELECT user_id FROM consume_credential_token(%s)", [link]) is None


def test_audit_event_accepts_tenant_level_rows(alpha):
    set_ctx(alpha.tenant_id)
    execute("""INSERT INTO audit_event(tenant_id, outlet_id, action, entity_type, entity_id)
               VALUES (%s, NULL, 'team.test', 'tenant', %s)""", [alpha.tenant_id, alpha.tenant_id])
```

- [ ] **Step 2: Run it to see it fail**

Run: `uv run pytest tests/test_schema_functions.py -q`
Expected: FAIL — `function resolve_entity(unknown, uuid) does not exist`.

- [ ] **Step 3: Write `db/migrations/006_staff_sessions.sql`**

```sql
BEGIN;

CREATE TABLE staff_session (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  token_hash bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
  user_agent text NOT NULL DEFAULT '',
  ip text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  CHECK (expires_at > created_at)
);
CREATE INDEX staff_session_user_active_idx ON staff_session(user_id) WHERE revoked_at IS NULL;

CREATE TABLE staff_credential_token (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES staff_user(id) ON DELETE RESTRICT,
  purpose text NOT NULL CHECK (purpose IN ('SETUP','RESET')),
  token_hash bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
  created_by_id uuid REFERENCES staff_user(id) ON DELETE RESTRICT,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  used_at timestamptz,
  CHECK (expires_at > created_at)
);
CREATE INDEX staff_credential_token_user_idx ON staff_credential_token(user_id) WHERE used_at IS NULL;

INSERT INTO schema_migration(version) VALUES ('006_staff_sessions');
COMMIT;
```

- [ ] **Step 4: Write `db/migrations/007_audit_tenant_level.sql`**

```sql
BEGIN;

-- Team changes are tenant-level. The composite FK uses MATCH SIMPLE, so a NULL outlet_id is not checked.
ALTER TABLE audit_event ALTER COLUMN outlet_id DROP NOT NULL;
CREATE INDEX audit_event_tenant_time_idx ON audit_event(tenant_id, occurred_at DESC) WHERE outlet_id IS NULL;

INSERT INTO schema_migration(version) VALUES ('007_audit_tenant_level');
COMMIT;
```

- [ ] **Step 5: Write `db/migrations/008_app_role_and_functions.sql`**

```sql
BEGIN;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dinebridge_app') THEN
    CREATE ROLE dinebridge_app NOLOGIN;
  END IF;
END $$;

GRANT USAGE ON SCHEMA public TO dinebridge_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO dinebridge_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO dinebridge_app;
REVOKE ALL ON schema_migration FROM dinebridge_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO dinebridge_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO dinebridge_app;

CREATE FUNCTION app_tenant() RETURNS uuid LANGUAGE sql STABLE
  AS $$ SELECT nullif(current_setting('app.tenant_id', true), '')::uuid $$;
CREATE FUNCTION app_staff() RETURNS uuid LANGUAGE sql STABLE
  AS $$ SELECT nullif(current_setting('app.staff_id', true), '')::uuid $$;

-- Resolvers run as the owner so they can look across tenants before a context exists.
CREATE FUNCTION resolve_entity(p_kind text, p_id uuid)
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
    ELSE RAISE EXCEPTION 'unknown entity kind %', p_kind;
  END CASE;
END $$;

CREATE FUNCTION resolve_table_qr(p_hash bytea) RETURNS TABLE(tenant_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT t.tenant_id FROM dining_table t WHERE t.qr_token_hash = p_hash $$;

CREATE FUNCTION resolve_browser_access(p_hash bytea) RETURNS TABLE(tenant_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT a.tenant_id FROM browser_access a WHERE a.token_hash = p_hash $$;

CREATE FUNCTION resolve_staff_login(p_email text)
RETURNS TABLE(id uuid, email text, full_name text, password text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT u.id, u.email, u.full_name, u.password FROM staff_user u
        WHERE lower(u.email) = lower(p_email) AND u.is_active $$;

-- Also refreshes last_seen_at at most once every five minutes.
CREATE FUNCTION resolve_staff_session(p_hash bytea)
RETURNS TABLE(session_id uuid, user_id uuid, email text, full_name text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  UPDATE staff_session s SET last_seen_at = now()
   WHERE s.token_hash = p_hash AND s.revoked_at IS NULL AND s.expires_at > now()
     AND s.last_seen_at < now() - interval '5 minutes';
  RETURN QUERY
    SELECT s.id, u.id, u.email, u.full_name
    FROM staff_session s JOIN staff_user u ON u.id = s.user_id
    WHERE s.token_hash = p_hash AND s.revoked_at IS NULL AND s.expires_at > now() AND u.is_active;
END $$;

CREATE FUNCTION revoke_staff_sessions(p_user uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ UPDATE staff_session SET revoked_at = now() WHERE user_id = p_user AND revoked_at IS NULL $$;

CREATE FUNCTION find_staff_user(p_email text) RETURNS TABLE(user_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT u.id FROM staff_user u WHERE lower(u.email) = lower(p_email) $$;

CREATE FUNCTION staff_user_scope(p_user uuid) RETURNS TABLE(tenant_id uuid, role text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
  AS $$ SELECT m.tenant_id, m.role FROM staff_membership m WHERE m.user_id = p_user AND m.active $$;

-- Issuing a new link invalidates the person's earlier unused links.
CREATE FUNCTION create_credential_token(p_user uuid, p_purpose text, p_hash bytea,
                                        p_ttl_seconds integer, p_created_by uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE staff_credential_token SET used_at = now() WHERE user_id = p_user AND used_at IS NULL;
  INSERT INTO staff_credential_token(user_id, purpose, token_hash, expires_at, created_by_id)
  VALUES (p_user, p_purpose, p_hash, now() + make_interval(secs => p_ttl_seconds), p_created_by);
$$;

CREATE FUNCTION consume_credential_token(p_hash bytea) RETURNS TABLE(user_id uuid)
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE staff_credential_token t SET used_at = now()
   WHERE t.token_hash = p_hash AND t.used_at IS NULL AND t.expires_at > now()
  RETURNING t.user_id;
$$;

REVOKE ALL ON FUNCTION
  resolve_entity(text, uuid), resolve_table_qr(bytea), resolve_browser_access(bytea),
  resolve_staff_login(text), resolve_staff_session(bytea), revoke_staff_sessions(uuid),
  find_staff_user(text), staff_user_scope(uuid),
  create_credential_token(uuid, text, bytea, integer, uuid), consume_credential_token(bytea)
FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
  resolve_entity(text, uuid), resolve_table_qr(bytea), resolve_browser_access(bytea),
  resolve_staff_login(text), resolve_staff_session(bytea), revoke_staff_sessions(uuid),
  find_staff_user(text), staff_user_scope(uuid),
  create_credential_token(uuid, text, bytea, integer, uuid), consume_credential_token(bytea)
TO dinebridge_app;

INSERT INTO schema_migration(version) VALUES ('008_app_role_and_functions');
COMMIT;
```

- [ ] **Step 6: Run the tests**

Run: `uv run pytest -q`
Expected: all pass (the test database is rebuilt with the new migrations).

- [ ] **Step 7: Apply to the local dev database and commit**

```bash
uv run python db/migrate.py
git add db/migrations/006_staff_sessions.sql db/migrations/007_audit_tenant_level.sql db/migrations/008_app_role_and_functions.sql tests/test_schema_functions.py
git commit -m "feat(db): staff sessions, credential tokens, app role and resolver functions"
```

---

### Task 4: Tenant context and middleware

**Files:**
- Create: `api/security/__init__.py` (empty), `api/security/context.py`
- Modify: `dinebridge/settings.py` (MIDDLEWARE)
- Test: `tests/test_context.py`

- [ ] **Step 1: Write the failing test**

`tests/test_context.py`:

```python
from api.db import one
from api.security.context import TenantContext


def _current():
    return one("SELECT app_tenant() AS tenant, app_staff() AS staff")


def test_set_and_clear(alpha):
    TenantContext.set(tenant_id=alpha.tenant_id, staff_id=alpha.owner_id)
    assert _current() == {"tenant": alpha.tenant_id, "staff": alpha.owner_id}
    TenantContext.clear()
    assert _current() == {"tenant": None, "staff": None}


def test_every_request_starts_and_ends_without_context(client, alpha):
    TenantContext.set(tenant_id=alpha.tenant_id)
    assert client.get("/healthz").status_code == 200
    assert _current() == {"tenant": None, "staff": None}
```

- [ ] **Step 2: Run it to see it fail**

Run: `uv run pytest tests/test_context.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'api.security'`.

- [ ] **Step 3: Implement `api/security/context.py`**

```python
"""PostgreSQL session variables that row-level security policies read."""
from contextlib import suppress

from django.db import DatabaseError, connection


class TenantContext:
    @staticmethod
    def set(tenant_id=None, staff_id=None):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('app.tenant_id', %s, false), set_config('app.staff_id', %s, false)",
                [str(tenant_id or ""), str(staff_id or "")],
            )

    @staticmethod
    def clear():
        TenantContext.set()


def tenant_context_middleware(get_response):
    """Connections are reused between requests, so a context must never outlive its request."""

    def middleware(request):
        TenantContext.clear()
        try:
            return get_response(request)
        finally:
            with suppress(DatabaseError):
                TenantContext.clear()

    return middleware
```

Create an empty `api/security/__init__.py`.

- [ ] **Step 4: Register the middleware**

In `dinebridge/settings.py`, replace the `MIDDLEWARE` list with:

```python
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "api.security.context.tenant_context_middleware",
]
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest -q`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add api/security/ dinebridge/settings.py tests/test_context.py
git commit -m "feat(security): tenant context with per-request reset"
```

---

### Task 5: Rate limiter

**Files:**
- Create: `api/security/limits.py`
- Modify: `api/errors.py`, `dinebridge/settings.py`
- Test: `tests/test_limits.py`

- [ ] **Step 1: Write the failing test**

`tests/test_limits.py`:

```python
from unittest.mock import patch

import pytest
from django.test import RequestFactory, override_settings

from api.errors import DomainError
from api.security.limits import Limit, client_ip


def test_allows_up_to_limit_then_rejects():
    limit = Limit("t_basic", 3, 60)
    for _ in range(3):
        limit.hit("someone")
    with pytest.raises(DomainError) as caught:
        limit.hit("someone")
    assert caught.value.status == 429 and caught.value.code == "RATE_LIMITED"
    assert 1 <= caught.value.details["retry_after"] <= 60


def test_identities_are_independent():
    limit = Limit("t_ident", 1, 60)
    limit.hit("a")
    limit.hit("b")


def test_cache_failure_fails_open_or_closed():
    with patch("api.security.limits.cache.add", side_effect=ConnectionError("redis down")):
        Limit("t_open", 1, 60).hit("x")
        with pytest.raises(DomainError) as caught:
            Limit("t_closed", 1, 60, fail_closed=True).hit("x")
    assert caught.value.status == 503


def test_client_ip_uses_trusted_proxy_count():
    request = RequestFactory().get("/", HTTP_X_FORWARDED_FOR="203.0.113.9, 10.0.0.1", REMOTE_ADDR="10.0.0.2")
    with override_settings(TRUSTED_PROXY_COUNT=0):
        assert client_ip(request) == "10.0.0.2"
    with override_settings(TRUSTED_PROXY_COUNT=1):
        assert client_ip(request) == "10.0.0.1"
    with override_settings(TRUSTED_PROXY_COUNT=2):
        assert client_ip(request) == "203.0.113.9"
```

- [ ] **Step 2: Run it to see it fail**

Run: `uv run pytest tests/test_limits.py -q`
Expected: FAIL — `No module named 'api.security.limits'`.

- [ ] **Step 3: Implement `api/security/limits.py`**

```python
"""Fixed-window rate limits stored in the Django cache (Redis in production)."""
import hashlib
import logging
import time
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache

from api.errors import DomainError

logger = logging.getLogger(__name__)


def client_ip(request):
    """The address added by our outermost trusted proxy, or the socket peer when there is none."""
    meta = getattr(request, "META", {})
    forwarded = [part.strip() for part in meta.get("HTTP_X_FORWARDED_FOR", "").split(",") if part.strip()]
    trusted = settings.TRUSTED_PROXY_COUNT
    if trusted and len(forwarded) >= trusted:
        return forwarded[-trusted]
    return meta.get("REMOTE_ADDR", "")


@dataclass(frozen=True)
class Limit:
    scope: str
    limit: int
    window: int  # seconds
    fail_closed: bool = False

    def hit(self, ident):
        now = time.time()
        digest = hashlib.sha256(str(ident).encode()).hexdigest()[:32]
        key = f"rl:{self.scope}:{digest}:{int(now // self.window)}"
        try:
            cache.add(key, 0, timeout=self.window)
            try:
                count = cache.incr(key)
            except ValueError:  # the key expired between add and incr
                cache.set(key, 1, timeout=self.window)
                count = 1
        except Exception:
            logger.exception("Rate limiter unavailable for scope %s", self.scope)
            if self.fail_closed:
                raise DomainError("LIMITER_UNAVAILABLE", "Sign-in is temporarily unavailable. Try again shortly.", 503)
            return
        if count > self.limit:
            retry_after = self.window - int(now % self.window)
            raise DomainError("RATE_LIMITED", f"Too many requests. Try again in {retry_after} seconds.",
                              429, {"retry_after": retry_after})


LOGIN_IP = Limit("login_ip", 20, 60, fail_closed=True)
LOGIN_EMAIL = Limit("login_email", 10, 900, fail_closed=True)
PASSWORD_SETUP = Limit("password_setup", 10, 60, fail_closed=True)
QR_SCAN = Limit("qr_scan", 120, 60)
ORDER = Limit("order", 10, 60)
SERVICE_REQUEST = Limit("service_request", 6, 60)
UPLOAD = Limit("upload", 30, 3600)
AI_DRAFT = Limit("ai_draft", 20, 3600)
GUEST_DEFAULT = Limit("guest", 120, 60)
STAFF_DEFAULT = Limit("staff", 600, 60)
PUBLIC_DEFAULT = Limit("public", 1200, 60)
```

- [ ] **Step 4: Send `Retry-After` on 429**

In `api/errors.py`, replace the `DomainError` branch of `exception_handler` with:

```python
    if isinstance(exc, DomainError):
        body = {"code": exc.code, "message": exc.message}
        if exc.details is not None:
            body["details"] = exc.details
        response = Response(body, status=exc.status)
        if exc.status == 429 and exc.details:
            response["Retry-After"] = str(exc.details["retry_after"])
        return response
```

- [ ] **Step 5: Add the setting**

Append to `dinebridge/settings.py`:

```python
# How many reverse proxies we run in front of the API (Caddy = 1). 0 trusts only the socket address.
TRUSTED_PROXY_COUNT = int(os.environ.get("TRUSTED_PROXY_COUNT", "0"))
```

- [ ] **Step 6: Run the tests and commit**

Run: `uv run pytest -q`
Expected: all pass.

```bash
git add api/security/limits.py api/errors.py dinebridge/settings.py tests/test_limits.py
git commit -m "feat(security): cache-backed rate limiter"
```

---

### Task 6: Principals, session store and route decorators

**Files:**
- Create: `api/security/principals.py`, `api/security/sessions.py`, `api/security/policy.py`
- Test: `tests/test_policy.py`

- [ ] **Step 1: Write the failing test**

`tests/test_policy.py`:

```python
import pytest
from django.test import RequestFactory

from api.errors import DomainError
from api.security.context import TenantContext
from api.security.policy import ALL_STAFF, MANAGERS, AccessPolicy
from api.security.principals import StaffPrincipal
from api.security.sessions import SessionStore
from tests.factory import make_staff


def _principal(user_id):
    TenantContext.set(staff_id=user_id)
    return StaffPrincipal(id=user_id, email="x@example.invalid", full_name="X", session_id=user_id)


def test_session_round_trip_and_revocation(alpha):
    TenantContext.set(staff_id=alpha.owner_id)
    raw = SessionStore.create(alpha.owner_id, RequestFactory().get("/"))
    principal = SessionStore.resolve(raw)
    assert principal.id == alpha.owner_id and principal.email == alpha.owner_email
    SessionStore.revoke(principal.session_id)
    assert SessionStore.resolve(raw) is None
    assert SessionStore.resolve("not-a-session") is None
    assert SessionStore.resolve(None) is None


def test_owner_is_authorized_for_own_outlet(alpha):
    target = AccessPolicy.authorize(_principal(alpha.owner_id), "outlet", alpha.outlet_id, MANAGERS)
    assert target.tenant_id == alpha.tenant_id and "OWNER" in target.roles


def test_other_tenant_is_forbidden(alpha, beta):
    with pytest.raises(DomainError) as caught:
        AccessPolicy.authorize(_principal(alpha.owner_id), "outlet", beta.outlet_id, ALL_STAFF)
    assert caught.value.status == 403


def test_unknown_entity_is_not_found(alpha):
    with pytest.raises(DomainError) as caught:
        AccessPolicy.authorize(_principal(alpha.owner_id), "line", alpha.outlet_id, ALL_STAFF)
    assert caught.value.status == 404 and caught.value.code == "LINE_NOT_FOUND"


def test_outlet_role_does_not_satisfy_tenant_scope(alpha):
    waiter_id, _ = make_staff(alpha, "MANAGER", "outlet-manager@alpha.invalid")
    principal = _principal(waiter_id)
    assert AccessPolicy.authorize(principal, "outlet", alpha.outlet_id, MANAGERS).roles == {"MANAGER"}
    with pytest.raises(DomainError) as caught:
        AccessPolicy.authorize(principal, "brand", alpha.brand_id, MANAGERS, scope="tenant")
    assert caught.value.status == 403


def test_require_role(alpha):
    target = AccessPolicy.authorize(_principal(alpha.owner_id), "outlet", alpha.outlet_id, ALL_STAFF)
    AccessPolicy.require_role(target, MANAGERS)
    with pytest.raises(DomainError):
        AccessPolicy.require_role(target, {"KITCHEN"})
```

- [ ] **Step 2: Run it to see it fail**

Run: `uv run pytest tests/test_policy.py -q`
Expected: FAIL — `No module named 'api.security.policy'`.

- [ ] **Step 3: Implement `api/security/principals.py`**

```python
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class StaffPrincipal:
    id: UUID
    email: str
    full_name: str
    session_id: UUID


@dataclass(frozen=True)
class GuestPrincipal:
    access: dict  # the browser_access row

    @property
    def id(self):
        return self.access["id"]


@dataclass(frozen=True)
class Target:
    """The tenant (and outlet, when there is one) a staff request acts on, with the caller's roles there."""
    tenant_id: UUID
    outlet_id: UUID | None
    brand_id: UUID | None
    roles: frozenset
```

- [ ] **Step 4: Implement `api/security/sessions.py`**

```python
"""Server-side staff sessions. The cookie holds a random token; only its hash is stored."""
import hashlib
import secrets

from django.conf import settings

from api.db import all_rows, execute, one
from api.security.limits import client_ip
from api.security.principals import StaffPrincipal


def cookie_options(max_age):
    return {
        "max_age": max_age,
        "httponly": True,
        "secure": not settings.DEBUG,
        "samesite": settings.CSRF_COOKIE_SAMESITE,
        "path": "/",
    }


class SessionStore:
    COOKIE = "db_staff"
    MAX_AGE = 12 * 60 * 60

    @staticmethod
    def _hash(raw):
        return hashlib.sha256(raw.encode("utf-8", "ignore")).digest()

    @classmethod
    def create(cls, user_id, request):
        """Caller must have set app.staff_id to user_id."""
        raw = secrets.token_urlsafe(32)
        execute(
            """INSERT INTO staff_session(user_id, token_hash, user_agent, ip, expires_at)
               VALUES (%s, %s, %s, %s, now() + make_interval(secs => %s))""",
            [user_id, cls._hash(raw), request.META.get("HTTP_USER_AGENT", "")[:300],
             client_ip(request), cls.MAX_AGE],
        )
        return raw

    @classmethod
    def resolve(cls, raw):
        if not raw:
            return None
        row = one("SELECT session_id, user_id, email, full_name FROM resolve_staff_session(%s)", [cls._hash(raw)])
        if not row:
            return None
        return StaffPrincipal(id=row["user_id"], email=row["email"], full_name=row["full_name"],
                              session_id=row["session_id"])

    @staticmethod
    def revoke(session_id):
        execute("UPDATE staff_session SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL", [session_id])

    @staticmethod
    def revoke_all(user_id):
        execute("SELECT revoke_staff_sessions(%s)", [user_id])

    @staticmethod
    def active_for(user_id):
        return all_rows(
            """SELECT id, user_agent, ip, created_at, last_seen_at, expires_at FROM staff_session
               WHERE user_id = %s AND revoked_at IS NULL AND expires_at > now() ORDER BY last_seen_at DESC""",
            [user_id],
        )
```

- [ ] **Step 5: Implement `api/security/policy.py`**

```python
"""Authentication, authorization and the three route decorators every view must use."""
import hashlib
from functools import wraps

from django.middleware.csrf import CsrfViewMiddleware
from django.utils import timezone
from rest_framework.decorators import api_view

from api.db import all_rows, one
from api.errors import DomainError
from api.security import limits
from api.security.context import TenantContext
from api.security.principals import GuestPrincipal, Target
from api.security.sessions import SessionStore

ALL_STAFF = frozenset({"OWNER", "MANAGER", "CASHIER", "KITCHEN", "WAITER"})
MANAGERS = frozenset({"OWNER", "MANAGER"})
ACCESS_COOKIE = "db_access"
ACCESS_MAX_AGE = 12 * 60 * 60

LABELS = {
    "outlet": "Outlet", "brand": "Brand", "category": "Category", "item": "Menu item",
    "variant": "Variant", "group": "Modifier group", "table": "Table", "visit": "Visit",
    "order": "Order", "line": "Order line", "request": "Service request", "membership": "Team member",
}


class AccessPolicy:
    @staticmethod
    def roles(staff_id, tenant_id, outlet_id, scope="outlet"):
        """Roles the staff member holds. Tenant scope counts only tenant-wide memberships."""
        if scope == "tenant" or outlet_id is None:
            rows = all_rows(
                """SELECT role FROM staff_membership
                   WHERE user_id = %s AND tenant_id = %s AND active AND outlet_id IS NULL""",
                [staff_id, tenant_id],
            )
        else:
            rows = all_rows(
                """SELECT role FROM staff_membership
                   WHERE user_id = %s AND tenant_id = %s AND active
                     AND (outlet_id IS NULL OR outlet_id = %s)""",
                [staff_id, tenant_id, outlet_id],
            )
        return frozenset(row["role"] for row in rows)

    @classmethod
    def authorize(cls, principal, kind, entity_id, roles, scope="outlet"):
        found = one("SELECT tenant_id, outlet_id, brand_id FROM resolve_entity(%s, %s)", [kind, entity_id])
        if not found:
            raise DomainError(f"{kind.upper()}_NOT_FOUND", f"{LABELS[kind]} not found.", 404)
        held = cls.roles(principal.id, found["tenant_id"], found["outlet_id"], scope)
        if not held & frozenset(roles):
            raise DomainError("FORBIDDEN", "No permitted role for this outlet.", 403)
        TenantContext.set(tenant_id=found["tenant_id"], staff_id=principal.id)
        return Target(found["tenant_id"], found["outlet_id"], found["brand_id"], held)

    @staticmethod
    def require_role(target, roles):
        if not target.roles & frozenset(roles):
            raise DomainError("FORBIDDEN", "No permitted role for this outlet.", 403)


def authenticate_staff(request):
    principal = SessionStore.resolve(request.COOKIES.get(SessionStore.COOKIE))
    if principal is None:
        raise DomainError("AUTH_REQUIRED", "Staff login required.", 401)
    TenantContext.set(staff_id=principal.id)
    return principal


def authenticate_guest(request, *, allow_revoked=False):
    raw = request.COOKIES.get(ACCESS_COOKIE)
    if not raw:
        raise DomainError("ACCESS_REQUIRED", "Scan the table QR code first.", 401)
    expired = DomainError("ACCESS_EXPIRED", "Scan the table QR code again.", 401)
    try:
        token_hash = hashlib.sha256(raw.encode("ascii")).digest()
    except UnicodeEncodeError as exc:
        raise expired from exc
    found = one("SELECT tenant_id FROM resolve_browser_access(%s)", [token_hash])
    if not found:
        raise expired
    TenantContext.set(tenant_id=found["tenant_id"])
    access = one(
        """SELECT id, tenant_id, outlet_id, table_id, visit_id, expected_visit_number,
                  expires_at, revoked_at
           FROM browser_access WHERE token_hash = %s""",
        [token_hash],
    )
    if not access or access["expires_at"] <= timezone.now() or (access["revoked_at"] and not allow_revoked):
        raise expired
    return GuestPrincipal(access)


def _csrf_rejection(request):
    """DRF views are csrf_exempt; enforce Django's check ourselves (it ignores safe methods)."""
    django_request = getattr(request, "_request", request)
    return CsrfViewMiddleware(lambda req: None).process_view(django_request, lambda req: None, (), {})


def _declare(kind, methods, handler):
    view = api_view(methods)(handler)
    view.route_kind = kind
    return view


def staff_route(methods, *, entity=None, roles=ALL_STAFF, scope="outlet", limit=None):
    """View signature: view(request, principal, target, **url_kwargs). target is None without entity.

    entity names a kind known to resolve_entity; its ID is read from the URL kwarg f"{entity}_id".
    limit applies to non-GET requests, keyed on the staff user.
    """

    def decorate(view):
        @wraps(view)
        def handler(request, *args, **kwargs):
            rejection = _csrf_rejection(request)
            if rejection is not None:
                return rejection
            principal = authenticate_staff(request)
            limits.STAFF_DEFAULT.hit(principal.session_id)
            if limit is not None and request.method != "GET":
                limit.hit(principal.id)
            target = None
            if entity is not None:
                target = AccessPolicy.authorize(principal, entity, kwargs[f"{entity}_id"], roles, scope)
            return view(request, principal, target, *args, **kwargs)

        return _declare("staff", methods, handler)

    return decorate


def guest_route(methods, *, limit=None, allow_revoked_for=()):
    """View signature: view(request, principal, **url_kwargs). limit applies to non-GET requests."""

    def decorate(view):
        @wraps(view)
        def handler(request, *args, **kwargs):
            rejection = _csrf_rejection(request)
            if rejection is not None:
                return rejection
            principal = authenticate_guest(request, allow_revoked=request.method in allow_revoked_for)
            limits.GUEST_DEFAULT.hit(principal.id)
            if limit is not None and request.method != "GET":
                limit.hit(principal.id)
            return view(request, principal, *args, **kwargs)

        return _declare("guest", methods, handler)

    return decorate


def public_route(methods, *, tenant_from=None, limit=limits.PUBLIC_DEFAULT):
    """View signature unchanged. tenant_from="outlet" sets the tenant context from the outlet_id kwarg."""

    def decorate(view):
        @wraps(view)
        def handler(request, *args, **kwargs):
            rejection = _csrf_rejection(request)
            if rejection is not None:
                return rejection
            if limit is not None:
                limit.hit(limits.client_ip(request))
            if tenant_from == "outlet":
                found = one("SELECT tenant_id FROM resolve_entity('outlet', %s)", [kwargs["outlet_id"]])
                if not found:
                    raise DomainError("OUTLET_NOT_FOUND", "Outlet not found.", 404)
                TenantContext.set(tenant_id=found["tenant_id"])
            return view(request, *args, **kwargs)

        return _declare("public", methods, handler)

    return decorate
```

- [ ] **Step 6: Run the tests and commit**

Run: `uv run pytest -q`
Expected: all pass.

```bash
git add api/security/principals.py api/security/sessions.py api/security/policy.py tests/test_policy.py
git commit -m "feat(security): principals, session store, access policy and route decorators"
```

---

### Task 7: Convert customer and staff operation views

**Files:**
- Modify: `api/views.py`, `api/services.py`, `dinebridge/urls.py` (no route changes yet)
- Test: `tests/test_sessions.py`

- [ ] **Step 1: Write the failing test**

`tests/test_sessions.py`:

```python
from api.security.context import TenantContext
from api.security.sessions import SessionStore
from tests.factory import PASSWORD, login, post, scan_and_order


def test_order_submissions_are_limited_per_table_browser(client, alpha):
    scan_and_order(client, alpha)  # the first of ten allowed submissions this minute
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    statuses = [post(client, "/api/v1/orders", {"lines": []}, csrf, HTTP_IDEMPOTENCY_KEY=f"key-number-{n}").status_code
                for n in range(10)]
    assert statuses == [400] * 9 + [429]


def test_login_sets_opaque_session_cookie(client, alpha):
    login(client, alpha.owner_email)
    raw = client.cookies["db_staff"].value
    TenantContext.set(staff_id=alpha.owner_id)
    assert SessionStore.resolve(raw).id == alpha.owner_id
    assert client.get("/api/v1/staff/me").json()["email"] == alpha.owner_email


def test_logout_revokes_the_session_server_side(client, alpha):
    csrf = login(client, alpha.owner_email)
    raw = client.cookies["db_staff"].value
    assert post(client, "/api/v1/staff/logout", {}, csrf).status_code == 200
    client.cookies["db_staff"] = raw  # replay the stolen cookie
    assert client.get("/api/v1/staff/me").status_code == 401


def test_wrong_password_is_rejected_and_rate_limited(client, alpha):
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    body = {"email": alpha.owner_email, "password": "wrong-password"}
    for _ in range(10):
        assert post(client, "/api/v1/staff/login", body, csrf).status_code == 401
    blocked = post(client, "/api/v1/staff/login", {"email": alpha.owner_email, "password": PASSWORD}, csrf)
    assert blocked.status_code == 429 and blocked["Retry-After"]
```

- [ ] **Step 2: Run it to see it fail**

Run: `uv run pytest tests/test_sessions.py -q`
Expected: FAIL — the cookie is still a signed blob, so `SessionStore.resolve` returns `None`.

- [ ] **Step 3: Update `api/services.py`**

Replace the import `from api.auth import access_expiry` with:

```python
from datetime import timedelta

from api.security.context import TenantContext
from api.security.policy import ACCESS_MAX_AGE
```

Add below the imports:

```python
def access_expiry():
    return timezone.now() + timedelta(seconds=ACCESS_MAX_AGE)
```

In `bootstrap_access`, insert between the `except UnicodeEncodeError` block and `with transaction.atomic():`:

```python
    found = one("SELECT tenant_id FROM resolve_table_qr(%s)", [token_hash])
    if not found:
        raise DomainError("QR_INVALID", "Invalid table QR code.", 404)
    TenantContext.set(tenant_id=found["tenant_id"])
```

- [ ] **Step 4: Replace the top of `api/views.py` through `staff_outlets`**

Replace everything from the first line down to (and including) the existing `staff_outlets` function with:

```python
import asyncio
import json
from urllib.parse import urlencode

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.http import HttpResponseRedirect, StreamingHttpResponse
from django.middleware.csrf import get_token
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework.response import Response

from api import admin_views, catalog, services, staff
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security import limits
from api.security.context import TenantContext
from api.security.policy import (ACCESS_COOKIE, ACCESS_MAX_AGE, MANAGERS, AccessPolicy,
                                 guest_route, public_route, staff_route)
from api.security.sessions import SessionStore, cookie_options
from api.serializers import (BillingInput, OrderInput, ProgressInput,
                             ServiceRequestInput, StaffLoginInput)

# Compared against when the email is unknown, so both outcomes cost one hash check.
_DUMMY_HASH = make_password("dinebridge-dummy-password")


@public_route(["GET"], limit=None)
def health(request):
    one("SELECT 1 AS ok")
    return Response({"status": "ok"})


@ensure_csrf_cookie
@public_route(["GET"])
def csrf_cookie(request):
    return Response({"csrf_token": get_token(request)})


@guest_route(["GET"])
def customer_access(request, principal):
    access = principal.access
    table = one("SELECT label FROM dining_table WHERE id = %s AND active", [access["table_id"]])
    if not table:
        raise DomainError("ACCESS_EXPIRED", "Scan the table QR code again.", 401)
    return Response({"outlet_id": access["outlet_id"], "table_label": table["label"]})


@public_route(["GET"], tenant_from="outlet")
def outlet_config(request, outlet_id):
    return Response(catalog.outlet_config(outlet_id))


@public_route(["GET"], tenant_from="outlet")
def outlet_menu(request, outlet_id):
    return Response(catalog.outlet_menu(outlet_id))


@never_cache
@public_route(["GET"], limit=limits.QR_SCAN)
def qr_bootstrap(request, token):
    raw, access = services.bootstrap_access(token)
    url = f"{settings.FRONTEND_URL}/menu?{urlencode({'outlet': str(access['outlet_id'])})}"
    response = HttpResponseRedirect(url)
    response.set_cookie(ACCESS_COOKIE, raw, **cookie_options(ACCESS_MAX_AGE))
    response["Referrer-Policy"] = "no-referrer"
    response["Cache-Control"] = "no-store"
    return response


@guest_route(["GET", "POST"], limit=limits.ORDER, allow_revoked_for=("POST",))
def orders(request, principal):
    access = principal.access
    if request.method == "GET":
        owned = all_rows("SELECT id FROM orders WHERE browser_access_id = %s ORDER BY placed_at, id", [access["id"]])
        return Response({"orders": [services.order_snapshot(row["id"]) for row in owned]})
    serializer = OrderInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    order_id, created = services.place_order(access, serializer.validated_data,
                                              request.headers.get("Idempotency-Key", ""))
    return Response(services.order_snapshot(order_id), status=201 if created else 200)


@guest_route(["GET"])
def order_detail(request, principal, order_id):
    owned = one("SELECT id FROM orders WHERE id = %s AND browser_access_id = %s", [order_id, principal.id])
    if not owned:
        raise DomainError("ORDER_NOT_FOUND", "Order not found.", 404)
    return Response(services.order_snapshot(order_id))


@guest_route(["POST"], limit=limits.SERVICE_REQUEST)
def service_requests(request, principal):
    access = principal.access
    serializer = ServiceRequestInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    kind = serializer.validated_data["kind"]
    with transaction.atomic():
        one("SELECT id FROM dining_table WHERE id = %s FOR UPDATE", [access["table_id"]])
        current = one("SELECT * FROM browser_access WHERE id = %s FOR UPDATE", [access["id"]])
        if current["revoked_at"] or not current["visit_id"]:
            raise DomainError("NO_ACTIVE_VISIT", "Place an order before requesting service.", 409)
        visit = one("SELECT status FROM dining_visit WHERE id = %s", [current["visit_id"]])
        if visit["status"] == "CLOSED":
            raise DomainError("VISIT_CLOSED", "Scan the QR code again.", 409)
        existing = one(
            """SELECT id, kind, status, requested_at FROM service_request
               WHERE browser_access_id = %s AND kind = %s AND status = 'OPEN'""",
            [access["id"], kind],
        )
        if existing:
            return Response(existing, status=200)
        saved = one(
            """INSERT INTO service_request(tenant_id, outlet_id, visit_id, browser_access_id, kind)
               VALUES (%s, %s, %s, %s, %s) RETURNING id, kind, status, requested_at""",
            [access["tenant_id"], access["outlet_id"], current["visit_id"], access["id"], kind],
        )
        services.append_event(access["tenant_id"], access["outlet_id"], "service_request.opened",
                              {"request_id": str(saved["id"]), "kind": kind}, current["visit_id"])
        return Response(saved, status=201)


@public_route(["POST"], limit=limits.LOGIN_IP)
def staff_login(request):
    serializer = StaffLoginInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    email = serializer.validated_data["email"].strip().lower()
    limits.LOGIN_EMAIL.hit(email)
    user = one("SELECT id, email, full_name, password FROM resolve_staff_login(%s)", [email])
    matches = check_password(serializer.validated_data["password"], user["password"] if user else _DUMMY_HASH)
    if not user or not matches:
        raise DomainError("INVALID_CREDENTIALS", "Invalid email or password.", 401)
    TenantContext.set(staff_id=user["id"])
    raw = SessionStore.create(user["id"], request)
    execute("UPDATE staff_user SET last_login = now() WHERE id = %s", [user["id"]])
    response = Response({"id": user["id"], "email": user["email"], "full_name": user["full_name"]})
    response.set_cookie(SessionStore.COOKIE, raw, **cookie_options(SessionStore.MAX_AGE))
    return response


@public_route(["POST"])
def staff_logout(request):
    principal = SessionStore.resolve(request.COOKIES.get(SessionStore.COOKIE))
    if principal:
        TenantContext.set(staff_id=principal.id)
        SessionStore.revoke(principal.session_id)
    response = Response({"status": "logged_out"})
    response.delete_cookie(SessionStore.COOKIE, path="/")
    return response


@staff_route(["GET"])
def staff_me(request, principal, target):
    memberships = all_rows(
        "SELECT tenant_id, outlet_id, role FROM staff_membership WHERE user_id = %s AND active ORDER BY role",
        [principal.id],
    )
    return Response({"id": principal.id, "email": principal.email, "full_name": principal.full_name,
                     "memberships": memberships})


@staff_route(["GET"])
def staff_outlets(request, principal, target):
    tenants = all_rows("SELECT DISTINCT tenant_id FROM staff_membership WHERE user_id = %s AND active",
                       [principal.id])
    outlets = []
    for tenant in tenants:
        # Outlets are tenant rows: read each tenant under its own context.
        TenantContext.set(tenant_id=tenant["tenant_id"], staff_id=principal.id)
        outlets += all_rows(
            """SELECT o.id, o.tenant_id, o.brand_id, o.name, o.slug,
                      o.ordering_enabled, b.display_name AS brand_name,
                      EXISTS (SELECT 1 FROM staff_membership bm
                              WHERE bm.user_id = %s AND bm.active AND bm.tenant_id = o.tenant_id
                                AND bm.outlet_id IS NULL AND bm.role IN ('OWNER', 'MANAGER')) AS can_edit_brand,
                      ARRAY(SELECT DISTINCT sm.role FROM staff_membership sm
                            WHERE sm.user_id = %s AND sm.active AND sm.tenant_id = o.tenant_id
                              AND (sm.outlet_id IS NULL OR sm.outlet_id = o.id)
                            ORDER BY sm.role) AS roles
               FROM outlet o JOIN brand b ON b.id = o.brand_id
               JOIN tenant t ON t.id = o.tenant_id
               WHERE o.active AND b.active AND t.active
                 AND EXISTS (SELECT 1 FROM staff_membership sm
                             WHERE sm.user_id = %s AND sm.active AND sm.tenant_id = o.tenant_id
                               AND (sm.outlet_id IS NULL OR sm.outlet_id = o.id))""",
            [principal.id, principal.id, principal.id],
        )
    outlets.sort(key=lambda row: (row["brand_name"], row["name"]))
    return Response({"outlets": outlets})
```

- [ ] **Step 5: Replace the rest of `api/views.py`**

Replace everything from the existing `staff_tables` function to the end of the file with:

```python
@staff_route(["GET", "POST"], entity="outlet")
def staff_tables(request, principal, target, outlet_id):
    if request.method == "POST":
        AccessPolicy.require_role(target, MANAGERS)
        return admin_views.create_table(request, principal, outlet_id)
    return Response(staff.tables_snapshot(outlet_id))


@staff_route(["GET"], entity="outlet", roles=MANAGERS)
def staff_catalogue(request, principal, target, outlet_id):
    rows = all_rows(
        """SELECT c.id AS category_id, c.name AS category_name, c.display_order AS category_order,
                  mi.id AS item_id, mi.name AS item_name, mi.description, mi.dietary_type,
                  iv.id AS variant_id, iv.name AS variant_name,
                  oo.id AS offering_id, oo.price_paise, oo.version,
                  oo.available, oo.active AS offering_active,
                  oo.estimate_min_minutes, oo.estimate_max_minutes,
                  photo.storage_key AS primary_image_key
           FROM outlet o
           JOIN menu_category c ON c.brand_id = o.brand_id AND c.active
           LEFT JOIN menu_item mi ON mi.category_id = c.id AND mi.active
           LEFT JOIN item_variant iv ON iv.item_id = mi.id AND iv.active
           LEFT JOIN outlet_offering oo ON oo.variant_id = iv.id AND oo.outlet_id = o.id
           LEFT JOIN LATERAL (
             SELECT ma.storage_key FROM menu_item_image mii
             JOIN media_asset ma ON ma.id = mii.asset_id AND ma.status = 'READY'
             WHERE mii.item_id = mi.id AND mii.active
             ORDER BY mii.display_order, mii.id LIMIT 1
           ) photo ON true
           WHERE o.id = %s
           ORDER BY c.display_order, c.name, mi.name, iv.display_order, iv.name""",
        [outlet_id],
    )
    for row in rows:
        key = row.pop("primary_image_key")
        row["primary_image_url"] = catalog._asset_url(key) if key else None
    return Response({"outlet_id": outlet_id, "items": rows})


@staff_route(["GET"], entity="outlet")
def staff_queue(request, principal, target, outlet_id):
    return Response({"outlet_id": outlet_id, "lines": staff.kitchen_queue(outlet_id)})


@staff_route(["GET"], entity="outlet")
def staff_requests(request, principal, target, outlet_id):
    rows = all_rows(
        """SELECT sr.id, sr.visit_id, sr.kind, sr.requested_at, dt.label AS table_label
           FROM service_request sr JOIN dining_visit dv ON dv.id = sr.visit_id
           JOIN dining_table dt ON dt.id = dv.table_id
           WHERE sr.outlet_id = %s AND sr.status = 'OPEN' ORDER BY sr.requested_at""",
        [outlet_id],
    )
    return Response({"outlet_id": outlet_id, "requests": rows})


@staff_route(["GET"], entity="visit")
def staff_visit_orders(request, principal, target, visit_id):
    orders_for_visit = all_rows("SELECT id FROM orders WHERE visit_id = %s ORDER BY placed_at, id", [visit_id])
    return Response({"visit_id": visit_id,
                     "orders": [services.order_snapshot(row["id"]) for row in orders_for_visit],
                     "reconciliation": staff.reconciliation(visit_id)})


@staff_route(["POST"], entity="order")
def staff_order_seen(request, principal, target, order_id):
    staff.mark_seen(order_id, principal.id)
    return Response({"id": order_id, "seen": True})


@staff_route(["PATCH"], entity="line", roles={"OWNER", "MANAGER", "KITCHEN", "WAITER"})
def staff_line_progress(request, principal, target, line_id):
    serializer = ProgressInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    AccessPolicy.require_role(target, MANAGERS if data["to_state"] == "CANCELLED" else
                              {"OWNER", "MANAGER", "WAITER"} if data["to_state"] == "SERVED" else
                              {"OWNER", "MANAGER", "KITCHEN"})
    return Response(staff.progress_line(line_id, principal.id, data["to_state"],
                                        data["quantity"], data["expected_revision"], data["reason"],
                                        data.get("from_state")))


@staff_route(["POST"], entity="visit", roles={"OWNER", "MANAGER", "CASHIER"})
def staff_checkout(request, principal, target, visit_id):
    return Response(staff.start_checkout(visit_id, principal.id))


@staff_route(["POST"], entity="visit", roles={"OWNER", "MANAGER", "CASHIER"})
def staff_cancel_checkout(request, principal, target, visit_id):
    return Response(staff.cancel_checkout(visit_id, principal.id))


@staff_route(["POST"], entity="visit", roles={"OWNER", "MANAGER", "CASHIER"})
def staff_complete_billing(request, principal, target, visit_id):
    serializer = BillingInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    closure, created = staff.complete_billing(visit_id, principal.id, serializer.validated_data)
    return Response(closure, status=201 if created else 200)


@staff_route(["POST"], entity="request", roles={"OWNER", "MANAGER", "WAITER", "CASHIER"})
def staff_resolve_request(request, principal, target, request_id):
    return Response(staff.resolve_request(request_id, principal.id))


@staff_route(["GET"], entity="outlet")
def staff_events(request, principal, target, outlet_id):
    after = _event_cursor(request)
    if _cursor_expired(outlet_id, after):
        return Response({"resync_required": True}, status=409)
    rows = all_rows(
        """SELECT id, event_type, payload, created_at FROM domain_event
           WHERE outlet_id = %s AND id > %s AND created_at > now() - interval '7 days'
           ORDER BY id LIMIT 200""",
        [outlet_id, after],
    )
    return Response({"outlet_id": outlet_id, "events": rows,
                     "cursor": rows[-1]["id"] if rows else after})


def _event_cursor(request):
    try:
        value = int(request.headers.get("Last-Event-ID") or request.query_params.get("after", "0"))
    except ValueError as exc:
        raise DomainError("INVALID_CURSOR", "Event cursor must be an integer.", 400) from exc
    if value < 0 or value > 2**63 - 1:
        raise DomainError("INVALID_CURSOR", "Event cursor is out of range.", 400)
    return value


def _cursor_expired(outlet_id, after):
    if after == 0:
        return False
    old = one(
        """SELECT max(id) AS id FROM domain_event WHERE outlet_id = %s
           AND created_at <= now() - interval '7 days'""",
        [outlet_id],
    )
    return old["id"] is not None and after <= old["id"]


def _poll_events(tenant_id, staff_id, outlet_id, cursor):
    """The stream outlives its request, so each poll sets and clears its own context."""
    TenantContext.set(tenant_id=tenant_id, staff_id=staff_id)
    try:
        return all_rows(
            """SELECT id, event_type, payload, created_at FROM domain_event
               WHERE outlet_id = %s AND id > %s AND created_at > now() - interval '7 days'
               ORDER BY id LIMIT 100""",
            [outlet_id, cursor],
        )
    finally:
        TenantContext.clear()


@staff_route(["GET"], entity="outlet")
def staff_event_stream(request, principal, target, outlet_id):
    after = _event_cursor(request)
    if _cursor_expired(outlet_id, after):
        return Response({"resync_required": True}, status=409)

    async def stream():
        cursor = after
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 30
        last_heartbeat = loop.time()
        while loop.time() < deadline:
            rows = await sync_to_async(_poll_events, thread_sensitive=True)(
                target.tenant_id, principal.id, outlet_id, cursor)
            for row in rows:
                cursor = row["id"]
                data = json.dumps(row, cls=DjangoJSONEncoder, separators=(",", ":"))
                yield f"id: {cursor}\nevent: {row['event_type']}\ndata: {data}\n\n"
            if loop.time() - last_heartbeat >= 15:
                yield ": heartbeat\n\n"
                last_heartbeat = loop.time()
            await asyncio.sleep(2)

    response = StreamingHttpResponse(stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache, no-transform"
    response["X-Accel-Buffering"] = "no"
    return response
```

- [ ] **Step 6: Make `create_table` accept the principal (bridge until Task 8)**

In `api/admin_views.py` change only `create_table`:

```python
def create_table(request, principal, outlet_id):
    outlet = _outlet(outlet_id)
    serializer = TableInput(data=request.data)
```

Delete its `user, _ = require_outlet_role(...)` line and change `user["id"]` to `principal.id` inside that function. The other admin views still use `api.auth` until Task 8; they will fail because the cookie format changed, so the smoke flow is expected to fail until Task 8 is done.

- [ ] **Step 7: Run the new tests**

Run: `uv run pytest tests/test_sessions.py tests/test_policy.py tests/test_context.py -q`
Expected: all pass. (`tests/test_smoke_flow.py` fails at the first admin route with 401; Task 8 fixes it.)

- [ ] **Step 8: Commit**

```bash
git add api/views.py api/services.py api/admin_views.py tests/test_sessions.py
git commit -m "feat(security): revocable sessions; customer and operations views use route decorators"
```

---

### Task 8: Convert admin, media and AI views; remove the old auth modules

**Files:**
- Modify: `api/admin_views.py`, `api/media_views.py`, `api/ai_views.py`
- Delete: `api/auth.py`, `api/csrf.py`
- Test: `tests/test_route_declarations.py`

- [ ] **Step 1: Write the failing test**

`tests/test_route_declarations.py`:

```python
from django.urls import get_resolver


def test_every_route_declares_how_it_is_protected():
    undeclared = [str(pattern.pattern) for pattern in get_resolver().url_patterns
                  if str(pattern.pattern).startswith(("api/", "q/", "healthz"))
                  and getattr(pattern.callback, "route_kind", None) not in {"staff", "guest", "public"}]
    assert undeclared == []
```

- [ ] **Step 2: Run it to see it fail**

Run: `uv run pytest tests/test_route_declarations.py -q`
Expected: FAIL listing the admin, media and AI routes.

- [ ] **Step 3: Convert `api/admin_views.py`**

Change the imports at the top: delete

```python
from rest_framework.decorators import api_view
from api.auth import require_outlet_role, require_tenant_role
from api.csrf import require_csrf
```

and add

```python
from api.security.policy import MANAGERS, staff_route
```

Rename the actor everywhere in the file:

```bash
perl -pi -e 's/user\["id"\]/principal.id/g' api/admin_views.py
```

For each view below: replace its `@api_view([...])` line and its `@require_csrf` line (if present) with the decorator shown, change the signature to the one shown, and delete the single line that calls `require_tenant_role(...)` or `require_outlet_role(...)`. Leave every other line as it is (the entity lookups such as `brand = _brand(brand_id)` stay; they now run inside the tenant context).

| Function | New decorator | New signature |
|---|---|---|
| `brand_update` | `@staff_route(["PATCH"], entity="brand", roles=MANAGERS, scope="tenant")` | `(request, principal, target, brand_id)` |
| `outlet_brand_update` | `@staff_route(["PATCH"], entity="outlet", roles=MANAGERS)` | `(request, principal, target, outlet_id)` |
| `outlet_ordering_update` | `@staff_route(["PATCH"], entity="outlet", roles=MANAGERS)` | `(request, principal, target, outlet_id)` |
| `category_create` | `@staff_route(["POST"], entity="brand", roles=MANAGERS, scope="tenant")` | `(request, principal, target, brand_id)` |
| `item_create` | `@staff_route(["POST"], entity="brand", roles=MANAGERS, scope="tenant")` | `(request, principal, target, brand_id)` |
| `quick_item_create` | `@staff_route(["POST"], entity="outlet", roles=MANAGERS, scope="tenant")` | `(request, principal, target, outlet_id)` |
| `category_delete` | `@staff_route(["DELETE"], entity="category", roles=MANAGERS, scope="tenant")` | `(request, principal, target, category_id)` |
| `item_manage` | `@staff_route(["PATCH", "DELETE"], entity="item", roles=MANAGERS, scope="tenant")` | `(request, principal, target, item_id)` |
| `variant_create` | `@staff_route(["POST"], entity="item", roles=MANAGERS, scope="tenant")` | `(request, principal, target, item_id)` |
| `modifier_group_create` | `@staff_route(["POST"], entity="variant", roles=MANAGERS, scope="tenant")` | `(request, principal, target, variant_id)` |
| `modifier_option_create` | `@staff_route(["POST"], entity="group", roles=MANAGERS, scope="tenant")` | `(request, principal, target, group_id)` |
| `outlet_modifier_create` | `@staff_route(["POST"], entity="outlet", roles=MANAGERS)` | `(request, principal, target, outlet_id)` |
| `offering_create` | `@staff_route(["POST"], entity="outlet", roles=MANAGERS)` | `(request, principal, target, outlet_id)` |
| `offering_update` | `@staff_route(["PATCH"], entity="outlet", roles=MANAGERS)` | `(request, principal, target, outlet_id, offering_id)` |
| `table_current_qr` | `@staff_route(["GET"], entity="table", roles=MANAGERS)` | `(request, principal, target, table_id)` |
| `table_rotate_qr` | `@staff_route(["POST"], entity="table", roles=MANAGERS)` | `(request, principal, target, table_id)` |
| `table_delete` | `@staff_route(["DELETE"], entity="table", roles=MANAGERS)` | `(request, principal, target, table_id)` |

Worked example — `brand_update` after the change:

```python
@staff_route(["PATCH"], entity="brand", roles=MANAGERS, scope="tenant")
def brand_update(request, principal, target, brand_id):
    brand = _brand(brand_id)
    serializer = BrandUpdateInput(data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    fields = _changes(data, ("display_name", "short_name", "primary_color", "accent_color",
                             "support_email", "support_phone", "logo_asset_id", "icon_asset_id", "hero_asset_id"))
    _validate_assets(brand["tenant_id"], data)
    with transaction.atomic():
        one("SELECT id FROM brand WHERE id = %s FOR UPDATE", [brand_id])
        assignments = ", ".join(f"{field} = %s" for field in fields)
        updated = one(f"UPDATE brand SET {assignments}, updated_at = now() WHERE id = %s RETURNING *",
                      [*(data[field] for field in fields), brand_id])
        _brand_event(brand, principal.id, "brand.updated", "brand", brand_id)
    return Response(updated)
```

`scope="tenant"` preserves today's rule that brand-level changes need a tenant-wide owner or manager.

Verify nothing was missed:

Run: `grep -n "require_\|api_view\|user\b" api/admin_views.py`
Expected: no output.

- [ ] **Step 4: Convert `api/media_views.py`**

Delete the imports of `api_view`, `require_tenant_role` and `require_csrf`; add:

```python
from api.security import limits
from api.security.policy import MANAGERS, staff_route
```

Replace the two view headers:

```python
@staff_route(["GET", "POST"], entity="item", roles=MANAGERS, scope="tenant", limit=limits.UPLOAD)
def item_images(request, principal, target, item_id):
    item = _item(item_id)
    if request.method == "GET":
        return Response({"images": _images(item_id)})
```

```python
@staff_route(["DELETE"], entity="item", roles=MANAGERS, scope="tenant")
def item_image_remove(request, principal, target, item_id, image_id):
    item = _item(item_id)
    with transaction.atomic():
```

Then: `perl -pi -e 's/user\["id"\]/principal.id/g' api/media_views.py`

- [ ] **Step 5: Convert `api/ai_views.py`**

Delete the imports of `api_view`, `require_tenant_role`, `require_csrf` and `one` (keep `DomainError`). Add:

```python
from api.security import limits
from api.security.policy import MANAGERS, staff_route
```

Replace the view header and its first lines (through the `require_tenant_role` call) with:

```python
@staff_route(["POST"], entity="outlet", roles=MANAGERS, scope="tenant", limit=limits.AI_DRAFT)
def description_draft(request, principal, target, outlet_id):
    serializer = DescriptionDraftInput(data=request.data)
```

- [ ] **Step 6: Delete the old modules**

```bash
git rm api/auth.py api/csrf.py
grep -rn "api.auth\|api.csrf" api/ dinebridge/ tests/
```

Expected: the `grep` prints nothing.

- [ ] **Step 7: Run everything**

Run: `uv run pytest -q`
Expected: all pass, including `tests/test_smoke_flow.py` and `tests/test_route_declarations.py`.

- [ ] **Step 8: Commit**

```bash
git add -A api/ tests/test_route_declarations.py
git commit -m "refactor(security): all views declared through route decorators; remove api.auth and api.csrf"
```

---

### Task 9: Row-level security and the restricted database role

**Files:**
- Create: `db/migrations/009_row_level_security.sql`, `db/set_app_password.py`, `db/rollback/009_disable_rls.sql`
- Modify: `dinebridge/settings.py`, `dinebridge/settings_test.py`, `manage.py`, `tests/conftest.py`, `.env.example`, `.github/workflows/ci.yml`
- Test: `tests/test_isolation.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_isolation.py`:

```python
import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import services, staff
from api.db import all_rows, execute, one
from api.errors import DomainError
from tests.factory import scan_and_order, set_ctx

# Tables protected by RLS that have no tenant_id column of their own.
NON_TENANT_RLS = {"tenant", "staff_user", "staff_session", "staff_credential_token", "outbox_entry"}


def _tenant_tables():
    return [row["table_name"] for row in all_rows(
        """SELECT c.table_name FROM information_schema.columns c
           JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name
           WHERE c.table_schema = 'public' AND c.column_name = 'tenant_id' AND t.table_type = 'BASE TABLE'
           ORDER BY c.table_name""")]


def test_api_connects_as_the_restricted_role():
    role = one("SELECT current_user::text AS name, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
    assert role == {"name": "dinebridge_app", "rolsuper": False, "rolbypassrls": False}
    assert one("SELECT count(*) AS n FROM pg_tables WHERE schemaname = 'public' AND tableowner = current_user")["n"] == 0
    assert one("SELECT has_table_privilege(current_user, 'schema_migration', 'SELECT') AS ok")["ok"] is False


def test_every_table_is_protected():
    """A new table fails here until its migration enables RLS and adds a policy."""
    tables = {row["relname"]: row for row in all_rows(
        """SELECT c.relname, c.relrowsecurity,
                  (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relkind = 'r'""")}
    expected = set(_tenant_tables()) | NON_TENANT_RLS
    assert set(tables) - expected == {"schema_migration"}
    assert [name for name in sorted(expected) if not tables[name]["relrowsecurity"]] == []
    # staff_credential_token has no policy on purpose: only definer functions reach it.
    assert [name for name in sorted(expected - {"staff_credential_token"}) if tables[name]["policies"] == 0] == []


def test_rows_of_another_tenant_are_invisible(alpha, beta):
    scan_and_order(Client(), beta)
    for table in _tenant_tables():
        set_ctx(alpha.tenant_id)
        assert one(f"SELECT count(*) AS n FROM {table} WHERE tenant_id = %s", [beta.tenant_id])["n"] == 0, table
        set_ctx()
        assert one(f"SELECT count(*) AS n FROM {table}")["n"] == 0, table
    set_ctx(beta.tenant_id)
    assert one("SELECT count(*) AS n FROM orders")["n"] == 1


def test_cross_tenant_writes_are_rejected(alpha, beta):
    set_ctx(alpha.tenant_id)
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("INSERT INTO menu_category(tenant_id, brand_id, name) VALUES (%s, %s, 'x')",
                [beta.tenant_id, beta.brand_id])
    assert execute("UPDATE menu_item SET name = 'hacked' WHERE id = %s", [beta.item_id]) == 0
    assert execute("UPDATE tenant SET legal_name = 'hacked' WHERE id = %s", [beta.tenant_id]) == 0


def test_staff_accounts_are_isolated(alpha, beta):
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT id FROM staff_user WHERE id = %s", [beta.owner_id]) is None
    assert one("SELECT id FROM staff_membership WHERE user_id = %s", [beta.owner_id]) is None
    assert execute("UPDATE staff_user SET password = 'x' WHERE id = %s", [beta.owner_id]) == 0
    assert one("SELECT id FROM staff_user WHERE id = %s", [alpha.owner_id]) is not None


def test_service_functions_cannot_cross_tenants_even_without_a_role_check(alpha, beta):
    """Calls the service layer directly, as a view with a forgotten check would."""
    order = scan_and_order(Client(), beta)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DomainError) as caught:
        services.order_snapshot(order["id"])
    assert caught.value.code == "ORDER_NOT_FOUND"
    assert staff.kitchen_queue(beta.outlet_id) == []
    assert staff.tables_snapshot(beta.outlet_id)["tables"] == []
    with pytest.raises(DomainError):
        staff.start_checkout(order["visit_id"], alpha.owner_id)
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_isolation.py -q`
Expected: FAIL — the role is still `dinebridge` and no table has RLS.

- [ ] **Step 3: Write `db/migrations/009_row_level_security.sql`**

```sql
BEGIN;

-- Standard policy for every table that carries tenant_id.
-- Not FORCEd: the owner role stays exempt so migrations and management commands work.
DO $$ DECLARE t text; BEGIN
  FOR t IN
    SELECT c.table_name FROM information_schema.columns c
    JOIN information_schema.tables tb ON tb.table_schema = c.table_schema AND tb.table_name = c.table_name
    WHERE c.table_schema = 'public' AND c.column_name = 'tenant_id' AND tb.table_type = 'BASE TABLE'
      AND c.table_name <> 'staff_membership'
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())', t);
  END LOOP;
END $$;

ALTER TABLE tenant ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenant USING (id = app_tenant()) WITH CHECK (id = app_tenant());

-- Staff can always read their own memberships (needed before a tenant is chosen).
ALTER TABLE staff_membership ENABLE ROW LEVEL SECURITY;
CREATE POLICY membership_read ON staff_membership FOR SELECT
  USING (tenant_id = app_tenant() OR user_id = app_staff());
CREATE POLICY membership_insert ON staff_membership FOR INSERT WITH CHECK (tenant_id = app_tenant());
CREATE POLICY membership_update ON staff_membership FOR UPDATE
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

-- Accounts are global. A tenant sees its own members; only the account holder can change it.
ALTER TABLE staff_user ENABLE ROW LEVEL SECURITY;
CREATE POLICY staff_user_read ON staff_user FOR SELECT
  USING (id = app_staff() OR EXISTS (
    SELECT 1 FROM staff_membership m WHERE m.user_id = staff_user.id AND m.tenant_id = app_tenant()));
CREATE POLICY staff_user_insert ON staff_user FOR INSERT WITH CHECK (app_tenant() IS NOT NULL);
CREATE POLICY staff_user_update ON staff_user FOR UPDATE
  USING (id = app_staff()) WITH CHECK (id = app_staff());

ALTER TABLE staff_session ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_sessions ON staff_session USING (user_id = app_staff()) WITH CHECK (user_id = app_staff());

-- No policy: the app role reaches this table only through SECURITY DEFINER functions.
ALTER TABLE staff_credential_token ENABLE ROW LEVEL SECURITY;

ALTER TABLE outbox_entry ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON outbox_entry
  USING (EXISTS (SELECT 1 FROM domain_event e WHERE e.id = outbox_entry.event_id AND e.tenant_id = app_tenant()))
  WITH CHECK (EXISTS (SELECT 1 FROM domain_event e WHERE e.id = outbox_entry.event_id AND e.tenant_id = app_tenant()));

INSERT INTO schema_migration(version) VALUES ('009_row_level_security');
COMMIT;
```

Rule for every future migration that creates a table: enable RLS and add a policy in the same file. `test_every_table_is_protected` fails otherwise.

- [ ] **Step 4: Write `db/rollback/009_disable_rls.sql`**

```sql
-- Emergency switch: turns row-level security off on every table. Policies are kept,
-- so `ALTER TABLE <name> ENABLE ROW LEVEL SECURITY` restores protection table by table.
BEGIN;
DO $$ DECLARE t text; BEGIN
  FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relrowsecurity
  LOOP
    EXECUTE format('ALTER TABLE %I DISABLE ROW LEVEL SECURITY', t);
  END LOOP;
END $$;
COMMIT;
```

- [ ] **Step 5: Write `db/set_app_password.py`**

```python
"""Enable login for the restricted API role. Run as the owner after migrations."""
import os
import sys
from pathlib import Path

import psycopg
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db.migrate import connection_options  # noqa: E402  (also loads .env)


def set_password(conn, password):
    if len(password) < 16:
        raise RuntimeError("APP_DB_PASSWORD must be at least 16 characters")
    conn.execute(sql.SQL("ALTER ROLE dinebridge_app LOGIN PASSWORD {}").format(sql.Literal(password)))


if __name__ == "__main__":
    with psycopg.connect(autocommit=True, **connection_options()) as connection:
        set_password(connection, os.environ["APP_DB_PASSWORD"])
    print("dinebridge_app can now log in.")
```

Create an empty `db/__init__.py` if `from db.migrate import …` fails with `ModuleNotFoundError` (the tests already import it through `pythonpath = ["."]`, which works for a namespace package).

- [ ] **Step 6: Choose the database role in `dinebridge/settings.py`**

Replace the whole `if os.environ.get("DATABASE_URL"): … else: …` block that defines `DATABASES` with:

```python
# The web process connects as the restricted role. manage.py sets DINEBRIDGE_DB_OWNER=1 so
# management commands (bootstrap_tenant, seed_local_demo, staff_reset_link) connect as the owner.
OWNER_MODE = os.environ.get("DINEBRIDGE_DB_OWNER") == "1"


def _database():
    url = (os.environ.get("OWNER_DATABASE_URL") if OWNER_MODE else None) or os.environ.get("DATABASE_URL")
    if url:
        return dj_database_url.parse(url, conn_max_age=60)
    app_user = None if OWNER_MODE else os.environ.get("APP_DB_USER")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "dinebridge"),
        "USER": app_user or os.environ.get("POSTGRES_USER", "dinebridge"),
        "PASSWORD": os.environ.get("APP_DB_PASSWORD", "") if app_user else os.environ.get("POSTGRES_PASSWORD", ""),
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 60,
    }


DATABASES = {"default": _database()}
```

In `manage.py`, add directly above the existing `os.environ.setdefault("DJANGO_SETTINGS_MODULE", …)` line:

```python
    os.environ.setdefault("DINEBRIDGE_DB_OWNER", "1")
```

- [ ] **Step 7: Run the tests as the restricted role**

Append to `dinebridge/settings_test.py`:

```python
DATABASES["default"]["USER"] = "dinebridge_app"
DATABASES["default"]["PASSWORD"] = os.environ.get("APP_DB_PASSWORD", "local-test-app-password")
```

In `tests/conftest.py` add the imports `import os` and `from db.set_app_password import set_password`, and extend the last `with` block of `django_db_setup`:

```python
    with psycopg.connect(autocommit=True, **connection_options(dbname=name)) as conn:
        apply_migrations(conn, log=lambda message: None)
        set_password(conn, settings.DATABASES["default"]["PASSWORD"])
```

Roles are shared by every database in the cluster, so the test run sets the same password your dev API uses. Add to your local `.env` (generate the value with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`):

```
APP_DB_USER=dinebridge_app
APP_DB_PASSWORD=<generated value>
```

Add to `.env.example` after `POSTGRES_PORT=5432`:

```
# Restricted role the API connects as. Leave APP_DB_USER empty to connect as the owner.
APP_DB_USER=dinebridge_app
APP_DB_PASSWORD=replace-with-a-second-long-random-password
```

In `.github/workflows/ci.yml` change `APP_DB_USER: ""` to `APP_DB_USER: dinebridge_app`.

- [ ] **Step 8: Apply locally and run everything**

```bash
uv run python db/migrate.py
uv run python db/set_app_password.py
uv run pytest -q
```

Expected: all pass. If `tests/test_smoke_flow.py` fails on a direct `one(…)` assertion returning `None` or `0`, a `set_ctx(r.tenant_id)` line from Task 1 Step 6 is missing before it.

- [ ] **Step 9: Commit**

```bash
git add db/migrations/009_row_level_security.sql db/rollback/ db/set_app_password.py dinebridge/settings.py dinebridge/settings_test.py manage.py tests/conftest.py tests/test_isolation.py .env.example .github/workflows/ci.yml
git commit -m "feat(db): row-level security; API connects as restricted role"
```

---

### Task 10: Route-level isolation suite

**Files:**
- Test: `tests/test_route_isolation.py`

- [ ] **Step 1: Write the test**

```python
"""Every staff route, called by tenant A's owner with tenant B's IDs, must refuse and change nothing."""
import re
import uuid

from django.test import Client
from django.urls import get_resolver

from api.db import one
from tests.factory import login, post, scan_and_order, set_ctx


def _beta_ids(beta):
    guest = Client()
    order = scan_and_order(guest, beta)
    request_id = post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    set_ctx(beta.tenant_id)
    group = one("""INSERT INTO modifier_group(tenant_id, brand_id, variant_id, name)
                   VALUES (%s, %s, %s, 'Extras') RETURNING id""",
                [beta.tenant_id, beta.brand_id, beta.variant_id])
    membership = one("SELECT id FROM staff_membership WHERE user_id = %s", [beta.owner_id])
    return {
        "outlet_id": beta.outlet_id, "brand_id": beta.brand_id, "category_id": beta.category_id,
        "item_id": beta.item_id, "variant_id": beta.variant_id, "group_id": group["id"],
        "table_id": beta.table_id, "visit_id": order["visit_id"], "order_id": order["id"],
        "line_id": order["lines"][0]["id"], "request_id": request_id,
        "membership_id": membership["id"], "offering_id": beta.offering_id, "image_id": uuid.uuid4(),
    }


def _fingerprint(beta):
    set_ctx(beta.tenant_id)
    return one("""SELECT (SELECT count(*) FROM audit_event) AS audits,
                         (SELECT count(*) FROM domain_event) AS events,
                         (SELECT count(*) FROM staff_membership) AS members,
                         (SELECT max(updated_at) FROM menu_item) AS item_changed""")


def test_staff_routes_refuse_another_tenants_ids(alpha, beta):
    ids = _beta_ids(beta)
    before = _fingerprint(beta)
    attacker = Client()
    login(attacker, alpha.owner_email)
    checked = 0
    for pattern in get_resolver().url_patterns:
        if getattr(pattern.callback, "route_kind", None) != "staff":
            continue
        route = str(pattern.pattern)
        if "<" not in route:
            continue  # no entity in the URL: the route acts only on the caller's own account
        # A KeyError here means a new URL parameter: add tenant B's ID for it to _beta_ids.
        path = "/" + re.sub(r"<\w+:(\w+)>", lambda match: str(ids[match.group(1)]), route)
        for method in ("get", "post", "patch", "delete"):
            if not hasattr(pattern.callback.cls, method):
                continue
            if method == "get":
                response = attacker.get(path)
            else:
                response = getattr(attacker, method)(path, data="{}", content_type="application/json")
            assert response.status_code in (403, 404), f"{method.upper()} {path} -> {response.status_code}"
            checked += 1
    assert checked >= 30
    assert _fingerprint(beta) == before
```

- [ ] **Step 2: Run it**

Run: `uv run pytest tests/test_route_isolation.py -q`
Expected: PASS. A failure names the method and path that let the request through; fix that view's decorator.

- [ ] **Step 3: Prove the suite catches a hole**

Temporarily change `staff_queue` in `api/views.py` to `@staff_route(["GET"])` with signature `(request, principal, target, outlet_id)` (no `entity`).

Run: `uv run pytest tests/test_route_isolation.py -q`
Expected: FAIL with `GET /api/v1/staff/outlets/<id>/queue -> 200`. Note that the response body is still an empty queue: with no tenant context, RLS returns no rows. Revert the change and confirm the test passes again.

- [ ] **Step 4: Commit**

```bash
git add tests/test_route_isolation.py
git commit -m "test: route isolation suite enumerates every staff route"
```

---

### Task 11: Redis and runtime configuration

**Files:**
- Modify: `pyproject.toml`, `requirements.txt`, `uv.lock`, `dinebridge/settings.py`, `compose.yaml`, `compose.aws.yaml`, `Dockerfile`, `.env.example`, `deploy/aws.env.example`, `deploy/init-aws-env.sh`

- [ ] **Step 1: Add the Redis client**

```bash
uv add "redis>=5"
uv export --no-hashes --format requirements-txt -o requirements.txt
```

- [ ] **Step 2: Configure the cache in `dinebridge/settings.py`**

Add `from django.core.exceptions import ImproperlyConfigured` to the imports, and append:

```python
REDIS_URL = os.environ.get("REDIS_URL", "")
if REDIS_URL:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": REDIS_URL}}
elif DEBUG:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
else:
    # A per-process cache would give every worker its own rate-limit counters.
    raise ImproperlyConfigured("REDIS_URL is required when DJANGO_DEBUG=0")
```

- [ ] **Step 3: Add Redis and the new variables to `compose.yaml`**

Add this service after `db`:

```yaml
  redis:
    image: redis:8-alpine
    restart: unless-stopped
    command: ["redis-server", "--save", "", "--appendonly", "no", "--maxmemory", "128mb", "--maxmemory-policy", "allkeys-lru"]
    ports:
      - "127.0.0.1:${REDIS_PORT:-6379}:6379"
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 10
```

In the `api` service, extend `depends_on`:

```yaml
    depends_on:
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
```

and add to its `environment`:

```yaml
      APP_DB_USER: ${APP_DB_USER:-}
      APP_DB_PASSWORD: ${APP_DB_PASSWORD:-}
      REDIS_URL: redis://redis:6379/0
      TRUSTED_PROXY_COUNT: ${TRUSTED_PROXY_COUNT:-0}
      QR_SIGNING_KEY: ${QR_SIGNING_KEY:-}
      WEB_CONCURRENCY: ${WEB_CONCURRENCY:-3}
```

- [ ] **Step 4: Make the same changes in `compose.aws.yaml`**

Add the same `redis` service without its `ports:` block (nothing outside the Compose network should reach it), and the same `depends_on` entry. Add to the `api` `environment`:

```yaml
      APP_DB_USER: ${APP_DB_USER:-}
      APP_DB_PASSWORD: ${APP_DB_PASSWORD:-}
      REDIS_URL: redis://redis:6379/0
      TRUSTED_PROXY_COUNT: "1"
      QR_SIGNING_KEY: ${QR_SIGNING_KEY:-}
      WEB_CONCURRENCY: ${WEB_CONCURRENCY:-3}
```

`TRUSTED_PROXY_COUNT` is 1 because Caddy is the only proxy in front of the API on this deployment.

In `deploy/aws.env.example` add after `DJANGO_SECRET_KEY=…`:

```
# Restricted database role for the API. Leave APP_DB_USER empty until migration 009 is applied.
APP_DB_USER=
APP_DB_PASSWORD=GENERATED_BY_SETUP_SCRIPT
```

In `deploy/init-aws-env.sh` add after the `DJANGO_SECRET_KEY` write:

```python
    file.write("APP_DB_USER=\n")
    file.write(f"APP_DB_PASSWORD={secrets.token_urlsafe(36)}\n")
```

- [ ] **Step 5: Worker count in `Dockerfile`**

Replace the `CMD` line with:

```dockerfile
CMD ["sh", "-c", "exec gunicorn dinebridge.asgi:application -k uvicorn_worker.UvicornWorker --workers ${WEB_CONCURRENCY:-3} --bind 0.0.0.0:${PORT:-8000}"]
```

Also add `COPY --chown=app:app db/set_app_password.py /app/db/set_app_password.py` after the existing `db/migrate.py` COPY line.

- [ ] **Step 6: Verify**

```bash
docker compose config --quiet && docker compose -f compose.aws.yaml --env-file deploy/aws.env.example config --quiet
docker compose up -d redis
REDIS_URL=redis://127.0.0.1:6379/0 uv run pytest tests/test_limits.py tests/test_sessions.py -q
```

Expected: both `config` commands print nothing; the tests pass. The third command runs the limiter tests against real Redis instead of the in-process cache.

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml uv.lock requirements.txt dinebridge/settings.py compose.yaml compose.aws.yaml Dockerfile deploy/
git commit -m "feat(ops): Redis cache for rate limits; app-role, proxy and worker settings"
```

---

### Task 12: Password setup, password change and session routes

**Files:**
- Create: `api/security/credentials.py`, `api/team_views.py`, `api/management/commands/staff_reset_link.py`
- Modify: `api/serializers.py`, `dinebridge/urls.py`, `dinebridge/settings.py`
- Test: `tests/test_credentials.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_credentials.py`:

```python
from urllib.parse import parse_qs, urlsplit

from django.test import Client

from api.security.context import TenantContext
from api.security.credentials import CredentialService
from tests.factory import PASSWORD, login, make_staff, post

NEW_PASSWORD = "a-much-longer-passphrase"


def _token(url):
    return parse_qs(urlsplit(url).query)["token"][0]


def test_setup_link_sets_a_password_exactly_once(client, alpha):
    user_id, _ = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    TenantContext.set(tenant_id=alpha.tenant_id, staff_id=alpha.owner_id)
    token = _token(CredentialService.issue(user_id, "SETUP", alpha.owner_id))
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]

    weak = post(client, "/api/v1/staff/password/setup", {"token": token, "password": "short"}, csrf)
    assert weak.status_code == 422 and weak.json()["code"] == "WEAK_PASSWORD"
    done = post(client, "/api/v1/staff/password/setup", {"token": token, "password": NEW_PASSWORD}, csrf)
    assert done.status_code == 200, done.content
    again = post(client, "/api/v1/staff/password/setup", {"token": token, "password": NEW_PASSWORD}, csrf)
    assert again.status_code == 410 and again.json()["code"] == "LINK_INVALID"
    login(client, "waiter@alpha.invalid", NEW_PASSWORD)


def test_a_newer_link_invalidates_the_older_one(client, alpha):
    TenantContext.set(tenant_id=alpha.tenant_id, staff_id=alpha.owner_id)
    old = _token(CredentialService.issue(alpha.owner_id, "RESET"))
    CredentialService.issue(alpha.owner_id, "RESET")
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    assert post(client, "/api/v1/staff/password/setup", {"token": old, "password": NEW_PASSWORD}, csrf).status_code == 410


def test_changing_password_signs_out_every_device(alpha):
    laptop, phone = Client(), Client()
    csrf = login(laptop, alpha.owner_email)
    login(phone, alpha.owner_email)
    wrong = post(laptop, "/api/v1/staff/password/change", {"current": "not-it", "new": NEW_PASSWORD}, csrf)
    assert wrong.status_code == 403
    changed = post(laptop, "/api/v1/staff/password/change", {"current": PASSWORD, "new": NEW_PASSWORD}, csrf)
    assert changed.status_code == 200, changed.content
    assert phone.get("/api/v1/staff/me").status_code == 401
    assert laptop.get("/api/v1/staff/me").status_code == 401
    login(phone, alpha.owner_email, NEW_PASSWORD)


def test_list_sessions_and_sign_out_everywhere(alpha):
    laptop, phone = Client(), Client()
    login(laptop, alpha.owner_email)
    login(phone, alpha.owner_email)
    assert len(laptop.get("/api/v1/staff/sessions").json()["sessions"]) == 2
    assert laptop.delete("/api/v1/staff/sessions").status_code == 200
    assert phone.get("/api/v1/staff/me").status_code == 401
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_credentials.py -q`
Expected: FAIL — `No module named 'api.security.credentials'`.

- [ ] **Step 3: Password rules in `dinebridge/settings.py`**

Append:

```python
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]
```

- [ ] **Step 4: Implement `api/security/credentials.py`**

```python
"""One-time setup/reset links and password changes."""
import hashlib
import secrets

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction

from api.db import execute, one
from api.errors import DomainError
from api.security.context import TenantContext
from api.security.sessions import SessionStore


class CredentialService:
    TTL_SECONDS = {"SETUP": 72 * 60 * 60, "RESET": 60 * 60}

    @staticmethod
    def _hash(raw):
        return hashlib.sha256(raw.encode("utf-8", "ignore")).digest()

    @classmethod
    def issue(cls, user_id, purpose, created_by_id=None):
        """Returns the link to hand to the person. Earlier unused links stop working."""
        raw = secrets.token_urlsafe(32)
        execute("SELECT create_credential_token(%s, %s, %s, %s, %s)",
                [user_id, purpose, cls._hash(raw), cls.TTL_SECONDS[purpose], created_by_id])
        return f"{settings.FRONTEND_URL}/staff/setup?token={raw}"

    @staticmethod
    def validate(password):
        try:
            validate_password(password)
        except ValidationError as exc:
            raise DomainError("WEAK_PASSWORD", " ".join(exc.messages), 422) from exc

    @classmethod
    def setup_password(cls, raw, password):
        cls.validate(password)  # before consuming, so a weak password does not burn the link
        with transaction.atomic():
            row = one("SELECT user_id FROM consume_credential_token(%s)", [cls._hash(raw)])
            if not row:
                raise DomainError("LINK_INVALID",
                                  "This link has expired or was already used. Ask your manager for a new one.", 410)
            cls._store(row["user_id"], password)

    @classmethod
    def change_password(cls, principal, current, new):
        row = one("SELECT password FROM staff_user WHERE id = %s", [principal.id])
        if not check_password(current, row["password"]):
            raise DomainError("INVALID_CREDENTIALS", "Current password is incorrect.", 403)
        cls.validate(new)
        with transaction.atomic():
            cls._store(principal.id, new)

    @staticmethod
    def _store(user_id, password):
        TenantContext.set(staff_id=user_id)  # staff_user rows are writable only by their owner
        execute("UPDATE staff_user SET password = %s, updated_at = now() WHERE id = %s",
                [make_password(password), user_id])
        SessionStore.revoke_all(user_id)
```

- [ ] **Step 5: Add serializers**

Append to `api/serializers.py`:

```python
class PasswordSetupInput(serializers.Serializer):
    token = serializers.CharField(max_length=200)
    password = serializers.CharField(max_length=200, trim_whitespace=False)


class PasswordChangeInput(serializers.Serializer):
    current = serializers.CharField(max_length=200, trim_whitespace=False)
    new = serializers.CharField(max_length=200, trim_whitespace=False)
```

- [ ] **Step 6: Create `api/team_views.py`**

```python
"""Account routes: password setup/change and session management. Team routes are added in Task 13."""
from rest_framework.response import Response

from api.security import limits
from api.security.credentials import CredentialService
from api.security.policy import public_route, staff_route
from api.security.sessions import SessionStore
from api.serializers import PasswordChangeInput, PasswordSetupInput


def _signed_out(body):
    response = Response(body)
    response.delete_cookie(SessionStore.COOKIE, path="/")
    return response


@public_route(["POST"], limit=limits.PASSWORD_SETUP)
def password_setup(request):
    serializer = PasswordSetupInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    CredentialService.setup_password(serializer.validated_data["token"], serializer.validated_data["password"])
    return Response({"status": "password_set"})


@staff_route(["POST"])
def password_change(request, principal, target):
    serializer = PasswordChangeInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    CredentialService.change_password(principal, serializer.validated_data["current"],
                                      serializer.validated_data["new"])
    return _signed_out({"status": "password_changed"})


@staff_route(["GET", "DELETE"])
def sessions(request, principal, target):
    if request.method == "DELETE":
        SessionStore.revoke_all(principal.id)
        return _signed_out({"status": "signed_out_everywhere"})
    rows = SessionStore.active_for(principal.id)
    for row in rows:
        row["current"] = row["id"] == principal.session_id
    return Response({"sessions": rows})
```

- [ ] **Step 7: Register the routes**

In `dinebridge/urls.py` add `team_views` to the `from api import …` line and add after the `staff/me` route:

```python
    path("api/v1/staff/password/setup", team_views.password_setup),
    path("api/v1/staff/password/change", team_views.password_change),
    path("api/v1/staff/sessions", team_views.sessions),
```

- [ ] **Step 8: Operator command for locked-out accounts**

`api/management/commands/staff_reset_link.py`:

```python
"""Print a one-hour password reset link for any staff account. Runs as the database owner."""
from django.core.management.base import BaseCommand, CommandError

from api.db import one
from api.security.credentials import CredentialService


class Command(BaseCommand):
    help = "Issue a password reset link for a staff account"

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)

    def handle(self, *args, **options):
        user = one("SELECT id FROM staff_user WHERE lower(email) = %s AND is_active",
                   [options["email"].strip().lower()])
        if not user:
            raise CommandError("No active staff account has that email.")
        self.stdout.write(CredentialService.issue(user["id"], "RESET"))
```

- [ ] **Step 9: Run the tests and commit**

Run: `uv run pytest -q`
Expected: all pass.

```bash
git add api/security/credentials.py api/team_views.py api/serializers.py api/management/commands/staff_reset_link.py dinebridge/urls.py dinebridge/settings.py tests/test_credentials.py
git commit -m "feat(security): one-time password links, password change, session management"
```

---

### Task 13: Team management

**Files:**
- Create: `api/team.py`
- Modify: `api/team_views.py`, `api/serializers.py`, `dinebridge/urls.py`
- Test: `tests/test_team.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_team.py`:

```python
import pytest
from django.test import Client

from api.db import execute, one
from api.errors import DomainError
from api.security.context import TenantContext
from api.security.principals import StaffPrincipal, Target
from api.team import TeamService
from tests.factory import login, make_outlet_row, make_staff, patch, post, set_ctx


def _team_url(restaurant):
    return f"/api/v1/staff/outlets/{restaurant.outlet_id}/team"


def test_owner_adds_a_waiter_and_gets_a_setup_link(alpha):
    owner = Client()
    login(owner, alpha.owner_email)
    added = post(owner, _team_url(alpha), {"email": "new@alpha.invalid", "full_name": "New Waiter", "role": "WAITER"})
    assert added.status_code == 201 and "/staff/setup?token=" in added.json()["setup_url"], added.content
    members = owner.get(_team_url(alpha)).json()["members"]
    waiter = next(member for member in members if member["email"] == "new@alpha.invalid")
    assert waiter["role"] == "WAITER" and waiter["pending_setup"] is True and waiter["active"] is True
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'team.member_added'")["n"] == 1


def test_manager_can_manage_floor_staff_but_not_managers(alpha):
    make_staff(alpha, "MANAGER", "manager@alpha.invalid")
    _, other_manager = make_staff(alpha, "MANAGER", "manager2@alpha.invalid")
    manager = Client()
    login(manager, "manager@alpha.invalid")
    assert post(manager, _team_url(alpha), {"email": "k@alpha.invalid", "full_name": "K", "role": "KITCHEN"}).status_code == 201
    assert post(manager, _team_url(alpha), {"email": "m@alpha.invalid", "full_name": "M", "role": "MANAGER"}).status_code == 403
    assert patch(manager, f"/api/v1/staff/memberships/{other_manager}", {"active": False}).status_code == 403


def test_nobody_edits_their_own_access(alpha):
    owner = Client()
    login(owner, alpha.owner_email)
    set_ctx(alpha.tenant_id)
    own = one("SELECT id FROM staff_membership WHERE user_id = %s", [alpha.owner_id])["id"]
    response = patch(owner, f"/api/v1/staff/memberships/{own}", {"active": False})
    assert response.status_code == 409 and response.json()["code"] == "CANNOT_EDIT_SELF"


def test_deactivating_a_member_ends_their_session(alpha):
    _, membership_id = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    waiter, owner = Client(), Client()
    login(waiter, "waiter@alpha.invalid")
    login(owner, alpha.owner_email)
    assert waiter.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/queue").status_code == 200
    assert patch(owner, f"/api/v1/staff/memberships/{membership_id}", {"active": False}).status_code == 200
    assert waiter.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/queue").status_code == 401


def test_role_change_and_duplicate_role(alpha):
    _, membership_id = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    owner = Client()
    login(owner, alpha.owner_email)
    changed = patch(owner, f"/api/v1/staff/memberships/{membership_id}", {"role": "CASHIER"})
    assert changed.status_code == 200 and changed.json()["role"] == "CASHIER"
    assert patch(owner, f"/api/v1/staff/memberships/{membership_id}", {"role": "OWNER"}).status_code == 400
    duplicate = post(owner, _team_url(alpha), {"email": "waiter@alpha.invalid", "full_name": "W", "role": "CASHIER"})
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "ALREADY_MEMBER"


def test_existing_account_from_another_restaurant_gets_no_link(alpha, beta):
    owner = Client()
    login(owner, alpha.owner_email)
    added = post(owner, _team_url(alpha), {"email": beta.owner_email, "full_name": "Ignored", "role": "WAITER"})
    assert added.status_code == 201 and added.json()["setup_url"] is None
    membership_id = added.json()["membership_id"]
    refused = post(owner, f"/api/v1/staff/memberships/{membership_id}/reset-link", {})
    assert refused.status_code == 409 and refused.json()["code"] == "RESET_NOT_ALLOWED"


def test_manager_cannot_reset_someone_who_is_a_manager_elsewhere(alpha):
    make_staff(alpha, "MANAGER", "manager@alpha.invalid")
    user_id, waiter_membership = make_staff(alpha, "WAITER", "both@alpha.invalid")
    set_ctx(alpha.tenant_id)
    second_outlet = make_outlet_row(alpha.tenant_id, alpha.brand_id, "two")
    execute("INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role) VALUES (%s, %s, %s, 'MANAGER')",
            [user_id, alpha.tenant_id, second_outlet])
    manager = Client()
    login(manager, "manager@alpha.invalid")
    assert post(manager, f"/api/v1/staff/memberships/{waiter_membership}/reset-link", {}).status_code == 403


def test_manager_resets_a_waiter(alpha):
    make_staff(alpha, "MANAGER", "manager@alpha.invalid")
    _, membership_id = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    manager = Client()
    login(manager, "manager@alpha.invalid")
    issued = post(manager, f"/api/v1/staff/memberships/{membership_id}/reset-link", {})
    assert issued.status_code == 200 and "/staff/setup?token=" in issued.json()["reset_url"]


def test_a_tenant_always_keeps_one_owner(alpha):
    """Two owners removing each other at the same moment: the second must be refused."""
    second_owner, _ = make_staff(alpha, "OWNER", "owner2@alpha.invalid")
    set_ctx(alpha.tenant_id)
    execute("UPDATE staff_membership SET active = false WHERE user_id = %s", [second_owner])
    first = one("SELECT id FROM staff_membership WHERE user_id = %s", [alpha.owner_id])["id"]
    TenantContext.set(tenant_id=alpha.tenant_id, staff_id=second_owner)
    stale = TeamService(StaffPrincipal(second_owner, "owner2@alpha.invalid", "", second_owner),
                        Target(alpha.tenant_id, None, None, frozenset({"OWNER"})))
    with pytest.raises(DomainError) as caught:
        stale.update(first, active=False)
    assert caught.value.code == "LAST_OWNER"
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_team.py -q`
Expected: FAIL — `No module named 'api.team'`.

- [ ] **Step 3: Implement `api/team.py`**

```python
"""Who may work at a restaurant, and in which role."""
import uuid

from django.contrib.auth.hashers import make_password
from django.db import IntegrityError, transaction

from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.credentials import CredentialService
from api.security.sessions import SessionStore
from api.services import audit

OUTLET_ROLES = ("MANAGER", "CASHIER", "KITCHEN", "WAITER")
FLOOR_ROLES = frozenset({"CASHIER", "KITCHEN", "WAITER"})


class TeamService:
    """Acts for one signed-in manager or owner (principal) at one tenant/outlet (target)."""

    def __init__(self, principal, target):
        self.principal = principal
        self.target = target
        self.is_owner = "OWNER" in target.roles

    def _may_manage(self, role):
        if not self.is_owner and role not in FLOOR_ROLES:
            raise DomainError("FORBIDDEN", "Only an owner can manage owners and managers.", 403)

    def _audit(self, action, membership_id, outlet_id, after=None):
        audit(self.target.tenant_id, outlet_id, self.principal.id, action, "staff_membership", membership_id,
              after=after)

    def members(self):
        return all_rows(
            """SELECT m.id, m.user_id, m.role, m.active, m.outlet_id, u.email, u.full_name, u.last_login,
                      (u.password LIKE '!%%') AS pending_setup
               FROM staff_membership m JOIN staff_user u ON u.id = m.user_id
               WHERE m.tenant_id = %s AND (m.outlet_id = %s OR m.outlet_id IS NULL)
               ORDER BY m.active DESC, u.full_name, u.email""",
            [self.target.tenant_id, self.target.outlet_id],
        )

    def add(self, email, full_name, role):
        self._may_manage(role)
        outlet_id = None if role == "OWNER" else self.target.outlet_id
        try:
            with transaction.atomic():
                found = one("SELECT user_id FROM find_staff_user(%s)", [email])
                user_id = found["user_id"] if found else uuid.uuid4()
                if not found:
                    # An unusable password ("!…") until the person opens their setup link.
                    execute("INSERT INTO staff_user(id, email, password, full_name) VALUES (%s, %s, %s, %s)",
                            [user_id, email, make_password(None), full_name])
                member = one(
                    """INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role)
                       VALUES (%s, %s, %s, %s) RETURNING id""",
                    [user_id, self.target.tenant_id, outlet_id, role],
                )
                self._audit("team.member_added", member["id"], outlet_id, after={"role": role})
                # An existing account keeps its password; issuing a link would hand it to this tenant.
                setup_url = None if found else CredentialService.issue(user_id, "SETUP", self.principal.id)
        except IntegrityError as exc:
            raise DomainError("ALREADY_MEMBER",
                              "This person already has that role here. Reactivate them from the list if needed.",
                              409) from exc
        return {"membership_id": member["id"], "setup_url": setup_url}

    def _load(self, membership_id):
        # Lock the tenant's owners first, always in the same order, so two owners acting on
        # each other cannot deadlock and the last-owner check sees committed state.
        owners = all_rows(
            """SELECT id FROM staff_membership
               WHERE tenant_id = %s AND role = 'OWNER' AND outlet_id IS NULL AND active
               ORDER BY id FOR UPDATE""",
            [self.target.tenant_id],
        )
        row = one(
            """SELECT m.id, m.user_id, m.outlet_id, m.role, m.active, u.password
               FROM staff_membership m JOIN staff_user u ON u.id = m.user_id
               WHERE m.id = %s AND m.tenant_id = %s FOR UPDATE OF m""",
            [membership_id, self.target.tenant_id],
        )
        if not row:
            raise DomainError("MEMBERSHIP_NOT_FOUND", "Team member not found.", 404)
        if row["user_id"] == self.principal.id:
            raise DomainError("CANNOT_EDIT_SELF", "Ask another owner or manager to change your own access.", 409)
        self._may_manage(row["role"])
        return row, owners

    def update(self, membership_id, role=None, active=None):
        try:
            with transaction.atomic():
                row, owners = self._load(membership_id)
                new_role = role or row["role"]
                new_active = row["active"] if active is None else active
                if new_role != row["role"]:
                    if row["outlet_id"] is None or new_role not in OUTLET_ROLES:
                        raise DomainError("INVALID_ROLE_CHANGE",
                                          "Tenant-wide roles cannot be changed. Deactivate and add again.", 422)
                    self._may_manage(new_role)
                removing_owner = row["role"] == "OWNER" and row["active"] and not new_active
                if removing_owner and len(owners) <= 1:
                    raise DomainError("LAST_OWNER", "A restaurant must keep at least one active owner.", 409)
                updated = one(
                    """UPDATE staff_membership SET role = %s, active = %s, updated_at = now()
                       WHERE id = %s RETURNING id, role, active""",
                    [new_role, new_active, membership_id],
                )
                self._audit("team.member_updated", membership_id, row["outlet_id"],
                            after={"role": new_role, "active": new_active})
                if not new_active:
                    SessionStore.revoke_all(row["user_id"])
        except IntegrityError as exc:
            raise DomainError("ALREADY_MEMBER", "This person already has that role here.", 409) from exc
        return updated

    def reset_link(self, membership_id):
        with transaction.atomic():
            row, _ = self._load(membership_id)
            scope = all_rows("SELECT tenant_id, role FROM staff_user_scope(%s)", [row["user_id"]])
            if any(entry["tenant_id"] != self.target.tenant_id for entry in scope):
                raise DomainError("RESET_NOT_ALLOWED",
                                  "This person also works with another restaurant. "
                                  "Contact DineBridge support to reset their password.", 409)
            if not self.is_owner and any(entry["role"] not in FLOOR_ROLES for entry in scope):
                raise DomainError("FORBIDDEN", "Only an owner can reset a manager's or owner's password.", 403)
            purpose = "SETUP" if row["password"].startswith("!") else "RESET"
            url = CredentialService.issue(row["user_id"], purpose, self.principal.id)
            self._audit("team.reset_link_issued", membership_id, row["outlet_id"])
        return url
```

- [ ] **Step 4: Add serializers**

Append to `api/serializers.py`:

```python
class TeamAddInput(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    full_name = serializers.CharField(max_length=120)
    role = serializers.ChoiceField(choices=["OWNER", "MANAGER", "CASHIER", "KITCHEN", "WAITER"])

    def validate_email(self, value):
        return value.strip().lower()


class MembershipUpdateInput(serializers.Serializer):
    role = serializers.ChoiceField(choices=["MANAGER", "CASHIER", "KITCHEN", "WAITER"], required=False)
    active = serializers.BooleanField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Provide role or active.")
        return attrs
```

- [ ] **Step 5: Add the views**

Append to `api/team_views.py` (and merge the imports at the top of the file):

```python
from api.security.policy import MANAGERS
from api.serializers import MembershipUpdateInput, TeamAddInput
from api.team import TeamService


@staff_route(["GET", "POST"], entity="outlet", roles=MANAGERS)
def team(request, principal, target, outlet_id):
    service = TeamService(principal, target)
    if request.method == "GET":
        return Response({"members": service.members()})
    serializer = TeamAddInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(service.add(**serializer.validated_data), status=201)


@staff_route(["PATCH"], entity="membership", roles=MANAGERS)
def membership_update(request, principal, target, membership_id):
    serializer = MembershipUpdateInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(TeamService(principal, target).update(membership_id, **serializer.validated_data))


@staff_route(["POST"], entity="membership", roles=MANAGERS)
def membership_reset_link(request, principal, target, membership_id):
    return Response({"reset_url": TeamService(principal, target).reset_link(membership_id)})
```

- [ ] **Step 6: Register the routes**

In `dinebridge/urls.py` add after the `staff/sessions` route:

```python
    path("api/v1/staff/outlets/<uuid:outlet_id>/team", team_views.team),
    path("api/v1/staff/memberships/<uuid:membership_id>", team_views.membership_update),
    path("api/v1/staff/memberships/<uuid:membership_id>/reset-link", team_views.membership_reset_link),
```

- [ ] **Step 7: Run everything and commit**

Run: `uv run pytest -q`
Expected: all pass. `tests/test_route_isolation.py` now also covers the three team routes automatically.

```bash
git add api/team.py api/team_views.py api/serializers.py dinebridge/urls.py tests/test_team.py
git commit -m "feat(team): owners and managers manage staff, roles and reset links"
```

---

### Task 14: QR signing key and security headers

**Files:**
- Modify: `api/table_qr.py`, `dinebridge/settings.py`, `frontend/Caddyfile.aws`, `frontend/vercel.json`
- Test: `tests/test_hardening.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_hardening.py`:

```python
import uuid

from django.test import override_settings

from api.table_qr import table_qr_token


def test_qr_tokens_use_the_dedicated_key():
    table_id, nonce = uuid.uuid4(), b"n" * 32
    with override_settings(SECRET_KEY="django-secret", QR_SIGNING_KEY="qr-key"):
        original = table_qr_token(table_id, nonce)
    with override_settings(SECRET_KEY="rotated-django-secret", QR_SIGNING_KEY="qr-key"):
        assert table_qr_token(table_id, nonce) == original
    with override_settings(SECRET_KEY="django-secret", QR_SIGNING_KEY="other-qr-key"):
        assert table_qr_token(table_id, nonce) != original


def test_responses_forbid_framing(client):
    assert client.get("/healthz")["X-Frame-Options"] == "DENY"
```

- [ ] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_hardening.py -q`
Expected: both FAIL (the token follows `SECRET_KEY`; no `X-Frame-Options` header).

- [ ] **Step 3: Use the dedicated key**

In `api/table_qr.py` replace the `digest = …` line with:

```python
    digest = hmac.new(settings.QR_SIGNING_KEY.encode(), message, hashlib.sha256).digest()
```

In `dinebridge/settings.py` add after `QR_PUBLIC_BASE_URL = …`:

```python
# Defaults to SECRET_KEY so already-printed QR codes keep working. Set it explicitly (to the
# current SECRET_KEY value) before ever rotating DJANGO_SECRET_KEY.
QR_SIGNING_KEY = os.environ.get("QR_SIGNING_KEY") or SECRET_KEY
```

- [ ] **Step 4: Security headers from Django**

In `dinebridge/settings.py` add `"django.middleware.clickjacking.XFrameOptionsMiddleware",` to `MIDDLEWARE` directly after `CsrfViewMiddleware`, and append:

```python
X_FRAME_OPTIONS = "DENY"
SECURE_HSTS_SECONDS = 0 if DEBUG else 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
```

- [ ] **Step 5: Headers on the frontend hosts**

In `frontend/Caddyfile.aws` add directly after the `encode zstd gzip` line:

```
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
        Referrer-Policy "no-referrer"
        Content-Security-Policy "default-src 'self'; img-src 'self' data: blob: https:; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    }
```

In `frontend/vercel.json` add a top-level `"headers"` key next to `"rewrites"`:

```json
  "headers": [
    {
      "source": "/(.*)",
      "headers": [
        { "key": "Strict-Transport-Security", "value": "max-age=31536000; includeSubDomains" },
        { "key": "X-Content-Type-Options", "value": "nosniff" },
        { "key": "X-Frame-Options", "value": "DENY" },
        { "key": "Referrer-Policy", "value": "no-referrer" },
        { "key": "Content-Security-Policy", "value": "default-src 'self'; img-src 'self' data: blob: https:; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'" }
      ]
    }
  ],
```

The policy allows images from any HTTPS host because these static host configs cannot read `ASSET_BASE_URL`; scripts, connections and frames stay limited to the site itself. `'unsafe-inline'` for styles is required by React inline styles and the Google Fonts stylesheet already used in `index.html`.

- [ ] **Step 6: Verify and commit**

```bash
uv run pytest -q
python3 -c "import json; json.load(open('frontend/vercel.json'))"
cd frontend && npm run build && npm run preview
```

Expected: tests pass; the JSON parses; the preview at `http://127.0.0.1:4173/demo` renders with fonts and images and no console errors. Stop the preview with Ctrl-C.

```bash
git add api/table_qr.py dinebridge/settings.py frontend/Caddyfile.aws frontend/vercel.json tests/test_hardening.py
git commit -m "feat(security): dedicated QR signing key and security headers"
```

---

### Task 15: Staff portal — team, account and set-password screens

There is no frontend test runner in this repository; verification is `npm run build` plus the manual checks in Step 6.

**Files:**
- Create: `frontend/src/Account.tsx`, `frontend/src/StaffSetup.tsx`, `frontend/src/account.css`
- Modify: `frontend/src/main.tsx`, `frontend/src/StaffApp.tsx`

- [ ] **Step 1: Create `frontend/src/account.css`**

```css
.account-grid{display:grid;gap:18px}
.account-form{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;align-items:end;margin-top:14px}
.account-form label,.account-stack label{display:grid;gap:5px;font-size:11px;font-weight:700;color:#5d6f63;letter-spacing:.04em;text-transform:uppercase}
.account-form input,.account-form select,.account-stack input,.account-row select{min-height:40px;border:1px solid #d5ddd2;border-radius:9px;padding:0 11px;font:inherit;font-size:14px;background:#fff;color:#263b32}
.account-button{min-height:40px;border:0;border-radius:9px;padding:0 15px;background:#263b32;color:#fff;font-weight:700;font-size:13px;cursor:pointer}
.account-button.quiet{background:#eef1ea;color:#263b32}
.account-button:disabled{opacity:.5;cursor:not-allowed}
.account-row{display:grid;grid-template-columns:1fr auto;gap:10px;align-items:center;padding:13px 0;border-top:1px solid #e6ebe2}
.account-row.inactive{opacity:.55}
.account-row strong{display:block;font-size:14px}
.account-row small{color:#6c7b70;font-size:12px}
.account-actions{display:flex;flex-wrap:wrap;gap:8px;justify-content:flex-end}
.account-link{margin-top:14px;padding:12px;border-radius:10px;background:#f1f6ee;border:1px solid #d5e2cf;font-size:13px}
.account-link code{display:block;margin:8px 0;word-break:break-all;font-size:12px}
.account-stack{display:grid;gap:10px;max-width:360px;margin-top:14px}
.setup-page{min-height:100vh;display:grid;place-items:center;padding:24px;background:#f5f6f2;font-family:'DM Sans',sans-serif;color:#263b32}
.setup-card{width:100%;max-width:400px;background:#fff;border-radius:16px;padding:28px;box-shadow:0 10px 40px rgba(38,59,50,.08)}
.setup-card h1{font-family:'Playfair Display',serif;font-size:26px;margin:0 0 6px}
.setup-error{color:#b43d37;font-size:13px;font-weight:600}
@media(max-width:600px){.account-row{grid-template-columns:1fr}.account-actions{justify-content:flex-start}}
```

- [ ] **Step 2: Create `frontend/src/Account.tsx`**

```tsx
import { useEffect, useState, type FormEvent } from 'react'
import { api } from './api'
import './account.css'

type Member = { id: string; user_id: string; email: string; full_name: string; role: string; active: boolean; outlet_id: string | null; last_login: string | null; pending_setup: boolean }
type Notify = (message: string, kind: 'success' | 'error') => void

const FLOOR_ROLES = ['WAITER', 'KITCHEN', 'CASHIER']
const OUTLET_ROLES = [...FLOOR_ROLES, 'MANAGER']
const roleLabel = (role: string) => role.charAt(0) + role.slice(1).toLowerCase()

export default function Account({ outletId, userId, canManage, isOwner, onNotify }: {
  outletId: string; userId: string; canManage: boolean; isOwner: boolean; onNotify: Notify
}) {
  const [members, setMembers] = useState<Member[]>([])
  const [email, setEmail] = useState('')
  const [fullName, setFullName] = useState('')
  const [role, setRole] = useState('WAITER')
  const [link, setLink] = useState('')
  const [busy, setBusy] = useState(false)
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')

  const assignable = isOwner ? [...OUTLET_ROLES, 'OWNER'] : FLOOR_ROLES
  const editable = (member: Member) => member.user_id !== userId && (isOwner || FLOOR_ROLES.includes(member.role))

  async function load() {
    if (!canManage) return
    try { setMembers((await api.get<{ members: Member[] }>(`/api/v1/staff/outlets/${outletId}/team`)).members) }
    catch (failure) { onNotify((failure as Error).message, 'error') }
  }
  useEffect(() => { void load() }, [outletId, canManage])

  async function run(work: () => Promise<void>) {
    setBusy(true)
    try { await work() } catch (failure) { onNotify((failure as Error).message, 'error') } finally { setBusy(false) }
  }
  function add(event: FormEvent) {
    event.preventDefault()
    void run(async () => {
      const result = await api.post<{ setup_url: string | null }>(`/api/v1/staff/outlets/${outletId}/team`, { email, full_name: fullName, role })
      setLink(result.setup_url || ''); setEmail(''); setFullName('')
      onNotify(result.setup_url ? 'Added. Send them the setup link shown below.' : 'Added. They sign in with their existing DineBridge password.', 'success')
      await load()
    })
  }
  const update = (member: Member, change: { role?: string; active?: boolean }, done: string) => run(async () => {
    await api.patch(`/api/v1/staff/memberships/${member.id}`, change); onNotify(done, 'success'); await load()
  })
  const resetLink = (member: Member) => run(async () => {
    const result = await api.post<{ reset_url: string }>(`/api/v1/staff/memberships/${member.id}/reset-link`, {})
    setLink(result.reset_url); onNotify('Link created. Send it to them; it works once.', 'success')
  })
  function changePassword(event: FormEvent) {
    event.preventDefault()
    void run(async () => {
      await api.post('/api/v1/staff/password/change', { current, new: next })
      window.location.assign('/staff')
    })
  }
  const signOutEverywhere = () => run(async () => { await api.delete('/api/v1/staff/sessions'); window.location.assign('/staff') })

  return <div className="account-grid">
    {canManage && <section className="staff-panel">
      <div className="staff-panel-head"><div><span className="staff-kicker">YOUR PEOPLE</span><h2>Team</h2></div><span className="staff-muted">{members.filter(member => member.active).length} active</span></div>
      <form className="account-form" onSubmit={add}>
        <label>Name<input value={fullName} onChange={event => setFullName(event.target.value)} required maxLength={120} /></label>
        <label>Email<input type="email" value={email} onChange={event => setEmail(event.target.value)} required /></label>
        <label>Role<select value={role} onChange={event => setRole(event.target.value)}>{assignable.map(entry => <option key={entry} value={entry}>{roleLabel(entry)}</option>)}</select></label>
        <button className="account-button" disabled={busy}>Add to team</button>
      </form>
      {link && <div className="account-link" role="status">Send this one-time link to the team member. It is shown only now.<code>{link}</code><button type="button" className="account-button quiet" onClick={() => void navigator.clipboard.writeText(link).then(() => onNotify('Link copied.', 'success'))}>Copy link</button></div>}
      {members.map(member => <div key={member.id} className={`account-row ${member.active ? '' : 'inactive'}`}>
        <div><strong>{member.full_name || member.email}{member.user_id === userId && ' (you)'}</strong><small>{member.email} · {roleLabel(member.role)}{member.outlet_id ? '' : ' · all outlets'}{member.pending_setup ? ' · has not set a password yet' : ''}{member.active ? '' : ' · deactivated'}</small></div>
        {editable(member) && <div className="account-actions">
          {member.outlet_id && member.active && <select aria-label={`Role for ${member.email}`} value={member.role} disabled={busy} onChange={event => void update(member, { role: event.target.value }, 'Role updated.')}>{(isOwner ? OUTLET_ROLES : FLOOR_ROLES).map(entry => <option key={entry} value={entry}>{roleLabel(entry)}</option>)}</select>}
          {member.active && <button type="button" className="account-button quiet" disabled={busy} onClick={() => void resetLink(member)}>{member.pending_setup ? 'New setup link' : 'Reset password'}</button>}
          <button type="button" className="account-button quiet" disabled={busy} onClick={() => void update(member, { active: !member.active }, member.active ? 'Deactivated. They are signed out.' : 'Reactivated.')}>{member.active ? 'Deactivate' : 'Reactivate'}</button>
        </div>}
      </div>)}
    </section>}
    <section className="staff-panel">
      <div className="staff-panel-head"><div><span className="staff-kicker">YOUR ACCOUNT</span><h2>Password and devices</h2></div></div>
      <form className="account-stack" onSubmit={changePassword}>
        <label>Current password<input type="password" autoComplete="current-password" value={current} onChange={event => setCurrent(event.target.value)} required /></label>
        <label>New password (12+ characters)<input type="password" autoComplete="new-password" value={next} onChange={event => setNext(event.target.value)} required minLength={12} /></label>
        <button className="account-button" disabled={busy}>Change password</button>
        <span className="staff-muted">Changing your password signs you out on every device.</span>
        <button type="button" className="account-button quiet" disabled={busy} onClick={() => void signOutEverywhere()}>Sign out of all devices</button>
      </form>
    </section>
  </div>
}
```

- [ ] **Step 3: Create `frontend/src/StaffSetup.tsx`**

```tsx
import { useState, type FormEvent } from 'react'
import { api } from './api'
import './account.css'

export default function StaffSetup() {
  const token = new URLSearchParams(window.location.search).get('token') || ''
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [error, setError] = useState(token ? '' : 'This link is incomplete. Ask your manager for a new one.')
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (password !== confirm) { setError('The two passwords do not match.'); return }
    setBusy(true); setError('')
    try { await api.post('/api/v1/staff/password/setup', { token, password }); setDone(true) }
    catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  return <div className="setup-page"><div className="setup-card">
    <span className="staff-kicker">DINEBRIDGE</span>
    <h1>{done ? 'Password saved' : 'Choose your password'}</h1>
    {done ? <><p>You can now sign in to the staff portal.</p><a className="account-button" style={{ display: 'inline-grid', placeItems: 'center', textDecoration: 'none' }} href="/staff">Go to sign in</a></> :
      <form className="account-stack" onSubmit={submit}>
        <label>New password (12+ characters)<input type="password" autoComplete="new-password" value={password} onChange={event => setPassword(event.target.value)} required minLength={12} /></label>
        <label>Repeat password<input type="password" autoComplete="new-password" value={confirm} onChange={event => setConfirm(event.target.value)} required minLength={12} /></label>
        {error && <span className="setup-error" role="alert">{error}</span>}
        <button className="account-button" disabled={busy || !token}>Save password</button>
      </form>}
  </div></div>
}
```

- [ ] **Step 4: Route the setup page in `frontend/src/main.tsx`**

Replace the file with:

```tsx
import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import StaffApp from './StaffApp'
import StaffSetup from './StaffSetup'
import './styles.css'

const path = window.location.pathname
const screen = path.startsWith('/staff/setup') ? <StaffSetup /> : path.startsWith('/staff') ? <StaffApp /> : <App />

ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode>{screen}</React.StrictMode>)
```

- [ ] **Step 5: Add the Team section to `frontend/src/StaffApp.tsx`**

Five edits:

1. In the `lucide-react` import, add `Users` to the list (after `UtensilsCrossed`).
2. Below `import StaffModal from './StaffModal'` add `import Account from './Account'`.
3. Change the `Section` type to `type Section = 'overview' | 'kitchen' | 'tables' | 'menu' | 'settings' | 'account'`.
4. In the `nav` array, change the last entry line to:

```tsx
    { id: 'settings', label: 'Settings', icon: Settings2 }, { id: 'account', label: canManage ? 'Team' : 'Account', icon: Users },
```

5. Insert this line immediately before the line that begins `{section === 'settings' && (canManage ?`:

```tsx
        {section === 'account' && <Account outletId={outletId} userId={user.id} canManage={canManage} isOwner={outlet.roles.includes('OWNER')} onNotify={(message, kind) => kind === 'error' ? setError(message) : setNotice(message)} />}
```

Then check the mobile navigation still fits six entries:

Run: `grep -o "\.staff-mobile-nav{[^}]*}" frontend/src/staff.css`
If the rule contains `repeat(5,1fr)`, change it to `repeat(6,1fr)`. If it uses `display:flex`, no change is needed.

- [ ] **Step 6: Build and check by hand**

```bash
cd frontend && npm run build
```

Expected: no TypeScript errors.

With the API (`docker compose up -d --build api`) and `npm run dev` running, sign in at `http://127.0.0.1:5173/staff` as the demo owner and confirm:

1. Team → add a waiter → a setup link appears; opening it shows the "Choose your password" page; saving works; the waiter can sign in and sees "Account" instead of "Team".
2. Back as the owner: change the waiter's role, deactivate them; the waiter's open tab returns to the sign-in screen within 10 seconds.
3. "Sign out of all devices" returns you to the sign-in screen.
4. Enter a wrong password 11 times: the message reads "Too many requests. Try again in N seconds."

- [ ] **Step 7: Commit**

```bash
git add frontend/src/Account.tsx frontend/src/StaffSetup.tsx frontend/src/account.css frontend/src/main.tsx frontend/src/StaffApp.tsx frontend/src/staff.css
git commit -m "feat(staff): team management, account screen and set-password page"
```

---

### Task 16: Concurrency test, documentation and rollout notes

**Files:**
- Create: `tests/test_concurrency.py`
- Delete: `db/tests/concurrency_api.py`
- Modify: `README.md`, `docs/api.md`, `docs/schema.md`, `docs/deployment.md`, `.claude/napkin.md`

- [ ] **Step 1: Port the concurrency check**

`tests/test_concurrency.py`:

```python
"""Two phones placing the first order at one table at the same instant must share one visit."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connections

from api import services, staff
from api.db import all_rows, execute, one
from tests.factory import make_restaurant, set_ctx


@pytest.mark.concurrency
@pytest.mark.django_db(transaction=True)
def test_concurrent_first_orders_share_one_visit():
    # Rows are really committed here, so use a slug no other test uses.
    r = make_restaurant(f"race-{uuid.uuid4().hex[:8]}")
    for index in (1, 2):
        execute("""INSERT INTO browser_access(tenant_id, outlet_id, table_id, expected_visit_number,
                                              token_hash, expires_at)
                   VALUES (%s, %s, %s, 1, sha256(%s::bytea), now() + interval '12 hours')""",
                [r.tenant_id, r.outlet_id, r.table_id, f"{r.qr_raw}-{index}".encode()])
    accesses = all_rows("""SELECT id, tenant_id, outlet_id, table_id, visit_id, expected_visit_number,
                                  expires_at, revoked_at FROM browser_access WHERE table_id = %s ORDER BY id""",
                        [r.table_id])
    payload = {"lines": [{"offering_id": r.offering_id, "quantity": 1, "expected_version": 1,
                          "expected_price_paise": 29900, "option_ids": [], "notes": ""}]}
    barrier = Barrier(2)

    def submit(index):
        try:
            set_ctx(r.tenant_id)  # each thread has its own connection, so its own context
            barrier.wait()
            return services.place_order(accesses[index], payload, f"race-order-{index}")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, (0, 1)))
    assert all(created for _, created in results)

    set_ctx(r.tenant_id, r.owner_id)
    visits = all_rows("SELECT id FROM dining_visit WHERE table_id = %s", [r.table_id])
    assert len(visits) == 1, visits
    visit_id = visits[0]["id"]
    assert one("SELECT count(*) AS n FROM orders WHERE visit_id = %s", [visit_id])["n"] == 2
    staff.start_checkout(visit_id, r.owner_id)
    for line in all_rows("SELECT ol.id FROM order_line ol JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = %s",
                         [visit_id]):
        for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
            staff.progress_line(line["id"], r.owner_id, state, 1, revision, "")
    billing = {"external_bill_ref": "RACE-1", "external_total_paise": 59800, "payment_method_label": "cash"}
    closure, created = staff.complete_billing(visit_id, r.owner_id, billing)
    repeated, created_again = staff.complete_billing(visit_id, r.owner_id, billing)
    assert created and not created_again and closure["id"] == repeated["id"]
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [r.table_id])["next_visit_number"] == 2
```

Run: `uv run pytest tests/test_concurrency.py -q`
Expected: PASS. Then `git rm db/tests/concurrency_api.py`.

- [ ] **Step 2: Update `docs/api.md`**

In "Authentication and request flow", replace item 4 with:

```markdown
4. Staff call `POST /api/v1/staff/login` and receive a 12-hour HttpOnly `db_staff` cookie holding a random session token. Sessions are stored server-side and end immediately on logout, password change or deactivation. Staff authorization is checked against active memberships on each request, and the API sets the tenant for the database connection so PostgreSQL row-level security filters every query.
```

Add a section before "Remaining work before a restaurant pilot":

```markdown
## Team, password and session routes

| Method | Route | Role/purpose |
| --- | --- | --- |
| GET, POST | `/api/v1/staff/outlets/{outlet_id}/team` | Owner/manager: list members; add `{email, full_name, role}`. A new account returns a one-time `setup_url`. |
| PATCH | `/api/v1/staff/memberships/{membership_id}` | Owner/manager: change `role` or `active`. Deactivation signs the person out. |
| POST | `/api/v1/staff/memberships/{membership_id}/reset-link` | Owner/manager: one-time `reset_url`. Refused for people who also work at another restaurant. |
| POST | `/api/v1/staff/password/setup` | Public: `{token, password}` from a setup or reset link. |
| POST | `/api/v1/staff/password/change` | Signed-in staff: `{current, new}`. Signs out every device. |
| GET, DELETE | `/api/v1/staff/sessions` | Signed-in staff: list own sessions; sign out everywhere. |

Managers manage cashiers, kitchen staff and waiters; only owners manage managers and owners. Nobody changes their own access. Passwords need 12 or more characters.

## Rate limits

Requests over a limit receive HTTP 429 with code `RATE_LIMITED` and a `Retry-After` header. Staff login: 20/minute per IP and 10 per 15 minutes per email. QR scans: 120/minute per IP. Orders: 10/minute and service requests: 6/minute per table browser. Photo uploads: 30/hour and AI drafts: 20/hour per staff user. Limits are stored in Redis (`REDIS_URL`).
```

In "Remaining work before a restaurant pilot", delete the words "request throttling, " from the first sentence.

- [ ] **Step 3: Update `docs/schema.md`**

Append:

```markdown
## Tenant isolation (row-level security)

Every business table has row-level security. Policies compare `tenant_id` with `app_tenant()`, which reads the `app.tenant_id` session variable the API sets after it has authenticated and authorized a request; with no variable set, queries return nothing. The API connects as `dinebridge_app`, which owns no tables and cannot bypass policies. Migrations and `manage.py` commands connect as the owner role, which is exempt.

Lookups that must happen before a tenant is known (QR token, access token, staff login, session, entity ID to tenant) go through `SECURITY DEFINER` functions defined in migration 008. `staff_session` holds hashed session tokens; `staff_credential_token` holds hashed one-time password links and is reachable only through those functions.

**Every migration that creates a table must enable row-level security and add a policy in the same file.** `tests/test_isolation.py::test_every_table_is_protected` fails otherwise.
```

- [ ] **Step 4: Update `README.md` and `docs/deployment.md`**

In `README.md`:

- Replace the migration list sentence with: `The schema includes migrations 001 through 009; 006–009 add staff sessions, tenant-level audit rows, the restricted database role and row-level security.`
- Replace the smoke-test paragraph (the `uv sync` / `.venv/bin/python db/tests/smoke_api.py` block and the `concurrency_api.py` sentence after it) with:

````markdown
Run the test suite from the host. It rebuilds a separate `dinebridge_test` database from `db/migrations/` on every run and connects as the restricted `dinebridge_app` role:

```sh
uv sync
uv run pytest -q
```

After applying migrations to a database for the first time, enable the API's restricted role (reads `APP_DB_PASSWORD` from `.env`):

```sh
uv run python db/migrate.py
uv run python db/set_app_password.py
```
````

- After the `bootstrap_tenant` paragraph add: `Add further staff in the portal under Team. If an owner is locked out, run \`docker compose exec api python manage.py staff_reset_link --email owner@example.com\` and open the printed link.`

In `docs/deployment.md` append:

```markdown
## Upgrading an existing deployment to the phase 1 security release

All staff must sign in again after step 2 (the session cookie format changed).

1. Back up the database.
2. Apply migrations 006–008 (`python db/migrate.py`) and deploy the new code with `APP_DB_USER` empty. The API still connects as the owner; behaviour is unchanged apart from the new session cookies. Verify sign-in, an order, and kitchen progress.
3. Apply migration 009 (`python db/migrate.py`), then run `python db/set_app_password.py` with `APP_DB_PASSWORD` set.
4. Set `APP_DB_USER=dinebridge_app` (or point `DATABASE_URL` at that role and `OWNER_DATABASE_URL` at the owner) and restart the API. Verify again.
5. If anything misbehaves: clear `APP_DB_USER` and restart (the API is back on the owner role at once). `db/rollback/009_disable_rls.sql` turns row-level security off entirely if needed.

New required settings: `REDIS_URL` (the API refuses to start without it when `DJANGO_DEBUG=0`) and `TRUSTED_PROXY_COUNT` (number of reverse proxies in front of the API; 1 behind Caddy). Set `QR_SIGNING_KEY` to the current `DJANGO_SECRET_KEY` value before ever rotating the Django secret, or printed QR codes stop working.
```

- [ ] **Step 5: Update `.claude/napkin.md`**

Under "Domain Behavior Guardrails" add:

```markdown
5. **[2026-11-29] Every view needs `staff_route`, `guest_route` or `public_route` (api/security/policy.py)**
   Do instead: never use bare `@api_view`; pass `entity=` so the decorator authorizes and sets the tenant context.
6. **[2026-11-29] New tables need RLS in the same migration**
   Do instead: `ALTER TABLE … ENABLE ROW LEVEL SECURITY` + a `tenant_isolation` policy; run `uv run pytest tests/test_isolation.py`.
7. **[2026-11-29] Direct SQL in tests returns nothing without context**
   Do instead: call `set_ctx(tenant_id)` from `tests/factory.py` before any `one()/execute()` in a test, again after each client request.
```

Under "Shell & Command Reliability" add:

```markdown
2. **[2026-11-29] Tests and commands use different DB roles**
   Do instead: `uv run pytest -q` (restricted role, `dinebridge_test` DB); `manage.py` and `db/migrate.py` run as owner.
```

- [ ] **Step 6: Final verification**

```bash
uv run pytest -q
docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/tests/001_integrity.sql
cd frontend && npm run build
```

Expected: every test passes; the integrity SQL ends without error; the frontend builds.

Check each "Done when" item in the spec:

| Spec criterion | Evidence |
|---|---|
| API runs as `dinebridge_app`; isolation suite passes | `tests/test_isolation.py`, `tests/test_route_isolation.py` |
| A removed role check still cannot read another tenant's row | `test_service_functions_cannot_cross_tenants_even_without_a_role_check`; Task 10 Step 3 |
| Owner adds waiter; waiter sets password; deactivation ends session | `tests/test_team.py`, `tests/test_credentials.py`; Task 15 Step 6 |
| Eleventh login attempt returns 429 | `test_wrong_password_is_rejected_and_rate_limited` |
| CI green and required | GitHub Actions run on the pushed branch; branch protection enabled by the repository owner |

- [ ] **Step 7: Commit**

```bash
git add -A tests/test_concurrency.py db/tests/ README.md docs/api.md docs/schema.md docs/deployment.md .claude/napkin.md
git commit -m "test: port concurrency check; docs for security release and rollout"
```
