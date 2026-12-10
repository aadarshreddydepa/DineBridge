"""Live ready-time estimates: the formula in api/eta.py and the places that expose it."""
import uuid
from datetime import datetime, timedelta, timezone

from django.test import Client

from api import eta, services, staff
from api.db import execute, one
from tests.factory import login, make_table, patch, scan_and_order, set_ctx, set_gate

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


def test_a_held_order_at_one_table_adds_no_load_to_another_tables_estimate(alpha):
    _, second_qr = make_table(alpha, "T2")
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    held = scan_and_order(Client(), alpha, key="held-at-table-two", qr_raw=second_qr)
    assert held["held"] is True
    set_gate(alpha, "NONE")
    order = scan_and_order(Client(), alpha, key="open-at-table-one")
    assert order["held"] is False
    set_ctx(alpha.tenant_id, alpha.owner_id)
    # The held order was sent first: if it counted, its two units would stand ahead of this one's.
    execute("UPDATE orders SET placed_at = placed_at - interval '5 minutes' WHERE id = %s", [held["id"]])
    set_pace(alpha, 1, 10)
    assert eta.line_estimates(alpha.outlet_id) == {line_of(order): placed_at(order) + minutes(20)}
    assert [line["line_id"] for line in staff.kitchen_queue(alpha.outlet_id)] == [line_of(order)]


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
