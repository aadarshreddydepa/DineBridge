"""The kitchen's ticket button, and undoing a mis-tapped move on the append-only ledger."""
import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import dispatch, staff, streams
from api.db import all_rows, execute, one
from tests.factory import event_types, member, order_body, patch, post, scan_and_order, set_ctx, staff_client


def progress(client, line_id, to_state, revision, quantity=2, **extra):
    return patch(client, f"/api/v1/staff/lines/{line_id}/progress",
                 {"to_state": to_state, "quantity": quantity, "expected_revision": revision, **extra})


def undo(client, line_id, revision, reason=None):
    body = {"expected_revision": revision, **({"reason": reason} if reason is not None else {})}
    return post(client, f"/api/v1/staff/lines/{line_id}/undo", body)


def line_row(restaurant, line_id):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return one("""SELECT queued_qty, preparing_qty, ready_qty, served_qty, revision, ready_at, served_at
                  FROM order_line WHERE id = %s""", [line_id])


def ledger(restaurant, line_id):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return all_rows("""SELECT id, from_state, to_state, quantity, line_revision, reason, reverses_id
                       FROM line_progress_event WHERE line_id = %s ORDER BY id""", [line_id])


@pytest.fixture
def kitchen(alpha):
    """An order of two units and a signed-in cook. Returns (line id, cook client, cook id)."""
    line_id = scan_and_order(Client(), alpha)["lines"][0]["id"]
    cook_id, cook = member(alpha, "KITCHEN", "cook")
    return line_id, cook, cook_id


def test_a_cook_undoes_their_own_tap_and_the_ledger_keeps_both_rows(alpha, kitchen):
    line_id, cook, _ = kitchen
    assert progress(cook, line_id, "PREPARING", 1).status_code == 200
    assert progress(cook, line_id, "READY", 2).status_code == 200
    ready = line_row(alpha, line_id)
    assert ready["ready_qty"] == 2 and ready["ready_at"] is not None
    assert one("SELECT status FROM delivery_task")["status"] == "OPEN"

    undone = undo(cook, line_id, 3)
    assert undone.status_code == 200 and undone.json() == {
        "queued_qty": 0, "preparing_qty": 2, "ready_qty": 0, "served_qty": 0, "cancelled_qty": 0, "revision": 4}
    assert line_row(alpha, line_id)["ready_at"] is None  # nothing is ready any more
    rows = ledger(alpha, line_id)
    assert [(row["from_state"], row["to_state"], row["line_revision"], row["reverses_id"]) for row in rows] == [
        ("QUEUED", "PREPARING", 2, None), ("PREPARING", "READY", 3, None), ("READY", "PREPARING", 4, rows[1]["id"])]
    assert rows[2]["reason"] == "Undo" and rows[2]["quantity"] == 2
    # The emptied delivery task is closed as cancelled, not as done.
    assert one("SELECT status FROM delivery_task")["status"] == "CANCELLED"
    assert event_types(alpha)[-2:] == ["line.reverted", "delivery.cancelled"]
    payload = one("SELECT payload FROM domain_event WHERE event_type = 'line.reverted'")["payload"]
    assert payload == {"line_id": line_id, "from_state": "READY", "to_state": "PREPARING", "quantity": 2}
    audit = one("SELECT before_state, after_state FROM audit_event WHERE action = 'line.progress_undone'")
    assert (audit["before_state"]["ready_qty"], audit["after_state"]["ready_qty"]) == (2, 0)


def test_an_undo_cannot_be_undone_and_only_the_latest_move_can(alpha, kitchen):
    line_id, cook, _ = kitchen
    progress(cook, line_id, "PREPARING", 1)
    assert undo(cook, line_id, 2).status_code == 200
    again = undo(cook, line_id, 3)
    assert again.status_code == 409 and again.json()["code"] == "UNDO_NOT_LATEST"
    stale = undo(cook, line_id, 2)
    assert stale.status_code == 409 and stale.json()["code"] == "REVISION_CONFLICT"
    assert len(ledger(alpha, line_id)) == 2
    untouched = scan_and_order(Client(), alpha, key="an-untouched-order")["lines"][0]["id"]
    assert undo(cook, untouched, 1).json()["code"] == "UNDO_NOT_LATEST"  # nobody has moved it: nothing to undo


def test_a_cancellation_cannot_be_undone(alpha, kitchen):
    line_id, _, _ = kitchen
    owner = staff_client(alpha.owner_email)
    assert progress(owner, line_id, "CANCELLED", 1, quantity=1, from_state="QUEUED", reason="Out of stock").status_code == 200
    refused = undo(owner, line_id, 2, "changed my mind")
    assert refused.status_code == 409 and refused.json()["code"] == "UNDO_NOT_ALLOWED"


