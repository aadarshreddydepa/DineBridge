# Phase 2 Real-time Delivery and Operations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Guests and staff see changes within about a second without polling, the estimated ready time follows kitchen load, and a single server is safe to run a first real restaurant (durable photos, verified backups, structured logs, readiness, no owner password in the API).

**Architecture:** A worker process running as a new least-privilege database role claims `outbox_entry` rows in event order and publishes them to Redis pub/sub, one channel per outlet. Two Server-Sent Event routes (staff, guest) subscribe to that channel and also read `domain_event` directly, so they keep working when Redis or the worker is down. Events are signals: the browser refetches the existing snapshot endpoints. The ready-time estimate is one SQL window query. Photo storage sits behind a two-method interface with local-disk and S3 implementations. Compose gains `worker`, `ops` and `backup` services, and the `api` service loses the owner credentials.

**Tech Stack:** Django 5.2 + DRF (raw SQL through `api/db.py`, no ORM models), PostgreSQL 18 (`LISTEN/NOTIFY`, row-level security), psycopg 3, Redis pub/sub (`redis` and `redis.asyncio`), asgiref, gunicorn + uvicorn workers, boto3, sentry-sdk, pytest + pytest-django, Caddy, React 19 + Vite (`EventSource`, Web Audio).

**Spec:** `docs/superpowers/specs/2026-11-30-phase2-realtime-ops-design.md`

## Ground rules for this repository

- **Work on a branch:** `git switch phase1-hardening && git switch -c phase2-realtime-ops` before Task 1. Commit after every task. The full suite must be green before each commit.
- **Stage by explicit path.** Every commit step lists its files. Never `git add -A` or `git add .`; other work may be in the tree.
- **Run Python through uv:** `uv run pytest`, `uv run python db/migrate.py`.
- **SQL migrations own the schema.** Add numbered files in `db/migrations/`; never run `makemigrations` or `migrate`. This plan uses **013** and **014**. Run `ls db/migrations` first: if 013 is already taken, add the same offset to both numbers everywhere in this plan (file names, the `schema_migration` insert inside each file, and the docs in Task 12).
- **Every new table gets RLS and a policy in the same migration.** This plan creates no table; `tests/test_isolation.py::test_every_table_is_protected` must stay untouched and green. If you find you need a table, stop and add the policy with it.
- **Tests need tenant context.** Tests connect as `dinebridge_app`. Any direct SQL in a test must be preceded by `set_ctx(tenant_id)` from `tests/factory.py` (and `set_ctx(tenant_id, staff_id)` for staff tables), again after every client request, because the middleware clears the context.
- **Tests that commit.** The outbox worker uses its own database connection, so its tests are marked `@pytest.mark.django_db(transaction=True)` and really commit rows. They must use a unique tenant slug and the `committed` fixture from Task 1, which leaves no pending outbox rows behind.
- **Async code is tested from synchronous tests** with `asgiref.sync.async_to_sync`. Do not add `pytest-asyncio` or `fakeredis`.
- **Local services:** `docker compose up -d db redis` must be running. `.env` supplies `POSTGRES_*` (this machine uses port 55432). Never print `.env` values.
- **Money is integer paise; `audit_event`, `domain_event`, `line_progress_event` are append-only**, and the API role cannot update or delete them.

## File structure

| File | Responsibility |
|---|---|
| `db/migrations/013_outbox_delivery.sql` | Role `dinebridge_worker`, grants, policies, notify trigger, `outbox_status()`, backlog marked processed |
| `db/migrations/014_kitchen_pace.sql` | `outlet.kitchen_parallelism`, `outlet.avg_unit_minutes` |
| `db/set_app_password.py` | (modify) also enables login for `dinebridge_worker` |
| `api/outbox.py` | `connect`, `channel`, `message`, `backoff_seconds`, `deliver_batch`, `run` |
| `api/management/commands/run_outbox.py` | The worker process |
| `manage.py` | (modify) `run_outbox` does not run in owner mode |
| `api/streams.py` | `Scope`, `fetch_events`, `latest_event_id`, `staff_frame`, `guest_frame`, `open_subscription`, `event_stream`, `sse_response` |
| `api/security/limits.py` | (modify) `StreamCap`, `STAFF_STREAMS`, `GUEST_STREAMS` |
| `api/eta.py` | `line_estimates`, `order_estimate` |
| `api/storage.py` | `StorageError`, `LocalStorage`, `S3Storage`, `s3_storage`, `get_storage` |
| `api/management/commands/copy_media_to_bucket.py` | One-off copy of local photos to the bucket |
| `api/logs.py` | `bind`, `JsonFormatter`, `request_log_middleware`, `scrub_event` |
| `api/health.py` | `outbox_status`, `readiness` |
| `api/views.py`, `api/services.py`, `api/staff.py`, `api/admin_views.py`, `api/catalog.py`, `api/media_views.py`, `api/serializers.py`, `api/security/context.py` | (modify) streams, ETA, storage, log context |
| `dinebridge/settings.py`, `dinebridge/settings_test.py`, `dinebridge/urls.py` | (modify) worker database, storage, logging, Sentry, thresholds; two routes |
| `tests/test_outbox.py`, `tests/test_streams.py`, `tests/test_stream_routes.py`, `tests/test_eta.py`, `tests/test_storage.py`, `tests/test_logs.py`, `tests/test_ready.py` | New suites |
| `tests/conftest.py` | (modify) worker password, `worker_db` and `committed` fixtures |
| `frontend/src/useEventStream.ts`, `frontend/src/useKitchenAlert.ts`, `frontend/src/KitchenPace.tsx` | Stream hook, kitchen sound, pace form |
| `frontend/src/StaffApp.tsx`, `frontend/src/App.tsx`, `frontend/src/types.ts` | (modify) refresh on events, ETA labels |
| `compose.yaml`, `compose.aws.yaml`, `frontend/Caddyfile.aws` | (rewrite) `worker`, `ops`, `backup` services; SSE proxying |
| `deploy/backup/Dockerfile`, `deploy/backup/backup.sh`, `deploy/backup/verify-restore.sh` | Backup image and scripts |
| `.env.example`, `deploy/aws.env.example`, `deploy/init-aws-env.sh`, `.github/workflows/ci.yml` | (modify) new settings |
| `README.md`, `docs/api.md`, `docs/schema.md`, `docs/deployment.md`, `docs/aws-trial.md`, `.claude/napkin.md` | (modify) documentation and upgrade procedure |

Names used across tasks (do not rename): the Redis channel is `outbox.channel(outlet_id)` → `"outlet:{outlet_id}"`; an event in Python is always the dict `{"id": int, "type": str, "visit_id": str | None, "payload": dict}`; the PostgreSQL notification channel is `dinebridge_outbox`.

---

### Task 1: Worker database role, notify trigger and outbox status

Schema and test harness only. Nothing reads the new objects yet, so behaviour is unchanged.

**Files:**
- Create: `db/migrations/013_outbox_delivery.sql`, `tests/test_outbox.py`
- Modify: `db/set_app_password.py`, `dinebridge/settings.py`, `dinebridge/settings_test.py`, `tests/conftest.py`, `.github/workflows/ci.yml`, `.env.example`

- [ ] **Step 1: Write the failing tests**

`tests/test_outbox.py`:

```python
"""The delivery worker: its database role, the notify trigger, and delivery itself."""
import uuid

import psycopg
import pytest

from api import services
from api.db import all_rows, one
from tests.factory import make_restaurant, set_ctx


def _unique_restaurant():
    # Tests that use the worker's own connection commit real rows, so slugs must never repeat.
    return make_restaurant(f"outbox-{uuid.uuid4().hex[:8]}")


def _emit(restaurant, count=1):
    set_ctx(restaurant.tenant_id)
    return [services.append_event(restaurant.tenant_id, restaurant.outlet_id, "test.ping", {"n": index})
            for index in range(count)]


def test_worker_role_is_ordinary_and_owns_nothing():
    role = one("""SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb
                  FROM pg_roles WHERE rolname = 'dinebridge_worker'""")
    assert role == {"rolsuper": False, "rolbypassrls": False, "rolcreaterole": False, "rolcreatedb": False}
    assert one("""SELECT count(*) AS n FROM pg_tables
                  WHERE schemaname = 'public' AND tableowner = 'dinebridge_worker'""")["n"] == 0


def test_worker_grants_are_exactly_what_delivery_needs():
    tables = all_rows(
        """SELECT c.relname AS table_name, p.privilege
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE']) AS p(privilege)
           WHERE n.nspname = 'public' AND c.relkind = 'r'
             AND has_table_privilege('dinebridge_worker', c.oid, p.privilege)""")
    assert {(row["table_name"], row["privilege"]) for row in tables} == {
        ("domain_event", "SELECT"), ("outbox_entry", "SELECT")}
    columns = all_rows(
        """SELECT column_name::text AS name FROM information_schema.columns
           WHERE table_schema = 'public' AND table_name = 'outbox_entry'
             AND has_column_privilege('dinebridge_worker', 'outbox_entry', column_name::text, 'UPDATE')""")
    assert {row["name"] for row in columns} == {"attempts", "next_attempt_at", "processed_at", "last_error"}


def test_worker_cannot_touch_anything_else(worker_db):
    for statement in (
        "SELECT 1 FROM orders LIMIT 1",
        "SELECT 1 FROM staff_user LIMIT 1",
        "SELECT 1 FROM schema_migration LIMIT 1",
        "INSERT INTO outbox_entry(event_id) VALUES (1)",
        "DELETE FROM outbox_entry",
        "UPDATE outbox_entry SET event_id = event_id",
        "UPDATE domain_event SET event_type = 'x'",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            worker_db.execute(statement)


@pytest.mark.django_db(transaction=True)
def test_worker_sees_every_tenant_and_the_api_role_only_its_own(worker_db, committed):
    first, second = _unique_restaurant(), _unique_restaurant()
    ids = _emit(first) + _emit(second)
    seen = worker_db.execute("SELECT event_id FROM outbox_entry WHERE event_id = ANY(%s)", [ids]).fetchall()
    assert {row["event_id"] for row in seen} == set(ids)
    set_ctx(first.tenant_id)
    mine = all_rows("SELECT event_id FROM outbox_entry WHERE event_id = ANY(%s)", [ids])
    assert [row["event_id"] for row in mine] == [ids[0]]


@pytest.mark.django_db(transaction=True)
def test_inserting_an_outbox_row_notifies_listeners(worker_db, committed):
    restaurant = _unique_restaurant()
    worker_db.execute("LISTEN dinebridge_outbox")
    _emit(restaurant)
    notifications = list(worker_db.notifies(timeout=3, stop_after=1))
    assert [notification.channel for notification in notifications] == ["dinebridge_outbox"]


def test_api_role_reads_outbox_lag_through_the_function(alpha):
    _emit(alpha)
    set_ctx()  # no tenant: a plain SELECT on outbox_entry would return nothing
    assert one("SELECT count(*) AS n FROM outbox_entry")["n"] == 0
    status = one("SELECT pending, oldest_seconds FROM outbox_status()")
    assert status["pending"] >= 1 and status["oldest_seconds"] >= 0
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_outbox.py -q`
Expected: errors and failures. `fixture 'worker_db' not found` for three tests, `assert None == {...}` for the role test, and `function outbox_status() does not exist`.

- [ ] **Step 3: Write `db/migrations/013_outbox_delivery.sql`**

```sql
BEGIN;

-- The delivery worker reads events of every tenant. It cannot use dinebridge_app (every policy
-- there needs a tenant) and must not use the owner (who can read and change everything).
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dinebridge_worker') THEN
    CREATE ROLE dinebridge_worker NOLOGIN;
  END IF;
END $$;

GRANT USAGE ON SCHEMA public TO dinebridge_worker;
GRANT SELECT ON domain_event TO dinebridge_worker;
GRANT SELECT ON outbox_entry TO dinebridge_worker;
GRANT UPDATE (attempts, next_attempt_at, processed_at, last_error) ON outbox_entry TO dinebridge_worker;

-- TO dinebridge_worker: these give the API role nothing. The existing tenant_isolation policies
-- still apply to the worker too, but with no tenant set they match no row; policies are OR-ed.
CREATE POLICY worker_read ON domain_event FOR SELECT TO dinebridge_worker USING (true);
CREATE POLICY worker_read ON outbox_entry FOR SELECT TO dinebridge_worker USING (true);
CREATE POLICY worker_deliver ON outbox_entry FOR UPDATE TO dinebridge_worker
  USING (true) WITH CHECK (true);

-- Wakes the worker when the inserting transaction commits. One notification per statement.
CREATE FUNCTION notify_outbox() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM pg_notify('dinebridge_outbox', '');
  RETURN NULL;
END $$;
CREATE TRIGGER outbox_entry_notify AFTER INSERT ON outbox_entry
FOR EACH STATEMENT EXECUTE FUNCTION notify_outbox();

-- /readyz reports delivery lag. The API role cannot count other tenants' rows, so this
-- definer function returns two numbers and nothing else.
CREATE FUNCTION outbox_status() RETURNS TABLE(pending bigint, oldest_seconds double precision)
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT count(*),
         coalesce(extract(epoch FROM clock_timestamp() - min(e.created_at)), 0)::double precision
  FROM outbox_entry o JOIN domain_event e ON e.id = o.event_id
  WHERE o.processed_at IS NULL
$$;
REVOKE ALL ON FUNCTION outbox_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION outbox_status() TO dinebridge_app, dinebridge_worker;

-- Nothing ever delivered the rows written so far. Do not publish that history on first start.
UPDATE outbox_entry
   SET processed_at = now(),
       last_error = 'not delivered: created before the delivery worker existed'
 WHERE processed_at IS NULL;

INSERT INTO schema_migration(version) VALUES ('013_outbox_delivery');
COMMIT;
```

- [ ] **Step 4: Let `db/set_app_password.py` enable the worker role**

Replace `set_password` and the `__main__` block in `db/set_app_password.py` with:

```python
def set_password(conn, password, role="dinebridge_app"):
    if len(password) < 16:
        raise RuntimeError(f"The password for {role} must be at least 16 characters")
    conn.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))


if __name__ == "__main__":
    with psycopg.connect(autocommit=True, **connection_options()) as connection:
        set_password(connection, os.environ["APP_DB_PASSWORD"])
        print("dinebridge_app can now log in.")
        if os.environ.get("WORKER_DB_PASSWORD"):
            set_password(connection, os.environ["WORKER_DB_PASSWORD"], role="dinebridge_worker")
            print("dinebridge_worker can now log in.")
```

Also change the module docstring's first line to `"""Enable login for the restricted API role and the outbox worker role. Run as the owner after migrations."""`.

- [ ] **Step 5: Worker connection settings**

In `dinebridge/settings.py`, add directly after the `DATABASES = {"default": _database()}` line:

```python

def _worker_database():
    """psycopg options for the outbox worker (api/outbox.py). It never uses DATABASES."""
    url = os.environ.get("WORKER_DATABASE_URL")
    if url:
        return {"conninfo": url}
    default = DATABASES["default"]
    options = {"host": default.get("HOST"), "port": default.get("PORT"), "dbname": default.get("NAME"),
               "user": os.environ.get("WORKER_DB_USER", "dinebridge_worker"),
               "password": os.environ.get("WORKER_DB_PASSWORD", "")}
    return {key: value for key, value in options.items() if value not in ("", None)}


WORKER_DATABASE = _worker_database()
```

In `dinebridge/settings_test.py`, append:

```python

# Never WORKER_DATABASE_URL here: tests must only ever reach the _test database.
WORKER_DATABASE = {
    "host": DATABASES["default"]["HOST"], "port": DATABASES["default"]["PORT"],
    "dbname": DATABASES["default"]["NAME"], "user": "dinebridge_worker",
    "password": os.environ.get("WORKER_DB_PASSWORD", "local-test-worker-password"),
}
# Streams and the worker read this. Like the cache above, never the Redis from .env.
REDIS_URL = TEST_REDIS_URL
```

- [ ] **Step 6: Fixtures in `tests/conftest.py`**

Add `from psycopg.rows import dict_row` to the imports. In `django_db_setup`, add one line after `set_password(conn, settings.DATABASES["default"]["PASSWORD"])`, at the same indentation:

```python
        set_password(conn, settings.WORKER_DATABASE["password"], role="dinebridge_worker")
```

Append to the file:

```python


@pytest.fixture
def worker_db(db):
    """A connection as dinebridge_worker. It is separate from the test's connection, so it sees
    only committed rows: tests that need it to see data use django_db(transaction=True)."""
    with psycopg.connect(autocommit=True, row_factory=dict_row, **settings.WORKER_DATABASE) as conn:
        yield conn


@pytest.fixture
def committed(worker_db):
    """For tests that commit: start and finish with no pending outbox rows, whatever ran before."""
    drain = "UPDATE outbox_entry SET processed_at = now() WHERE processed_at IS NULL"
    worker_db.execute(drain)
    yield
    worker_db.execute(drain)
```

- [ ] **Step 7: CI and the example environment**

In `.github/workflows/ci.yml`, add under `APP_DB_PASSWORD: ci-app-password-0123456789`:

```yaml
      WORKER_DB_PASSWORD: ci-worker-password-0123456789
```

In `.env.example`, add after the `APP_DB_PASSWORD=…` line:

```
# Role of the outbox worker (dinebridge_worker). 16 or more characters.
WORKER_DB_PASSWORD=replace-with-a-third-long-random-password
```

Add a `WORKER_DB_PASSWORD=` line with a long random value to your own `.env` as well. The test suite sets the server-wide `dinebridge_worker` password to this value on every run, exactly as it already does for `dinebridge_app`.

- [ ] **Step 8: Run**

Run: `uv run pytest tests/test_outbox.py -q`
Expected: `6 passed`.

Run: `uv run pytest -q`
Expected: every test passes (the phase 1 suites are untouched).

- [ ] **Step 9: Commit**

```bash
git add db/migrations/013_outbox_delivery.sql db/set_app_password.py dinebridge/settings.py dinebridge/settings_test.py tests/conftest.py tests/test_outbox.py .github/workflows/ci.yml .env.example
git commit -m "feat(db): least-privilege outbox worker role, notify trigger and outbox status"
```

---

### Task 2: Outbox delivery and the `run_outbox` worker

**Files:**
- Create: `api/outbox.py`, `api/management/commands/run_outbox.py`
- Modify: `manage.py`, `tests/test_outbox.py`

- [ ] **Step 1: Write the failing tests**

In `tests/test_outbox.py`, add `import json` at the top, add `from django.core.management import call_command`, `from django.core.management.base import CommandError` and `from django.test import override_settings` to the imports, change `from api import services` to `from api import outbox, services`, and append:

```python


def _ids_sent(sent):
    return [message["id"] for _, message in sent]


@pytest.mark.django_db(transaction=True)
def test_delivers_in_event_order_and_marks_rows_processed(worker_db, committed):
    first, second = _unique_restaurant(), _unique_restaurant()
    early = _emit(first, 2)
    middle = _emit(second, 1)
    late = _emit(first, 1)
    everything = early + middle + late
    sent = []

    def publish(channel, message):
        sent.append((channel, json.loads(message)))

    assert outbox.deliver_batch(worker_db, publish) == (4, 0)
    assert _ids_sent(sent) == sorted(everything)
    assert [message["id"] for channel, message in sent if channel == f"outlet:{first.outlet_id}"] == early + late
    assert sent[0] == (f"outlet:{first.outlet_id}",
                       {"id": early[0], "type": "test.ping", "visit_id": None, "payload": {"n": 0}})
    rows = worker_db.execute(
        "SELECT attempts, processed_at, last_error FROM outbox_entry WHERE event_id = ANY(%s)",
        [everything]).fetchall()
    assert len(rows) == 4
    assert all(row["attempts"] == 1 and row["processed_at"] and row["last_error"] is None for row in rows)
    assert outbox.deliver_batch(worker_db, publish) == (0, 0)
    assert len(sent) == 4


@pytest.mark.django_db(transaction=True)
def test_a_failed_publish_backs_off_and_holds_back_only_that_outlet(worker_db, committed):
    first, second = _unique_restaurant(), _unique_restaurant()
    first_ids = _emit(first, 2)
    second_ids = _emit(second, 1)

    def broken(channel, message):
        raise ConnectionError("redis is down")

    assert outbox.deliver_batch(worker_db, broken) == (0, 1)
    head = worker_db.execute(
        """SELECT attempts, last_error, processed_at, next_attempt_at > now() AS waiting
           FROM outbox_entry WHERE event_id = %s""", [first_ids[0]]).fetchone()
    assert head == {"attempts": 1, "last_error": "ConnectionError: redis is down",
                    "processed_at": None, "waiting": True}

    sent = []

    def publish(channel, message):
        sent.append((channel, json.loads(message)))

    # The first outlet's second event waits behind the failed one; the other outlet is not held up.
    assert outbox.deliver_batch(worker_db, publish) == (1, 0)
    assert _ids_sent(sent) == second_ids
    worker_db.execute("UPDATE outbox_entry SET next_attempt_at = now() WHERE event_id = %s", [first_ids[0]])
    assert outbox.deliver_batch(worker_db, publish) == (2, 0)
    assert _ids_sent(sent) == second_ids + first_ids


def test_backoff_doubles_up_to_thirty_seconds():
    assert [outbox.backoff_seconds(attempts) for attempts in (1, 2, 3, 4, 5, 6, 50)] == [2, 4, 8, 16, 30, 30, 30]


@pytest.mark.django_db(transaction=True)
def test_run_delivers_touches_the_alive_marker_and_stops(worker_db, committed):
    restaurant = _unique_restaurant()
    ids = _emit(restaurant, 2)
    sent, beats = [], []
    answers = iter([False, False])  # outer loop check, inner loop check, then stop

    outbox.run(lambda channel, message: sent.append((channel, json.loads(message))),
               lambda: next(answers, True), poll_seconds=0.05, alive=lambda: beats.append(1))
    assert _ids_sent(sent) == ids
    assert beats == [1]
    # The advisory lock was released with the connection: a second run can take it.
    answers = iter([False, False])
    outbox.run(lambda channel, message: None, lambda: next(answers, True), poll_seconds=0.05)


def test_run_outbox_refuses_to_start_without_redis():
    with override_settings(REDIS_URL=""), pytest.raises(CommandError):
        call_command("run_outbox")
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_outbox.py -q`
Expected: collection error, `ImportError: cannot import name 'outbox' from 'api'`.

- [ ] **Step 3: Write `api/outbox.py`**

