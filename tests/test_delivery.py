"""Ready food: one delivery task per visit, kept in step with the ready units of its lines."""
import uuid

import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import dispatch, staff, streams
from api.db import all_rows, execute, one
from api.errors import DomainError
from tests.factory import (event_types, go_on_duty, make_table, member, order_body, patch, post, put, scan,
                           scan_and_order, set_ctx, set_gate, staff_client)
from tests.test_stream_routes import GUEST, event_ids, events_in, read_stream, sse


def line_ids(order):
    return [line["id"] for line in order["lines"]]


def two_line_order(restaurant):
    """One visit with two orders of two units each. Returns (first line id, second line id, visit id)."""
    guest = Client()
    first = scan_and_order(guest, restaurant, key="delivery-order-one")
    second = post(guest, "/api/v1/orders", order_body(restaurant), HTTP_IDEMPOTENCY_KEY="delivery-order-two").json()
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return first["lines"][0]["id"], second["lines"][0]["id"], first["visit_id"]


def make_ready(restaurant, line_id, quantity=2):
    """Queued to ready as the owner. Leaves the line at revision 3."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    staff.progress_line(line_id, restaurant.owner_id, "PREPARING", quantity, 1, "")
    staff.progress_line(line_id, restaurant.owner_id, "READY", quantity, 2, "")


def tasks(restaurant):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return all_rows("""SELECT id, status, assigned_to_id, assigned_at, acknowledged_at, closed_by_id
                       FROM delivery_task ORDER BY created_at, id""")


def action(client, task_id, name, body=None):
    return post(client, f"/api/v1/staff/deliveries/{task_id}/{name}", body or {})


def shown(client, restaurant, task_id):
    """What the task card showed: {line_id: ready_qty}, read from the staff snapshot as the screen does."""
    listed = client.get(f"/api/v1/staff/outlets/{restaurant.outlet_id}/tasks").json()["deliveries"]
    return {"lines": {line["line_id"]: line["ready_qty"]
                      for task in listed if task["id"] == str(task_id) for line in task["lines"]}}


def serve(client, restaurant, task_id):
    """ "Served" as the waiter view sends it: with the lines and quantities it rendered."""
    return action(client, task_id, "served", shown(client, restaurant, task_id))


def waiter_with_table(restaurant, name="ravi"):
    user_id, client = member(restaurant, "WAITER", name)
    go_on_duty(client, restaurant)
    assert put(client, f"/api/v1/staff/tables/{restaurant.table_id}/waiter", {"user_id": str(user_id)}).status_code == 200
    return user_id, client


# --- the task follows the buckets ---------------------------------------------------------------

def test_the_first_ready_unit_opens_one_task_and_more_ready_units_join_it(alpha):
    ravi_id, _ = waiter_with_table(alpha)
    first, second, _ = two_line_order(alpha)
    staff.progress_line(first, alpha.owner_id, "PREPARING", 2, 1, "")
    assert tasks(alpha) == []
    staff.progress_line(first, alpha.owner_id, "READY", 1, 2, "")
    opened = tasks(alpha)
    assert [(task["status"], task["assigned_to_id"]) for task in opened] == [("OPEN", ravi_id)]
    assert opened[0]["assigned_at"] is not None
    assert event_types(alpha)[-2:] == ["line.progress", "delivery.opened"]
    staff.progress_line(first, alpha.owner_id, "READY", 1, 3, "")
    make_ready(alpha, second)
    assert [task["id"] for task in tasks(alpha)] == [opened[0]["id"]]
    assert event_types(alpha).count("delivery.opened") == 1


def test_with_no_waiter_on_duty_at_the_table_the_task_is_unassigned(alpha):
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    assert [(task["status"], task["assigned_to_id"], task["assigned_at"]) for task in tasks(alpha)] == [("OPEN", None, None)]
    payload = one("SELECT payload FROM domain_event WHERE event_type = 'delivery.opened'")["payload"]
    assert payload == {"task_id": str(tasks(alpha)[0]["id"]), "table_id": str(alpha.table_id), "assigned_to_id": None}


def test_serving_the_last_ready_unit_closes_the_task_as_done(alpha):
    first, second, _ = two_line_order(alpha)
    make_ready(alpha, first)
    make_ready(alpha, second)
    staff.progress_line(first, alpha.owner_id, "SERVED", 2, 3, "")
    assert tasks(alpha)[0]["status"] == "OPEN"  # the second line is still at the pass
    staff.progress_line(second, alpha.owner_id, "SERVED", 2, 3, "")
    done = tasks(alpha)[0]
    assert (done["status"], done["closed_by_id"]) == ("DONE", alpha.owner_id)
    assert event_types(alpha)[-2:] == ["line.progress", "delivery.done"]
    # Food that becomes ready later is a new task.
    guest_line = scan_and_order(Client(), alpha, key="a-later-order")["lines"][0]["id"]
    make_ready(alpha, guest_line)
    assert sorted(task["status"] for task in tasks(alpha)) == ["DONE", "OPEN"]


def test_cancelling_the_last_ready_unit_closes_the_task_as_cancelled(alpha):
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    staff.progress_line(first, alpha.owner_id, "CANCELLED", 2, 3, "Dropped", "READY")
    assert tasks(alpha)[0]["status"] == "CANCELLED"
    assert event_types(alpha)[-2:] == ["line.progress", "delivery.cancelled"]


def test_the_database_allows_one_active_task_per_visit_and_checks_its_state(alpha):
    first, _, visit_id = two_line_order(alpha)
    make_ready(alpha, first)
    scope = [alpha.tenant_id, alpha.outlet_id, visit_id]
    with pytest.raises(DatabaseError, match="delivery_task_active_visit_uq"), transaction.atomic():
        execute("INSERT INTO delivery_task(tenant_id, outlet_id, visit_id) VALUES (%s, %s, %s)", scope)
    with pytest.raises(DatabaseError, match="delivery_task_state_check"), transaction.atomic():  # acknowledged needs a person
        execute("UPDATE delivery_task SET status = 'ACKNOWLEDGED', acknowledged_at = now() WHERE visit_id = %s", [visit_id])
    with pytest.raises(DatabaseError, match="delivery_task_state_check"), transaction.atomic():  # closed needs who and when
        execute("UPDATE delivery_task SET status = 'DONE' WHERE visit_id = %s", [visit_id])


# --- acting on a task ---------------------------------------------------------------------------

def test_served_on_a_task_moves_every_ready_unit_with_one_ledger_row_per_line(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    first, second, _ = two_line_order(alpha)
    make_ready(alpha, first)
    make_ready(alpha, second, quantity=1)  # one unit of the second line is still queued
    task_id = tasks(alpha)[0]["id"]
    snapshot = ravi.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()["deliveries"]
    assert [(task["id"], task["table_label"], task["assigned_to_name"]) for task in snapshot] == [
        (str(task_id), "T1", "Ravi Tester")]
    assert sorted((line["line_id"], line["ready_qty"]) for line in snapshot[0]["lines"]) == sorted(
        [(first, 2), (second, 1)])

    assert action(ravi, task_id, "claim").json()["status"] == "ACKNOWLEDGED"
    carried = shown(ravi, alpha, task_id)
    served = action(ravi, task_id, "served", carried)
    assert served.status_code == 200 and served.json()["status"] == "DONE", served.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    rows = all_rows("""SELECT line_id, quantity, actor_id FROM line_progress_event
                       WHERE to_state = 'SERVED' ORDER BY quantity DESC""")
    assert [(str(row["line_id"]), row["quantity"], row["actor_id"]) for row in rows] == [
        (first, 2, ravi_id), (second, 1, ravi_id)]
    assert one("SELECT served_qty, queued_qty FROM order_line WHERE id = %s", [second]) == {"served_qty": 1, "queued_qty": 1}
    assert event_types(alpha)[-3:] == ["line.progress", "line.progress", "delivery.done"]
    assert tasks(alpha)[0]["closed_by_id"] == ravi_id
    closed = action(ravi, task_id, "served", carried)
    assert closed.status_code == 409 and closed.json()["code"] == "TASK_CLOSED"


def test_a_waiter_serves_an_unassigned_task_and_is_recorded_but_not_a_colleagues(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    _, cook = member(alpha, "KITCHEN", "cook")
    first, second, _ = two_line_order(alpha)
    make_ready(alpha, first)
    task_id = tasks(alpha)[0]["id"]
    assert action(cook, task_id, "served").status_code == 403       # the kitchen never marks served
    assert action(cook, task_id, "claim").status_code == 403
    carried = shown(ravi, alpha, task_id)
    assert action(ravi, task_id, "served", carried).json()["code"] == "NOT_ON_DUTY"
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    assert action(ravi, task_id, "claim").status_code == 200
    taken = action(asha, task_id, "served", carried)
    assert taken.status_code == 409 and taken.json()["details"] == {"holder_name": "Ravi"}
    assert action(ravi, task_id, "release").status_code == 200
    assert action(asha, task_id, "served", carried).status_code == 200
    done = tasks(alpha)[0]
    assert (done["status"], done["assigned_to_id"], done["closed_by_id"]) == ("DONE", asha_id, asha_id)


def test_a_manager_assigns_a_delivery_and_take_over_follows_the_delivery_timing(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    owner = staff_client(alpha.owner_email)
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    task_id = tasks(alpha)[0]["id"]
    assert action(ravi, task_id, "assign", {"user_id": str(ravi_id)}).status_code == 403
    assert action(owner, task_id, "assign", {"user_id": str(ravi_id)}).status_code == 200
    assert action(asha, task_id, "claim").json()["code"] == "TASK_TAKEN"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE delivery_task SET assigned_at = assigned_at - interval '239 seconds' WHERE id = %s", [task_id])
    assert action(asha, task_id, "claim").json()["code"] == "TASK_TAKEN"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE delivery_task SET assigned_at = assigned_at - interval '1 second' WHERE id = %s", [task_id])
    assert action(asha, task_id, "claim").status_code == 200
    assert tasks(alpha)[0]["assigned_to_id"] == asha_id
    payloads = [row["payload"] for row in all_rows(
        "SELECT payload FROM domain_event WHERE event_type IN ('delivery.assigned', 'delivery.acknowledged') ORDER BY id")]
    assert payloads == [{"task_id": str(task_id), "table_id": str(alpha.table_id), "assigned_to_id": str(ravi_id)},
                        {"task_id": str(task_id), "table_id": str(alpha.table_id)}]


def test_marking_one_line_served_is_never_blocked_by_who_holds_the_task(alpha):
    _, ravi = waiter_with_table(alpha)
    _, asha = member(alpha, "WAITER", "asha")
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    action(ravi, tasks(alpha)[0]["id"], "claim")
    served = patch(asha, f"/api/v1/staff/lines/{first}/progress",
                   {"to_state": "SERVED", "quantity": 2, "expected_revision": 3})
    assert served.status_code == 200, served.content
    assert tasks(alpha)[0]["status"] == "DONE"


def test_going_off_duty_returns_an_unanswered_delivery_to_the_pool(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    assert tasks(alpha)[0]["assigned_to_id"] == ravi_id
    put(ravi, f"/api/v1/staff/outlets/{alpha.outlet_id}/duty", {"on_duty": False})
    assert tasks(alpha)[0]["assigned_to_id"] is None


# --- isolation ----------------------------------------------------------------------------------

def test_delivery_tasks_are_for_staff_of_the_restaurant_only(alpha, beta):
    first, _, _ = two_line_order(beta)
    make_ready(beta, first)
    task_id = tasks(beta)[0]["id"]
    for context in ((beta.tenant_id, None), (alpha.tenant_id, alpha.owner_id), (beta.tenant_id, alpha.owner_id)):
        set_ctx(*context)  # a guest of the restaurant, another restaurant's owner, a non-member
        assert one("SELECT count(*) AS n FROM delivery_task")["n"] == 0, context
        assert execute("UPDATE delivery_task SET status = 'CANCELLED' WHERE id = %s", [task_id]) == 0
    set_ctx(beta.tenant_id, beta.owner_id)
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("DELETE FROM delivery_task WHERE id = %s", [task_id])
    assert one("SELECT has_table_privilege('dinebridge_worker', 'delivery_task', 'SELECT') AS ok")["ok"] is False
    assert one("SELECT tenant_id, outlet_id FROM resolve_entity('delivery', %s)", [task_id]) == {
        "tenant_id": beta.tenant_id, "outlet_id": beta.outlet_id}
    owner = staff_client(alpha.owner_email)
    for name in ("assign", "claim", "release", "served"):
        assert action(owner, task_id, name, {"user_id": None}).status_code == 403
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DomainError) as caught:
        dispatch.serve_delivery(task_id, alpha.owner_id, frozenset({"OWNER"}), {})
    assert caught.value.code == "DELIVERY_NOT_FOUND"


def test_the_tables_snapshot_says_what_is_waiting_at_each_table(alpha):
    ravi_id, _ = waiter_with_table(alpha)
    guest = Client()
    order = scan_and_order(guest, alpha)
    post(guest, "/api/v1/service-requests", {"kind": "BILL"})
    make_ready(alpha, order["lines"][0]["id"], quantity=1)
    table = staff.tables_snapshot(alpha.outlet_id)["tables"][0]
    assert (table["status"], table["waiter_id"], table["order_count"], table["ready_units"]) == ("OPEN", str(ravi_id), 1, 1)
    assert (table["open_requests"], table["bill_requests"], table["unseen_orders"]) == (1, 1, 0)
    assert table["confirmed_at"] is not None and table["waiting_since"] is not None


def test_guests_never_hear_about_deliveries():
    mine = "11111111-1111-1111-1111-111111111111"
    for kind in ("delivery.opened", "delivery.assigned", "delivery.acknowledged", "delivery.released",
                 "delivery.done", "delivery.cancelled"):
        event = {"id": 1, "type": kind, "visit_id": mine, "payload": {"task_id": "t", "table_id": "x"}}
        assert streams.guest_frame(event, mine) is None, kind


# --- added while implementing -------------------------------------------------------------------

@pytest.fixture
def quick_streams(monkeypatch):
    monkeypatch.setattr(streams, "LIFETIME_SECONDS", 0.2)
    monkeypatch.setattr(streams, "CATCHUP_SECONDS", 0.05)
    monkeypatch.setattr(streams, "FALLBACK_POLL_SECONDS", 0.05)


def test_a_guests_stream_and_table_view_say_nothing_about_who_carries_the_food(alpha, quick_streams):
    """Through the routes, with every delivery event except .cancelled really in the outlet's log."""
    ravi_id, ravi = waiter_with_table(alpha)
    owner = staff_client(alpha.owner_email)
    guest = Client()
    order = scan_and_order(guest, alpha)
    cursor = max(event_ids(alpha).values())
    make_ready(alpha, order["lines"][0]["id"])
    task_id = tasks(alpha)[0]["id"]
    assert action(ravi, task_id, "claim").status_code == 200
    assert action(ravi, task_id, "release").status_code == 200
    assert action(owner, task_id, "assign", {"user_id": str(ravi_id)}).status_code == 200
    assert serve(ravi, alpha, task_id).status_code == 200
    assert event_types(alpha)[-8:] == ["line.progress", "line.progress", "delivery.opened", "delivery.acknowledged",
                                       "delivery.released", "delivery.assigned", "line.progress", "delivery.done"]

    stream = read_stream(sse(guest, GUEST, HTTP_LAST_EVENT_ID=str(cursor)))
    heard = events_in(stream)
    assert [event["type"] for event in heard] == ["line.progress"] * 3
    assert all(set(event) == {"id", "type"} for event in heard)
    view = guest.get("/api/v1/table")
    assert view.status_code == 200 and view.json()["orders"][0]["lines"][0]["served_qty"] == 2
    for body in (stream, view.content.decode(), guest.get("/api/v1/orders").content.decode()):
        for leaked in ("delivery", "task_id", str(task_id), str(ravi_id), "Ravi", "assigned"):
            assert leaked not in body, leaked


