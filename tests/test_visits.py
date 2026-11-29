"""Staff confirm, reject, open and release tables (api/visits.py)."""
import json

import pytest
from django.test import Client

from api import dispatch, staff, streams, visits
from api.db import all_rows, execute, one
from api.errors import DomainError
from tests.factory import (event_types, go_on_duty, make_staff, make_table, order_body, post, scan,
                           scan_and_order, set_ctx, set_gate, staff_client)


def held_order(restaurant):
    """A guest's first order under ACCEPT_FIRST_ORDER. Returns (guest client, order)."""
    set_gate(restaurant, "ACCEPT_FIRST_ORDER")
    guest = Client()
    return guest, scan_and_order(guest, restaurant, key="held-order-one")


def open_path(table_id):
    return f"/api/v1/staff/tables/{table_id}/open"


def visit_path(visit_id, action):
    return f"/api/v1/staff/visits/{visit_id}/{action}"


def test_accept_releases_the_held_orders_oldest_first_and_tells_the_kitchen(alpha):
    guest, first = held_order(alpha)
    second = post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="held-order-two").json()
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE orders SET placed_at = placed_at - interval '1 minute' WHERE id = %s", [first["id"]])
    owner = staff_client(alpha.owner_email)

    accepted = post(owner, visit_path(first["visit_id"], "accept"), {})
    assert accepted.status_code == 200 and accepted.json()["status"] == "OPEN", accepted.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visit = one("SELECT status, confirmed_at, confirmed_by_id FROM dining_visit WHERE id = %s", [first["visit_id"]])
    assert visit["status"] == "OPEN" and visit["confirmed_at"] is not None
    assert visit["confirmed_by_id"] == alpha.owner_id
    released = all_rows("""SELECT event_type, payload FROM domain_event WHERE outlet_id = %s
                           ORDER BY id DESC LIMIT 3""", [alpha.outlet_id])[::-1]
    assert [event["event_type"] for event in released] == ["visit.opened", "order.placed", "order.placed"]
    assert [event["payload"]["order_id"] for event in released[1:]] == [first["id"], second["id"]]
    assert [str(line["order_id"]) for line in staff.kitchen_queue(alpha.outlet_id)] == [first["id"], second["id"]]
    assert one("SELECT action FROM audit_event WHERE entity_id = %s AND action = 'visit.accepted'",
               [first["visit_id"]]) is not None
    # Accepting again (a second waiter, a double tap) changes nothing.
    events_before = len(event_types(alpha))
    assert post(owner, visit_path(first["visit_id"], "accept"), {}).status_code == 200
    assert len(event_types(alpha)) == events_before


def test_reject_cancels_the_held_lines_ends_every_access_and_frees_the_table(alpha):
    guest, order = held_order(alpha)
    owner = staff_client(alpha.owner_email)
    without_reason = post(owner, visit_path(order["visit_id"], "void"), {})
    assert without_reason.status_code == 422 and without_reason.json()["code"] == "REASON_REQUIRED"
    rejected = post(owner, visit_path(order["visit_id"], "void"), {"reason": "Nobody at the table"})
    assert rejected.status_code == 200 and rejected.json()["status"] == "VOID", rejected.content

    set_ctx(alpha.tenant_id, alpha.owner_id)
    visit = one("SELECT status, closed_at, checkout_at FROM dining_visit WHERE id = %s", [order["visit_id"]])
    assert visit["status"] == "VOID" and visit["closed_at"] is not None and visit["checkout_at"] is None
    line_id = order["lines"][0]["id"]
    assert one("SELECT queued_qty, cancelled_qty, revision FROM order_line WHERE id = %s", [line_id]) == {
        "queued_qty": 0, "cancelled_qty": 2, "revision": 2}
    assert one("SELECT from_state, to_state, quantity, reason FROM line_progress_event WHERE line_id = %s",
               [line_id]) == {"from_state": "QUEUED", "to_state": "CANCELLED", "quantity": 2,
                              "reason": "Nobody at the table"}
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert one("SELECT count(*) AS n FROM browser_access WHERE table_id = %s AND revoked_at IS NULL",
               [alpha.table_id])["n"] == 0
    assert one("SELECT count(*) AS n FROM closure_record")["n"] == 0
    assert one("SELECT reason FROM audit_event WHERE action = 'visit.voided'")["reason"] == "Nobody at the table"
    types = event_types(alpha)
    assert types[-1] == "visit.voided" and "order.placed" not in types
    assert staff.kitchen_queue(alpha.outlet_id) == []
    assert guest.get("/api/v1/orders").status_code == 401

    # The table is free: the next scan belongs to a new visit.
    again = scan_and_order(Client(), alpha, key="after-the-reject")
    assert again["visit_id"] != order["visit_id"] and again["display_ref"] == "T1-2-1"


@pytest.mark.parametrize("answered", [False, True])
def test_rejecting_a_pending_table_finishes_its_call_too(alpha, answered):
    guest, order = held_order(alpha)
    request_id = post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    owner = staff_client(alpha.owner_email)
    if answered:
        go_on_duty(owner, alpha)
        assert post(owner, f"/api/v1/staff/service-requests/{request_id}/claim", {}).status_code == 200
    rejected = post(owner, visit_path(order["visit_id"], "void"), {"reason": "Nobody at the table"})
    assert rejected.status_code == 200 and rejected.json()["status"] == "VOID", rejected.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    call = one("SELECT status, resolved_at, resolved_by_id FROM service_request WHERE id = %s", [request_id])
    assert call["status"] == "RESOLVED" and call["resolved_at"] is not None and call["resolved_by_id"] == alpha.owner_id
    assert dispatch.tasks_snapshot(alpha.outlet_id)["requests"] == []
    # The table is free and the next party's call is a new one.
    again = Client()
    scan(again, alpha)
    fresh = post(again, "/api/v1/service-requests", {"kind": "WAITER"})
    assert fresh.status_code == 201 and fresh.json()["id"] != request_id