```python
"""Outbox delivery: claim pending outbox_entry rows in event order and publish each event to the
Redis channel of its outlet.

Runs as dinebridge_worker on its own psycopg connection (settings.WORKER_DATABASE), never on
Django's connection. Delivery is at-least-once and ordered per outlet; consumers ignore any event
whose id is not greater than the last one they handled.
"""
import json
import logging
import time

import psycopg
from django.conf import settings
from psycopg.rows import dict_row

logger = logging.getLogger(__name__)

NOTIFY_CHANNEL = "dinebridge_outbox"
BATCH = 100
POLL_SECONDS = 5
MAX_BACKOFF_SECONDS = 30
ADVISORY_LOCK = 20261130  # one active worker per database; a second instance stands by

# The NOT EXISTS clause keeps per-outlet order across retries: while an earlier event of an outlet
# is waiting for its next attempt, later events of that outlet are not claimed.
CLAIM = """
SELECT o.id, o.event_id, o.attempts, e.outlet_id, e.visit_id, e.event_type, e.payload
FROM outbox_entry o JOIN domain_event e ON e.id = o.event_id
WHERE o.processed_at IS NULL AND o.next_attempt_at <= now()
  AND NOT EXISTS (
    SELECT 1 FROM outbox_entry p JOIN domain_event pe ON pe.id = p.event_id
    WHERE pe.outlet_id = e.outlet_id AND p.processed_at IS NULL
      AND p.event_id < o.event_id AND p.next_attempt_at > now())
ORDER BY o.event_id
LIMIT %s
FOR UPDATE OF o SKIP LOCKED
"""


def connect():
    return psycopg.connect(autocommit=True, row_factory=dict_row, **settings.WORKER_DATABASE)


def channel(outlet_id):
    return f"outlet:{outlet_id}"


def message(row):
    return json.dumps({"id": row["event_id"], "type": row["event_type"],
                       "visit_id": str(row["visit_id"]) if row["visit_id"] else None,
                       "payload": row["payload"]}, separators=(",", ":"))


def backoff_seconds(attempts):
    """Wait after the attempts-th failure: 2, 4, 8, 16, then 30 seconds."""
    return min(MAX_BACKOFF_SECONDS, 2 ** min(attempts, 6))


def deliver_batch(conn, publish, limit=BATCH):
    """Publish up to limit due events in one transaction. Returns (delivered, failed).

    publish(channel, message) raises on failure. A failure stops the batch: the cause is Redis,
    not the message, so trying the rest would only burn attempts. failed is 0 or 1.
    """
    with conn.transaction():
        rows = conn.execute(CLAIM, [limit]).fetchall()
        delivered, failure = [], None
        for row in rows:
            try:
                publish(channel(row["outlet_id"]), message(row))
            except Exception as exc:
                failure = (row, exc)
                break
            delivered.append(row["id"])
        if delivered:
            conn.execute(
                """UPDATE outbox_entry SET processed_at = now(), attempts = attempts + 1, last_error = NULL
                   WHERE id = ANY(%s)""", [delivered])
        if failure:
            row, exc = failure
            attempts = row["attempts"] + 1
            conn.execute(
                """UPDATE outbox_entry SET attempts = %s, last_error = %s,
                          next_attempt_at = now() + make_interval(secs => %s)
                   WHERE id = %s""",
                [attempts, f"{type(exc).__name__}: {exc}"[:500], backoff_seconds(attempts), row["id"]])
            logger.warning("outbox: publish failed", extra={"event_id": row["event_id"], "attempts": attempts})
    return len(delivered), 1 if failure else 0


def run(publish, should_stop, *, connect=connect, poll_seconds=POLL_SECONDS, alive=lambda: None):
    """Deliver until should_stop() is true. Wakes on NOTIFY, and every poll_seconds regardless."""
    while not should_stop():
        try:
            with connect() as conn:
                locked = conn.execute("SELECT pg_try_advisory_lock(%s) AS locked", [ADVISORY_LOCK]).fetchone()
                if not locked["locked"]:
                    logger.info("outbox: another worker is active; standing by")
                    alive()
                    time.sleep(poll_seconds)
                    continue
                conn.execute(f"LISTEN {NOTIFY_CHANNEL}")
                logger.info("outbox: delivering")
                while not should_stop():
                    alive()
                    delivered, failed = deliver_batch(conn, publish)
                    if delivered == BATCH:
                        continue  # a full batch: more may be waiting
                    for _ in conn.notifies(timeout=1 if failed else poll_seconds, stop_after=1):
                        pass
        except psycopg.Error:
            logger.exception("outbox: database error; reconnecting")
            time.sleep(min(poll_seconds, 2))
```

- [ ] **Step 4: Write `api/management/commands/run_outbox.py`**

```python
"""Deliver outbox events to Redis until stopped. Connects as dinebridge_worker (WORKER_DB_*)."""
import signal
import threading
from pathlib import Path

import redis
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from api import outbox

# The Compose health check looks at this file's age.
ALIVE_FILE = Path("/tmp/outbox.alive")


class Command(BaseCommand):
    help = "Publish pending outbox events to Redis (long-running)"

    def handle(self, *args, **options):
        if not settings.REDIS_URL:
            raise CommandError("REDIS_URL is required: the worker publishes events to Redis.")
        client = redis.Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2)
        stop = threading.Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: stop.set())
        outbox.run(client.publish, stop.is_set, alive=ALIVE_FILE.touch)
```

- [ ] **Step 5: Keep the worker out of owner mode**

In `manage.py`, replace

```python
    if sys.argv[1:2] != ["runserver"]:
```

with

```python
    # The outbox worker has its own least-privilege role and must never hold the owner connection.
    if sys.argv[1:2] not in (["runserver"], ["run_outbox"]):
```

Keep the existing comment line above it.

- [ ] **Step 6: Run**

Run: `uv run pytest tests/test_outbox.py -q`
Expected: `11 passed`.

Run: `uv run pytest -q`
Expected: every test passes.

- [ ] **Step 7: Try the worker by hand**

```bash
docker compose up -d db redis
uv run python db/migrate.py
uv run python db/set_app_password.py
REDIS_URL=redis://127.0.0.1:${REDIS_PORT:-6379}/0 uv run python manage.py run_outbox
```

Expected: one log line `outbox: delivering`, then silence. In a second terminal, `docker compose exec redis redis-cli psubscribe 'outlet:*'`, then place an order through the UI or the API: a `pmessage` with `"type":"order.placed"` appears at once. Stop the worker with Ctrl-C; it exits within a few seconds. (If `REDIS_PORT` is not exported in your shell, write the port from your `.env` in its place.)

- [ ] **Step 8: Commit**

```bash
git add api/outbox.py api/management/commands/run_outbox.py manage.py tests/test_outbox.py
git commit -m "feat(outbox): ordered at-least-once delivery to Redis with backoff; run_outbox worker"
```

---
### Task 3: Stream building blocks

The generator, the frames, the database reader and the concurrent-stream cap, all tested without a browser or a running server. No route uses them until Task 4.

How the async code is tested: `asgiref.sync.async_to_sync` runs a coroutine from a synchronous test. Inside it, anything wrapped in `sync_to_async(..., thread_sensitive=True)` runs back on the test's own thread, so it uses the test's database connection and sees the test's uncommitted rows. The generator takes its Redis subscription and its database reader as arguments; most tests pass in-memory fakes and short timings.

**Files:**
- Create: `api/streams.py`, `tests/test_streams.py`
- Modify: `api/security/limits.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_streams.py`:

```python
"""Event streams: the generator with fake sources, the frames, the database reader, stream caps."""
import asyncio
import json
from functools import partial
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.test import Client

from api import services, streams
from api.db import one
from api.errors import DomainError
from api.security.limits import StreamCap
from tests.factory import scan_and_order, set_ctx

QUICK = {"lifetime": 0.3, "heartbeat": 5, "catchup": 5, "fallback": 0.05}


def frames_of(generator):
    async def consume():
        return [frame async for frame in generator]
    return async_to_sync(consume)()


def data(frame):
    return json.loads(frame.split("data: ", 1)[1])


def event(event_id, kind="order.placed", visit_id=None, payload=None):
    return {"id": event_id, "type": kind, "visit_id": visit_id, "payload": payload or {}}


class FakeSubscription:
    def __init__(self, events=(), fail=False):
        self.events, self.fail, self.closed = list(events), fail, False

    async def get(self, timeout):
        if self.fail:
            raise ConnectionError("redis went away")
        if self.events:
            return self.events.pop(0)
        await asyncio.sleep(timeout)
        return None

    async def close(self):
        self.closed = True


def subscriber(subscription, calls=None):
    async def subscribe(channel_name):
        if calls is not None:
            calls.append(channel_name)
        return subscription
    return subscribe


async def no_redis(channel_name):
    raise ConnectionError("redis is down")


def reader(stored):
    """Stands in for the database: one page of events after the cursor."""
    async def fetch(cursor):
        return [item for item in stored if item["id"] > cursor][:streams.REPLAY_LIMIT]
    return fetch


def test_replays_from_the_database_then_relays_live_without_duplicates():
    subscription = FakeSubscription([event(2), event(3)])
    frames = frames_of(streams.event_stream(
        "outlet:x", 0, reader([event(1), event(2)]), streams.staff_frame,
        subscribe=subscriber(subscription), **QUICK))
    assert frames[0] == "retry: 2000\n\n"
    assert frames[1] == 'id: 1\ndata: {"id":1,"type":"order.placed","visit_id":null,"payload":{}}\n\n'
    assert [data(frame)["id"] for frame in frames[1:]] == [1, 2, 3]
    assert subscription.closed


def test_replay_starts_after_the_cursor_and_reads_every_page():
    stored = [event(number) for number in range(1, 451)]
    frames = frames_of(streams.event_stream(
        "outlet:x", 2, reader(stored), streams.staff_frame, subscribe=subscriber(FakeSubscription()), **QUICK))
    assert [data(frame)["id"] for frame in frames[1:]] == list(range(3, 451))


def test_sends_heartbeats():
    frames = frames_of(streams.event_stream(
        "outlet:x", 0, reader([]), streams.staff_frame, subscribe=subscriber(FakeSubscription()),
        lifetime=0.25, heartbeat=0.1, catchup=5, fallback=5))
    assert frames.count(": heartbeat\n\n") >= 1


def test_without_redis_it_polls_the_database():
    calls = []

    async def fetch(cursor):
        calls.append(cursor)
        return [event(7)] if len(calls) >= 2 and cursor < 7 else []

    frames = frames_of(streams.event_stream("outlet:x", 0, fetch, streams.staff_frame, subscribe=no_redis, **QUICK))
    assert [data(frame)["id"] for frame in frames[1:]] == [7]
    assert len(calls) >= 3 and calls[-1] == 7


def test_when_the_live_channel_fails_it_is_closed_and_the_database_takes_over():
    subscription, subscribe_calls = FakeSubscription(fail=True), []
    frames = frames_of(streams.event_stream(
        "outlet:x", 0, reader([event(4)]), streams.staff_frame,
        subscribe=subscriber(subscription, subscribe_calls), **QUICK))
    assert [data(frame)["id"] for frame in frames[1:]] == [4]
    assert subscription.closed
    # It retries the subscription once per fallback interval, not in a tight loop.
    assert 2 <= len(subscribe_calls) <= 8


def test_catches_up_from_the_database_when_nothing_is_published():
    """The worker is down: Redis is reachable but silent. The periodic read still delivers."""
    calls = []

    async def fetch(cursor):
        calls.append(cursor)
        return [event(5)] if len(calls) >= 2 and cursor < 5 else []

    frames = frames_of(streams.event_stream(
        "outlet:x", 0, fetch, streams.staff_frame, subscribe=subscriber(FakeSubscription()),
        lifetime=0.3, heartbeat=5, catchup=0.05, fallback=5))
    assert [data(frame)["id"] for frame in frames[1:]] == [5]


def test_a_database_failure_ends_the_stream_and_releases_everything():
    subscription, closed = FakeSubscription(), []

    async def fetch(cursor):
        raise RuntimeError("database is down")

    frames = frames_of(streams.event_stream(
        "outlet:x", 0, fetch, streams.staff_frame, subscribe=subscriber(subscription),
        on_close=lambda: closed.append(1), **QUICK))
    assert frames == ["retry: 2000\n\n"]
    assert closed == [1] and subscription.closed


def test_on_close_runs_once_when_the_stream_reaches_its_lifetime():
    closed = []
    frames_of(streams.event_stream("outlet:x", 0, reader([]), streams.staff_frame, subscribe=no_redis,
                                   on_close=lambda: closed.append(1), **QUICK))
    assert closed == [1]


def test_guest_frames_carry_only_an_id_and_a_type():
    mine, other = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    secret = {"order_id": "another-phones-order", "table_id": "the-table"}
    assert streams.guest_frame(event(9, "order.placed", mine, secret), mine) == \
        'id: 9\ndata: {"id":9,"type":"order.placed"}\n\n'
    assert streams.guest_frame(event(10, "line.progress", other), mine) is None  # another table's visit
    assert streams.guest_frame(event(11, "order.placed", mine), None) is None    # not bound to a visit yet
    assert streams.guest_frame(event(12, "something.new", mine), mine) is None   # not on the allow-list
    assert streams.guest_frame(event(13, "table.qr_rotated"), mine) is None      # outlet-wide, not the menu
    for kind in ("brand.updated", "catalogue.item_created", "offering.updated",
                 "outlet.ordering_updated", "outlet_modifier.created"):
        assert data(streams.guest_frame(event(14, kind, None, secret), None)) == {"id": 14, "type": "menu.changed"}


def test_fetch_events_reads_under_its_own_context_and_clears_it(alpha, beta):
    order = scan_and_order(Client(), alpha)
    scope = streams.Scope(tenant_id=alpha.tenant_id, outlet_id=alpha.outlet_id, staff_id=alpha.owner_id)
    events = streams.fetch_events(scope, 0)
    assert [item["type"] for item in events] == ["order.placed"]
    assert events[0]["visit_id"] == order["visit_id"]
    assert events[0]["payload"]["order_id"] == order["id"]
    assert one("SELECT app_tenant() AS tenant, app_staff() AS staff") == {"tenant": None, "staff": None}
    assert streams.fetch_events(scope, events[0]["id"]) == []
    # Another tenant's context finds nothing, whichever outlet id it asks for.
    intruder = streams.Scope(tenant_id=beta.tenant_id, outlet_id=alpha.outlet_id, staff_id=beta.owner_id)
    assert streams.fetch_events(intruder, 0) == []
    set_ctx(alpha.tenant_id)
    assert streams.latest_event_id(alpha.outlet_id) == events[0]["id"]
    assert streams.latest_event_id(beta.outlet_id) == 0


def test_fetch_events_for_a_guest_leaves_out_other_visits(alpha):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id)
    services.append_event(alpha.tenant_id, alpha.outlet_id, "catalogue.item_created", {})
    bound = streams.Scope(tenant_id=alpha.tenant_id, outlet_id=alpha.outlet_id, guest=True,
                          visit_id=order["visit_id"])
    unbound = streams.Scope(tenant_id=alpha.tenant_id, outlet_id=alpha.outlet_id, guest=True)
    assert [item["type"] for item in streams.fetch_events(bound, 0)] == ["order.placed", "catalogue.item_created"]
    assert [item["type"] for item in streams.fetch_events(unbound, 0)] == ["catalogue.item_created"]


def test_the_generator_reads_the_real_database_on_the_callers_thread(alpha):
    scan_and_order(Client(), alpha)
    scope = streams.Scope(tenant_id=alpha.tenant_id, outlet_id=alpha.outlet_id, staff_id=alpha.owner_id)
    fetch = sync_to_async(partial(streams.fetch_events, scope), thread_sensitive=True)
    frames = frames_of(streams.event_stream("outlet:x", 0, fetch, streams.staff_frame, subscribe=no_redis, **QUICK))
    assert [data(frame)["type"] for frame in frames[1:]] == ["order.placed"]


def test_stream_cap_counts_open_streams_and_gives_slots_back():
    cap = StreamCap("t_streams", 2)
    first, second = cap.acquire("session"), cap.acquire("session")
    with pytest.raises(DomainError) as caught:
        cap.acquire("session")
    assert caught.value.status == 429 and caught.value.code == "TOO_MANY_STREAMS"
    assert caught.value.details == {"retry_after": 30}
    cap.acquire("someone else")  # other keys are independent
    first()
    third = cap.acquire("session")
    for release in (second, third, third):  # a double release must not go below zero
        release()
    cap.acquire("session")
    cap.acquire("session")
    with pytest.raises(DomainError):
        cap.acquire("session")


def test_stream_cap_fails_open_when_the_cache_is_unreachable():
    with patch("api.security.limits.cache.add", side_effect=ConnectionError("redis down")):
        release = StreamCap("t_streams_open", 1).acquire("x")
        StreamCap("t_streams_open", 1).acquire("x")
    release()
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_streams.py -q`
Expected: collection error, `ImportError: cannot import name 'streams' from 'api'`.

- [ ] **Step 3: Add `StreamCap` to `api/security/limits.py`**

Add `from functools import partial` to the imports (after `from dataclasses import dataclass`). Append to the file:

```python


@dataclass(frozen=True)
class StreamCap:
    """At most `limit` event streams open at once per key. The count lives in the cache."""
    scope: str
    limit: int
    ttl: int = 360  # the longest stream (300 s) plus a margin, so slots of a killed process expire

    def acquire(self, ident):
        """Take a slot. Returns the function that gives it back. Fails open like the other limits."""
        digest = hashlib.sha256(str(ident).encode()).hexdigest()[:32]
        key = f"sc:{self.scope}:{digest}"
        try:
            cache.add(key, 0, timeout=self.ttl)
            try:
                count = cache.incr(key)
            except ValueError:  # the key expired between add and incr
                cache.set(key, 1, timeout=self.ttl)
                count = 1
            if count <= self.limit:
                cache.touch(key, self.ttl)
        except Exception:
            logger.exception("Stream cap unavailable for scope %s", self.scope)
            return lambda: None
        if count > self.limit:
            self._release(key)
            raise DomainError("TOO_MANY_STREAMS",
                              "Too many live connections are open from this device. Close another tab.",
                              429, {"retry_after": 30})
        return partial(self._release, key)

    @staticmethod
    def _release(key):
        try:
            if cache.decr(key) < 0:
                cache.incr(key)
        except Exception:  # the key expired (ValueError) or the cache is unreachable: nothing to return
            pass


STAFF_STREAMS = StreamCap("staff_streams", 4)  # keyed on the staff session
GUEST_STREAMS = StreamCap("guest_streams", 3)  # keyed on the guest access
```

- [ ] **Step 4: Write `api/streams.py`**

```python
"""Server-sent event streams.

Events are signals: a client that receives one refetches the snapshot endpoints, which stay
authoritative. A stream relays the outlet's Redis channel (fed by the outbox worker) and also reads
domain_event itself, so it keeps working, more slowly, when Redis or the worker is down.
"""
import asyncio
import json
import logging
from contextlib import suppress
from dataclasses import dataclass
from uuid import UUID

import redis.asyncio
from django.conf import settings
from django.db import DatabaseError, connection
from django.http import StreamingHttpResponse

from api.db import all_rows, one
from api.security.context import TenantContext

logger = logging.getLogger(__name__)

LIFETIME_SECONDS = 300      # then the server ends the response and the browser reconnects
HEARTBEAT_SECONDS = 15
CATCHUP_SECONDS = 15        # database read while the live channel is healthy
FALLBACK_POLL_SECONDS = 3   # database read while it is not
REPLAY_LIMIT = 200
RETRY_MS = 2000

GUEST_VISIT_EVENTS = frozenset({
    "order.placed", "line.progress", "visit.checkout", "visit.checkout_cancelled", "visit.closed",
    "service_request.opened", "service_request.resolved",
})
# Outlet-wide events that change what the public menu shows.
GUEST_MENU_PREFIXES = ("brand.", "catalogue.", "offering.", "outlet.", "outlet_modifier.")


@dataclass(frozen=True)
class Scope:
    """Whose stream this is. staff_id for a staff stream; guest=True (and the visit the access is
    bound to, if any) for a guest stream."""
    tenant_id: UUID
    outlet_id: UUID
    staff_id: UUID | None = None
    guest: bool = False
    visit_id: UUID | None = None


def latest_event_id(outlet_id):
    """Newest event of the outlet, 0 if none. The caller has set the tenant context."""
    return one("SELECT coalesce(max(id), 0) AS id FROM domain_event WHERE outlet_id = %s", [outlet_id])["id"]


def fetch_events(scope, cursor):
    """One page of events after cursor, oldest first.

    A stream outlives its request, so this sets and clears its own context. It also closes the
    connection: each stream runs in its own thread, and a connection kept open between reads
    would pin one PostgreSQL connection per open stream.
    """
    guest_filter = "AND (visit_id IS NULL OR visit_id = %s)" if scope.guest else ""
    params = [scope.outlet_id, cursor, *([scope.visit_id] if scope.guest else []), REPLAY_LIMIT]
    try:
        TenantContext.set(tenant_id=scope.tenant_id, staff_id=scope.staff_id)
        rows = all_rows(
            f"""SELECT id, event_type, visit_id, payload FROM domain_event
                WHERE outlet_id = %s AND id > %s AND created_at > now() - interval '7 days' {guest_filter}
                ORDER BY id LIMIT %s""",
            params,
        )
    finally:
        with suppress(DatabaseError):
            TenantContext.clear()
        if not connection.in_atomic_block:  # tests run inside one transaction; never close under it
            connection.close()
    return [{"id": row["id"], "type": row["event_type"],
             "visit_id": str(row["visit_id"]) if row["visit_id"] else None,
             "payload": row["payload"]} for row in rows]


def _frame(event_id, body):
    return f"id: {event_id}\ndata: {json.dumps(body, separators=(',', ':'))}\n\n"


def staff_frame(event):
    return _frame(event["id"], event)


def guest_frame(event, visit_id):
    """What a guest may see of an event: its id and a type from the allow-lists, or nothing.

    Never the payload: an order.placed payload names another phone's order and the table.
    """
    if event["visit_id"] is None:
        kind = "menu.changed" if event["type"].startswith(GUEST_MENU_PREFIXES) else None
    elif visit_id is not None and event["visit_id"] == str(visit_id) and event["type"] in GUEST_VISIT_EVENTS:
        kind = event["type"]
    else:
        kind = None
    return _frame(event["id"], {"id": event["id"], "type": kind}) if kind else None


class RedisSubscription:
    def __init__(self, client, pubsub):
        self.client, self.pubsub = client, pubsub

    async def get(self, timeout):
        """The next event, or None after timeout seconds. Raises when the connection is lost."""
        raw = await self.pubsub.get_message(ignore_subscribe_messages=True, timeout=timeout)
        if raw is None:
            return None
        try:
            return json.loads(raw["data"])
        except (TypeError, ValueError):
            return None

    async def close(self):
        with suppress(Exception):
            await self.pubsub.aclose()
        with suppress(Exception):
            await self.client.aclose()


async def open_subscription(channel_name):
    """Subscribe to one outlet's channel. Raises when Redis is not configured or unreachable."""
    if not settings.REDIS_URL:
        raise RuntimeError("REDIS_URL is not set")
    client = redis.asyncio.Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1)
    pubsub = client.pubsub()
    try:
        await pubsub.subscribe(channel_name)
    except Exception:
        await RedisSubscription(client, pubsub).close()
        raise
    return RedisSubscription(client, pubsub)


async def event_stream(channel_name, cursor, fetch, render, *, subscribe=open_subscription,
                       lifetime=None, heartbeat=None, catchup=None, fallback=None, on_close=None):
    """Async generator of SSE frames for one client.

    fetch(cursor): awaitable, one page of events after cursor from the database.
    render(event): the frame text, or None when this client must not see the event.
    subscribe(channel_name): awaitable returning an object with get(timeout) and close().
    on_close(): called once when the stream ends for any reason.
    """
    lifetime = LIFETIME_SECONDS if lifetime is None else lifetime
    heartbeat = HEARTBEAT_SECONDS if heartbeat is None else heartbeat
    catchup = CATCHUP_SECONDS if catchup is None else catchup
    fallback = FALLBACK_POLL_SECONDS if fallback is None else fallback
    loop = asyncio.get_running_loop()
    deadline = loop.time() + lifetime
    subscription = None
    told = False

    def degraded(reason, exc):
        # Once per stream at INFO: with Redis down, every open stream gets here every few seconds.
        nonlocal told
        logger.log(logging.DEBUG if told else logging.INFO,
                   "stream: %s (%s: %s); reading the database instead", reason, type(exc).__name__, exc)
        told = True

    async def try_subscribe():
        try:
            return await subscribe(channel_name)
        except Exception as exc:
            degraded("live channel unavailable", exc)
            return None

    try:
        yield f"retry: {RETRY_MS}\n\n"
        # Subscribe before the first database read, so nothing published in between is missed.
        subscription = await try_subscribe()
        resubscribe_at = loop.time() + fallback
        next_catchup = loop.time()
        next_beat = loop.time() + heartbeat
        while loop.time() < deadline:
            if loop.time() >= next_catchup:
                while True:
                    try:
                        page = await fetch(cursor)
                    except Exception:
                        logger.exception("stream: database read failed; ending so the client reconnects")
                        return
                    for event in page:
                        cursor = event["id"]
                        frame = render(event)
                        if frame:
                            yield frame
                    if len(page) < REPLAY_LIMIT:
                        break
                if subscription is None and loop.time() >= resubscribe_at:
                    subscription = await try_subscribe()
                    resubscribe_at = loop.time() + fallback
                next_catchup = loop.time() + (catchup if subscription else fallback)
            if loop.time() >= next_beat:
                yield ": heartbeat\n\n"
                next_beat = loop.time() + heartbeat
            wait = max(0.0, min(next_catchup, next_beat, deadline) - loop.time())
            if subscription is None:
                await asyncio.sleep(wait)
                continue
            try:
                event = await subscription.get(wait)
            except Exception as exc:
                degraded("live channel lost", exc)
                await subscription.close()
                subscription = None
                resubscribe_at = loop.time() + fallback
                next_catchup = loop.time()
                continue
            # The database read may already have delivered it: ids only ever go up.
            if event is not None and event["id"] > cursor:
                cursor = event["id"]
                frame = render(event)
                if frame:
                    yield frame
    finally:
        if subscription is not None:
            await subscription.close()
        if on_close is not None:
            on_close()


def sse_response(frames):
    response = StreamingHttpResponse(frames, content_type="text/event-stream")
    response["Cache-Control"] = "no-cache, no-transform"
    response["X-Accel-Buffering"] = "no"
    return response
```