def test_an_answered_delivery_stays_with_a_waiter_who_goes_off_duty(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    task_id = tasks(alpha)[0]["id"]
    assert action(ravi, task_id, "claim").status_code == 200
    put(ravi, f"/api/v1/staff/outlets/{alpha.outlet_id}/duty", {"on_duty": False})
    kept = tasks(alpha)[0]
    assert (kept["status"], kept["assigned_to_id"]) == ("ACKNOWLEDGED", ravi_id)  # on the manager's list
    listed = staff_client(alpha.owner_email).get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()["deliveries"]
    assert [(task["id"], task["assignee_on_duty"]) for task in listed] == [(str(task_id), False)]


# --- review fixes: "Served" covers only what the waiter saw; tasks follow the visit ---------------

def test_served_covers_only_the_lines_the_waiter_was_shown(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    guest = Client()
    first = scan_and_order(guest, alpha, key="shown-one")["lines"][0]["id"]
    second = post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="shown-two").json()["lines"][0]["id"]
    third = post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="shown-three").json()["lines"][0]["id"]
    make_ready(alpha, first)
    make_ready(alpha, second, quantity=1)
    task_id = tasks(alpha)[0]["id"]
    assert action(ravi, task_id, "claim").status_code == 200
    carried = shown(ravi, alpha, task_id)
    assert carried == {"lines": {first: 2, second: 1}}
    make_ready(alpha, third)                       # plated after Ravi left the pass
    staff.progress_line(second, alpha.owner_id, "PREPARING", 1, 3, "")
    staff.progress_line(second, alpha.owner_id, "READY", 1, 4, "")   # and one more unit of a line he carries

    served = action(ravi, task_id, "served", carried)
    assert served.status_code == 200 and served.json()["status"] == "DONE", served.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    state = {str(row["id"]): (row["ready_qty"], row["served_qty"])
             for row in all_rows("SELECT id, ready_qty, served_qty FROM order_line")}
    assert state == {first: (0, 2), second: (1, 1), third: (2, 0)}
    # What stayed at the pass is a new task, routed like any other: nobody has answered it.
    after = sorted(tasks(alpha), key=lambda task: task["status"])  # both were created at this instant
    assert [(task["status"], task["assigned_to_id"], task["closed_by_id"]) for task in after] == [
        ("DONE", ravi_id, ravi_id), ("OPEN", ravi_id, None)]
    assert event_types(alpha)[-4:] == ["line.progress", "line.progress", "delivery.done", "delivery.opened"]
    listed = ravi.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()["deliveries"]
    assert [(task["id"], sorted((line["line_id"], line["ready_qty"]) for line in task["lines"])) for task in listed] == [
        (str(after[1]["id"]), sorted([(second, 1), (third, 2)]))]