def test_the_time_to_undo_your_own_tap_runs_out(alpha, kitchen, settings):
    line_id, cook, _ = kitchen
    progress(cook, line_id, "PREPARING", 1)
    # Every row of a test is written at the same instant, so the window is closed by shrinking it.
    settings.SERVICE_TIMINGS = {**settings.SERVICE_TIMINGS, "UNDO_OWN_SECONDS": -1}
    late = undo(cook, line_id, 2)
    assert late.status_code == 409 and late.json()["code"] == "UNDO_EXPIRED"
    assert line_row(alpha, line_id)["revision"] == 2


def test_a_manager_undoes_anyones_move_with_a_reason_within_fifteen_minutes(alpha, kitchen, settings):
    line_id, cook, _ = kitchen
    owner = staff_client(alpha.owner_email)
    progress(cook, line_id, "PREPARING", 1)
    missing = undo(owner, line_id, 2)
    assert missing.status_code == 422 and missing.json()["code"] == "REASON_REQUIRED"
    assert undo(owner, line_id, 2, "Wrong table").status_code == 200
    assert ledger(alpha, line_id)[-1]["reason"] == "Wrong table"
    progress(cook, line_id, "PREPARING", 3)
    settings.SERVICE_TIMINGS = {**settings.SERVICE_TIMINGS, "UNDO_MANAGER_SECONDS": -1}
    assert undo(owner, line_id, 4, "Too late").json()["code"] == "UNDO_EXPIRED"


def test_someone_else_cannot_undo_and_the_undoer_needs_the_role_for_the_move(alpha, kitchen):
    line_id, cook, _ = kitchen
    _, other_cook = member(alpha, "KITCHEN", "second")
    _, waiter = member(alpha, "WAITER", "ravi")
    _, cashier = member(alpha, "CASHIER", "cashier")
    progress(cook, line_id, "PREPARING", 1)
    assert undo(other_cook, line_id, 2).status_code == 403   # not their tap, not a manager
    assert undo(waiter, line_id, 2).status_code == 403       # a waiter may not move lines to preparing
    assert undo(cashier, line_id, 2).status_code == 403      # the route itself is closed to cashiers
    progress(cook, line_id, "READY", 2)
    assert progress(waiter, line_id, "SERVED", 3).status_code == 200
    assert undo(cook, line_id, 4).status_code == 403         # the kitchen cannot touch a served move
    assert undo(waiter, line_id, 4).status_code == 200
    assert line_row(alpha, line_id)["revision"] == 5


def test_undoing_served_puts_the_food_back_at_the_pass_even_during_checkout(alpha, kitchen):
    line_id, cook, _ = kitchen
    _, waiter = member(alpha, "WAITER", "ravi")
    progress(cook, line_id, "PREPARING", 1)
    progress(cook, line_id, "READY", 2)
    progress(waiter, line_id, "SERVED", 3)
    served = line_row(alpha, line_id)
    assert served["served_at"] is not None
    assert one("SELECT status FROM delivery_task")["status"] == "DONE"
    visit_id = one("SELECT o.visit_id FROM orders o JOIN order_line ol ON ol.order_id = o.id WHERE ol.id = %s",
                   [line_id])["visit_id"]
    staff.start_checkout(visit_id, alpha.owner_id)

    assert undo(waiter, line_id, 4).status_code == 200
    back = line_row(alpha, line_id)
    assert (back["ready_qty"], back["served_qty"], back["served_at"]) == (2, 0, None)
    assert back["ready_at"] == served["ready_at"]  # it is ready again, since when it first was
    statuses = sorted(row["status"] for row in all_rows("SELECT status FROM delivery_task"))
    assert statuses == ["DONE", "OPEN"]  # a new task: someone has to carry it again
    assert staff.reconciliation(visit_id)["outstanding_units"] == 2  # and billing waits for it


def test_an_undo_keeps_the_one_delivery_task_in_step_while_other_food_is_ready(alpha, kitchen):
    line_id, cook, _ = kitchen
    other = scan_and_order(Client(), alpha, key="a-second-order")["lines"][0]["id"]
    _, waiter = member(alpha, "WAITER", "ravi")
    for line in (line_id, other):
        progress(cook, line, "PREPARING", 1)
        progress(cook, line, "READY", 2)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    task_id = one("SELECT id FROM delivery_task")["id"]

    # One dish goes back to the stove: the task shrinks, it is not cancelled.
    assert undo(cook, other, 3).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert all_rows("SELECT id, status FROM delivery_task") == [{"id": task_id, "status": "OPEN"}]
    assert [str(line["line_id"]) for line in dispatch.tasks_snapshot(alpha.outlet_id)["deliveries"][0]["lines"]] == [line_id]
    assert "delivery.cancelled" not in event_types(alpha)

    # The first dish is carried out (task done), the second is ready again (a new task), and then
    # the "served" turns out to be a mis-tap: its units join the task that is open, no third one.
    assert progress(waiter, line_id, "SERVED", 3).status_code == 200
    assert progress(cook, other, "READY", 4).status_code == 200
    assert undo(waiter, line_id, 4).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert sorted(row["status"] for row in all_rows("SELECT status FROM delivery_task")) == ["DONE", "OPEN"]
    ready = dispatch.tasks_snapshot(alpha.outlet_id)["deliveries"]
    assert len(ready) == 1 and sorted(str(line["line_id"]) for line in ready[0]["lines"]) == sorted([line_id, other])
    assert event_types(alpha).count("delivery.opened") == 2