- [ ] **Step 5: Run**

Run: `uv run pytest tests/test_streams.py -q`
Expected: `14 passed` in a few seconds (each generator test runs for its 0.25–0.3 second lifetime).

Run: `uv run pytest -q`
Expected: every test passes.

- [ ] **Step 6: Commit**

```bash
git add api/streams.py api/security/limits.py tests/test_streams.py
git commit -m "feat(streams): SSE generator over Redis with database replay and fallback; stream caps"
```

---

### Task 4: Staff stream on push, and the guest stream route

**Files:**
- Create: `tests/test_stream_routes.py`
- Modify: `api/views.py`, `dinebridge/urls.py`, `pyproject.toml`, `uv.lock`, `requirements.txt`

- [ ] **Step 1: Pin the Redis client floor**

`redis.asyncio` clients gained `aclose()` in 5.0.1. In `pyproject.toml` change `"redis>=5",` to `"redis>=5.0.1",`, then:

```bash
uv lock
uv export --no-hashes --format requirements-txt -o requirements.txt
```

Expected: `uv.lock` keeps the already locked `redis` 8.x; `requirements.txt` is regenerated.

- [ ] **Step 2: Write the failing tests**

`tests/test_stream_routes.py`:

```python
"""The two stream routes: who may open one, how many, and exactly what comes out."""
import hashlib
import json
import uuid

import pytest
import redis
from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.test import Client

from api import outbox, services, staff, streams
from api.db import all_rows, execute
from tests.factory import login, make_restaurant, post, scan_and_order, set_ctx

GUEST = "/api/v1/events/stream"
BILL = {"external_bill_ref": "B-1", "external_total_paise": 59800, "payment_method_label": "cash"}


def staff_stream(outlet_id):
    return f"/api/v1/staff/outlets/{outlet_id}/events/stream"


def read_stream(response):
    """Run the response's async body to its end and return it as text."""
    async def consume():
        return [chunk async for chunk in response.streaming_content]
    return b"".join(async_to_sync(consume)()).decode()


def events_in(body):
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


def event_ids(restaurant):
    set_ctx(restaurant.tenant_id)
    return {row["event_type"]: row["id"] for row in all_rows(
        "SELECT id, event_type FROM domain_event WHERE outlet_id = %s ORDER BY id", [restaurant.outlet_id])}


@pytest.fixture
def quick_streams(monkeypatch):
    monkeypatch.setattr(streams, "LIFETIME_SECONDS", 0.2)
    monkeypatch.setattr(streams, "CATCHUP_SECONDS", 0.05)
    monkeypatch.setattr(streams, "FALLBACK_POLL_SECONDS", 0.05)


def test_staff_stream_opens_for_a_member_only(client, alpha, beta):
    assert client.get(staff_stream(alpha.outlet_id)).status_code == 401
    login(client, alpha.owner_email)
    response = client.get(staff_stream(alpha.outlet_id))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/event-stream")
    assert response["Cache-Control"] == "no-cache, no-transform" and response["X-Accel-Buffering"] == "no"
    response.close()
    assert client.get(staff_stream(beta.outlet_id)).status_code == 403


def test_staff_stream_replays_after_the_cursor_and_is_live_only_without_one(client, alpha, quick_streams):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    ids = event_ids(alpha)
    login(client, alpha.owner_email)

    replayed = read_stream(client.get(staff_stream(alpha.outlet_id), HTTP_LAST_EVENT_ID=str(ids["order.placed"])))
    assert replayed.startswith("retry: 2000\n\n")
    assert events_in(replayed) == [{
        "id": ids["line.progress"], "type": "line.progress", "visit_id": order["visit_id"],
        "payload": {"line_id": order["lines"][0]["id"], "to_state": "PREPARING", "quantity": 2}}]
    assert f"id: {ids['line.progress']}\n" in replayed

    assert events_in(read_stream(client.get(staff_stream(alpha.outlet_id)))) == []


def test_a_fifth_staff_stream_is_refused(client, alpha):
    login(client, alpha.owner_email)
    opened = [client.get(staff_stream(alpha.outlet_id)) for _ in range(4)]
    assert [response.status_code for response in opened] == [200] * 4
    refused = client.get(staff_stream(alpha.outlet_id))
    assert refused.status_code == 429 and refused.json()["code"] == "TOO_MANY_STREAMS"
    assert refused["Retry-After"] == "30"
    for response in opened:
        response.close()


def test_a_finished_stream_gives_its_slot_back(client, alpha, quick_streams):
    login(client, alpha.owner_email)
    for _ in range(6):  # more than the cap of 4, one after another
        response = client.get(staff_stream(alpha.outlet_id))
        assert response.status_code == 200
        read_stream(response)


def test_guest_stream_needs_table_access_and_ends_with_the_visit(alpha):
    guest = Client()
    assert guest.get(GUEST).status_code == 401
    order = scan_and_order(guest, alpha)
    response = guest.get(GUEST)
    assert response.status_code == 200 and response["Content-Type"].startswith("text/event-stream")
    response.close()
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    staff.complete_billing(order["visit_id"], alpha.owner_id, BILL)
    assert guest.get(GUEST).status_code == 401  # billing revoked the access


def test_guest_stream_delivers_only_the_guests_own_visit_and_never_a_payload(alpha, quick_streams):
    mine, neighbour = Client(), Client()
    order = scan_and_order(mine, alpha)
    set_ctx(alpha.tenant_id)
    neighbour_qr = "second-table-qr-token-with-enough-entropy"
    execute("""INSERT INTO dining_table(tenant_id, outlet_id, label, qr_token_hash)
               VALUES (%s, %s, 'T2', %s)""",
            [alpha.tenant_id, alpha.outlet_id, hashlib.sha256(neighbour_qr.encode()).digest()])
    assert neighbour.get(f"/q/{neighbour_qr}").status_code == 302
    line = {"offering_id": str(alpha.offering_id), "quantity": 1, "expected_version": 1,
            "expected_price_paise": 29900, "option_ids": [], "notes": ""}
    theirs = post(neighbour, "/api/v1/orders", {"lines": [line]}, HTTP_IDEMPOTENCY_KEY="neighbour-order")
    assert theirs.status_code == 201, theirs.content
    cursor = event_ids(alpha)["order.placed"]  # the dict keeps the last id per type: the neighbour's order

    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(theirs.json()["lines"][0]["id"], alpha.owner_id, "PREPARING", 1, 1, "")
    menu_event = services.append_event(alpha.tenant_id, alpha.outlet_id, "catalogue.item_created", {"entity_id": "x"})
    services.append_event(alpha.tenant_id, alpha.outlet_id, "table.qr_rotated", {"table_id": "x"})
    set_ctx(alpha.tenant_id)
    my_progress = all_rows("""SELECT id FROM domain_event WHERE event_type = 'line.progress' AND visit_id = %s""",
                           [order["visit_id"]])[0]["id"]

    body = read_stream(mine.get(GUEST, HTTP_LAST_EVENT_ID=str(cursor)))
    assert events_in(body) == [{"id": my_progress, "type": "line.progress"},
                               {"id": menu_event, "type": "menu.changed"}]
    for leaked in ("payload", "order_id", "line_id", "table_id", theirs.json()["id"], theirs.json()["visit_id"]):
        assert leaked not in body


def test_a_fourth_guest_stream_is_refused(alpha):
    guest = Client()
    scan_and_order(guest, alpha)
    opened = [guest.get(GUEST) for _ in range(3)]
    assert [response.status_code for response in opened] == [200] * 3
    assert guest.get(GUEST).json()["code"] == "TOO_MANY_STREAMS"
    for response in opened:
        response.close()


@pytest.mark.skipif(not settings.TEST_REDIS_URL, reason="needs the real Redis in TEST_REDIS_URL (CI sets it)")
@pytest.mark.django_db(transaction=True)
def test_an_event_travels_from_the_outbox_through_redis_to_a_subscriber(worker_db, committed):
    restaurant = make_restaurant(f"relay-{uuid.uuid4().hex[:8]}")
    publisher = redis.Redis.from_url(settings.TEST_REDIS_URL)

    def emit_and_deliver():
        set_ctx(restaurant.tenant_id)
        event_id = services.append_event(restaurant.tenant_id, restaurant.outlet_id, "order.placed", {"n": 1})
        assert outbox.deliver_batch(worker_db, publisher.publish) == (1, 0)
        return event_id

    async def scenario():
        subscription = await streams.open_subscription(outbox.channel(restaurant.outlet_id))
        try:
            event_id = await sync_to_async(emit_and_deliver, thread_sensitive=True)()
            for _ in range(20):
                received = await subscription.get(0.25)
                if received is not None:
                    return event_id, received
            return event_id, None
        finally:
            await subscription.close()

    event_id, received = async_to_sync(scenario)()
    assert received == {"id": event_id, "type": "order.placed", "visit_id": None, "payload": {"n": 1}}
```

- [ ] **Step 3: Run to confirm failure**

Run: `uv run pytest tests/test_stream_routes.py -q`
Expected: failures. The guest route answers 404; the staff replay test hangs for 30 seconds on the old polling stream and then fails on the frame format (press Ctrl-C if you do not want to wait). The fifth-stream test fails because there is no cap.

- [ ] **Step 4: Rewrite the stream views in `api/views.py`**

Replace the import block at the top of the file, from `import asyncio` through `from django.http import HttpResponseRedirect, StreamingHttpResponse`, with:

```python
import logging
from functools import partial
from urllib.parse import urlencode

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.http import HttpResponseRedirect
```

(`asyncio`, `json`, `DjangoJSONEncoder` and `StreamingHttpResponse` were used only by the old stream.)

Change `from api import admin_views, catalog, services, staff` to:

```python
from api import admin_views, catalog, outbox, services, staff, streams
```

Delete the function `_poll_events` entirely. Replace the function `staff_event_stream` (from its `@staff_route` line to the end of the file) with:

```python
def _open_stream(scope, after, render, cap, ident):
    """Shared by both stream routes. The decorator has already authorized and set the context."""
    # No cursor: the client has just loaded a snapshot and needs only what happens next.
    cursor = after or streams.latest_event_id(scope.outlet_id)
    release = cap.acquire(ident)
    fetch = sync_to_async(partial(streams.fetch_events, scope), thread_sensitive=True)
    return streams.sse_response(streams.event_stream(
        outbox.channel(scope.outlet_id), cursor, fetch, render, on_close=release))


@staff_route(["GET"], entity="outlet")
def staff_event_stream(request, principal, target, outlet_id):
    after = _event_cursor(request)
    if _cursor_expired(outlet_id, after):
        return Response({"resync_required": True}, status=409)
    scope = streams.Scope(tenant_id=target.tenant_id, outlet_id=outlet_id, staff_id=principal.id)
    return _open_stream(scope, after, streams.staff_frame, limits.STAFF_STREAMS, principal.session_id)


@guest_route(["GET"])
def guest_event_stream(request, principal):
    """Only this guest's visit and menu changes, as event type and id; see streams.guest_frame."""
    access = principal.access
    scope = streams.Scope(tenant_id=access["tenant_id"], outlet_id=access["outlet_id"],
                          guest=True, visit_id=access["visit_id"])
    return _open_stream(scope, _event_cursor(request), partial(streams.guest_frame, visit_id=access["visit_id"]),
                        limits.GUEST_STREAMS, principal.id)
```

`_event_cursor` and `_cursor_expired` stay as they are; `staff_events` (the JSON replay) is not touched.

- [ ] **Step 5: Add the guest route**

In `dinebridge/urls.py`, add after the `path("api/v1/service-requests", views.service_requests),` line:

```python
    path("api/v1/events/stream", views.guest_event_stream),
```

- [ ] **Step 6: Run**

Run: `uv run pytest tests/test_stream_routes.py -q`
Expected: `7 passed, 1 skipped` without `TEST_REDIS_URL`.