def test_served_with_a_stale_quantity_is_a_conflict_and_changes_nothing(alpha):
    _, ravi = waiter_with_table(alpha)
    first, second, _ = two_line_order(alpha)
    make_ready(alpha, first)
    make_ready(alpha, second)
    task_id = tasks(alpha)[0]["id"]
    carried = shown(ravi, alpha, task_id)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.undo_line(second, alpha.owner_id, frozenset({"OWNER"}), 3, "")  # the kitchen took one plate back
    before = len(event_types(alpha))
    stale = action(ravi, task_id, "served", carried)
    assert stale.status_code == 409 and stale.json()["code"] == "REVISION_CONFLICT", stale.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert all_rows("SELECT ready_qty, served_qty FROM order_line ORDER BY ready_qty") == [
        {"ready_qty": 0, "served_qty": 0}, {"ready_qty": 2, "served_qty": 0}]
    assert tasks(alpha)[0]["status"] == "OPEN" and len(event_types(alpha)) == before
    assert one("SELECT count(*) AS n FROM line_progress_event WHERE to_state = 'SERVED'")["n"] == 0
    refreshed = shown(ravi, alpha, task_id)
    assert refreshed == {"lines": {first: 2}}
    # A line of another visit is never served through this task either.
    table_id, qr_raw = make_table(alpha, "T2")
    other = scan_and_order(Client(), alpha, key="another-table", qr_raw=qr_raw)["lines"][0]["id"]
    make_ready(alpha, other)
    foreign = action(ravi, task_id, "served", {"lines": {first: 2, other: 2}})
    assert foreign.status_code == 409 and foreign.json()["code"] == "REVISION_CONFLICT"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM line_progress_event WHERE to_state = 'SERVED'")["n"] == 0


