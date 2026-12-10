"""The delivery worker: its database role, the notify trigger, and delivery itself."""
import json
import logging
import uuid

import psycopg
import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from api import outbox, services
from api.db import all_rows, one
from api.management.commands import run_outbox
from dinebridge.settings import _worker_database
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


@pytest.mark.django_db(transaction=True)
def test_a_row_locked_elsewhere_delays_the_outlets_later_events_instead_of_being_overtaken(
        worker_db, committed, monkeypatch):
    monkeypatch.setattr(outbox, "LOCK_TIMEOUT_MS", 150, raising=False)
    restaurant = _unique_restaurant()
    ids = _emit(restaurant, 2)
    sent = []

    def publish(channel, message):
        sent.append((channel, json.loads(message)))

    with psycopg.connect(**settings.WORKER_DATABASE) as other:  # not autocommit: it holds the lock
        other.execute("SELECT 1 FROM outbox_entry WHERE event_id = %s FOR UPDATE", [ids[0]])
        # The pass gives up after the lock timeout, as a failed one, and publishes nothing.
        assert outbox.deliver_batch(worker_db, publish) == (0, 1)
        assert sent == []
        other.rollback()
    row = worker_db.execute("SELECT attempts, processed_at FROM outbox_entry WHERE event_id = %s", [ids[0]]).fetchone()
    assert row == {"attempts": 0, "processed_at": None}  # waiting for a lock is not a failed publish
    assert outbox.deliver_batch(worker_db, publish) == (2, 0)
    assert _ids_sent(sent) == ids


@pytest.mark.django_db(transaction=True)
def test_a_row_that_keeps_failing_is_reported_at_error_once(worker_db, committed, caplog):
    restaurant = _unique_restaurant()
    event_id = _emit(restaurant)[0]
    worker_db.execute("UPDATE outbox_entry SET attempts = %s WHERE event_id = %s",
                      [outbox.STUCK_ATTEMPTS - 2, event_id])

    def broken(channel, message):
        raise ConnectionError("redis is down")

    def errors_after_another_failure():
        caplog.clear()
        worker_db.execute("UPDATE outbox_entry SET next_attempt_at = now() WHERE event_id = %s", [event_id])
        with caplog.at_level(logging.WARNING, logger="api.outbox"):
            assert outbox.deliver_batch(worker_db, broken) == (0, 1)
        return [record for record in caplog.records if record.levelno >= logging.ERROR]

    assert errors_after_another_failure() == []  # attempt 19
    stuck = errors_after_another_failure()       # attempt 20
    assert len(stuck) == 1 and stuck[0].event_id == event_id and stuck[0].attempts == outbox.STUCK_ATTEMPTS
    assert str(restaurant.outlet_id) in stuck[0].getMessage()
    assert errors_after_another_failure() == []  # attempt 21: still retried, not reported again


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
    # The advisory lock was released with the connection: a second run can take it. A run that
    # could not would stand by and deliver nothing.
    later = _emit(restaurant, 1)
    answers = iter([False, False])
    outbox.run(lambda channel, message: sent.append((channel, json.loads(message))),
               lambda: next(answers, True), poll_seconds=0.05, alive=lambda: beats.append(1))
    assert _ids_sent(sent) == ids + later
    assert beats == [1, 1]


def test_the_publishing_client_does_not_retry():
    """A retry inside publish would hold the delivery transaction, and its row locks, far longer
    than the socket timeouts."""
    with override_settings(REDIS_URL="redis://127.0.0.1:1/0"):
        options = run_outbox.redis_client().connection_pool.connection_kwargs
    assert options["retry"].get_retries() == 0
    assert options["socket_timeout"] == 2 and options["socket_connect_timeout"] == 2


def test_worker_database_copies_the_default_databases_options(monkeypatch):
    for name in ("WORKER_DATABASE_URL", "WORKER_DB_USER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WORKER_DB_PASSWORD", "worker-secret")
    default = {"HOST": "db.internal", "PORT": 5433, "NAME": "dinebridge", "USER": "dinebridge_app",
               "PASSWORD": "app-secret",
               "OPTIONS": {"sslmode": "verify-full", "sslrootcert": "/etc/ssl/rds.pem",
                           # Django's own settings, not libpq's: psycopg.connect would reject them.
                           "pool": True, "isolation_level": 1, "server_side_binding": True, "assume_role": "x",
                           # Never the web role's identity.
                           "user": "someone", "password": "else"}}
    assert _worker_database(default) == {
        "host": "db.internal", "port": 5433, "dbname": "dinebridge", "user": "dinebridge_worker",
        "password": "worker-secret", "sslmode": "verify-full", "sslrootcert": "/etc/ssl/rds.pem"}
    assert _worker_database({"HOST": "h", "NAME": "n"}) == {
        "host": "h", "dbname": "n", "user": "dinebridge_worker", "password": "worker-secret"}
    monkeypatch.setenv("WORKER_DATABASE_URL", "postgresql://worker@elsewhere/db?sslmode=require")
    assert _worker_database(default) == {"conninfo": "postgresql://worker@elsewhere/db?sslmode=require"}


def test_run_outbox_refuses_to_start_without_redis():
    with override_settings(REDIS_URL=""), pytest.raises(CommandError):
        call_command("run_outbox")