Run the Redis-backed test too (the port is the one Redis publishes on your machine; database 1 keeps the test's `FLUSHDB` away from development data in database 0):

```bash
TEST_REDIS_URL=redis://127.0.0.1:6379/1 uv run pytest tests/test_stream_routes.py tests/test_streams.py tests/test_limits.py -q
```

Expected: all pass, none skipped.

Run: `uv run pytest -q`
Expected: every test passes. In particular `tests/test_smoke_flow.py` still opens the staff stream and gets 200 with `text/event-stream`, and `tests/test_route_isolation.py` still counts 40 (the new route is a guest route).

- [ ] **Step 7: See it work**

With `docker compose up -d db redis`, in three terminals:

```bash
REDIS_URL=redis://127.0.0.1:6379/0 uv run python manage.py run_outbox
REDIS_URL=redis://127.0.0.1:6379/0 uv run uvicorn dinebridge.asgi:application --port 8000
cd frontend && npm run dev
```

Sign in at `http://127.0.0.1:5173/staff`, copy the `db_staff` cookie value from the browser's developer tools, and run (outlet ID from the address of any staff API call in the network tab):

```bash
curl -N --cookie "db_staff=PASTE" http://127.0.0.1:8000/api/v1/staff/outlets/OUTLET_ID/events/stream
```

Expected: `retry: 2000` at once; place an order from a second browser and a `data:` line with `"type":"order.placed"` appears within a second; `: heartbeat` every 15 seconds. Stop the worker: the next order appears within 15 seconds. Stop Redis (`docker compose stop redis`): the next order appears within 3 seconds, and the API log says `stream: live channel lost`. Start both again.

- [ ] **Step 8: Commit**

```bash
git add api/views.py dinebridge/urls.py tests/test_stream_routes.py pyproject.toml uv.lock requirements.txt
git commit -m "feat(streams): push staff stream; guest stream scoped to the guest's own visit"
```

---

### Task 5: Live ETA

**Files:**
- Create: `db/migrations/014_kitchen_pace.sql`, `api/eta.py`, `tests/test_eta.py`
- Modify: `api/services.py`, `api/staff.py`, `api/views.py`, `api/admin_views.py`, `api/serializers.py`, `api/catalog.py`

The formula, with its worked examples, is in section 4 of the spec. In one line: `expected_ready_at = max(now + ceil(units_through / parallelism) × unit_minutes, placed_at + item minimum)`, frozen at `ready_at` once nothing of the line is queued or preparing.

A note for the tests: inside one test everything runs in one transaction, so `now()` and every `placed_at` are the same instant. That makes the differences exact, and it means two orders must be told apart by moving one `placed_at` back.

- [ ] **Step 1: Write the failing tests**

`tests/test_eta.py`:

```python
"""Live ready-time estimates: the formula in api/eta.py and the places that expose it."""
import uuid
from datetime import datetime, timedelta, timezone

from django.test import Client

from api import eta, services, staff
from api.db import execute, one
from tests.factory import login, patch, scan_and_order, set_ctx

BILL = {"external_bill_ref": "B-1", "external_total_paise": 59800, "payment_method_label": "cash"}


def minutes(count):
    return timedelta(minutes=count)


def line_of(order):
    return uuid.UUID(order["lines"][0]["id"])


def placed_at(order):
    return one("SELECT placed_at FROM orders WHERE id = %s", [order["id"]])["placed_at"]


def set_pace(restaurant, parallelism, unit_minutes):
    execute("UPDATE outlet SET kitchen_parallelism = %s, avg_unit_minutes = %s WHERE id = %s",
            [parallelism, unit_minutes, restaurant.outlet_id])


def two_orders(restaurant):
    """Two orders of two units each at one table; the first was placed five minutes earlier."""
    first = scan_and_order(Client(), restaurant, key="first-order-key")
    second = scan_and_order(Client(), restaurant, key="second-order-key")
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    execute("UPDATE orders SET placed_at = placed_at - interval '5 minutes' WHERE id = %s", [first["id"]])
    return first, second


def test_default_pace_is_three_at_once_and_eight_minutes(alpha):
    order = scan_and_order(Client(), alpha)  # two units, alone in the queue: ceil(2 / 3) * 8
    set_ctx(alpha.tenant_id)
    assert eta.line_estimates(alpha.outlet_id)[line_of(order)] - placed_at(order) == minutes(8)


def test_units_ahead_in_the_queue_push_the_estimate_later(alpha):
    first, second = two_orders(alpha)
    set_pace(alpha, 1, 10)
    estimates = eta.line_estimates(alpha.outlet_id)
    now = placed_at(second)
    assert estimates[line_of(first)] - now == minutes(20)   # 2 units through
    assert estimates[line_of(second)] - now == minutes(40)  # 4 units through


def test_never_earlier_than_the_items_own_minimum(alpha):
    set_ctx(alpha.tenant_id)
    execute("UPDATE outlet_offering SET estimate_min_minutes = 25 WHERE id = %s", [alpha.offering_id])
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id)
    assert eta.line_estimates(alpha.outlet_id)[line_of(order)] - placed_at(order) == minutes(25)


def test_frozen_once_ready_and_no_longer_counted_as_load(alpha):
    first, second = two_orders(alpha)
    set_pace(alpha, 1, 10)
    staff.progress_line(line_of(first), alpha.owner_id, "PREPARING", 2, 1, "")
    # Units being prepared still count.
    assert eta.line_estimates(alpha.outlet_id)[line_of(second)] - placed_at(second) == minutes(40)
    staff.progress_line(line_of(first), alpha.owner_id, "READY", 2, 2, "")
    estimates = eta.line_estimates(alpha.outlet_id)
    ready_at = one("SELECT ready_at FROM order_line WHERE id = %s", [line_of(first)])["ready_at"]
    assert ready_at is not None and estimates[line_of(first)] == ready_at
    assert estimates[line_of(second)] - placed_at(second) == minutes(20)
    staff.progress_line(line_of(first), alpha.owner_id, "SERVED", 2, 3, "")
    assert eta.line_estimates(alpha.outlet_id)[line_of(first)] == ready_at


def test_a_line_cancelled_before_it_was_ready_has_no_estimate(alpha):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(line_of(order), alpha.owner_id, "CANCELLED", 2, 1, "Out of stock", from_state="QUEUED")
    assert eta.line_estimates(alpha.outlet_id)[line_of(order)] is None
    assert services.order_snapshot(order["id"])["expected_ready_at"] is None


def test_order_estimate_is_the_latest_known_line():
    one_pm = datetime(2026, 11, 30, 13, 0, tzinfo=timezone.utc)
    assert eta.order_estimate([one_pm, None, one_pm + minutes(5)]) == one_pm + minutes(5)
    assert eta.order_estimate([None, None]) is None
    assert eta.order_estimate([]) is None


def test_snapshots_and_the_kitchen_queue_carry_the_estimate(client, alpha):
    guest = Client()
    order = scan_and_order(guest, alpha)
    assert order["expected_ready_at"] is not None
    listed = guest.get("/api/v1/orders").json()["orders"][0]
    assert listed["expected_ready_at"] == order["expected_ready_at"]
    assert listed["lines"][0]["expected_ready_at"] == order["expected_ready_at"]
    assert "ready_at" not in listed["lines"][0]
    assert guest.get(f"/api/v1/orders/{order['id']}").json()["expected_ready_at"] == order["expected_ready_at"]
    login(client, alpha.owner_email)
    queue = client.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/queue").json()["lines"]
    assert queue[0]["expected_ready_at"] == order["expected_ready_at"]
    detail = client.get(f"/api/v1/staff/visits/{order['visit_id']}/orders").json()["orders"][0]
    assert detail["expected_ready_at"] == order["expected_ready_at"]


def test_a_closed_visit_keeps_the_recorded_ready_time(alpha):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(line_of(order), alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    staff.complete_billing(order["visit_id"], alpha.owner_id, BILL)
    assert line_of(order) not in eta.line_estimates(alpha.outlet_id)  # not in the queue any more
    ready_at = one("SELECT ready_at FROM order_line WHERE id = %s", [line_of(order)])["ready_at"]
    snapshot = services.order_snapshot(order["id"])
    assert snapshot["expected_ready_at"] == ready_at
    assert snapshot["lines"][0]["expected_ready_at"] == ready_at


def test_managers_set_the_kitchen_pace_on_the_ordering_route(client, alpha):
    csrf = login(client, alpha.owner_email)
    path = f"/api/v1/staff/outlets/{alpha.outlet_id}/ordering"
    saved = patch(client, path, {"kitchen_parallelism": 2, "avg_unit_minutes": 12}, csrf)
    assert saved.status_code == 200, saved.content
    assert (saved.json()["kitchen_parallelism"], saved.json()["avg_unit_minutes"]) == (2, 12)
    config = client.get(f"/api/v1/outlets/{alpha.outlet_id}/config").json()
    assert (config["kitchen_parallelism"], config["avg_unit_minutes"]) == (2, 12)
    for bad in ({"kitchen_parallelism": 0}, {"kitchen_parallelism": 21},
                {"avg_unit_minutes": 0}, {"avg_unit_minutes": 121}):
        assert patch(client, path, bad, csrf).status_code == 400, bad
    cleared = patch(client, path, {"kitchen_parallelism": None, "avg_unit_minutes": None}, csrf)
    assert cleared.status_code == 200 and cleared.json()["kitchen_parallelism"] is None
    still_works = patch(client, path, {"ordering_enabled": True}, csrf)
    assert still_works.status_code == 200 and still_works.json()["ordering_enabled"] is True


def test_estimates_do_not_cross_tenants(alpha, beta):
    scan_and_order(Client(), alpha)
    set_ctx(beta.tenant_id, beta.owner_id)
    assert eta.line_estimates(alpha.outlet_id) == {}
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_eta.py -q`
Expected: collection error, `ImportError: cannot import name 'eta' from 'api'`.

- [ ] **Step 3: Write `db/migrations/014_kitchen_pace.sql`**

```sql
BEGIN;

-- Inputs of the live ready-time estimate (api/eta.py). NULL means "use the default there".
ALTER TABLE outlet
  ADD COLUMN kitchen_parallelism integer CHECK (kitchen_parallelism BETWEEN 1 AND 20),
  ADD COLUMN avg_unit_minutes integer CHECK (avg_unit_minutes BETWEEN 1 AND 120);

COMMENT ON COLUMN outlet.kitchen_parallelism IS 'Units the kitchen prepares at the same time';
COMMENT ON COLUMN outlet.avg_unit_minutes IS 'Minutes one unit takes once started';

INSERT INTO schema_migration(version) VALUES ('014_kitchen_pace');
COMMIT;
```

- [ ] **Step 4: Write `api/eta.py`**

```python
"""When will each order line be ready? One estimate from the outlet's current kitchen load.

expected_ready_at = max(now + ceil(units_through / parallelism) * unit_minutes,
                        placed_at + the item's own minimum estimate)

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
  SELECT ol.id AS line_id, o.placed_at, ol.ready_at,
         ol.estimate_min_minutes_snapshot AS floor_minutes,
         ol.queued_qty + ol.preparing_qty AS units,
         sum(ol.queued_qty + ol.preparing_qty)
           OVER (ORDER BY o.placed_at, o.id, ol.created_at, ol.id) AS units_through
  FROM order_line ol
  JOIN orders o ON o.id = ol.order_id
  JOIN dining_visit dv ON dv.id = o.visit_id
  WHERE o.outlet_id = %s AND dv.status IN ('OPEN', 'CHECKOUT')
)
SELECT q.line_id,
       CASE WHEN q.units = 0 THEN q.ready_at
            ELSE greatest(
              now() + make_interval(mins => (ceil(q.units_through::numeric / p.parallelism) * p.unit_minutes)::int),
              q.placed_at + make_interval(mins => q.floor_minutes))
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

- [ ] **Step 5: Add the estimate to `order_snapshot`**

In `api/services.py`, add `from api import eta` on the line before `from api.db import all_rows, execute, one`. Replace the whole function `order_snapshot` with:

```python
def order_snapshot(order_id, estimates=None):
    """estimates: eta.line_estimates(outlet_id), passed in by callers that return several orders."""
    order = one(
        """SELECT id, outlet_id, visit_id, browser_access_id, source, display_ref,
                  subtotal_paise, placed_at, seen_at FROM orders WHERE id = %s""",
        [order_id],
    )
    if not order:
        raise DomainError("ORDER_NOT_FOUND", "Order not found.", 404)
    lines = all_rows(
        """SELECT id, item_name_snapshot AS item_name, variant_name_snapshot AS variant_name,
                  dietary_type_snapshot AS dietary_type, allergens_snapshot AS allergens,
                  base_unit_paise, modifier_unit_paise, quantity, queued_qty, preparing_qty,
                  ready_qty, served_qty, cancelled_qty, notes,
                  estimate_min_minutes_snapshot AS estimate_min_minutes,
                  estimate_max_minutes_snapshot AS estimate_max_minutes, revision, ready_at
           FROM order_line WHERE order_id = %s ORDER BY created_at, id""",
        [order_id],
    )
    modifiers = all_rows(
        """SELECT lm.line_id, lm.group_name_snapshot AS group_name,
                  lm.option_name_snapshot AS option_name, lm.delta_paise_snapshot AS delta_paise
           FROM line_modifier lm JOIN order_line ol ON ol.id = lm.line_id
           WHERE ol.order_id = %s ORDER BY lm.id""",
        [order_id],
    )
    if estimates is None:
        estimates = eta.line_estimates(order["outlet_id"])
    by_line = {line["id"]: line for line in lines}
    for line in lines:
        line["modifiers"] = []
        # A line of a closed visit is no longer in the queue: its recorded ready time stands.
        line["expected_ready_at"] = estimates.get(line["id"], line.pop("ready_at"))
    for modifier in modifiers:
        by_line[modifier.pop("line_id")]["modifiers"].append(modifier)
    order.pop("browser_access_id")
    order["lines"] = lines
    order["expected_ready_at"] = eta.order_estimate(line["expected_ready_at"] for line in lines)
    return order
```

In `api/views.py`, add `eta` to the `from api import …` line (`from api import admin_views, catalog, eta, outbox, services, staff, streams`), and make the two routes that return several orders compute the estimates once.

In `orders`, replace

```python
        return Response({"orders": [services.order_snapshot(row["id"]) for row in owned]})
```

with

```python
        estimates = eta.line_estimates(access["outlet_id"])
        return Response({"orders": [services.order_snapshot(row["id"], estimates) for row in owned]})
```

In `staff_visit_orders`, replace

```python
    return Response({"visit_id": visit_id,
                     "orders": [services.order_snapshot(row["id"]) for row in orders_for_visit],
```

with

```python
    estimates = eta.line_estimates(target.outlet_id)
    return Response({"visit_id": visit_id,
                     "orders": [services.order_snapshot(row["id"], estimates) for row in orders_for_visit],
```

- [ ] **Step 6: Add the estimate to the kitchen queue**

In `api/staff.py`, add `from api import eta` as the second import line (after `from django.db import transaction` and its blank line, before `from api.db import all_rows, execute, one`). In `kitchen_queue`, replace the final `return lines` with:

```python
    estimates = eta.line_estimates(outlet_id)
    for row in lines:
        row["expected_ready_at"] = estimates.get(row["line_id"])
    return lines
```

- [ ] **Step 7: Make the pace editable and visible**

In `api/serializers.py`, add to `OutletOrderingInput` after its `delay_message` field:

```python
    kitchen_parallelism = serializers.IntegerField(min_value=1, max_value=20, allow_null=True, required=False)
    avg_unit_minutes = serializers.IntegerField(min_value=1, max_value=120, allow_null=True, required=False)
```

In `api/admin_views.py::outlet_ordering_update`, replace

```python
    fields = _changes(data, ("ordering_enabled", "delay_message"))
```

with

```python
    fields = _changes(data, ("ordering_enabled", "delay_message", "kitchen_parallelism", "avg_unit_minutes"))
```

and in the same function replace

```python
                         updated_at = now() WHERE id = %s RETURNING id, ordering_enabled,
                         delay_message, menu_version""",
```

with

```python
                         updated_at = now() WHERE id = %s RETURNING id, ordering_enabled,
                         delay_message, menu_version, kitchen_parallelism, avg_unit_minutes""",
```

In `api/catalog.py::outlet_config`, replace the line

```python
                  o.menu_version, o.active, t.active AS tenant_active, b.active AS brand_active,
```

with

```python
                  o.menu_version, o.active, t.active AS tenant_active, b.active AS brand_active,
                  o.kitchen_parallelism, o.avg_unit_minutes,
```

- [ ] **Step 8: Run**

Run: `uv run pytest tests/test_eta.py -q`
Expected: `10 passed`.

Run: `uv run pytest -q`
Expected: every test passes. If an existing test compares a whole order, queue line or outlet config for equality and now fails on the added keys, add the new keys to that test's expectation; do not remove the fields.

- [ ] **Step 9: Commit**

```bash
git add db/migrations/014_kitchen_pace.sql api/eta.py api/services.py api/staff.py api/views.py api/admin_views.py api/serializers.py api/catalog.py tests/test_eta.py
git commit -m "feat(eta): expected ready time from kitchen load, with per-outlet pace settings"
```

---
### Task 6: Staff portal — live refresh, kitchen alert, kitchen pace

There is no frontend test runner in this repository. Verification is `npm run build` (TypeScript is strict, with `noUnusedLocals`) plus the manual checks in Step 7. `StaffApp.tsx` has JSX lines several thousand characters long: every edit below names a short string that occurs exactly once in the file. Replace only that string. Do not reformat the line.

**Files:**
- Create: `frontend/src/useEventStream.ts`, `frontend/src/useKitchenAlert.ts`, `frontend/src/KitchenPace.tsx`
- Modify: `frontend/src/StaffApp.tsx`, `frontend/src/types.ts`

- [ ] **Step 1: Create `frontend/src/useEventStream.ts`**

```ts
import { useEffect, useRef, useState } from 'react'

// Events are signals: on any of them the screen refetches its snapshot. `stream.open` is sent by
// this hook on every (re)connect, so whatever was missed while disconnected is picked up too.
export type StreamEvent = { id: number; type: string; visit_id?: string | null; payload?: Record<string, unknown> }
export type StreamStatus = 'connecting' | 'live' | 'down'

const base = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')
// VITE_EVENT_STREAMS=0 keeps a deployment on polling (the Vercel proxy cannot hold a stream open).
const supported = import.meta.env.VITE_EVENT_STREAMS !== '0' && typeof EventSource !== 'undefined'

export function useEventStream(
  path: string | null,
  onEvent: (event: StreamEvent) => void,
  options: { restartKey?: string | number; pauseWhenHidden?: boolean } = {},
): StreamStatus {
  const { restartKey = 0, pauseWhenHidden = false } = options
  const [status, setStatus] = useState<StreamStatus>('down')
  const handler = useRef(onEvent)
  handler.current = onEvent

  useEffect(() => {
    if (!path || !supported) { setStatus('down'); return }
    let source: EventSource | null = null
    let timer = 0
    let failures = 0
    let lastId = 0
    let stopped = false

    const close = () => { window.clearTimeout(timer); source?.close(); source = null }
    const connect = () => {
      if (stopped || source || (pauseWhenHidden && document.hidden)) return
      setStatus('connecting')
      const stream = new EventSource(`${base}${path}`, { withCredentials: true })
      source = stream
      stream.onopen = () => { failures = 0; setStatus('live'); handler.current({ id: lastId, type: 'stream.open' }) }
      stream.onmessage = message => {
        let event: StreamEvent
        try { event = JSON.parse(message.data) as StreamEvent } catch { return }
        // Delivery is at-least-once: ignore anything not newer than the last event handled.
        if (typeof event.id !== 'number' || event.id <= lastId) return
        lastId = event.id
        handler.current(event)
      }
      stream.onerror = () => {
        // Still CONNECTING: the browser is retrying by itself and will send Last-Event-ID.
        if (stream.readyState !== EventSource.CLOSED) { setStatus('connecting'); return }
        // CLOSED: the server refused (signed out, too many tabs, unavailable). Retry slowly ourselves.
        close(); failures += 1; setStatus('down')
        timer = window.setTimeout(connect, Math.min(60000, 2000 * 2 ** Math.min(failures - 1, 5)))
      }
    }
    const onVisibility = () => {
      if (!pauseWhenHidden) return
      if (document.hidden) { close(); setStatus('down') } else connect()
    }
    document.addEventListener('visibilitychange', onVisibility)
    connect()
    return () => { stopped = true; close(); document.removeEventListener('visibilitychange', onVisibility) }
  }, [path, restartKey, pauseWhenHidden])

  return status
}
```

- [ ] **Step 2: Create `frontend/src/useKitchenAlert.ts`**

```ts
import { useCallback, useEffect, useRef, useState } from 'react'

const KEY = 'dinebridge:kitchen-muted'

function readMuted() {
  try { return localStorage.getItem(KEY) === '1' } catch { return false }
}

// A two-tone beep made with Web Audio, so there is no sound file to host.
export function useKitchenAlert() {
  const [muted, setMuted] = useState(readMuted)
  const mutedNow = useRef(muted)
  mutedNow.current = muted
  const audio = useRef<AudioContext | null>(null)

  useEffect(() => {
    // Browsers allow sound only after the person has tapped or typed on the page.
    const unlock = () => {
      if (!audio.current) {
        const Context = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
        if (!Context) return
        audio.current = new Context()
      }
      if (audio.current.state === 'suspended') void audio.current.resume()
    }
    window.addEventListener('pointerdown', unlock)
    window.addEventListener('keydown', unlock)
    return () => { window.removeEventListener('pointerdown', unlock); window.removeEventListener('keydown', unlock) }
  }, [])

  const play = useCallback(() => {
    const context = audio.current
    if (mutedNow.current || !context || context.state !== 'running') return
    const start = context.currentTime
    for (const [offset, frequency] of [[0, 880], [0.22, 1175]]) {
      const oscillator = context.createOscillator()
      const gain = context.createGain()
      oscillator.frequency.value = frequency
      gain.gain.setValueAtTime(0.0001, start + offset)
      gain.gain.exponentialRampToValueAtTime(0.35, start + offset + 0.02)
      gain.gain.exponentialRampToValueAtTime(0.0001, start + offset + 0.2)
      oscillator.connect(gain)
      gain.connect(context.destination)
      oscillator.start(start + offset)
      oscillator.stop(start + offset + 0.21)
    }
  }, [])

  const toggle = useCallback(() => {
    setMuted(current => {
      const next = !current
      try { localStorage.setItem(KEY, next ? '1' : '0') } catch { /* private browsing: not remembered */ }
      return next
    })
  }, [])

  return { muted, toggle, play }
}
```

- [ ] **Step 3: Create `frontend/src/KitchenPace.tsx`**

```tsx
import { useEffect, useState, type FormEvent } from 'react'

type Pace = { kitchen_parallelism: number | null; avg_unit_minutes: number | null }

// The two inputs of the ready-time estimate. Empty means "use the default" (3 at once, 8 minutes).
export default function KitchenPace({ parallelism, unitMinutes, busy, onSave }: {
  parallelism: number | null; unitMinutes: number | null; busy: boolean; onSave: (pace: Pace) => void
}) {
  const [stations, setStations] = useState('')
  const [minutes, setMinutes] = useState('')
  useEffect(() => {
    setStations(parallelism ? String(parallelism) : ''); setMinutes(unitMinutes ? String(unitMinutes) : '')
  }, [parallelism, unitMinutes])

  function submit(event: FormEvent) {
    event.preventDefault()
    onSave({ kitchen_parallelism: stations ? Number(stations) : null, avg_unit_minutes: minutes ? Number(minutes) : null })
  }

  return <form className="staff-form" onSubmit={submit}>
    <div className="setting-row"><span><strong>Kitchen pace</strong><small>Used to tell guests when their order should be ready.</small></span></div>
    <div className="staff-form-pair">
      <label>Dishes cooked at once<input type="number" min="1" max="20" placeholder="3" value={stations} onChange={event => setStations(event.target.value)} /></label>
      <label>Minutes per dish<input type="number" min="1" max="120" placeholder="8" value={minutes} onChange={event => setMinutes(event.target.value)} /></label>
    </div>
    <button className="staff-primary" disabled={busy}>Save kitchen pace</button>
  </form>
}
```

- [ ] **Step 4: Types**

In `frontend/src/types.ts`:

- In `interface Config`, add after `delay_message: string | null`:

```ts
  kitchen_parallelism?: number | null
  avg_unit_minutes?: number | null
```

- In `interface OrderLine`, add after `cancelled_qty: number`:

```ts
  expected_ready_at?: string | null
```

- In `interface Order`, add after `subtotal_paise: number`:

```ts
  expected_ready_at?: string | null
```

- [ ] **Step 5: Edit `frontend/src/StaffApp.tsx`**

Make these nine edits. Each "find" string occurs once.

1. Line 1. Find `import { useEffect, useState, type FormEvent } from 'react'` and replace with:

```tsx
import { useEffect, useRef, useState, type FormEvent } from 'react'
```

2. Line 3 (the `lucide-react` import). Find `ArrowRight, Bell, ChefHat,` and replace with `ArrowRight, Bell, BellOff, ChefHat,`.

3. After the line `import Account from './Account'` add:

```tsx
import KitchenPace from './KitchenPace'
import { useEventStream, type StreamEvent } from './useEventStream'
import { useKitchenAlert } from './useKitchenAlert'
```

4. The `QueueLine` type. Find `ready_qty: number; revision: number; modifiers:` and replace with `ready_qty: number; revision: number; expected_ready_at: string | null; modifiers:`.

5. Replace this whole effect:

```tsx
  useEffect(() => {
    if (!outletId || !user) return
    void refresh(outletId)
    const timer = window.setInterval(() => void refresh(outletId, true), 10000)
    return () => window.clearInterval(timer)
  }, [outletId, user?.id])
```

with:

```tsx
  const refreshTimer = useRef(0)
  const kitchenAlert = useKitchenAlert()
  const streamStatus = useEventStream(outletId && user ? `/api/v1/staff/outlets/${outletId}/events/stream` : null, onStreamEvent)
  useEffect(() => {
    if (!outletId || !user) return
    void refresh(outletId)
  }, [outletId, user?.id])
  useEffect(() => {
    if (!outletId || !user) return
    // With a live stream this is only a safety net; without one it is the old 10-second poll.
    const timer = window.setInterval(() => void refresh(outletId, true), streamStatus === 'live' ? 60000 : 10000)
    return () => window.clearInterval(timer)
  }, [outletId, user?.id, streamStatus])
```

These hooks sit above the component's early `return`s, as the old effect did. Keep them there.

6. Directly above the line `  async function action(work: () => Promise<unknown>, success: string, after?: () => Promise<void>) {` add:

```tsx
  function onStreamEvent(event: StreamEvent) {
    if (event.type === 'order.placed') kitchenAlert.play()
    // A burst of events (one order can emit several) becomes one refetch.
    window.clearTimeout(refreshTimer.current)
    refreshTimer.current = window.setTimeout(() => void refresh(outletId, true), 250)
  }
```

7. The kitchen panel header. Find `<span className="staff-muted">Updates every 10 seconds</span>` and replace with:

```tsx
<div className="staff-head-actions" style={{ alignItems: 'center' }}><span className="staff-muted">{streamStatus === 'live' ? 'Live' : 'Updates every 10 seconds'}</span><button onClick={kitchenAlert.toggle} aria-pressed={!kitchenAlert.muted} aria-label={kitchenAlert.muted ? 'Turn the new-order sound on' : 'Turn the new-order sound off'}>{kitchenAlert.muted ? <BellOff size={17} /> : <Bell size={17} />}</button></div>
```

8. The kitchen card header. Find `<span>Order {line.display_ref}</span>` and replace with:

```tsx
<span>Order {line.display_ref}{line.expected_ready_at && line.queued_qty + line.preparing_qty > 0 ? ` · due ${new Date(line.expected_ready_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}` : ''}</span>
```

9. The Ordering panel in Settings. Find `>Save</button></div></div></section>` and replace with:

```tsx
>Save</button></div></div><KitchenPace parallelism={config?.kitchen_parallelism ?? null} unitMinutes={config?.avg_unit_minutes ?? null} busy={busy} onSave={pace => void action(() => api.patch(`/api/v1/staff/outlets/${outletId}/ordering`, pace), 'Kitchen pace saved.')} /></section>
```

- [ ] **Step 6: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors. An "is declared but never read" error means one of the nine edits was skipped.

- [ ] **Step 7: Manual checks**

Start the stack as in Task 4 Step 7 (worker, API, `npm run dev`), sign in at `http://127.0.0.1:5173/staff` and open the browser's network tab.

1. One request to `…/events/stream` stays open (type `eventsource`); the 10-second burst of `tables`/`queue`/`service-requests` requests is gone and comes back once a minute. Kitchen shows "Live".
2. Place an order from a second browser window. The kitchen card appears in under a second and, after you have clicked anywhere in the portal once, a two-tone beep plays. The card shows "due h:mm".
3. Click the bell in the kitchen panel: it becomes a crossed bell, the next order is silent, and the choice survives a page reload.
4. Wait five minutes: the stream request ends and a new one starts by itself; the kitchen keeps updating.
5. Stop the API process: the kitchen label returns to "Updates every 10 seconds" and an error toast appears. Start it again: the label returns to "Live" without a reload.
6. Open a fifth tab of the portal in the same browser: it works by polling (its stream request shows 429); the first four stay live.
7. Settings → Kitchen pace: save 1 and 10. The next order's "due" time on the kitchen card is 10 minutes per unit from now. Clear both fields and save: the defaults apply again.
8. Stop the frontend and run `VITE_EVENT_STREAMS=0 npm run dev`: no stream request is made and the portal polls every 10 seconds as before this task.

- [ ] **Step 8: Commit**

```bash
git add frontend/src/useEventStream.ts frontend/src/useKitchenAlert.ts frontend/src/KitchenPace.tsx frontend/src/StaffApp.tsx frontend/src/types.ts
git commit -m "feat(staff): refresh on pushed events, new-order sound, kitchen pace setting"
```

---

### Task 7: Guest menu — live order updates and ready time

**Files:**
- Modify: `frontend/src/App.tsx`

Same rule as Task 6: each "find" string occurs once; replace only that string.

- [ ] **Step 1: Edit `frontend/src/App.tsx`**

1. After the line `import { api, ApiError } from './api'` add:

```tsx
import { useEventStream, type StreamEvent } from './useEventStream'
```

2. Directly above `function Intro({ name, onClose }: { name: string; onClose: () => void }) {` add:

```tsx
function readyLabel(order: Order) {
  // Only while something is still being made; a finished order keeps its normal heading.
  if (!order.expected_ready_at || order.lines.every(line => line.queued_qty + line.preparing_qty === 0)) return ''
  return `Ready around ${new Date(order.expected_ready_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`
}

```

3. Replace this whole effect:

```tsx
  useEffect(() => {
    if (activeTab !== 'orders' || demo || !hasAccess) return
    refreshOrders()
    const timer = window.setInterval(refreshOrders, 15000)
    return () => window.clearInterval(timer)
  }, [activeTab, hasAccess])
```

with:

```tsx
  // restartKey: a browser that had not ordered is bound to no visit, so its stream carries only
  // menu changes. Reopening after the first order makes the server read the visit again.
  const streamStatus = useEventStream(hasAccess && !demo ? '/api/v1/events/stream' : null, onStreamEvent, { restartKey: orders.length ? 1 : 0, pauseWhenHidden: true })
  useEffect(() => {
    if (activeTab !== 'orders' || demo || !hasAccess) return
    refreshOrders()
    const timer = window.setInterval(refreshOrders, streamStatus === 'live' ? 60000 : 15000)
    return () => window.clearInterval(timer)
  }, [activeTab, hasAccess, streamStatus])
```

4. Directly above the line `  function addItem(item: MenuItem, variant: Variant, optionIds: string[], notes: string, quantity: number) {` add:

```tsx
  function onStreamEvent(event: StreamEvent) {
    if (event.type === 'menu.changed') { api.menu(outletId).then(setMenu).catch(() => {}); return }
    if (activeTab === 'orders' || orders.length) void refreshOrders()
  }
```

5. The order card heading. Find `<h3>Made with care</h3>` and replace with:

```tsx
<h3>{readyLabel(order) || 'Made with care'}</h3>
```

6. Find `Check back here for updates.` and replace with `This page updates on its own.`

Leave the 30-second menu refresh effect as it is; it is the fallback when the stream is down.

- [ ] **Step 2: Build**

Run: `cd frontend && npm run build`
Expected: completes with no TypeScript errors.

- [ ] **Step 3: Manual checks**

With the stack from Task 6 Step 7 running, scan a table QR in a second browser (or open the `/q/…` link from the staff portal's QR dialog).

1. Before ordering: one `events/stream` request is open. In the staff portal, edit a dish name under Menu: the guest's menu shows the new name within a second or two, without waiting for the 30-second refresh.
2. Place an order. The stream request is replaced by a new one. The Orders tab shows "Ready around h:mm".
3. In the staff kitchen screen press Start, then Mark ready: the guest's status changes to "Being prepared" and then "Ready soon" within a second each time, and the heading returns to "Made with care" once everything is ready.
4. In the stream's response in the network tab, every `data:` line contains only `id` and `type`.
5. Order from a second table in a third browser: the first guest's stream shows no line for it.
6. Switch the guest's tab to the background: the stream request ends. Switch back: a new one opens and the orders refresh at once.
7. Complete billing for the table in the staff portal: the guest's next stream attempt is refused (401) and the page shows its existing "scan again" error on the Orders tab.
8. Open `http://127.0.0.1:5173/demo`: no stream request is made.

- [ ] **Step 4: Commit**

```bash
git add frontend/src/App.tsx
git commit -m "feat(guest): live order status and expected ready time"
```

---
### Task 8: Media storage behind an interface

**Files:**
- Create: `api/storage.py`, `api/management/commands/copy_media_to_bucket.py`, `tests/test_storage.py`
- Modify: `api/media_views.py`, `api/catalog.py`, `dinebridge/settings.py`, `pyproject.toml`, `uv.lock`, `requirements.txt`

S3 is tested with a small fake client object passed into `S3Storage`; no network and no extra test dependency. A real bucket is checked by hand in Step 9.

- [ ] **Step 1: Add boto3**

```bash
uv add "boto3>=1.35,<2"
uv export --no-hashes --format requirements-txt -o requirements.txt
```

- [ ] **Step 2: Write the failing tests**

`tests/test_storage.py`:

```python
"""Photo storage: local disk, an S3-compatible bucket (faked), the upload route, the copy command."""
import io
from unittest.mock import patch as mock_patch

import pytest
from botocore.exceptions import ClientError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from PIL import Image

from api import catalog, storage
from api.db import execute, one
from tests.factory import login, set_ctx

S3 = {"MEDIA_STORAGE": "s3", "S3_BUCKET": "photos", "MEDIA_PUBLIC_BASE_URL": "https://cdn.example.test"}
CACHE = "public, max-age=31536000, immutable"


class FakeS3:
    """The three boto3 client calls S3Storage makes."""

    def __init__(self, fail=False):
        self.objects, self.fail = {}, fail

    def put_object(self, **kwargs):
        if self.fail:
            raise ClientError({"Error": {"Code": "500", "Message": "boom"}}, "PutObject")
        self.objects[kwargs["Key"]] = kwargs

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
        return {}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)


def fake_bucket(fake):
    return mock_patch("api.storage._s3_client", return_value=fake)


def png():
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), "tomato").save(buffer, format="PNG")
    return SimpleUploadedFile("dish.png", buffer.getvalue(), content_type="image/png")


def test_local_storage_round_trip(tmp_path):
    with override_settings(MEDIA_ROOT=tmp_path):
        local = storage.LocalStorage()
        local.save("uploaded/t/a.webp", b"abc", "image/webp")
        assert (tmp_path / "uploaded/t/a.webp").read_bytes() == b"abc"
        assert local.exists("uploaded/t/a.webp") and not local.exists("uploaded/t/b.webp")
        assert local.url("uploaded/t/a b.webp") == "/uploads/uploaded/t/a%20b.webp"
        with pytest.raises(storage.StorageError):
            local.save("uploaded/t/a.webp", b"again", "image/webp")  # never overwrites
        local.delete("uploaded/t/a.webp")
        local.delete("uploaded/t/a.webp")  # deleting what is not there is not an error
        assert not local.exists("uploaded/t/a.webp")


def test_s3_storage_puts_cacheable_objects_and_builds_public_urls():
    fake = FakeS3()
    bucket = storage.S3Storage("photos", "https://cdn.example.test", fake)
    bucket.save("uploaded/t/a.webp", b"abc", "image/webp")
    assert fake.objects["uploaded/t/a.webp"] == {
        "Bucket": "photos", "Key": "uploaded/t/a.webp", "Body": b"abc",
        "ContentType": "image/webp", "CacheControl": CACHE}
    assert bucket.exists("uploaded/t/a.webp") and not bucket.exists("uploaded/t/missing.webp")
    assert bucket.url("uploaded/t/a b.webp") == "https://cdn.example.test/uploaded/t/a%20b.webp"
    bucket.delete("uploaded/t/a.webp")
    assert not bucket.exists("uploaded/t/a.webp")
    with pytest.raises(storage.StorageError):
        storage.S3Storage("photos", "https://cdn.example.test", FakeS3(fail=True)).save("k", b"x", "image/webp")


def test_storage_and_asset_urls_follow_the_setting():
    assert isinstance(storage.get_storage(), storage.LocalStorage)
    assert catalog._asset_url("uploaded/t/a.webp") == "/uploads/uploaded/t/a.webp"
    with override_settings(**S3), fake_bucket(FakeS3()):
        chosen = storage.get_storage()
        assert isinstance(chosen, storage.S3Storage) and chosen.bucket == "photos"
        assert catalog._asset_url("uploaded/t/a.webp") == "https://cdn.example.test/uploaded/t/a.webp"
    # Keys that were never uploads keep using ASSET_BASE_URL.
    with override_settings(ASSET_BASE_URL="https://assets.example.test"):
        assert catalog._asset_url("seed/logo.png") == "https://assets.example.test/seed/logo.png"
    assert catalog._asset_url(None) is None


def test_an_upload_goes_to_the_bucket_when_configured(client, alpha):
    csrf = login(client, alpha.owner_email)
    fake = FakeS3()
    with override_settings(**S3), fake_bucket(fake):
        response = client.post(f"/api/v1/staff/items/{alpha.item_id}/images", {"images": png()},
                               HTTP_X_CSRFTOKEN=csrf)
    assert response.status_code == 201, response.content
    (key,) = fake.objects
    assert key.startswith(f"uploaded/{alpha.tenant_id}/") and key.endswith(".webp")
    assert fake.objects[key]["ContentType"] == "image/webp"
    assert response.json()["images"][0]["url"] == f"https://cdn.example.test/{key}"


def test_a_storage_failure_is_a_503_and_leaves_no_rows(client, alpha):
    csrf = login(client, alpha.owner_email)
    with override_settings(**S3), fake_bucket(FakeS3(fail=True)):
        response = client.post(f"/api/v1/staff/items/{alpha.item_id}/images", {"images": png()},
                               HTTP_X_CSRFTOKEN=csrf)
    assert response.status_code == 503 and response.json()["code"] == "PHOTO_STORAGE_UNAVAILABLE"
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM media_asset")["n"] == 0


def test_copy_media_to_bucket_copies_once_and_reports_what_is_missing(alpha, tmp_path):
    # In production the command runs as the owner and sees every tenant. Here it runs on the test
    # connection, so it sees the tenant in the context.
    present, lost = f"uploaded/{alpha.tenant_id}/photo.webp", f"uploaded/{alpha.tenant_id}/lost.webp"
    set_ctx(alpha.tenant_id)
    for key in (present, lost, "seed/logo.webp"):
        execute("""INSERT INTO media_asset(tenant_id, storage_key, mime_type, size_bytes, status)
                   VALUES (%s, %s, 'image/webp', 3, 'READY')""", [alpha.tenant_id, key])
    (tmp_path / present).parent.mkdir(parents=True)
    (tmp_path / present).write_bytes(b"abc")
    fake = FakeS3()
    overrides = {"MEDIA_ROOT": tmp_path, "S3_BUCKET": "photos", "MEDIA_PUBLIC_BASE_URL": "https://cdn.example.test"}
    with override_settings(**overrides), fake_bucket(fake):
        dry = io.StringIO()
        with pytest.raises(CommandError):
            call_command("copy_media_to_bucket", "--dry-run", stdout=dry, stderr=io.StringIO())
        assert fake.objects == {} and "1 would be copied" in dry.getvalue()

        with pytest.raises(CommandError):  # one key is in neither place
            call_command("copy_media_to_bucket", stdout=io.StringIO(), stderr=io.StringIO())
        assert list(fake.objects) == [present] and fake.objects[present]["Body"] == b"abc"

        execute("DELETE FROM media_asset WHERE storage_key = %s", [lost])
        again = io.StringIO()
        call_command("copy_media_to_bucket", stdout=again)
        assert "1 photos: 0 copied, 1 already in the bucket, 0 missing" in again.getvalue()

    with override_settings(S3_BUCKET=""), pytest.raises(CommandError):
        call_command("copy_media_to_bucket")
```

- [ ] **Step 3: Run to confirm failure**

Run: `uv run pytest tests/test_storage.py -q`
Expected: collection error, `ImportError: cannot import name 'storage' from 'api'`.

- [ ] **Step 4: Settings**

In `dinebridge/settings.py`, add after the `MEDIA_ROOT = …` line:

```python
# Where uploaded menu photos go: "local" (MEDIA_ROOT) or "s3" (any S3-compatible bucket).
MEDIA_STORAGE = os.environ.get("MEDIA_STORAGE") or "local"
S3_BUCKET = os.environ.get("S3_BUCKET", "")
S3_REGION = os.environ.get("S3_REGION", "")
S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL", "")
# Empty: boto3's default chain (for example an EC2 instance role).
S3_ACCESS_KEY_ID = os.environ.get("S3_ACCESS_KEY_ID", "")
S3_SECRET_ACCESS_KEY = os.environ.get("S3_SECRET_ACCESS_KEY", "")
# Public URL prefix of the bucket or its CDN; photos are read from there, never through the API.
MEDIA_PUBLIC_BASE_URL = os.environ.get("MEDIA_PUBLIC_BASE_URL", "").rstrip("/")
if MEDIA_STORAGE not in ("local", "s3"):
    raise ImproperlyConfigured("MEDIA_STORAGE must be 'local' or 's3'")
if MEDIA_STORAGE == "s3" and not (S3_BUCKET and MEDIA_PUBLIC_BASE_URL):
    raise ImproperlyConfigured("MEDIA_STORAGE=s3 needs S3_BUCKET and MEDIA_PUBLIC_BASE_URL")
```

- [ ] **Step 5: Write `api/storage.py`**

```python
"""Where uploaded menu photos live. MEDIA_STORAGE selects local disk or an S3-compatible bucket.

Both classes offer save(key, content, content_type), delete(key), exists(key) and url(key),
and raise StorageError when the store cannot be reached.
"""
from functools import lru_cache
from urllib.parse import quote

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings


class StorageError(Exception):
    """The file could not be stored, checked or removed."""


class LocalStorage:
    """Files under MEDIA_ROOT, served at /uploads/ (Caddy in production, Django in DEBUG)."""

    def save(self, key, content, content_type):
        path = settings.MEDIA_ROOT / key
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as file:
                file.write(content)
        except OSError as exc:
            raise StorageError(str(exc)) from exc

    def delete(self, key):
        try:
            (settings.MEDIA_ROOT / key).unlink(missing_ok=True)
        except OSError as exc:
            raise StorageError(str(exc)) from exc

    def exists(self, key):
        return (settings.MEDIA_ROOT / key).is_file()

    def url(self, key):
        return f"/uploads/{quote(key, safe='/')}"


class S3Storage:
    """Objects in one bucket, read publicly through public_base_url (the bucket or a CDN)."""

    def __init__(self, bucket, public_base_url, client):
        self.bucket, self.public_base_url, self.client = bucket, public_base_url.rstrip("/"), client

    def save(self, key, content, content_type):
        try:
            # Keys contain a random name and are never rewritten, so browsers may cache for good.
            self.client.put_object(Bucket=self.bucket, Key=key, Body=content, ContentType=content_type,
                                   CacheControl="public, max-age=31536000, immutable")
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(str(exc)) from exc

    def delete(self, key):
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageError(str(exc)) from exc

    def exists(self, key):
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return False
            raise StorageError(str(exc)) from exc
        except BotoCoreError as exc:
            raise StorageError(str(exc)) from exc
        return True

    def url(self, key):
        return f"{self.public_base_url}/{quote(key, safe='/')}"


@lru_cache(maxsize=1)
def _s3_client():
    import boto3
    from botocore.config import Config

    # Uploads happen inside a request that holds a row lock: fail fast instead of hanging.
    return boto3.client(
        "s3",
        region_name=settings.S3_REGION or None,
        endpoint_url=settings.S3_ENDPOINT_URL or None,
        aws_access_key_id=settings.S3_ACCESS_KEY_ID or None,
        aws_secret_access_key=settings.S3_SECRET_ACCESS_KEY or None,
        config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 2}),
    )


def s3_storage():
    return S3Storage(settings.S3_BUCKET, settings.MEDIA_PUBLIC_BASE_URL, _s3_client())


def get_storage():
    return s3_storage() if settings.MEDIA_STORAGE == "s3" else LocalStorage()
```

- [ ] **Step 6: Use it in `api/catalog.py` and `api/media_views.py`**

In `api/catalog.py`, add `from api.storage import get_storage` after `from api.errors import DomainError`, and replace `_asset_url` with:

```python
def _asset_url(key):
    if key and key.startswith("uploaded/"):
        return get_storage().url(key)
    base = getattr(settings, "ASSET_BASE_URL", "")
    return f"{base.rstrip('/')}/{quote(key, safe='/')}" if base and key else None
```

In `api/media_views.py`:

- Replace everything above `MAX_UPLOAD_BYTES = 12 * 1024 * 1024` (the docstring, the imports and the `register_heif_opener` call) with:

```python
"""Tenant-scoped menu photos, kept in the configured storage (api/storage.py)."""

import io
import logging
import uuid
from contextlib import suppress

from django.db import transaction
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener
from rest_framework.response import Response

from api.admin_views import _brand_event
from api.catalog import _asset_url
from api.db import all_rows, one
from api.errors import DomainError
from api.security import limits
from api.security.policy import MANAGERS, staff_route
from api.storage import StorageError, get_storage


register_heif_opener(thumbnails=False)
logger = logging.getLogger(__name__)

```

  (`Path` and `settings` are no longer used in this module.)

- In `item_images`, replace everything from the line `    created_paths: list[Path] = []` down to and including the `finally:` block (the lines ending with `path.unlink(missing_ok=True)`) with:

```python
    storage = get_storage()
    created_keys: list[str] = []
    committed = False
    try:
        with transaction.atomic():
            one("SELECT id FROM menu_item WHERE id = %s FOR UPDATE", [item_id])
            count = one("SELECT count(*) AS n, coalesce(max(display_order), -1) AS last_order "
                        "FROM menu_item_image WHERE item_id = %s AND active", [item_id])
            if count["n"] + len(prepared) > MAX_IMAGES_PER_ITEM:
                raise DomainError("IMAGE_LIMIT", "A dish can have up to 10 photos.", 422)
            for offset, (content, width, height) in enumerate(prepared, start=1):
                key = f"uploaded/{item['tenant_id']}/{uuid.uuid4().hex}.webp"
                try:
                    storage.save(key, content, "image/webp")
                except StorageError:
                    logger.exception("Photo storage failed")
                    raise DomainError("PHOTO_STORAGE_UNAVAILABLE", "Photo storage is unavailable. Try again shortly.", 503)
                created_keys.append(key)
                asset = one(
                    """INSERT INTO media_asset(tenant_id, storage_key, mime_type, width_px, height_px,
                                               size_bytes, alt_text, status)
                       VALUES (%s, %s, 'image/webp', %s, %s, %s, %s, 'READY') RETURNING id""",
                    [item["tenant_id"], key, width, height, len(content), item["name"]],
                )
                one(
                    """INSERT INTO menu_item_image(tenant_id, brand_id, item_id, asset_id, display_order)
                       VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                    [item["tenant_id"], item["brand_id"], item_id, asset["id"], count["last_order"] + offset],
                )
            _brand_event({"id": item["brand_id"], "tenant_id": item["tenant_id"]}, principal.id,
                         "catalogue.images_added", "menu_item", item_id)
        committed = True
    finally:
        if not committed:
            # The rows rolled back; do not leave their files behind.
            for key in created_keys:
                with suppress(StorageError):
                    storage.delete(key)
```

  The line `prepared = [_prepare(upload) for upload in uploads]` above it and the final `return Response({"images": _images(item_id)}, status=201)` below it stay.

- [ ] **Step 7: Write `api/management/commands/copy_media_to_bucket.py`**

```python
"""Copy locally stored menu photos to the S3 bucket. Run once, before MEDIA_STORAGE becomes s3."""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from api.db import all_rows
from api.storage import LocalStorage, s3_storage


class Command(BaseCommand):
    help = "Copy uploaded photos from MEDIA_ROOT to the S3 bucket (safe to run again)"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report what would be copied")

    def handle(self, *args, **options):
        if not settings.S3_BUCKET:
            raise CommandError("Set S3_BUCKET (and credentials) first.")
        local, bucket = LocalStorage(), s3_storage()
        rows = all_rows("""SELECT DISTINCT storage_key, mime_type FROM media_asset
                           WHERE starts_with(storage_key, 'uploaded/') ORDER BY storage_key""")
        copied = present = missing = 0
        for row in rows:
            key = row["storage_key"]
            if bucket.exists(key):
                present += 1
            elif not local.exists(key):
                missing += 1
                self.stderr.write(f"in neither place: {key}")
            else:
                if not options["dry_run"]:
                    bucket.save(key, (settings.MEDIA_ROOT / key).read_bytes(), row["mime_type"])
                copied += 1
        verb = "would be copied" if options["dry_run"] else "copied"
        self.stdout.write(f"{len(rows)} photos: {copied} {verb}, {present} already in the bucket, {missing} missing")
        if missing:
            raise CommandError(f"{missing} photos are in the database but in neither place.")
```

- [ ] **Step 8: Run**

Run: `uv run pytest tests/test_storage.py -q`
Expected: `6 passed`.

Run: `uv run pytest -q`
Expected: every test passes. `tests/test_smoke_flow.py` still uploads to a temporary `MEDIA_ROOT` and reads `/uploads/…` URLs: local storage behaves as before.

- [ ] **Step 9: Check a real bucket (manual, needs credentials)**

Create a bucket with public read (or a CDN in front of it) at your provider. Then, with the variables exported in the shell rather than written to a file:

```bash
export MEDIA_STORAGE=s3 S3_BUCKET=your-bucket S3_REGION=your-region MEDIA_PUBLIC_BASE_URL=https://your-public-prefix
export S3_ACCESS_KEY_ID=… S3_SECRET_ACCESS_KEY=…      # and S3_ENDPOINT_URL for a non-AWS provider
uv run python manage.py copy_media_to_bucket --dry-run
uv run python manage.py copy_media_to_bucket
uv run uvicorn dinebridge.asgi:application --port 8000
```

Expected: the command reports the photos copied; in the staff portal an existing photo and a newly uploaded one both load, and their address starts with `MEDIA_PUBLIC_BASE_URL`. If you have no bucket yet, skip this step and note it as open in the pull request; Task 12's upgrade procedure repeats it on the server.

- [ ] **Step 10: Commit**

```bash
git add api/storage.py api/management/commands/copy_media_to_bucket.py api/media_views.py api/catalog.py dinebridge/settings.py tests/test_storage.py pyproject.toml uv.lock requirements.txt
git commit -m "feat(media): storage interface with local and S3 backends; copy_media_to_bucket"
```

---

### Task 9: Structured logs, request IDs and optional Sentry

**Files:**
- Create: `api/logs.py`, `tests/test_logs.py`
- Modify: `dinebridge/settings.py`, `api/security/context.py`, `pyproject.toml`, `uv.lock`, `requirements.txt`

The rule this task enforces: **no log line contains a table token.** `/q/{token}` is the permanent secret of a table. Our access line records the route pattern (`q/<str:token>`) instead of the path. Django itself logs `Not Found: /q/…`, `Too Many Requests: /q/…` and `Internal Server Error: /q/…` with the real path for every response of 400 or above (`django.request`), so both formatters also replace whatever follows `/q/` with `[redacted]` in every line they write.

- [ ] **Step 1: Add the Sentry SDK**

```bash
uv add "sentry-sdk>=2,<3"
uv export --no-hashes --format requirements-txt -o requirements.txt
```

- [ ] **Step 2: Write the failing tests**

`tests/test_logs.py`:

```python
"""Structured logs, request ids, and what must never be logged."""
import json
import logging
import sys

from api import logs
from tests.factory import login


def access_records(caplog):
    return [record for record in caplog.records if record.name == "dinebridge.access"]


def test_json_formatter_writes_one_object_with_context_and_extras():
    record = logging.LogRecord("api.test", logging.WARNING, __file__, 1, "hello %s", ("there",), None)
    record.order_id = "o-1"
    token = logs._context.set({"request_id": "req-12345678"})
    try:
        logs.bind(tenant_id="t-1", staff_id=None)
        line = logs.JsonFormatter().format(record)
    finally:
        logs._context.reset(token)
    entry = json.loads(line)
    assert "\n" not in line
    assert (entry["level"], entry["logger"], entry["msg"]) == ("WARNING", "api.test", "hello there")
    assert (entry["request_id"], entry["tenant_id"], entry["order_id"]) == ("req-12345678", "t-1", "o-1")
    assert "staff_id" not in entry and entry["ts"].endswith("+00:00")


def test_json_formatter_includes_the_traceback():
    try:
        raise ValueError("broken")
    except ValueError:
        record = logging.LogRecord("api.test", logging.ERROR, __file__, 1, "failed", (), sys.exc_info())
    entry = json.loads(logs.JsonFormatter().format(record))
    assert "ValueError: broken" in entry["exc"]


def test_bind_outside_a_request_does_nothing():
    logs.bind(tenant_id="t-1")
    assert logs._context.get() is None


def test_every_response_carries_a_request_id(client):
    generated = client.get("/healthz")["X-Request-ID"]
    assert len(generated) == 32 and int(generated, 16) >= 0
    assert client.get("/healthz", HTTP_X_REQUEST_ID="trace-abc-12345")["X-Request-ID"] == "trace-abc-12345"
    replaced = client.get("/healthz", HTTP_X_REQUEST_ID="bad id with spaces!")["X-Request-ID"]
    assert replaced != "bad id with spaces!" and len(replaced) == 32


def test_the_access_line_names_the_route_and_never_the_qr_token(client, alpha, caplog):
    caplog.set_level(logging.INFO, logger="dinebridge.access")
    caplog.clear()
    assert client.get(f"/q/{alpha.qr_raw}").status_code == 302
    (record,) = access_records(caplog)
    assert (record.method, record.route, record.status) == ("GET", "q/<str:token>", 302)
    assert record.tenant_id == str(alpha.tenant_id) and len(record.request_id) == 32
    assert record.duration_ms >= 0
    assert alpha.qr_raw not in json.dumps(record.__dict__, default=str)
    assert alpha.qr_raw not in logs.JsonFormatter().format(record)


def test_the_access_line_carries_the_staff_member(client, alpha, caplog):
    login(client, alpha.owner_email)
    caplog.set_level(logging.INFO, logger="dinebridge.access")
    caplog.clear()  # the sign-in requests were logged too
    assert client.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tables").status_code == 200
    (record,) = access_records(caplog)
    assert record.route == "api/v1/staff/outlets/<uuid:outlet_id>/tables"
    assert (record.tenant_id, record.staff_id) == (str(alpha.tenant_id), str(alpha.owner_id))


def test_health_checks_are_quiet_and_unknown_paths_are_not_recorded(client, caplog):
    caplog.set_level(logging.INFO, logger="dinebridge.access")
    caplog.clear()
    client.get("/healthz")
    assert access_records(caplog) == []
    assert client.get("/no-such/secret-looking-path").status_code == 404
    (record,) = access_records(caplog)
    assert (record.route, record.status) == ("unmatched", 404)
    assert "secret-looking-path" not in json.dumps(record.__dict__, default=str)


def test_formatters_redact_the_token_in_djangos_own_request_warnings(client, caplog):
    """Django logs "Not Found: <path>" for every 4xx and 5xx response, with the real path."""
    token = "t0ken" * 8
    caplog.set_level(logging.WARNING, logger="django.request")
    caplog.clear()
    assert client.get(f"/q/{token}").status_code == 404
    warnings = [record for record in caplog.records if record.name == "django.request"]
    assert warnings and token in warnings[0].getMessage()  # the raw record does hold the path
    for record in caplog.records:
        assert token not in logs.JsonFormatter().format(record)
        assert token not in logs.TextFormatter("%(levelname)s %(name)s %(message)s").format(record)
    as_json = logs.JsonFormatter().format(warnings[0])
    assert "/q/[redacted]" in as_json and json.loads(as_json)["level"] == "WARNING"  # still valid JSON
    assert token in logging.Formatter("%(message)s").format(warnings[0])  # a plain formatter would leak it


def test_sentry_events_are_scrubbed():
    event = {"request": {
        "url": "https://example.test/q/TABLE-SECRET-TOKEN?x=1",
        "query_string": "x=1", "cookies": {"db_staff": "session"}, "data": {"password": "pw"},
        "headers": {"Cookie": "db_staff=session", "X-CSRFToken": "csrf", "Authorization": "Bearer x",
                    "Idempotency-Key": "key", "User-Agent": "Safari"},
    }}
    event["logentry"] = {"message": "%s: %s", "params": ["Not Found", "/q/TABLE-SECRET-TOKEN"],
                         "formatted": "Not Found: /q/TABLE-SECRET-TOKEN"}
    event["breadcrumbs"] = {"values": [{"message": "Too Many Requests: /q/TABLE-SECRET-TOKEN"}, {"category": "query"}]}
    scrubbed = logs.scrub_event(event, {})
    assert scrubbed["request"] == {"url": "https://example.test/q/[redacted]?x=1",
                                   "headers": {"User-Agent": "Safari"}}
    assert "TABLE-SECRET-TOKEN" not in json.dumps(scrubbed)
    assert scrubbed["logentry"]["params"] == ["Not Found", "/q/[redacted]"]
    assert logs.scrub_event({"message": "no request"}, {}) == {"message": "no request"}
```

- [ ] **Step 3: Run to confirm failure**

Run: `uv run pytest tests/test_logs.py -q`
Expected: collection error, `ImportError: cannot import name 'logs' from 'api'`.

- [ ] **Step 4: Write `api/logs.py`**

```python
"""Structured logging: JSON lines carrying the request id, the tenant and the staff member.

No line may contain a table token: /q/<token> is the permanent secret of a table. The access line
records the URL pattern instead of the path, and both formatters redact whatever follows /q/
(Django's own django.request warnings include the real path). Query strings, cookies, headers
and bodies are never logged.

This module imports nothing from Django, so settings.py can import it.
"""
import contextvars
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone

access_logger = logging.getLogger("dinebridge.access")

# One dict per request. It is mutated in place, so values bound in the worker thread that runs
# the view are visible to the middleware that created it.
_context = contextvars.ContextVar("dinebridge_log_context", default=None)
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
# Only characters a token can contain, so redacting inside a JSON line stops at the closing quote.
_QR_PATH = re.compile(r"(/q/)[A-Za-z0-9_.~%-]+")
_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}
_SECRET_HEADERS = {"cookie", "authorization", "x-csrftoken", "idempotency-key"}
_QUIET_ROUTES = {"healthz", "readyz"}


def redact(text):
    return _QR_PATH.sub(r"\1[redacted]", text)


def bind(**values):
    """Attach values (tenant_id, staff_id) to every later log line of this request."""
    current = _context.get()
    if current is not None:
        current.update({key: str(value) for key, value in values.items() if value})


class TextFormatter(logging.Formatter):
    def format(self, record):
        return redact(super().format(record))


class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            **(_context.get() or {}),
            **{key: value for key, value in record.__dict__.items() if key not in _RESERVED},
        }
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return redact(json.dumps(entry, default=str, separators=(",", ":")))


def request_log_middleware(get_response):
    """Outermost middleware: request id in, X-Request-ID and one access line out."""

    def middleware(request):
        supplied = request.META.get("HTTP_X_REQUEST_ID", "")
        context = {"request_id": supplied if _REQUEST_ID.match(supplied) else uuid.uuid4().hex}
        token = _context.set(context)
        started = time.monotonic()
        status = 500
        try:
            response = get_response(request)
            status = response.status_code
            response["X-Request-ID"] = context["request_id"]
            return response
        finally:
            match = getattr(request, "resolver_match", None)
            route = match.route if match else "unmatched"
            if not (route in _QUIET_ROUTES and status < 400):
                access_logger.info("request", extra={
                    **context, "method": request.method, "route": route, "status": status,
                    "duration_ms": round((time.monotonic() - started) * 1000, 1)})
            _context.reset(token)

    return middleware


def _redact_strings(holder, keys):
    for key in keys:
        value = holder.get(key)
        if isinstance(value, str):
            holder[key] = redact(value)
        elif isinstance(value, list):
            holder[key] = [redact(item) if isinstance(item, str) else item for item in value]


def scrub_event(event, hint):
    """sentry_sdk before_send: drop cookies, bodies and secret headers; hide the table token."""
    request = event.get("request")
    if isinstance(request, dict):
        for key in ("cookies", "data", "query_string", "env"):
            request.pop(key, None)
        if isinstance(request.get("headers"), dict):
            request["headers"] = {name: value for name, value in request["headers"].items()
                                  if name.lower() not in _SECRET_HEADERS}
        _redact_strings(request, ("url",))
    _redact_strings(event, ("message", "transaction"))
    if isinstance(event.get("logentry"), dict):
        _redact_strings(event["logentry"], ("message", "formatted", "params"))
    crumbs = event.get("breadcrumbs")
    for crumb in (crumbs.get("values", []) if isinstance(crumbs, dict) else []):
        if isinstance(crumb, dict):
            _redact_strings(crumb, ("message",))
    return event
```

- [ ] **Step 5: Record the tenant and staff member**

In `api/security/context.py`, add `from api import logs` after the `from django.db import DatabaseError, connection` line (with a blank line between the Django import and it), and in `TenantContext.set` add one line after the `cursor.execute(...)` call, at the indentation of the `with` statement:

```python
        logs.bind(tenant_id=values[0], staff_id=values[1])
```

`bind` ignores empty values, so `TenantContext.clear()` at the end of a request does not erase what the access line is about to log.

- [ ] **Step 6: Settings**

In `dinebridge/settings.py`:

Add `"api.logs.request_log_middleware",` as the **first** entry of `MIDDLEWARE` (above `"django.middleware.security.SecurityMiddleware"`).

Append to the end of the file:

```python

# One JSON object per line in production; readable text while developing.
LOG_FORMAT = os.environ.get("LOG_FORMAT") or ("text" if DEBUG else "json")
if LOG_FORMAT not in ("json", "text"):
    raise ImproperlyConfigured("LOG_FORMAT must be 'json' or 'text'")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": {"()": "api.logs.JsonFormatter"},
        "text": {"()": "api.logs.TextFormatter", "fmt": "%(asctime)s %(levelname)s %(name)s %(message)s"},
    },
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": LOG_FORMAT}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL") or "INFO"},
    # Django's own handlers would print everything a second time, unformatted.
    "loggers": {"django": {"handlers": [], "level": "INFO", "propagate": True}},
}

SENTRY_DSN = os.environ.get("SENTRY_DSN", "")
if SENTRY_DSN:
    import sentry_sdk

    from api.logs import scrub_event

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment=os.environ.get("SENTRY_ENVIRONMENT") or "production",
        send_default_pii=False,
        max_request_body_size="never",
        include_local_variables=False,  # stack frames hold tokens and passwords
        traces_sample_rate=0.0,
        before_send=scrub_event,
    )
```

- [ ] **Step 7: Run**

Run: `uv run pytest tests/test_logs.py -q`
Expected: `9 passed`.

Run: `uv run pytest -q`
Expected: every test passes. `tests/test_hardening.py::test_health_refuses_a_role_that_bypasses_row_level_security` reads `api.views` log records through `caplog` and is unaffected by the formatter.

- [ ] **Step 8: Look at real output**

```bash
LOG_FORMAT=json uv run uvicorn dinebridge.asgi:application --port 8000
```

Open the staff portal, sign in, scan a table QR. Expected in the terminal: one JSON object per request with `request_id`, `route`, `status`, `duration_ms`; staff requests also carry `tenant_id` and `staff_id`; the `/q/…` request shows `"route":"q/<str:token>"` and the token appears nowhere. Then open `/q/not-a-real-token` in the browser: Django's own warning line reads `Not Found: /q/[redacted]`. Search the whole output for both tokens to be sure.

Sentry (optional, needs a DSN): `SENTRY_DSN=… uv run python manage.py shell -c "import sentry_sdk; sentry_sdk.capture_message('dinebridge test'); sentry_sdk.flush()"`, then confirm the message arrives in the project. Without a DSN, skip and note it as open.

- [ ] **Step 9: Commit**

```bash
git add api/logs.py api/security/context.py dinebridge/settings.py tests/test_logs.py pyproject.toml uv.lock requirements.txt
git commit -m "feat(ops): JSON logs with request, tenant and staff ids; optional Sentry with scrubbing"
```

---

### Task 10: `/readyz`

`/healthz` stays shallow and stays the container health check. `/readyz` is for a monitor: it fails when the database or Redis is unreachable or when outbox delivery has stalled.

**Files:**
- Create: `api/health.py`, `tests/test_ready.py`
- Modify: `api/views.py`, `dinebridge/urls.py`, `dinebridge/settings.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_ready.py`:

```python
"""/readyz: database, Redis and outbox lag, with thresholds. Other tests leave pending outbox
rows in the shared test database, so the lag itself is supplied by a patch."""
from unittest.mock import patch

from django.test import override_settings

from api import health


def lag(pending=0, oldest_seconds=0.0):
    return patch("api.health.outbox_status", return_value={"pending": pending, "oldest_seconds": oldest_seconds})


def test_ready_reports_each_check(client):
    with lag():
        response = client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok" and body["checks"]["database"] == "ok"
    assert body["checks"]["redis"] in ("ok", "skipped")  # skipped without TEST_REDIS_URL
    assert body["checks"]["outbox"] == {"status": "ok", "pending": 0, "oldest_seconds": 0.0}


def test_outbox_lag_degrades_and_then_fails(client):
    with lag(3, 12.34):
        degraded = client.get("/readyz")
    assert degraded.status_code == 200 and degraded.json()["status"] == "degraded"
    assert degraded.json()["checks"]["outbox"] == {"status": "degraded", "pending": 3, "oldest_seconds": 12.3}
    with lag(40, 75.0):
        failed = client.get("/readyz")
    assert failed.status_code == 503 and failed.json()["status"] == "fail"
    assert failed.json()["checks"]["outbox"]["status"] == "fail"


def test_thresholds_come_from_settings(client):
    with override_settings(OUTBOX_LAG_WARN_SECONDS=1, OUTBOX_LAG_FAIL_SECONDS=2), lag(1, 1.5):
        assert client.get("/readyz").json()["status"] == "degraded"
    with override_settings(OUTBOX_LAG_WARN_SECONDS=1, OUTBOX_LAG_FAIL_SECONDS=2), lag(1, 2.5):
        assert client.get("/readyz").status_code == 503


def test_unreachable_redis_fails_readiness(client):
    with override_settings(REDIS_URL="redis://unreachable.invalid:6379/0"), lag(), \
            patch("api.health.cache.set", side_effect=ConnectionError("redis down")):
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"]["redis"] == "fail" and response.json()["checks"]["database"] == "ok"


def test_a_failing_database_check_fails_readiness(client):
    with patch("api.health.outbox_status", side_effect=RuntimeError("function outbox_status() does not exist")):
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "fail", "checks": {"database": "fail"}}


def test_the_real_lag_query_runs_as_the_api_role():
    status = health.outbox_status()
    assert set(status) == {"pending", "oldest_seconds"}
    assert status["pending"] >= 0 and status["oldest_seconds"] >= 0


def test_healthz_is_unchanged(client):
    assert client.get("/healthz").json() == {"status": "ok"}
```

- [ ] **Step 2: Run to confirm failure**

Run: `uv run pytest tests/test_ready.py -q`
Expected: collection error, `ImportError: cannot import name 'health' from 'api'`.

- [ ] **Step 3: Thresholds**

In `dinebridge/settings.py`, add after the `CACHES` block (before `AUTH_PASSWORD_VALIDATORS`):

```python
# /readyz: age of the oldest undelivered outbox entry. "degraded" still answers 200.
OUTBOX_LAG_WARN_SECONDS = float(os.environ.get("OUTBOX_LAG_WARN_SECONDS") or 10)
OUTBOX_LAG_FAIL_SECONDS = float(os.environ.get("OUTBOX_LAG_FAIL_SECONDS") or 60)
```

- [ ] **Step 4: Write `api/health.py`**

```python
"""Readiness for monitoring: database, Redis, and outbox delivery lag.

/healthz stays the container health check. Do not point a container health check at /readyz:
a stalled worker should alert a person, not restart the API.
"""
import logging

from django.conf import settings
from django.core.cache import cache

from api.db import one

logger = logging.getLogger(__name__)


def outbox_status():
    """Pending entries and the age of the oldest, across all tenants (definer function, 013)."""
    return one("SELECT pending, oldest_seconds FROM outbox_status()")


def readiness():
    """Returns (body, http_status)."""
    try:
        status = outbox_status()
    except Exception:
        logger.exception("readyz: database check failed")
        return {"status": "fail", "checks": {"database": "fail"}}, 503
    checks = {"database": "ok"}

    if not settings.REDIS_URL:
        checks["redis"] = "skipped"  # development without Redis: the cache is in-process
    else:
        try:
            cache.set("readyz", 1, 10)
            checks["redis"] = "ok"
        except Exception:
            logger.exception("readyz: Redis check failed")
            checks["redis"] = "fail"

    seconds = float(status["oldest_seconds"])
    if seconds >= settings.OUTBOX_LAG_FAIL_SECONDS:
        level = "fail"
    elif seconds >= settings.OUTBOX_LAG_WARN_SECONDS:
        level = "degraded"
    else:
        level = "ok"
    checks["outbox"] = {"status": level, "pending": status["pending"], "oldest_seconds": round(seconds, 1)}

    if checks["redis"] == "fail" or level == "fail":
        return {"status": "fail", "checks": checks}, 503
    return {"status": level, "checks": checks}, 200
```

- [ ] **Step 5: Route**

`api/views.py` already defines a view function named `health`, so the new module is imported under another name. Add this line directly below `from api import admin_views, catalog, eta, outbox, services, staff, streams`:

```python
from api import health as readiness_checks
```

and add this view directly after the existing `health` view function:

```python
@public_route(["GET"], limit=None)
def ready(request):
    body, status = readiness_checks.readiness()
    return Response(body, status=status)
```

In `dinebridge/urls.py`, add after `path("healthz", views.health),`:

```python
    path("readyz", views.ready),
```

- [ ] **Step 6: Run**

Run: `uv run pytest tests/test_ready.py -q`
Expected: `7 passed`.

Run: `uv run pytest -q`
Expected: every test passes, including `tests/test_route_declarations.py` (the new route is declared with `public_route`).

- [ ] **Step 7: See it change (manual)**

With the API and the worker running as in Task 4 Step 7:

```bash
curl -s http://127.0.0.1:8000/readyz
```

Expected: `"status":"ok"`, `"pending":0`. Stop the worker, place an order, and repeat the request for a minute: `pending` becomes 1, the status turns `degraded` after 10 seconds and the response becomes HTTP 503 with `fail` after 60. Start the worker: back to `ok` within a few seconds.

- [ ] **Step 8: Commit**

```bash
git add api/health.py api/views.py dinebridge/urls.py dinebridge/settings.py tests/test_ready.py
git commit -m "feat(ops): /readyz reports database, Redis and outbox lag"
```

---
### Task 11: Compose services — worker, ops, backup; SSE through Caddy

After this task the `api` container has no owner credentials, migrations and management commands run through a one-off `ops` service, the worker runs with only its own password, and a `backup` service dumps and restore-checks the database.

Nothing here is covered by pytest. CI parses the shell scripts and validates both Compose files; everything else is the manual verification in Steps 9 and 10, which needs Docker.

**Files:**
- Create: `deploy/backup/Dockerfile`, `deploy/backup/backup.sh`, `deploy/backup/verify-restore.sh`
- Rewrite: `compose.yaml`, `compose.aws.yaml`, `frontend/Caddyfile.aws`
- Modify: `.env.example`, `deploy/aws.env.example`, `deploy/init-aws-env.sh`, `.github/workflows/ci.yml`

- [ ] **Step 1: Write `deploy/backup/backup.sh`**

```bash
#!/usr/bin/env bash
# Dump the database, prove the dump restores, copy it off the server, prune old dumps.
# Runs in the backup container (deploy/backup/Dockerfile). The connection comes from PG* variables.
#   backup.sh loop     one backup every BACKUP_INTERVAL_SECONDS, forever (the default)
#   backup.sh once     one backup now; exits non-zero if any step fails
#   backup.sh verify   restore-check the newest dump only
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/backups}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
INTERVAL="${BACKUP_INTERVAL_SECONDS:-86400}"

log() { printf '%s backup: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

run_once() {
  local stamp file
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  file="$BACKUP_DIR/${PGDATABASE}-${stamp}.dump"
  mkdir -p "$BACKUP_DIR"
  pg_dump --no-password --format=custom --file "$file.partial"
  mv "$file.partial" "$file"
  log "wrote $file ($(du -h "$file" | cut -f1))"

  # A dump that does not restore is not a backup.
  verify-restore.sh "$file"

  if [[ -n "${BACKUP_S3_URI:-}" ]]; then
    local endpoint=()
    if [[ -n "${BACKUP_S3_ENDPOINT_URL:-}" ]]; then endpoint=(--endpoint-url "$BACKUP_S3_ENDPOINT_URL"); fi
    aws "${endpoint[@]}" s3 cp --only-show-errors "$file" "${BACKUP_S3_URI%/}/$(basename "$file")"
    log "uploaded to ${BACKUP_S3_URI%/}/$(basename "$file")"
  fi

  find "$BACKUP_DIR" -maxdepth 1 -name "${PGDATABASE}-*.dump" -mtime "+${KEEP_DAYS}" -delete
  find "$BACKUP_DIR" -maxdepth 1 -name '*.partial' -mmin +120 -delete
  date -u +%Y-%m-%dT%H:%M:%SZ > "$BACKUP_DIR/LAST_SUCCESS"
  log "done"
}

case "${1:-loop}" in
  once) run_once ;;
  verify) verify-restore.sh ;;
  loop)
    trap 'exit 0' TERM INT
    log "one backup every ${INTERVAL}s, keeping ${KEEP_DAYS} days in ${BACKUP_DIR}"
    while true; do
      # A child process, so that set -e stops a failed run at the step that failed.
      if ! "$0" once; then log "FAILED; next attempt in ${INTERVAL}s"; fi
      sleep "$INTERVAL" &
      wait $!
    done ;;
  *) echo "usage: backup.sh [loop|once|verify]" >&2; exit 2 ;;
esac
```

- [ ] **Step 2: Write `deploy/backup/verify-restore.sh`**

```bash
#!/usr/bin/env bash
# Restore a dump into a scratch database, compare it with the live one, drop the scratch database.
#   verify-restore.sh [dump-file]     default: the newest dump in BACKUP_DIR
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/backups}"
SCRATCH="${PGDATABASE}_restore_check"

dump="${1:-}"
if [[ -z "$dump" ]]; then
  dump="$(ls -1t "$BACKUP_DIR"/"$PGDATABASE"-*.dump 2>/dev/null | head -n 1 || true)"
fi
if [[ -z "$dump" || ! -f "$dump" ]]; then
  echo "verify-restore: no dump found in $BACKUP_DIR" >&2
  exit 1
fi

sql() { psql --no-password -v ON_ERROR_STOP=1 -AtX -d "$1" -c "$2"; }
drop_scratch() { dropdb --no-password --if-exists --force "$SCRATCH"; }
fail() { echo "verify-restore: FAILED for $dump: $*" >&2; exit 1; }
trap drop_scratch EXIT

drop_scratch
createdb --no-password "$SCRATCH"
# The dump holds grants and policies for dinebridge_app and dinebridge_worker; on this server
# those roles exist. On a new server create them (NOLOGIN) before restoring.
pg_restore --no-password --no-owner --exit-on-error --dbname "$SCRATCH" "$dump"

COUNTS="SELECT (SELECT count(*) FROM schema_migration), (SELECT count(*) FROM tenant), (SELECT count(*) FROM orders)"
IFS='|' read -r live_migrations live_tenants live_orders <<<"$(sql "$PGDATABASE" "$COUNTS")"
IFS='|' read -r migrations tenants orders <<<"$(sql "$SCRATCH" "$COUNTS")"

[[ "$migrations" == "$live_migrations" ]] || fail "restored $migrations migrations, live has $live_migrations"
if (( live_tenants > 0 && tenants == 0 )); then fail "restored no tenants, live has $live_tenants"; fi
if (( orders > live_orders )); then fail "restored $orders orders, live has only $live_orders"; fi

date -u +%Y-%m-%dT%H:%M:%SZ > "$BACKUP_DIR/LAST_VERIFIED"
echo "verify-restore: ok $dump migrations=$migrations tenants=$tenants orders=$orders"
```

- [ ] **Step 3: Write `deploy/backup/Dockerfile`**

```dockerfile
# pg_dump must match the server's major version, so this starts from the same image as the db service.
FROM postgres:18.6

RUN apt-get update \
    && apt-get install -y --no-install-recommends awscli ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY backup.sh verify-restore.sh /usr/local/bin/
RUN chmod 0755 /usr/local/bin/backup.sh /usr/local/bin/verify-restore.sh \
    && mkdir -p /backups && chown postgres:postgres /backups

USER postgres
VOLUME /backups
ENTRYPOINT ["/usr/local/bin/backup.sh"]
CMD ["loop"]
```

- [ ] **Step 4: Rewrite `compose.yaml`**

Replace the whole file with:

```yaml
name: dinebridge

# Settings every container built from the app image needs to load Django.
x-django: &django
  DJANGO_DEBUG: ${DJANGO_DEBUG:-1}
  POSTGRES_DB: ${POSTGRES_DB:-dinebridge}
  POSTGRES_HOST: db
  POSTGRES_PORT: 5432
  REDIS_URL: redis://redis:6379/0
  TRUSTED_PROXY_COUNT: ${TRUSTED_PROXY_COUNT:-0}
  LOG_FORMAT: ${LOG_FORMAT:-}
  LOG_LEVEL: ${LOG_LEVEL:-}
  SENTRY_DSN: ${SENTRY_DSN:-}
  SENTRY_ENVIRONMENT: ${SENTRY_ENVIRONMENT:-local}

x-media: &media
  MEDIA_ROOT: /app/uploads
  MEDIA_STORAGE: ${MEDIA_STORAGE:-local}
  S3_BUCKET: ${S3_BUCKET:-}
  S3_REGION: ${S3_REGION:-}
  S3_ENDPOINT_URL: ${S3_ENDPOINT_URL:-}
  S3_ACCESS_KEY_ID: ${S3_ACCESS_KEY_ID:-}
  S3_SECRET_ACCESS_KEY: ${S3_SECRET_ACCESS_KEY:-}
  MEDIA_PUBLIC_BASE_URL: ${MEDIA_PUBLIC_BASE_URL:-}

services:
  db:
    image: postgres:18.6
    restart: unless-stopped
    environment:
      POSTGRES_DB: ${POSTGRES_DB:-dinebridge}
      POSTGRES_USER: ${POSTGRES_USER:-dinebridge}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD in .env}
      POSTGRES_INITDB_ARGS: --data-checksums
    ports:
      - "127.0.0.1:${POSTGRES_PORT:-5432}:5432"
    volumes:
      - postgres_data:/var/lib/postgresql
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U \"$$POSTGRES_USER\" -d \"$$POSTGRES_DB\""]
      interval: 5s
      timeout: 3s
      retries: 10
      start_period: 15s
    stop_grace_period: 30s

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

  # The API holds no owner credentials: it can only ever connect as dinebridge_app.
  api:
    build: .
    restart: unless-stopped
    depends_on:
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
    environment:
      <<: [*django, *media]
      DJANGO_SECRET_KEY: ${DJANGO_SECRET_KEY:?Set DJANGO_SECRET_KEY in .env}
      DJANGO_ALLOWED_HOSTS: ${DJANGO_ALLOWED_HOSTS:-localhost,127.0.0.1}
      FRONTEND_URL: ${FRONTEND_URL:-http://127.0.0.1:5173}
      QR_PUBLIC_BASE_URL: ${QR_PUBLIC_BASE_URL:-}
      CORS_ALLOWED_ORIGINS: ${CORS_ALLOWED_ORIGINS:-http://127.0.0.1:5173,http://localhost:5173}
      CSRF_TRUSTED_ORIGINS: ${CSRF_TRUSTED_ORIGINS:-http://127.0.0.1:5173,http://localhost:5173}
      COOKIE_SAMESITE: ${COOKIE_SAMESITE:-Lax}
      ASSET_BASE_URL: ${ASSET_BASE_URL:-}
      GROQ_API_KEY: ${GROQ_API_KEY:-}
      GROQ_MODEL: ${GROQ_MODEL:-qwen/qwen3.8-27b}
      PORT: 8000
      APP_DB_USER: dinebridge_app
      APP_DB_PASSWORD: ${APP_DB_PASSWORD:?Set APP_DB_PASSWORD in .env}
      QR_SIGNING_KEY: ${QR_SIGNING_KEY:-}
      WEB_CONCURRENCY: ${WEB_CONCURRENCY:-3}
      OUTBOX_LAG_WARN_SECONDS: ${OUTBOX_LAG_WARN_SECONDS:-}
      OUTBOX_LAG_FAIL_SECONDS: ${OUTBOX_LAG_FAIL_SECONDS:-}
    volumes:
      - media_data:/app/uploads
    ports:
      - "127.0.0.1:${API_PORT:-8000}:8000"
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]
      interval: 10s
      timeout: 5s
      retries: 5
      start_period: 20s

  # Publishes outbox events to Redis. Its only database credential is dinebridge_worker.
  worker:
    build: .
    command: ["python", "manage.py", "run_outbox"]
    restart: unless-stopped
    stop_grace_period: 15s
    depends_on:
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
    environment:
      <<: *django
      # The worker signs and verifies nothing, so it is not given the real secret.
      DJANGO_SECRET_KEY: unused-by-the-outbox-worker
      WORKER_DB_USER: dinebridge_worker
      WORKER_DB_PASSWORD: ${WORKER_DB_PASSWORD:?Set WORKER_DB_PASSWORD in .env}
    healthcheck:
      test: ["CMD", "python", "-c", "import os, sys, time; sys.exit(time.time() - os.path.getmtime('/tmp/outbox.alive') > 60)"]
      interval: 15s
      timeout: 5s
      retries: 3
      start_period: 20s

  # One-off tasks that need the database owner: migrations, set_app_password.py, manage.py commands.
  #   docker compose run --rm ops python db/migrate.py
  ops:
    build: .
    profiles: ["ops"]
    command: ["python", "manage.py", "help"]
    depends_on:
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
    environment:
      <<: [*django, *media]
      DJANGO_SECRET_KEY: ${DJANGO_SECRET_KEY:?Set DJANGO_SECRET_KEY in .env}
      QR_SIGNING_KEY: ${QR_SIGNING_KEY:-}
      FRONTEND_URL: ${FRONTEND_URL:-http://127.0.0.1:5173}
      QR_PUBLIC_BASE_URL: ${QR_PUBLIC_BASE_URL:-}
      POSTGRES_USER: ${POSTGRES_USER:-dinebridge}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD in .env}
      APP_DB_PASSWORD: ${APP_DB_PASSWORD:?Set APP_DB_PASSWORD in .env}
      WORKER_DB_PASSWORD: ${WORKER_DB_PASSWORD:?Set WORKER_DB_PASSWORD in .env}
    volumes:
      - media_data:/app/uploads

  # Not started by a plain `docker compose up` on a development machine:
  #   docker compose --profile backup run --rm backup once
  backup:
    build: ./deploy/backup
    profiles: ["backup"]
    restart: unless-stopped
    depends_on:
      db:
        condition: service_healthy
    environment:
      PGHOST: db
      PGPORT: "5432"
      PGDATABASE: ${POSTGRES_DB:-dinebridge}
      PGUSER: ${POSTGRES_USER:-dinebridge}
      PGPASSWORD: ${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD in .env}
      BACKUP_INTERVAL_SECONDS: ${BACKUP_INTERVAL_SECONDS:-86400}
      BACKUP_KEEP_DAYS: ${BACKUP_KEEP_DAYS:-14}
      BACKUP_S3_URI: ${BACKUP_S3_URI:-}
      BACKUP_S3_ENDPOINT_URL: ${BACKUP_S3_ENDPOINT_URL:-}
      AWS_ACCESS_KEY_ID: ${BACKUP_S3_ACCESS_KEY_ID:-}
      AWS_SECRET_ACCESS_KEY: ${BACKUP_S3_SECRET_ACCESS_KEY:-}
      AWS_DEFAULT_REGION: ${BACKUP_S3_REGION:-}
    volumes:
      - backup_data:/backups

volumes:
  postgres_data:
  media_data:
  backup_data:
```

Compared with the old file, the `api` service lost `POSTGRES_USER`, `POSTGRES_PASSWORD` and `ALLOW_OWNER_DB_ROLE`, and `APP_DB_USER` is no longer a variable.

- [ ] **Step 5: Rewrite `compose.aws.yaml`**

Replace the whole file with:

```yaml
name: dinebridge-aws

x-django: &django
  DJANGO_DEBUG: "0"
  POSTGRES_DB: dinebridge
  POSTGRES_HOST: db
  POSTGRES_PORT: "5432"
  REDIS_URL: redis://redis:6379/0
  # Caddy is the only proxy in front of the API on this deployment.
  TRUSTED_PROXY_COUNT: "1"
  LOG_FORMAT: json
  LOG_LEVEL: ${LOG_LEVEL:-}
  SENTRY_DSN: ${SENTRY_DSN:-}
  SENTRY_ENVIRONMENT: ${SENTRY_ENVIRONMENT:-production}

x-media: &media
  MEDIA_ROOT: /app/uploads
  MEDIA_STORAGE: ${MEDIA_STORAGE:-local}
  S3_BUCKET: ${S3_BUCKET:-}
  S3_REGION: ${S3_REGION:-}
  S3_ENDPOINT_URL: ${S3_ENDPOINT_URL:-}
  S3_ACCESS_KEY_ID: ${S3_ACCESS_KEY_ID:-}
  S3_SECRET_ACCESS_KEY: ${S3_SECRET_ACCESS_KEY:-}
  MEDIA_PUBLIC_BASE_URL: ${MEDIA_PUBLIC_BASE_URL:-}

services:
  db:
    image: postgres:18.6
    restart: unless-stopped
    environment:
      POSTGRES_DB: dinebridge
      POSTGRES_USER: dinebridge
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD in deploy/aws.env}
      POSTGRES_INITDB_ARGS: --data-checksums
    volumes:
      - postgres_data:/var/lib/postgresql
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U dinebridge -d dinebridge"]
      interval: 5s
      timeout: 3s
      retries: 10
      start_period: 15s

  redis:
    image: redis:8-alpine
    restart: unless-stopped
    command: ["redis-server", "--save", "", "--appendonly", "no", "--maxmemory", "128mb", "--maxmemory-policy", "allkeys-lru"]
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 10

  # The API holds no owner credentials: it can only ever connect as dinebridge_app.
  api:
    build: .
    restart: unless-stopped
    depends_on:
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
    environment:
      <<: [*django, *media]
      DJANGO_SECRET_KEY: ${DJANGO_SECRET_KEY:?Set DJANGO_SECRET_KEY in deploy/aws.env}
      DJANGO_ALLOWED_HOSTS: ${APP_DOMAIN:?Set APP_DOMAIN in deploy/aws.env},127.0.0.1,localhost
      FRONTEND_URL: https://${APP_DOMAIN}
      QR_PUBLIC_BASE_URL: https://${APP_DOMAIN}
      CSRF_TRUSTED_ORIGINS: https://${APP_DOMAIN}
      CORS_ALLOWED_ORIGINS: https://${APP_DOMAIN}
      COOKIE_SAMESITE: Lax
      ASSET_BASE_URL: ${ASSET_BASE_URL:-}
      GROQ_API_KEY: ${GROQ_API_KEY:-}
      GROQ_MODEL: ${GROQ_MODEL:-qwen/qwen3.8-27b}
      PORT: "8000"
      APP_DB_USER: dinebridge_app
      APP_DB_PASSWORD: ${APP_DB_PASSWORD:?Set APP_DB_PASSWORD in deploy/aws.env}
      QR_SIGNING_KEY: ${QR_SIGNING_KEY:-}
      WEB_CONCURRENCY: ${WEB_CONCURRENCY:-3}
      OUTBOX_LAG_WARN_SECONDS: ${OUTBOX_LAG_WARN_SECONDS:-}
      OUTBOX_LAG_FAIL_SECONDS: ${OUTBOX_LAG_FAIL_SECONDS:-}
    volumes:
      - media_data:/app/uploads
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]
      interval: 10s
      timeout: 5s
      retries: 5
      start_period: 20s

  # Publishes outbox events to Redis. Its only database credential is dinebridge_worker.
  worker:
    build: .
    command: ["python", "manage.py", "run_outbox"]
    restart: unless-stopped
    stop_grace_period: 15s
    depends_on:
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
    environment:
      <<: *django
      # The worker signs and verifies nothing, so it is not given the real secret.
      DJANGO_SECRET_KEY: unused-by-the-outbox-worker
      WORKER_DB_USER: dinebridge_worker
      WORKER_DB_PASSWORD: ${WORKER_DB_PASSWORD:?Set WORKER_DB_PASSWORD in deploy/aws.env}
    healthcheck:
      test: ["CMD", "python", "-c", "import os, sys, time; sys.exit(time.time() - os.path.getmtime('/tmp/outbox.alive') > 60)"]
      interval: 15s
      timeout: 5s
      retries: 3
      start_period: 20s

  # One-off tasks that need the database owner: migrations, set_app_password.py, manage.py commands.
  #   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/migrate.py
  ops:
    build: .
    profiles: ["ops"]
    command: ["python", "manage.py", "help"]
    depends_on:
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
    environment:
      <<: [*django, *media]
      DJANGO_SECRET_KEY: ${DJANGO_SECRET_KEY:?Set DJANGO_SECRET_KEY in deploy/aws.env}
      QR_SIGNING_KEY: ${QR_SIGNING_KEY:-}
      FRONTEND_URL: https://${APP_DOMAIN}
      QR_PUBLIC_BASE_URL: https://${APP_DOMAIN}
      POSTGRES_USER: dinebridge
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
      APP_DB_PASSWORD: ${APP_DB_PASSWORD}
      WORKER_DB_PASSWORD: ${WORKER_DB_PASSWORD}
    volumes:
      - media_data:/app/uploads

  # Daily pg_dump, restore check, optional copy to a bucket. Dumps are in the backup_data volume.
  backup:
    build: ./deploy/backup
    restart: unless-stopped
    depends_on:
      db:
        condition: service_healthy
    environment:
      PGHOST: db
      PGPORT: "5432"
      PGDATABASE: dinebridge
      PGUSER: dinebridge
      PGPASSWORD: ${POSTGRES_PASSWORD}
      BACKUP_INTERVAL_SECONDS: ${BACKUP_INTERVAL_SECONDS:-86400}
      BACKUP_KEEP_DAYS: ${BACKUP_KEEP_DAYS:-14}
      BACKUP_S3_URI: ${BACKUP_S3_URI:-}
      BACKUP_S3_ENDPOINT_URL: ${BACKUP_S3_ENDPOINT_URL:-}
      AWS_ACCESS_KEY_ID: ${BACKUP_S3_ACCESS_KEY_ID:-}
      AWS_SECRET_ACCESS_KEY: ${BACKUP_S3_SECRET_ACCESS_KEY:-}
      AWS_DEFAULT_REGION: ${BACKUP_S3_REGION:-}
    volumes:
      - backup_data:/backups

  web:
    build:
      context: ./frontend
      dockerfile: Dockerfile.aws
    restart: unless-stopped
    depends_on:
      api:
        condition: service_healthy
    environment:
      APP_DOMAIN: ${APP_DOMAIN}
    ports:
      - "80:80"
      - "443:443"
      - "443:443/udp"
    volumes:
      - caddy_data:/data
      - caddy_config:/config
      - media_data:/srv/uploads:ro

volumes:
  postgres_data:
  caddy_data:
  caddy_config:
  media_data:
  backup_data:
```

- [ ] **Step 6: Rewrite `frontend/Caddyfile.aws`**

Replace the whole file with:

```
{$APP_DOMAIN} {
    # Event streams must reach the browser frame by frame: no compression, no buffering.
    @not_stream not path /api/v1/events/stream /api/v1/staff/outlets/*/events/stream
    encode @not_stream zstd gzip

    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
        Referrer-Policy "no-referrer"
        Content-Security-Policy "default-src 'self'; img-src 'self' data: blob: https:; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    }

    handle /api/* {
        @stream path /api/v1/events/stream /api/v1/staff/outlets/*/events/stream
        reverse_proxy @stream api:8000 {
            flush_interval -1
        }
        reverse_proxy api:8000
    }

    handle /q/* {
        reverse_proxy api:8000
    }

    handle /healthz {
        reverse_proxy api:8000
    }

    handle /readyz {
        reverse_proxy api:8000
    }

    handle /uploads/* {
        root * /srv
        file_server
    }

    handle {
        root * /srv
        try_files {path} /index.html
        file_server
    }
}
```

Do not add a `log` directive: an access log would record `/q/{token}` paths. Caddy has no response timeout for proxied requests by default, and none is added; the stream's 15-second heartbeat keeps the connection busy.

- [ ] **Step 7: Environment templates**

In `.env.example`, append:

```
# Photos: "local" (the media volume) or "s3" (any S3-compatible bucket). A pilot must use s3.
MEDIA_STORAGE=local
S3_BUCKET=
S3_REGION=
S3_ENDPOINT_URL=
S3_ACCESS_KEY_ID=
S3_SECRET_ACCESS_KEY=
MEDIA_PUBLIC_BASE_URL=
# Logs: json or text (default: text while DJANGO_DEBUG=1). Sentry is off when the DSN is empty.
LOG_FORMAT=
LOG_LEVEL=INFO
SENTRY_DSN=
# Backup service (docker compose --profile backup ...). Leave BACKUP_S3_URI empty to keep dumps local.
BACKUP_KEEP_DAYS=14
BACKUP_S3_URI=
BACKUP_S3_ENDPOINT_URL=
BACKUP_S3_ACCESS_KEY_ID=
BACKUP_S3_SECRET_ACCESS_KEY=
BACKUP_S3_REGION=
```

In the same file, replace the two lines

```
# Restricted role the API connects as. Leave APP_DB_USER empty to connect as the owner.
APP_DB_USER=dinebridge_app
```

with

```
# Restricted role the API connects as. Compose always uses dinebridge_app; this line is read by
# host tools (uv run python manage.py runserver).
APP_DB_USER=dinebridge_app
```

Replace `deploy/aws.env.example` with:

```
# Copy with deploy/init-aws-env.sh. APP_DOMAIN is a hostname without https://.
APP_DOMAIN=YOUR_PUBLIC_HOSTNAME
POSTGRES_PASSWORD=GENERATED_BY_SETUP_SCRIPT
DJANGO_SECRET_KEY=GENERATED_BY_SETUP_SCRIPT
# Passwords of the two restricted database roles (API and outbox worker).
APP_DB_PASSWORD=GENERATED_BY_SETUP_SCRIPT
WORKER_DB_PASSWORD=GENERATED_BY_SETUP_SCRIPT
# For sample images only.
ASSET_BASE_URL=
# Menu photos. Use s3 before real service: create a bucket, then fill these in.
MEDIA_STORAGE=local
S3_BUCKET=
S3_REGION=
S3_ENDPOINT_URL=
S3_ACCESS_KEY_ID=
S3_SECRET_ACCESS_KEY=
MEDIA_PUBLIC_BASE_URL=
# Database backups: dumps stay in the backup_data volume and are also copied here when set.
BACKUP_S3_URI=
BACKUP_S3_ENDPOINT_URL=
BACKUP_S3_ACCESS_KEY_ID=
BACKUP_S3_SECRET_ACCESS_KEY=
BACKUP_S3_REGION=
# Optional error reporting.
SENTRY_DSN=
# Optional staff menu description polishing; keep the key in deploy/aws.env on EC2.
GROQ_API_KEY=
GROQ_MODEL=qwen/qwen3.8-27b
```

In `deploy/init-aws-env.sh`, replace the two lines

```python
    file.write("APP_DB_USER=\n")
    file.write(f"APP_DB_PASSWORD={secrets.token_urlsafe(36)}\n")
```

with

```python
    file.write(f"APP_DB_PASSWORD={secrets.token_urlsafe(36)}\n")
    file.write(f"WORKER_DB_PASSWORD={secrets.token_urlsafe(36)}\n")
```

- [ ] **Step 8: CI**

In `.github/workflows/ci.yml`, add to the `api` job after the `SQL integrity checks` step:

```yaml
      - name: Deployment files
        run: |
          bash -n deploy/backup/backup.sh
          bash -n deploy/backup/verify-restore.sh
          docker compose --env-file .env.example config --quiet
          docker compose --env-file deploy/aws.env.example -f compose.aws.yaml config --quiet
```

- [ ] **Step 9: Verify locally (manual, Docker)**

Your `.env` needs `WORKER_DB_PASSWORD` (Task 1 Step 7). Then:

```bash
bash -n deploy/backup/backup.sh && bash -n deploy/backup/verify-restore.sh
docker compose config --quiet
docker compose --env-file deploy/aws.env.example -f compose.aws.yaml config --quiet
docker run --rm -e APP_DOMAIN=localhost -v "$PWD/frontend/Caddyfile.aws:/etc/caddy/Caddyfile:ro" caddy:2-alpine caddy validate --config /etc/caddy/Caddyfile
docker compose build api
docker compose up -d db redis
docker compose run --rm ops python db/migrate.py
docker compose run --rm ops python db/set_app_password.py
docker compose up -d api worker
docker compose ps
```

Expected: the `bash -n` and `config` lines print nothing; `caddy validate` ends with `Valid configuration`; `migrate.py` prints `Already applied` or `Applied` for 001–014; `set_app_password.py` prints both "can now log in" lines; `ps` shows `api` and `worker` as `healthy` within half a minute.

```bash
docker compose exec api env | grep -c -E '^(POSTGRES_PASSWORD|POSTGRES_USER|WORKER_DB_PASSWORD)=' || true
docker compose exec worker env | grep -c -E '^(POSTGRES_PASSWORD|APP_DB_PASSWORD)=' || true
curl -s http://127.0.0.1:8000/readyz
docker compose logs --tail=5 worker
```

Expected: `0`, `0`, a readiness body with `"status":"ok"`, and the worker's `outbox: delivering` line as JSON or text according to `LOG_FORMAT`. (`grep -c` prints only a count, so no secret value reaches the terminal.)

Management commands now go through `ops`:

```bash
docker compose run --rm ops python manage.py staff_reset_link --email nobody@example.invalid
docker compose exec api python manage.py staff_reset_link --email nobody@example.invalid
```

Expected: the first prints `CommandError: No active staff account has that email.` The second fails to connect to the database (the API container has no owner password); that failure is the point.

Backups:

```bash
docker compose --profile backup build backup
docker compose --profile backup run --rm backup once
docker compose --profile backup run --rm backup verify
docker compose --profile backup run --rm --entrypoint ls backup -l /backups
```

Expected: `backup: wrote /backups/dinebridge-….dump`, `verify-restore: ok … migrations=14 tenants=… orders=…`, `backup: done`; the listing shows the dump, `LAST_SUCCESS` and `LAST_VERIFIED`. If the image build fails at `apt-get install awscli`, the base image's Debian release no longer carries that package: replace `awscli` with `python3-pip` and add `&& pip3 install --break-system-packages awscli` to the same `RUN`, then rebuild.

If you set `BACKUP_S3_URI` and credentials in `.env`, run `once` again and confirm the object exists in the bucket. Without a bucket, note it as open.

- [ ] **Step 10: Verify streams through Caddy (manual, Docker, ports 80 and 443 free)**

This proves frames are not buffered by the proxy. It uses a throwaway environment file for the hostname `localhost`; Caddy issues itself a local certificate, hence `-k`.

```bash
bash deploy/init-aws-env.sh localhost
docker compose --env-file deploy/aws.env -f compose.aws.yaml build
docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d db redis
docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/migrate.py
docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/set_app_password.py
docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python manage.py bootstrap_tenant \
  --tenant-slug caddy-check --legal-name "Caddy Check" --brand-slug caddy-check --brand-name "Caddy Check" \
  --outlet-slug main --outlet-name "Main" --owner-email owner@example.invalid
```

Open `https://localhost/staff` (accept the local certificate), sign in, enable ordering under Settings, add a dish and a table, and open the table's QR link in a second browser window. Then:

1. In the staff tab's network panel the `events/stream` request stays pending and its response shows `retry: 2000` immediately and `: heartbeat` every 15 seconds as they are sent, not in one lump at the end. If the heartbeats arrive together after five minutes, the proxy is buffering: recheck Step 6.
2. The response headers of the stream have no `Content-Encoding`; a normal API response (for example `…/tables`) has `Content-Encoding: zstd` or `gzip`.
3. Place an order as the guest: the kitchen card appears in under a second with the beep; press Start and the guest's status changes in under a second.
4. `curl -sk https://localhost/readyz` returns `"status":"ok"`.
5. `docker compose --env-file deploy/aws.env -f compose.aws.yaml stop worker`, place another order: it appears on the kitchen screen within 15 seconds, and `/readyz` turns to 503 after a minute. Start the worker again.
6. `docker compose --env-file deploy/aws.env -f compose.aws.yaml stop redis`, place another order: it still appears, within a few seconds. Start Redis again.
7. `docker compose --env-file deploy/aws.env -f compose.aws.yaml logs api | grep -c 'q/<str:token>'` is at least 1, and searching the same logs for the table's real token finds nothing.

Tear down, including the throwaway volumes and environment file:

```bash
docker compose --env-file deploy/aws.env -f compose.aws.yaml down --volumes
rm deploy/aws.env
```

(`deploy/aws.env` is in `.gitignore`. This project name is `dinebridge-aws`, so the volumes removed are not the development database's.)

- [ ] **Step 11: Run the suite and commit**

Run: `uv run pytest -q`
Expected: every test passes (no Python changed in this task).

```bash
git add compose.yaml compose.aws.yaml frontend/Caddyfile.aws deploy/backup/Dockerfile deploy/backup/backup.sh deploy/backup/verify-restore.sh .env.example deploy/aws.env.example deploy/init-aws-env.sh .github/workflows/ci.yml
git commit -m "feat(ops): worker, ops and backup services; API without owner credentials; SSE through Caddy"
```

---

### Task 12: Documentation, upgrade procedure and final verification

**Files:**
- Modify: `README.md`, `docs/api.md`, `docs/schema.md`, `docs/deployment.md`, `docs/aws-trial.md`, `.claude/napkin.md`

- [ ] **Step 1: Update `docs/api.md`**

In "Authentication and request flow", add a fifth item after item 4:

```markdown
5. Screens learn about changes from a server-sent event stream (`/api/v1/events/stream` for guests, `/api/v1/staff/outlets/{outlet_id}/events/stream` for staff). Events are signals only: on any event the client refetches the snapshot routes below, which stay authoritative. If a stream cannot be opened, clients poll as before.
```

In the "Customer and public routes" table:

- Add after the `/healthz` row:

```markdown
| GET | `/readyz` | For monitoring, not for container health checks. Reports `database`, `redis` and `outbox` (pending entries and the age of the oldest). 200 with `"status":"ok"` or `"degraded"` (oldest entry at least `OUTBOX_LAG_WARN_SECONDS`, default 10); 503 with `"fail"` when the database or Redis is unreachable or the oldest entry is at least `OUTBOX_LAG_FAIL_SECONDS` (default 60). |
```

- Add after the `POST /api/v1/service-requests` row:

```markdown
| GET | `/api/v1/events/stream` | Server-sent events for this table browser: events of its own visit and `menu.changed`. Each `data` is `{"id", "type"}` only; refetch `/api/v1/orders` or the menu on receipt. |
```

In the "Staff routes" table, replace the `events/stream` row with:

```markdown
| GET | `/api/v1/staff/outlets/{outlet_id}/events/stream` | Server-sent events for the outlet, pushed within about a second. `data` is `{"id", "type", "visit_id", "payload"}`. Heartbeat every 15 seconds; the server ends the stream after 5 minutes and the browser reconnects with `Last-Event-ID`. Without a cursor the stream starts at the newest event. |
```

Add a section before "Team, password and session routes":

````markdown
## Event streams

Both stream routes answer `text/event-stream`. A frame is:

```
id: 4812
data: {"id":4812,"type":"order.placed","visit_id":"…","payload":{…}}
```

There is no `event:` line; read the type from `data`. The first frame is `retry: 2000`. Comment lines (`: heartbeat`) arrive every 15 seconds.

- **At-least-once, ordered per outlet.** Ignore any event whose `id` is not greater than the last one handled.
- **Signals, not state.** Payloads are small (`order_id`, `line_id`, `to_state`, …). Always refetch the snapshot route.
- **Guests** receive `order.placed`, `line.progress`, `visit.checkout`, `visit.checkout_cancelled`, `visit.closed`, `service_request.opened` and `service_request.resolved` for their own visit, and `menu.changed` when the menu, prices, availability or ordering switch change. They never receive a payload or another table's events. A browser that has not ordered yet receives only `menu.changed`; reopen the stream after the first order.
- **Authorization** is checked when a stream opens. A revoked session or closed visit stops receiving within 5 minutes, when the stream is next reopened.
- **Limits:** 4 concurrent streams per staff session and 3 per table browser; more answer 429 `TOO_MANY_STREAMS`.
- **Fallbacks:** without Redis a stream reads the database every 3 seconds; without the outbox worker, every 15 seconds. The frontend polls (10 seconds staff, 15 seconds guests) whenever its stream is not connected, and every 60 seconds as a safety net when it is. Building the frontend with `VITE_EVENT_STREAMS=0` disables streams.

## Estimated ready time

Every order and order line returned by `/api/v1/orders`, `/api/v1/orders/{id}` and `/api/v1/staff/visits/{id}/orders`, and every line of `/api/v1/staff/outlets/{id}/queue`, carries `expected_ready_at` (ISO timestamp or `null`). It is `now + ceil(units ahead and in this line / kitchen_parallelism) × avg_unit_minutes`, never earlier than `placed_at` plus the item's minimum estimate, and fixed at the line's ready time once nothing of it is queued or preparing. `PATCH /api/v1/staff/outlets/{id}/ordering` accepts `kitchen_parallelism` (1–20, default 3) and `avg_unit_minutes` (1–120, default 8); `null` restores the default. `/api/v1/outlets/{id}/config` returns both.
````

In the "Rate limits" table, add two rows after the "Any staff route" row:

```markdown
| Open event streams | 4 at once | Staff session |
| Open event streams | 3 at once | Table browser (access cookie) |
```

In "Operational notes", replace the first sentence (`A staff tab whose session has ended … on its next 10-second refresh.`) with:

```markdown
A staff tab whose session has ended (logout elsewhere, password change, deactivation or expiry) returns to the sign-in screen on its next refresh: within 10 seconds when it is polling, within 60 seconds when its stream is live. Logs are JSON lines with `request_id` (also returned as `X-Request-ID`), `tenant_id` and `staff_id`; the access line records the route pattern rather than the path, and every line has the token after `/q/` redacted, because `/q/{token}` is a secret.
```

Replace the whole "Remaining work before a restaurant pilot" section body with:

```markdown
Event delivery, guest event scoping, durable photo storage, backups with restore checks, structured logs and readiness reporting are in place (phase 2). Before a real pilot the deployment still needs: `MEDIA_STORAGE=s3` with a real bucket, an uptime monitor on `/readyz`, an off-server copy of backups (`BACKUP_S3_URI`), and one rehearsed restore onto a fresh server. Still open in the API: full catalogue edit/archive routes and broader PostgreSQL concurrency/load tests. The automated test suite (`uv run pytest -q`) is not a live-service reliability gate. The existing POS remains authoritative for payment and invoices.
```

- [ ] **Step 2: Update `docs/schema.md`**

Replace the paragraph under "## Audit and event delivery" with:

```markdown
`audit_event` and `domain_event` are append-only. Every state change inserts a `domain_event` and an `outbox_entry` in its own transaction, after locking the outlet's `outlet_event_mutex` row, so event IDs are commit-ordered per outlet. A statement trigger on `outbox_entry` sends `NOTIFY dinebridge_outbox` (migration 013). The outbox worker (`python manage.py run_outbox`) claims pending entries in event order with `FOR UPDATE SKIP LOCKED`, publishes each event to the Redis channel `outlet:{outlet_id}`, and sets `processed_at`; a failed publish records `attempts`, `last_error` and a `next_attempt_at` up to 30 seconds ahead, and later events of that outlet wait behind it. Delivery is at-least-once, so consumers deduplicate by event ID. `outbox_status()` returns the number of pending entries and the age of the oldest for `/readyz`.

`outlet.kitchen_parallelism` and `outlet.avg_unit_minutes` (migration 014, both nullable) are the inputs of the ready-time estimate computed in `api/eta.py`; nothing about the estimate is stored.
```

In "## Tenant isolation (row-level security)", add a paragraph before the final bold paragraph:

```markdown
The outbox worker connects as a third role, `dinebridge_worker` (migration 013). It may `SELECT` from `domain_event` and `outbox_entry` and `UPDATE` four delivery columns of `outbox_entry`, through three policies granted only to that role; it has no rights on any other table and cannot bypass row-level security. It needs no tenant context because its policies do not use one. The API role gains nothing from those policies.
```

- [ ] **Step 3: Update `docs/deployment.md`**

In the "What runs where" table, replace the `Menu/brand images` and `Event worker` rows with:

```markdown
| Menu/brand images | Compose media volume (`MEDIA_STORAGE=local`) | S3-compatible bucket (`MEDIA_STORAGE=s3`) | S3-compatible bucket with public read or a CDN |
| Event worker | Compose `worker` service | None: streams fall back to reading the database (changes appear within 15 seconds); build the frontend with `VITE_EVENT_STREAMS=0` | Compose `worker` service, or a background worker running `python manage.py run_outbox` with `WORKER_DATABASE_URL` |
| Backups | `docker compose --profile backup run --rm backup once` | Provider's | Compose `backup` service with `BACKUP_S3_URI`, or the managed provider's backups and point-in-time recovery |
```

In "Deployment sequence", replace items 5 and 6 with:

```markdown
5. Store menu photos in a bucket: set `MEDIA_STORAGE=s3`, `S3_BUCKET`, `MEDIA_PUBLIC_BASE_URL` and credentials. Do not rely on Render's local filesystem.
6. On Vercel, set `VITE_EVENT_STREAMS=0`: the proxy function cannot hold an event stream open and does not forward `Last-Event-ID`, so this path stays on polling. Managed PostgreSQL deployments rely on the provider's backups; perform one restore from them before a pilot. Exercise the full scan-to-order-to-billing flow during a Render cold start and database interruption.
```

Append to the end of the file:

````markdown
## Settings added by the phase 2 release

| Setting | Purpose |
| --- | --- |
| `WORKER_DB_PASSWORD` | Password of `dinebridge_worker`, the outbox worker's role (16 or more characters). `db/set_app_password.py` applies it. `WORKER_DB_USER` defaults to `dinebridge_worker`; `WORKER_DATABASE_URL` replaces both where a URL is used. |
| `MEDIA_STORAGE`, `S3_BUCKET`, `S3_REGION`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `MEDIA_PUBLIC_BASE_URL` | Photo storage. `local` (default) or `s3`. With `s3`, `S3_BUCKET` and `MEDIA_PUBLIC_BASE_URL` are required; empty keys use the machine's own AWS credentials. The key needs `PutObject`, `GetObject` and `DeleteObject` on the bucket. |
| `LOG_FORMAT`, `LOG_LEVEL` | `json` (default when `DJANGO_DEBUG=0`) or `text`; level defaults to `INFO`. |
| `SENTRY_DSN`, `SENTRY_ENVIRONMENT` | Optional error reporting. No request bodies, cookies or local variables are sent. |
| `OUTBOX_LAG_WARN_SECONDS`, `OUTBOX_LAG_FAIL_SECONDS` | `/readyz` thresholds, default 10 and 60. |
| `BACKUP_INTERVAL_SECONDS`, `BACKUP_KEEP_DAYS`, `BACKUP_S3_URI`, `BACKUP_S3_ENDPOINT_URL`, `BACKUP_S3_ACCESS_KEY_ID`, `BACKUP_S3_SECRET_ACCESS_KEY`, `BACKUP_S3_REGION` | Backup service: interval (default one day), local retention (default 14 days), and the optional bucket the dumps are copied to. Retention in the bucket is a lifecycle rule on the bucket. |
| `VITE_EVENT_STREAMS` | Frontend build setting. `0` keeps a build on polling. |

## Services and who holds which credential

| Service | Runs | Database credential |
| --- | --- | --- |
| `api` | Always | `dinebridge_app` only. `POSTGRES_PASSWORD` is not in its environment, and `ALLOW_OWNER_DB_ROLE` no longer has any use on the Compose paths. |
| `worker` | Always | `dinebridge_worker` only, and a placeholder Django secret. |
| `ops` | `docker compose run --rm ops …` | Owner. Use it for `python db/migrate.py`, `python db/set_app_password.py` and every `python manage.py` command (`bootstrap_tenant`, `staff_reset_link`, `copy_media_to_bucket`). `docker compose exec api python manage.py …` no longer works. |
| `backup` | Always on the server; `--profile backup` locally | Owner. |

## Backups and restore

The `backup` service runs `pg_dump --format=custom` once a day into the `backup_data` volume, restores each dump into a scratch database (`dinebridge_restore_check`) on the same server, compares it with the live database, drops the scratch database, copies the dump to `BACKUP_S3_URI` if set, and deletes local dumps older than `BACKUP_KEEP_DAYS`. `… run --rm backup once` takes one now; `… run --rm backup verify` re-checks the newest. `LAST_SUCCESS` and `LAST_VERIFIED` in the volume hold the time of the last good run; `… logs backup` shows `FAILED` lines.

To restore onto a new server: start `db`, create the two roles the dump refers to, restore, then give the roles their passwords.

```sh
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d db
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db \
  psql -v ON_ERROR_STOP=1 -U dinebridge -d dinebridge \
  -c "CREATE ROLE dinebridge_app NOLOGIN" -c "CREATE ROLE dinebridge_worker NOLOGIN"
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db \
  pg_restore --no-owner --exit-on-error -U dinebridge -d dinebridge < dinebridge-YYYYMMDDTHHMMSSZ.dump
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/set_app_password.py
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
```

The database must be empty before `pg_restore` (do not run `db/migrate.py` first). Photos are not in the dump: with `MEDIA_STORAGE=s3` they are in the bucket, which should have versioning enabled. With `MEDIA_STORAGE=local` they exist only in the `media_data` volume and are not backed up by this service.

## Upgrading an existing deployment to the phase 2 release

The deployment must already run as `dinebridge_app` (the phase 1 upgrade is finished and `ALLOW_OWNER_DB_ROLE` is gone). Guests and staff notice nothing during the upgrade except one reload of the page.

1. Take a manual dump and copy it off the server:

   ```sh
   cd ~/dinebridge
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml exec -T db \
     pg_dump --format=custom -U dinebridge dinebridge > ~/dinebridge-before-phase2.dump
   ```

2. Update the checkout (for a private repository, prefix `git pull` with the `GIT_SSH_COMMAND` used for cloning):

   ```sh
   git pull --ff-only origin main
   ```

3. Add the worker's password to `deploy/aws.env`, and remove the line the API no longer reads:

   ```sh
   printf 'WORKER_DB_PASSWORD=%s\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(36))')" >> deploy/aws.env
   sed -i '/^APP_DB_USER=/d; /^ALLOW_OWNER_DB_ROLE=/d' deploy/aws.env
   chmod 600 deploy/aws.env
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml config --quiet
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build
   ```

4. Apply migrations 013 and 014 and enable the worker role. The running (old) API is not affected: both migrations only add things.

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/migrate.py
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/set_app_password.py
   ```

   Migration 013 marks every outbox entry written before this release as processed, so the worker does not publish old history.

5. Start everything:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml ps
   curl -fsS https://YOUR_HOSTNAME/readyz
   ```

   `api` and `worker` must be `healthy` and `/readyz` must say `"status":"ok"`. Place an order from a phone: it must appear on the kitchen screen within a second.

6. Move photos to a bucket. Create the bucket (public read, or a CDN in front), add `S3_BUCKET`, `S3_REGION`, `MEDIA_PUBLIC_BASE_URL` and credentials to `deploy/aws.env` but leave `MEDIA_STORAGE=local` for now, then:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python manage.py copy_media_to_bucket --dry-run
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python manage.py copy_media_to_bucket
   sed -i 's/^MEDIA_STORAGE=.*/MEDIA_STORAGE=s3/' deploy/aws.env
   grep -q '^MEDIA_STORAGE=s3$' deploy/aws.env || echo 'MEDIA_STORAGE=s3' >> deploy/aws.env
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d api
   ```

   Check that an existing photo and a newly uploaded one both load. A photo uploaded between the copy and the restart is still on the volume: run `copy_media_to_bucket` once more afterwards.

7. Backups. Add `BACKUP_S3_URI` and its credentials to `deploy/aws.env`, `up -d backup`, then:

   ```sh
   sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm backup once
   ```

   It must end with `verify-restore: ok …` and `backup: done`, and the dump must be in the bucket.

8. Point an uptime monitor at `https://YOUR_HOSTNAME/readyz` (alert on any non-200 answer). Set `SENTRY_DSN` if you use Sentry and recreate `api` and `worker`.

**Rolling back.** Stop the new services and return to the previous release; the migrations stay, and the old code ignores what they added.

```sh
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml stop worker backup
git checkout PREVIOUS_COMMIT
printf 'APP_DB_USER=dinebridge_app\n' >> deploy/aws.env
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build api web
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d api web
```

If photos were already moved (step 6), do not roll back past that point: the previous release cannot serve photos from the bucket. Fix forward instead.
````

Also, in the existing section "Upgrading an existing deployment to the phase 1 security release", add this sentence at the end of its first paragraph: `These steps apply to the phase 1 release itself. From the phase 2 release on, the Compose files give the API no owner credentials, so the temporary owner mode in step 2 is not available: finish this upgrade on the phase 1 release before pulling phase 2.`

- [ ] **Step 4: Update `docs/aws-trial.md`**

In section 4, replace the command block (from `cd ~/dinebridge` to `… ps`) with:

```sh
cd ~/dinebridge
bash deploy/init-aws-env.sh YOUR_HOSTNAME
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml config --quiet
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d db redis
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/migrate.py
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/set_app_password.py
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml ps
```

and replace the paragraph that follows it (`The order matters. …`) with:

```markdown
The order matters. The migrations create two restricted database roles, `dinebridge_app` for the API and `dinebridge_worker` for the event worker; `db/set_app_password.py` gives them the passwords that `init-aws-env.sh` generated. Until that has run, the API and the worker cannot connect and `web` does not start. Migrations and every `manage.py` command run through the one-off `ops` service, the only application container that holds the database owner's password. `up -d` starts `api`, `worker`, `backup` and `web`.
```

After the `curl -f https://YOUR_HOSTNAME/healthz` block, add:

````markdown
`https://YOUR_HOSTNAME/readyz` also reports Redis and event delivery; it should say `"status":"ok"`.
````

In section 5, replace the bootstrap command block with:

```sh
cd ~/dinebridge
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops \
  python manage.py bootstrap_tenant \
  --tenant-slug my-restaurant --legal-name 'My Restaurant' \
  --brand-slug my-brand --brand-name 'My Restaurant' \
  --outlet-slug main --outlet-name 'Main Outlet' \
  --owner-email you@example.com
```

In section 6:

- Change `logs --tail=100 api web` to `logs --tail=100 api worker backup web`.
- Replace the sentence that begins `If this deployment was created before the phase 1 security release` (to the end of that sentence) with: `If this deployment was created before the phase 2 release (its \`deploy/aws.env\` has no \`WORKER_DB_PASSWORD\`), do not use the commands below for that one update; follow "Upgrading an existing deployment to the phase 2 release" in [deployment.md](deployment.md) instead.`
- Replace the deploy command block with:

```sh
cd ~/dinebridge
git pull --ff-only origin main
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/migrate.py
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml ps
```

- Replace the paragraph `The \`media_data\` volume holds uploaded menu photos …` with:

```markdown
The `backup` service dumps the database once a day into the `backup_data` volume and restore-checks every dump; set `BACKUP_S3_URI` in `deploy/aws.env` so a copy also leaves the instance. The `media_data` volume holds uploaded menu photos only while `MEDIA_STORAGE=local`, and nothing backs it up: switch to `MEDIA_STORAGE=s3` (see [deployment.md](deployment.md)) before real service. `docker compose down --volumes` deletes the database, the photos and the local dumps.
```

- In the last paragraph, replace the final sentence (`This single-node setup does not include automated backup, monitoring, or high availability.`) with: `This single-node setup has daily verified backups and a readiness URL, but no high availability: if the instance stops, service stops until it is started again.`

- [ ] **Step 5: Update `README.md`**

In "Local database", step 2, replace the command block with:

```sh
docker compose up -d db redis
docker compose build api
docker compose run --rm ops python db/migrate.py
docker compose run --rm ops python db/set_app_password.py
docker compose up -d api worker
docker compose ps
```

and replace the paragraph below it with:

```markdown
The API connects as `dinebridge_app` and the outbox worker as `dinebridge_worker`; neither can bypass row-level security. The migrations create both roles without a login, and `db/set_app_password.py` gives them the passwords in `APP_DB_PASSWORD` and `WORKER_DB_PASSWORD`. Migrations and `manage.py` commands run in the one-off `ops` service, which is the only application container that has the owner's password (`POSTGRES_USER`). `worker` publishes order and kitchen events to Redis so open screens update within a second; without it they still update, by reading the database every 15 seconds.
```

In step 4, change the comment line to `# or: docker compose run --rm ops python db/migrate.py`.

Replace the sentence `The schema includes migrations 001 through 011; 006–011 add staff sessions, tenant-level audit rows, the restricted database role, row-level security and the staff-account policies.` with:

```markdown
The schema includes migrations 001 through 014; 006–012 add staff sessions, tenant-level audit rows, the restricted database role, row-level security and the staff-account policies, 013 adds the outbox worker's role and delivery trigger, and 014 adds the kitchen pace settings.
```

After the sentence `The API health check is [http://127.0.0.1:8000/healthz](http://127.0.0.1:8000/healthz).` add: ` [http://127.0.0.1:8000/readyz](http://127.0.0.1:8000/readyz) also reports Redis and outbox delivery lag.`

In the paragraph that starts `The suite refuses to run unless`, replace `It sets the password of the server-wide \`dinebridge_app\` role to \`APP_DB_PASSWORD\`, so keep that value in \`.env\`.` with `It sets the passwords of the server-wide \`dinebridge_app\` and \`dinebridge_worker\` roles to \`APP_DB_PASSWORD\` and \`WORKER_DB_PASSWORD\`, so keep both values in \`.env\`.` and append to the same paragraph: ` Two tests that need a real Redis are skipped unless \`TEST_REDIS_URL\` is set, for example \`TEST_REDIS_URL=redis://127.0.0.1:6379/1 uv run pytest -q\`.`

Replace `docker compose exec api python manage.py bootstrap_tenant \` with `docker compose run --rm ops python manage.py bootstrap_tenant \`, and in the paragraph about a locked-out owner replace `docker compose exec api python manage.py staff_reset_link --email owner@example.com` with `docker compose run --rm ops python manage.py staff_reset_link --email owner@example.com`.

In the last paragraph of the section, replace `Named Docker volumes preserve database data and uploaded menu photos` with `Named Docker volumes preserve database data, uploaded menu photos (while \`MEDIA_STORAGE=local\`) and local backups`, and replace `deletes both` with `deletes all of them`. Add after it:

```markdown
Take a verified backup at any time with `docker compose --profile backup run --rm backup once`; it writes a dump to the `backup_data` volume and proves it restores. To run the outbox worker outside Docker: `uv run python manage.py run_outbox` (it needs `REDIS_URL` and `WORKER_DB_PASSWORD`).
```

- [ ] **Step 6: Update `.claude/napkin.md`**

Under "Domain Behavior Guardrails" add:

```markdown
9. **[2026-11-30] Events are signals; snapshots are the truth**
   Do instead: after a state change call `append_event` (it feeds the outbox) and let clients refetch; never put data a guest must not see in a guest frame (`api/streams.py::guest_frame` is an allow-list) and never make a screen depend on an event arriving.
10. **[2026-11-30] Anything that outlives its request sets and closes its own database access**
   Do instead: in stream code read through `streams.fetch_events` (sets context, clears it, closes the connection); a connection left open in a stream pins one PostgreSQL connection per client.
```

Under "Shell & Command Reliability" add:

```markdown
4. **[2026-11-30] The `api` container has no owner password**
   Do instead: `docker compose run --rm ops python db/migrate.py` / `… ops python manage.py <command>`; never `docker compose exec api python manage.py …`.
5. **[2026-11-30] Worker tests commit and async tests are synchronous**
   Do instead: mark tests that use `worker_db` with data as `django_db(transaction=True)`, take the `committed` fixture and a unique slug; drive async generators with `asgiref.sync.async_to_sync`, not pytest-asyncio.
6. **[2026-11-30] `/q/{token}` is a secret that appears in URLs**
   Do instead: log `request.resolver_match.route`, never `request.path`; use the formatters in `api/logs.py` (they redact `/q/…`); keep proxy and gunicorn access logs off.
```

If a category would exceed ten items, drop the lowest-value item as the file's curation rules say.

- [ ] **Step 7: Final verification**

```bash
uv run pytest -q
TEST_REDIS_URL=redis://127.0.0.1:6379/1 uv run pytest -q
docker compose exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < db/tests/001_integrity.sql
cd frontend && npm run build
```

Expected: every test passes in both runs (two fewer skips in the second); the integrity SQL ends without error; the frontend builds.

Check each "Done when" item in the spec:

| Spec criterion | Evidence |
|---|---|
| Order appears on the kitchen screen in under a second with the alert; ready status reaches the guest in under a second | Task 6 Step 7 items 1–2; Task 7 Step 3 item 3; Task 11 Step 10 item 3 (through Caddy) |
| Worker stopped: within 15 seconds. Redis stopped: within 3 seconds. Streams disabled: within 10 seconds. No order lost | Task 11 Step 10 items 5–6; Task 6 Step 7 item 8; `test_catches_up_from_the_database_when_nothing_is_published`, `test_without_redis_it_polls_the_database` |
| Guest frames hold only `id` and `type`, never another visit | `test_guest_frames_carry_only_an_id_and_a_type`, `test_guest_stream_delivers_only_the_guests_own_visit_and_never_a_payload` |
| `dinebridge_worker` reads `domain_event`, updates four columns of `outbox_entry`, nothing else | `test_worker_grants_are_exactly_what_delivery_needs`, `test_worker_cannot_touch_anything_else` |
| Estimate moves later behind other orders and is fixed once ready | `test_units_ahead_in_the_queue_push_the_estimate_later`, `test_frozen_once_ready_and_no_longer_counted_as_load` |
| S3 upload served from `MEDIA_PUBLIC_BASE_URL`; earlier photos load after the copy | `test_an_upload_goes_to_the_bucket_when_configured`, `test_copy_media_to_bucket_copies_once_and_reports_what_is_missing`; Task 8 Step 9 with a real bucket |
| Backup produced a dump, restored it, wrote `LAST_SUCCESS` | Task 11 Step 9 |
| `/readyz` 503 within 60 seconds of stopping the worker, `ok` after restart | `test_outbox_lag_degrades_and_then_fails`; Task 10 Step 7; Task 11 Step 10 item 5 |
| No `POSTGRES_PASSWORD` in the API container; JSON logs with `request_id`; no QR token in logs | Task 11 Step 9 and Step 10 item 7; `test_the_access_line_names_the_route_and_never_the_qr_token`, `test_formatters_redact_the_token_in_djangos_own_request_warnings` |
| pytest and frontend build green in CI | GitHub Actions run on the pushed branch |

Anything marked "note it as open" in Tasks 8, 9 and 11 (real bucket, Sentry DSN, bucket copy of backups) must be listed in the pull request description if it was not done.

- [ ] **Step 8: Commit**

```bash
git add README.md docs/api.md docs/schema.md docs/deployment.md docs/aws-trial.md .claude/napkin.md
git commit -m "docs: event streams, live ETA, storage, backups, readiness and the phase 2 upgrade procedure"
```