@pytest.mark.parametrize("body", [{}, {"lines": {}}, {"lines": None}, {"lines": {"not-a-line": 1}},
                                  {"lines": ["x"]}, {"lines": "all"}])
def test_served_without_the_lines_it_covers_is_refused(alpha, body):
    _, ravi = waiter_with_table(alpha)
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    task_id = tasks(alpha)[0]["id"]
    for payload in (body, {"lines": {first: 0}}):
        refused = action(ravi, task_id, "served", payload)
        assert refused.status_code in (400, 422), refused.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT ready_qty FROM order_line WHERE id = %s", [first])["ready_qty"] == 2
    assert tasks(alpha)[0]["status"] == "OPEN"


def test_serving_part_of_a_line_leaves_the_rest_at_the_pass(alpha):
    _, ravi = waiter_with_table(alpha)
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    task_id = tasks(alpha)[0]["id"]
    assert action(ravi, task_id, "served", {"lines": {first: 1}}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT ready_qty, served_qty FROM order_line WHERE id = %s", [first]) == {"ready_qty": 1, "served_qty": 1}
    assert sorted(task["status"] for task in tasks(alpha)) == ["DONE", "OPEN"]


def test_served_works_while_the_visit_is_in_checkout(alpha):
    _, ravi = waiter_with_table(alpha)
    first, _, visit_id = two_line_order(alpha)
    make_ready(alpha, first)
    staff.start_checkout(visit_id, alpha.owner_id)
    task_id = tasks(alpha)[0]["id"]
    assert serve(ravi, alpha, task_id).status_code == 200
    assert tasks(alpha)[0]["status"] == "DONE"
    assert one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"] == "CHECKOUT"


def test_releasing_a_table_closes_a_delivery_task_that_was_left_on_it(alpha):
    """A release only happens with nothing live on the visit, so its task should already be closed.
    One that older code left open must not outlive the visit."""
    owner = staff_client(alpha.owner_email)
    visit_id = post(owner, f"/api/v1/staff/tables/{alpha.table_id}/open", {}).json()["visit_id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("INSERT INTO delivery_task(tenant_id, outlet_id, visit_id) VALUES (%s, %s, %s)",
            [alpha.tenant_id, alpha.outlet_id, visit_id])
    assert post(owner, f"/api/v1/staff/visits/{visit_id}/void", {}).status_code == 200
    left = tasks(alpha)[0]
    assert (left["status"], left["closed_by_id"]) == ("CANCELLED", alpha.owner_id)
    assert event_types(alpha)[-2:] == ["delivery.cancelled", "visit.voided"]


def test_the_snapshot_lists_no_task_of_a_visit_that_has_ended(alpha):
    guest = Client()
    order = scan_and_order(guest, alpha)
    assert post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).status_code == 201
    make_ready(alpha, order["lines"][0]["id"])
    owner = staff_client(alpha.owner_email)
    listed = owner.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()
    assert (len(listed["requests"]), len(listed["deliveries"])) == (1, 1)
    # As after a rollback to code that ends a visit without closing its tasks.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE dining_visit SET status = 'VOID', closed_at = now() WHERE id = %s", [order["visit_id"]])
    listed = owner.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()
    assert (listed["requests"], listed["deliveries"]) == ([], [])


