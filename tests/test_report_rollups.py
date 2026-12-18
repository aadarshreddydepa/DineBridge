from datetime import UTC, datetime, time, timedelta
from uuid import uuid4

import psycopg
import pytest
from django.conf import settings as django_settings
from django.test import Client
from psycopg.rows import dict_row

from api import report_rollups
from api.db import all_rows, one
from database.migrate import connection_options
from tests.factory import make_restaurant, scan_and_order, set_ctx, staff_client


@pytest.fixture
def owner_db():
    with psycopg.connect(autocommit=True, row_factory=dict_row,
                         **connection_options(django_settings.DATABASES["default"]["NAME"])) as conn:
        yield conn


@pytest.mark.django_db(transaction=True)
def test_materialized_counts_match_live_and_late_service_undo_invalidates_them(owner_db, settings):
    settings.REPORTS_ENABLED = True
    outlet = make_restaurant(f"rollup-{uuid4().hex[:8]}")
    order = scan_and_order(Client(), outlet)
    line = order["lines"][0]["id"]
    old = datetime.combine(datetime.now(UTC).date() - timedelta(days=4), time(12), UTC)
    owner_db.execute("UPDATE orders SET placed_at = %s WHERE id = %s", [old, order["id"]])
    day = owner_db.execute("SELECT outlet_business_date(%s, %s) AS day", [outlet.outlet_id, old]).fetchone()["day"]
    with owner_db.transaction():
        owner_db.execute("UPDATE order_line SET queued_qty = 0, served_qty = 2 WHERE id = %s", [line])
        for before, after, revision in (("QUEUED", "PREPARING", 2), ("PREPARING", "READY", 3)):
            owner_db.execute("""
                INSERT INTO line_progress_event(tenant_id, outlet_id, line_id, from_state, to_state,
                                                quantity, line_revision, actor_id, occurred_at)
                VALUES (%s, %s, %s, %s, %s, 2, %s, %s, %s)
                """, [outlet.tenant_id, outlet.outlet_id, line, before, after, revision, outlet.owner_id,
                      old + timedelta(seconds=30 * (revision - 1))])
        served = owner_db.execute("""
            INSERT INTO line_progress_event(tenant_id, outlet_id, line_id, from_state, to_state,
                                            quantity, line_revision, actor_id, occurred_at)
            VALUES (%s, %s, %s, 'READY', 'SERVED', 2, 4, %s, %s) RETURNING id
            """, [outlet.tenant_id, outlet.outlet_id, line, outlet.owner_id, old + timedelta(seconds=120)]).fetchone()["id"]
    # Leave a current order outside the rollup and include both dates in the same report.
    scan_and_order(Client(), outlet, key="rollup-current-order")
    today = owner_db.execute("SELECT outlet_business_date(%s, now()) AS day", [outlet.outlet_id]).fetchone()["day"]
    client = staff_client(outlet.owner_email)

    def report(name):
        response = client.get(f"/api/v1/staff/outlets/{outlet.outlet_id}/reports/{name}?from={day}&to={today}")
        assert response.status_code == 200, response.content
        return response.json()

    live_items, live_hours, live_overview = report("items"), report("hours"), report("overview")
    live_service, live_staff = report("service"), report("staff")
    assert live_items["totals"]["served_units"] == 2
    assert live_hours["totals"]["orders"] == 2
    assert live_hours["totals"]["ordered_units"] == 4
    assert live_staff["totals"]["average_pass_seconds"] == 60
    assert {row["kind"] for row in live_service["rows"]} >= {"PREPARATION", "PASS_WAIT", "ORDER_TO_TABLE"}
    assert report_rollups.candidates(owner_db, outlet.outlet_id, day, day, 200) == [
        {"outlet_id": outlet.outlet_id, "business_date": day},
    ]
    assert report_rollups.refresh_day(owner_db, outlet.outlet_id, day)
    assert not report_rollups.refresh_day(owner_db, outlet.outlet_id, day)
    assert not report_rollups.refresh_day(owner_db, outlet.outlet_id, today, force=True)
    assert report_rollups.candidates(owner_db, outlet.outlet_id, day, day, 200) == []
    assert report("items") == live_items
    assert report("hours") == live_hours
    assert report("overview") == live_overview
    assert report("service") == live_service
    assert report("staff") == live_staff

    with owner_db.transaction():
        owner_db.execute("UPDATE order_line SET ready_qty = 2, served_qty = 0 WHERE id = %s", [line])
        owner_db.execute("""
            INSERT INTO line_progress_event(tenant_id, outlet_id, line_id, from_state, to_state,
                                            quantity, line_revision, actor_id, reverses_id, reason)
            VALUES (%s, %s, %s, 'SERVED', 'READY', 2, 5, %s, %s, 'Late correction')
            """, [outlet.tenant_id, outlet.outlet_id, line, outlet.owner_id, served])
    # Both a live query on a dirty day and its subsequent refreshed snapshot reflect the undo.
    assert report("items")["totals"]["served_units"] == 0
    assert report("staff")["totals"]["served_units"] == 0
    assert {row["kind"] for row in report("service")["rows"]} == {"PREPARATION"}
    assert report("hours") == live_hours
    assert report_rollups.refresh_day(owner_db, outlet.outlet_id, day)
    assert report("items")["totals"]["served_units"] == 0

    # Date-rule changes invalidate closed snapshots even if the old setting is then restored.
    for cutover in ("05:15", "04:00"):
        owner_db.execute("UPDATE outlet_billing_settings SET day_start = %s WHERE outlet_id = %s", [cutover, outlet.outlet_id])
    assert owner_db.execute("SELECT dirty FROM report_activity_day WHERE outlet_id = %s AND business_date = %s",
                            [outlet.outlet_id, day]).fetchone()["dirty"]
    set_ctx()
    assert all_rows("SELECT outlet_id FROM report_activity_day WHERE outlet_id = %s", [outlet.outlet_id]) == []


@pytest.mark.django_db(transaction=True)
def test_a_refresh_skips_a_day_while_another_transaction_can_change_it(owner_db):
    outlet = make_restaurant(f"snapshot-{uuid4().hex[:8]}")
    order = scan_and_order(Client(), outlet)
    old = datetime.combine(datetime.now(UTC).date() - timedelta(days=4), time(12), UTC)
    day = owner_db.execute("SELECT outlet_business_date(%s, %s) AS day", [outlet.outlet_id, old]).fetchone()["day"]
    with psycopg.connect(autocommit=True, **connection_options(django_settings.DATABASES["default"]["NAME"])) as writer:
        with writer.transaction():
            writer.execute("UPDATE orders SET placed_at = %s WHERE id = %s", [old, order["id"]])
            assert not report_rollups.refresh_day(owner_db, outlet.outlet_id, day)
    assert report_rollups.refresh_day(owner_db, outlet.outlet_id, day)
    set_ctx(outlet.tenant_id, outlet.owner_id)
    assert one("SELECT orders FROM report_order_hour_day WHERE outlet_id = %s AND business_date = %s",
               [outlet.outlet_id, day]) == {"orders": 1}
    set_ctx()