def test_the_database_rejects_a_reverse_pair_without_a_reversed_event_and_a_second_reversal(alpha, kitchen):
    line_id, cook, cook_id = kitchen
    progress(cook, line_id, "PREPARING", 1)
    first = ledger(alpha, line_id)[0]["id"]
    insert = """INSERT INTO line_progress_event(tenant_id, outlet_id, line_id, from_state, to_state, quantity,
                                                line_revision, actor_id, reason, reverses_id)
                VALUES (%s, %s, %s, %s, %s, 1, 3, %s, %s, %s)"""
    scope = [alpha.tenant_id, alpha.outlet_id, line_id]
    for row in (["PREPARING", "QUEUED", cook_id, "Undo", None],     # a reverse pair that reverses nothing
                ["QUEUED", "PREPARING", cook_id, "Undo", first],    # a forward pair claiming to be an undo
                ["PREPARING", "QUEUED", cook_id, None, first],      # an undo without a reason
                ["PREPARING", "QUEUED", cook_id, "Undo", 999999]):  # an event that does not exist
        with pytest.raises(DatabaseError), transaction.atomic():
            execute(insert, [*scope, *row])
    execute(insert, [*scope, "PREPARING", "QUEUED", cook_id, "Undo", first])
    with pytest.raises(DatabaseError), transaction.atomic():        # an event is reversed at most once
        execute(insert, [*scope, "PREPARING", "QUEUED", cook_id, "Undo", first])


def test_guests_hear_that_a_line_went_back():
    mine = "11111111-1111-1111-1111-111111111111"
    frame = streams.guest_frame({"id": 8, "type": "line.reverted", "visit_id": mine, "payload": {"line_id": "x"}}, mine)
    assert frame == 'id: 8\ndata: {"id":8,"type":"line.reverted"}\n\n'


# --- the ticket button --------------------------------------------------------------------------

def bulk(client, order_id, to_state):
    return post(client, f"/api/v1/staff/orders/{order_id}/progress", {"to_state": to_state})


def test_the_ticket_button_moves_every_line_of_the_order_in_one_step(alpha):
    guest = Client()
    order = scan_and_order(guest, alpha)
    body = order_body(alpha)
    body["lines"].append({**body["lines"][0], "notes": "Extra spicy", "quantity": 1})
    two_lines = post(guest, "/api/v1/orders", body, HTTP_IDEMPOTENCY_KEY="two-line-order").json()
    cook_id, cook = member(alpha, "KITCHEN", "cook")

    started = bulk(cook, two_lines["id"], "PREPARING")
    assert started.status_code == 200, started.content
    assert sorted(move["quantity"] for move in started.json()["moved"]) == [1, 2]
    assert {move["revision"] for move in started.json()["moved"]} == {2}
    set_ctx(alpha.tenant_id, alpha.owner_id)
    lines = all_rows("SELECT queued_qty, preparing_qty FROM order_line WHERE order_id = %s", [two_lines["id"]])
    assert sorted((line["queued_qty"], line["preparing_qty"]) for line in lines) == [(0, 1), (0, 2)]
    assert one("SELECT queued_qty FROM order_line WHERE order_id = %s", [order["id"]])["queued_qty"] == 2  # another order
    assert one("SELECT count(*) AS n FROM line_progress_event WHERE actor_id = %s", [cook_id])["n"] == 2
    assert one("SELECT seen_by_id FROM orders WHERE id = %s", [two_lines["id"]])["seen_by_id"] == cook_id
    assert event_types(alpha)[-2:] == ["line.progress", "line.progress"]

    assert bulk(cook, two_lines["id"], "READY").status_code == 200
    assert event_types(alpha)[-3:] == ["line.progress", "line.progress", "delivery.opened"]
    nothing = bulk(cook, two_lines["id"], "READY")
    assert nothing.status_code == 409 and nothing.json()["code"] == "INVALID_PROGRESS"
    # Each line of the ticket can still be undone by itself.
    line_id = started.json()["moved"][0]["line_id"]
    assert undo(cook, line_id, 3).status_code == 200


def test_the_ticket_button_is_for_the_kitchen_and_never_serves(alpha):
    order = scan_and_order(Client(), alpha)
    _, waiter = member(alpha, "WAITER", "ravi")
    _, cook = member(alpha, "KITCHEN", "cook")
    assert bulk(waiter, order["id"], "PREPARING").status_code == 403
    assert bulk(cook, order["id"], "SERVED").status_code == 400
    assert bulk(cook, order["id"], "PREPARING").status_code == 200