def test_a_call_at_a_table_waiting_to_be_confirmed_is_listed(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    guest = Client()
    scan(guest, alpha)
    assert post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).status_code == 201
    listed = staff_client(alpha.owner_email).get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()
    assert len(listed["requests"]) == 1 and len(listed["pending_visits"]) == 1


def test_a_delivery_whose_waiter_left_after_answering_can_be_claimed(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    asha_id, asha = member(alpha, "WAITER", "asha")
    go_on_duty(asha, alpha)
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    task_id = tasks(alpha)[0]["id"]
    assert action(ravi, task_id, "claim").status_code == 200
    assert action(asha, task_id, "claim").json()["code"] == "TASK_TAKEN"
    put(ravi, f"/api/v1/staff/outlets/{alpha.outlet_id}/duty", {"on_duty": False})
    assert action(asha, task_id, "claim").status_code == 200
    held = tasks(alpha)[0]
    assert (held["status"], held["assigned_to_id"]) == ("ACKNOWLEDGED", asha_id)


def test_served_refuses_a_list_of_more_than_200_lines(alpha):
    _, ravi = waiter_with_table(alpha)
    first, _, _ = two_line_order(alpha)
    make_ready(alpha, first)
    task_id = tasks(alpha)[0]["id"]
    too_many = {"lines": {str(uuid.uuid4()): 1 for _ in range(201)}}
    refused = action(ravi, task_id, "served", too_many)
    assert refused.status_code == 400, refused.content
    assert tasks(alpha)[0]["status"] != "DONE"
    assert serve(ravi, alpha, task_id).status_code == 200
