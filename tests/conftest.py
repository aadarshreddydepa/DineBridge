import os
import time

import psycopg
import pytest
from django.conf import settings
from django.core.cache import cache
from django.test import Client
from psycopg import sql

from db.migrate import apply_migrations, connection_options
from db.set_app_password import set_password
from tests.factory import make_restaurant


def _is_local_host(host):
    """Loopback or a Unix socket directory. The rebuild drops a database and resets a cluster-wide role."""
    return host in ("127.0.0.1", "localhost", "::1") or host.startswith("/")


@pytest.fixture(scope="session")
def django_db_setup():
    """Rebuild the test database from db/migrations as the owner. Django creates nothing."""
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


@pytest.fixture(autouse=True)
def _database_and_cache(db):
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def frozen_limit_clock(monkeypatch):
    """Rate limits use fixed windows; a test counting up to a limit must not straddle a window boundary."""
    now = time.time()
    monkeypatch.setattr("api.security.limits.time.time", lambda: now)


@pytest.fixture
def client():
    return Client(enforce_csrf_checks=True, SERVER_NAME="localhost")


@pytest.fixture
def alpha():
    return make_restaurant("alpha")


@pytest.fixture
def beta():
    return make_restaurant("beta", display_name="Beta Diner")
