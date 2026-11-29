"""Two outlets of one restaurant: a role at one of them is no role at the other."""
import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import dispatch, staff
from api.db import execute, one
from tests.factory import (go_on_duty, member, post, put, scan, scan_and_order, set_ctx, set_gate,
                           sibling_outlet, staff_client)


def counts(restaurant):
    """What a refused request must leave unchanged at an outlet."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return one("""SELECT (SELECT count(*) FROM audit_event WHERE outlet_id = %s) AS audits,
                         (SELECT count(*) FROM domain_event WHERE outlet_id = %s) AS events,
                         (SELECT count(*) FROM floor_duty WHERE outlet_id = %s AND on_duty_until > now()) AS on_duty,
                         (SELECT count(*) FROM dining_visit WHERE outlet_id = %s) AS visits""",
               [restaurant.outlet_id] * 4)


def test_a_waiter_of_one_outlet_can_do_nothing_on_the_floor_of_a_sibling_outlet(alpha):
    two = sibling_outlet(alpha)
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    owner = staff_client(alpha.owner_email)  # tenant-wide: the owner works at both outlets

    # Outlet two: a table waiting to be confirmed, with a call.
    set_gate(two, "ACCEPT_FIRST_ORDER")
    guest = Client()
    order = scan_and_order(guest, two, key="outlet-two-order")
    request_id = post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    before = counts(two)
    visit = f"/api/v1/staff/visits/{order['visit_id']}"
    call = f"/api/v1/staff/service-requests/{request_id}"
    refused = [put(ravi, f"/api/v1/staff/outlets/{two.outlet_id}/duty", {"on_duty": True}),
               put(ravi, f"/api/v1/staff/tables/{two.table_id}/waiter", {"user_id": str(ravi_id)}),
               post(ravi, f"/api/v1/staff/tables/{two.table_id}/open", {}),
               post(ravi, f"{visit}/accept", {}),
               post(ravi, f"{visit}/void", {"reason": "Not our guest"}),
               post(ravi, f"{call}/claim", {}),
               post(ravi, f"{call}/release", {}),
               post(ravi, f"{call}/resolve", {})]
    assert [response.status_code for response in refused] == [403] * 8
    assert counts(two) == before

    # The same table, accepted, with food at the pass.
    assert post(owner, f"{visit}/accept", {}).status_code == 200
    set_ctx(two.tenant_id, two.owner_id)
    line_id = order["lines"][0]["id"]
    staff.progress_line(line_id, two.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(line_id, two.owner_id, "READY", 2, 2, "")
    delivery = f"/api/v1/staff/deliveries/{one('SELECT id FROM delivery_task WHERE outlet_id = %s', [two.outlet_id])['id']}"
    before = counts(two)
    refused = [post(ravi, f"{delivery}/claim", {}), post(ravi, f"{delivery}/release", {}),
               post(ravi, f"{delivery}/served", {"lines": {line_id: 2}}), post(ravi, f"{visit}/void", {}),
               ravi.get(f"/api/v1/staff/outlets/{two.outlet_id}/tasks"),
               ravi.get(f"/api/v1/staff/outlets/{two.outlet_id}/duty")]
    assert [response.status_code for response in refused] == [403] * 6
    assert counts(two) == before
    set_ctx(two.tenant_id, two.owner_id)
    assert one("SELECT ready_qty FROM order_line WHERE id = %s", [line_id])["ready_qty"] == 2
    assert one("SELECT status, assigned_to_id FROM service_request WHERE id = %s", [request_id]) == {
        "status": "OPEN", "assigned_to_id": None}


def test_work_at_one_outlet_is_never_routed_to_a_waiter_of_a_sibling_outlet(alpha):
    two = sibling_outlet(alpha)
    asha_id, asha = member(two, "WAITER", "asha")
    go_on_duty(asha, two)
    assert put(asha, f"/api/v1/staff/tables/{two.table_id}/waiter", {"user_id": str(asha_id)}).status_code == 200
    owner = staff_client(alpha.owner_email)
    # She is on duty, but not here: neither a manager nor the database puts outlet one's table in her section.
    given = put(owner, f"/api/v1/staff/tables/{alpha.table_id}/waiter", {"user_id": str(asha_id)})
    assert given.status_code == 409 and given.json()["code"] == "NOT_ON_DUTY"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("UPDATE dining_table SET waiter_id = %s WHERE id = %s", [asha_id, alpha.table_id])
    assert dispatch.on_duty(alpha.outlet_id, asha_id) is False and dispatch.route(alpha.table_id) is None

    guest = Client()
    order = scan_and_order(guest, alpha, key="outlet-one-order")
    request_id = post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "READY", 2, 2, "")
    assert one("SELECT assigned_to_id FROM service_request WHERE id = %s", [request_id])["assigned_to_id"] is None
    task = one("SELECT id, assigned_to_id FROM delivery_task WHERE outlet_id = %s", [alpha.outlet_id])
    assert task["assigned_to_id"] is None
    # Nor can a manager hand her outlet one's work, or she take it.
    for path in (f"/api/v1/staff/service-requests/{request_id}", f"/api/v1/staff/deliveries/{task['id']}"):
        handed = post(owner, f"{path}/assign", {"user_id": str(asha_id)})
        assert handed.status_code == 409 and handed.json()["code"] == "NOT_ON_DUTY"
        assert post(asha, f"{path}/claim", {}).status_code == 403
    assert asha.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").status_code == 403
    # Her own outlet's snapshot shows nothing of outlet one.
    snapshot = asha.get(f"/api/v1/staff/outlets/{two.outlet_id}/tasks").json()
    assert (snapshot["requests"], snapshot["deliveries"]) == ([], [])
    scan(Client(), two)  # and a table of hers still routes to her
    set_ctx(two.tenant_id, two.owner_id)
    assert dispatch.route(two.table_id) == asha_id


def test_the_kitchen_order_entry_and_moving_stop_at_the_outlets_edge_too(alpha):
    two = sibling_outlet(alpha)
    order = scan_and_order(Client(), two, key="outlet-two-order")
    line_id = order["lines"][0]["id"]
    _, cook = member(alpha, "KITCHEN", "cook")
    _, manager = member(alpha, "MANAGER", "manager")  # a manager of outlet one only
    set_ctx(two.tenant_id, two.owner_id)
    staff.progress_line(line_id, two.owner_id, "PREPARING", 2, 1, "")
    before = counts(two)
    body = {"lines": [{"offering_id": str(two.offering_id), "quantity": 1, "expected_version": 1,
                       "expected_price_paise": 29900, "option_ids": [], "notes": ""}]}
    refused = [post(cook, f"/api/v1/staff/orders/{order['id']}/progress", {"to_state": "READY"}),
               post(cook, f"/api/v1/staff/lines/{line_id}/undo", {"expected_revision": 2}),
               post(manager, f"/api/v1/staff/lines/{line_id}/undo", {"expected_revision": 2, "reason": "x"}),
               post(manager, f"/api/v1/staff/tables/{two.table_id}/orders", body, HTTP_IDEMPOTENCY_KEY="across-outlets"),
               post(manager, f"/api/v1/staff/visits/{order['visit_id']}/move", {"to_table_id": str(alpha.table_id)}),
               post(manager, f"/api/v1/staff/orders/{order['id']}/seen", {})]
    assert [response.status_code for response in refused] == [403] * 6
    assert counts(two) == before
    # Nor does a manager of outlet one pull a party of their own outlet onto outlet two's table.
    mine = scan_and_order(Client(), alpha, key="outlet-one-order")
    across = post(manager, f"/api/v1/staff/visits/{mine['visit_id']}/move", {"to_table_id": str(two.table_id)})
    assert across.status_code == 404 and across.json()["code"] == "TABLE_NOT_FOUND"
    set_ctx(two.tenant_id, two.owner_id)
    assert one("SELECT table_id FROM dining_visit WHERE id = %s", [mine["visit_id"]])["table_id"] == alpha.table_id
    assert one("SELECT count(*) AS n FROM orders WHERE outlet_id = %s", [two.outlet_id])["n"] == 1