def test_staff_open_a_table_and_its_first_order_goes_straight_to_the_kitchen(alpha):
    set_gate(alpha, "STAFF_OPENS")
    owner = staff_client(alpha.owner_email)
    opened = post(owner, open_path(alpha.table_id), {})
    assert opened.status_code == 201 and opened.json()["status"] == "OPEN", opened.content
    again = post(owner, open_path(alpha.table_id), {})
    assert again.status_code == 200 and again.json()["visit_id"] == opened.json()["visit_id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visit = one("SELECT confirmed_at, confirmed_by_id FROM dining_visit WHERE id = %s", [opened.json()["visit_id"]])
    assert visit["confirmed_at"] is not None and visit["confirmed_by_id"] == alpha.owner_id
    assert event_types(alpha) == ["visit.opened"]

    order = scan_and_order(Client(), alpha)
    assert order["held"] is False and order["visit_id"] == opened.json()["visit_id"]
    assert event_types(alpha)[-1] == "order.placed"


def test_opening_a_table_where_guests_are_waiting_points_at_them_instead(alpha):
    _, order = held_order(alpha)
    refused = post(staff_client(alpha.owner_email), open_path(alpha.table_id), {})
    assert refused.status_code == 409 and refused.json()["code"] == "VISIT_PENDING"
    assert refused.json()["details"] == {"visit_id": order["visit_id"]}
    set_ctx(alpha.tenant_id)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [order["visit_id"]])["status"] == "PENDING"


def test_a_table_is_released_only_when_nothing_live_is_on_it(alpha):
    owner = staff_client(alpha.owner_email)
    empty = post(owner, open_path(alpha.table_id), {}).json()["visit_id"]
    assert post(owner, visit_path(empty, "void"), {}).status_code == 200  # no reason needed to release
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT reason FROM audit_event WHERE action = 'visit.voided'")["reason"] == "Table released"

    order = scan_and_order(Client(), alpha)
    refused = post(owner, visit_path(order["visit_id"], "void"), {"reason": "Guests left"})
    assert refused.status_code == 409 and refused.json()["code"] == "VISIT_HAS_ORDERS"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "CANCELLED", 2, 1, "Guests left", "QUEUED")
    assert post(owner, visit_path(order["visit_id"], "void"), {"reason": "Guests left"}).status_code == 200
    # A visit that is over cannot be voided again.
    assert post(owner, visit_path(order["visit_id"], "void"), {"reason": "again"}).json()["code"] == "VISIT_CLOSED"


def test_a_visit_in_checkout_is_closed_through_billing_not_voided(alpha):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    refused = post(staff_client(alpha.owner_email), visit_path(order["visit_id"], "void"), {"reason": "x"})
    assert refused.status_code == 409 and refused.json()["code"] == "INVALID_VISIT_STATE"


@pytest.mark.parametrize("role, allowed", [("MANAGER", True), ("WAITER", True), ("KITCHEN", False), ("CASHIER", False)])
def test_owners_managers_and_waiters_confirm_tables_and_nobody_else(alpha, role, allowed):
    _, order = held_order(alpha)
    second_table, _ = make_table(alpha, "T2")
    make_staff(alpha, role, "member@alpha.invalid")
    member = staff_client("member@alpha.invalid")
    opened = post(member, open_path(second_table), {})
    accepted = post(member, visit_path(order["visit_id"], "accept"), {})
    released = post(member, visit_path(opened.json().get("visit_id", order["visit_id"]), "void"), {"reason": "x"})
    expected = [201, 200, 200] if allowed else [403, 403, 403]
    assert [opened.status_code, accepted.status_code, released.status_code] == expected
    set_ctx(alpha.tenant_id)
    status = one("SELECT status FROM dining_visit WHERE id = %s", [order["visit_id"]])["status"]
    assert status == ("OPEN" if allowed else "PENDING")


def test_guests_are_told_that_their_visit_changed_and_nothing_more():
    mine, other = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    for kind in ("visit.pending", "visit.opened", "visit.voided", "order.held"):
        event = {"id": 7, "type": kind, "visit_id": mine, "payload": {"table_id": "the-table", "order_id": "x"}}
        frame = streams.guest_frame(event, mine)
        assert json.loads(frame.split("data: ", 1)[1]) == {"id": 7, "type": kind}
        assert streams.guest_frame({**event, "visit_id": other}, mine) is None


def test_a_table_of_a_deactivated_outlet_cannot_be_opened(alpha):
    owner = staff_client(alpha.owner_email)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert execute("UPDATE outlet SET active = false WHERE id = %s", [alpha.outlet_id]) == 1
    refused = post(owner, open_path(alpha.table_id), {})
    assert refused.status_code == 404 and refused.json()["code"] == "TABLE_NOT_FOUND", refused.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM dining_visit")["n"] == 0
    with pytest.raises(DomainError) as refusal:  # the service itself, not only the route in front of it
        visits.open_table(alpha.table_id, alpha.owner_id)
    assert refusal.value.code == "TABLE_NOT_FOUND"
