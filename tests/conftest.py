import os
import time

import psycopg
import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import Client
from psycopg import sql
from psycopg.rows import dict_row

from api.games import store as games_store
from database.migrate import apply_migrations, connection_options
from database.set_app_password import set_password
from tests.factory import make_restaurant, set_ctx


def _is_local_host(host):
    """Loopback or a Unix socket directory. The rebuild drops a database and resets a cluster-wide role."""
    return host in ("127.0.0.1", "localhost", "::1") or host.startswith("/")


@pytest.fixture(scope="session")
def django_db_setup():
    """Rebuild the test database from database/migrations as the owner. Django creates nothing."""
    name = settings.DATABASES["default"]["NAME"]
    if not name.endswith("_test"):
        pytest.exit(f"Refusing to rebuild database {name!r}: name must end in _test")
    with psycopg.connect(autocommit=True, **connection_options(dbname="postgres")) as admin:
        if not (_is_local_host(admin.info.host) or os.environ.get("ALLOW_REMOTE_TEST_DB") == "1"):
            pytest.exit(f"Refusing to rebuild a test database on {admin.info.host!r}: the owner connection "
                        "must point at a local server (set ALLOW_REMOTE_TEST_DB=1 to override)")
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with psycopg.connect(autocommit=True, **connection_options(dbname=name)) as conn:
        apply_migrations(conn, log=lambda message: None)
        set_password(conn, settings.DATABASES["default"]["PASSWORD"])
        set_password(conn, settings.WORKER_DATABASE["password"], role="dinebridge_worker")


@pytest.fixture(autouse=True)
def _database_and_cache(db):
    cache.clear()
    games_store.reset()   # a new in-process game store for each test (with TEST_REDIS_URL, cache.clear flushed it)
    yield
    cache.clear()


class GameClock:
    """The time game code sees. Tests move it; nothing sleeps."""

    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at

    def tick(self, seconds):
        self.at += seconds
        return self.at


@pytest.fixture
def game_clock(monkeypatch):
    # 2027-01-15 08:00 UTC, a Friday afternoon in Asia/Kolkata.
    game_time = GameClock(1_800_000_000.0)
    monkeypatch.setattr("api.games.clock.now", game_time)
    return game_time


@pytest.fixture
def frozen_limit_clock(monkeypatch):
    """Rate limits use fixed windows; a test counting up to a limit must not straddle a window boundary."""
    now = time.time()
    monkeypatch.setattr("api.security.limits.time.time", lambda: now)


@pytest.fixture
def client():
    return Client(enforce_csrf_checks=True, SERVER_NAME="localhost")


@pytest.fixture
def raw_outlet():
    return make_restaurant(configured=False)


@pytest.fixture
def alpha():
    return make_restaurant("alpha")


@pytest.fixture
def beta():
    return make_restaurant("beta", display_name="Beta Diner")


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
    # These tests run in autocommit: the context they set would stay on the connection.
    set_ctx()
