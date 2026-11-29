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
