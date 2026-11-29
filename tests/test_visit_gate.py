"""How a visit starts: outlet.visit_gate, the PENDING state and held orders."""
import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import eta, staff
from api.db import all_rows, execute, one
from api.errors import DomainError
from tests.factory import (event_types, login, make_staff, order_body, patch, post, scan, scan_and_order,
                           set_ctx, set_gate, staff_client)


def visit_of(restaurant):
    """The newest visit of the restaurant's first table."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return one("""SELECT id, status, confirmed_at, confirmed_by_id FROM dining_visit
                  WHERE table_id = %s ORDER BY visit_number DESC LIMIT 1""", [restaurant.table_id])


def test_existing_outlets_keep_no_gate_and_new_ones_hold_the_first_order(alpha):
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT visit_gate FROM outlet WHERE id = %s", [alpha.outlet_id])["visit_gate"] == "NONE"
    created = one("""INSERT INTO outlet(tenant_id, brand_id, slug, name)
                     VALUES (%s, %s, 'new', 'New') RETURNING visit_gate""", [alpha.tenant_id, alpha.brand_id])
    assert created["visit_gate"] == "ACCEPT_FIRST_ORDER"


def test_without_a_gate_the_first_order_opens_the_visit_and_reaches_the_kitchen(alpha):
    order = scan_and_order(Client(), alpha)
    assert order["held"] is False and order["expected_ready_at"] is not None
    visit = visit_of(alpha)
    assert visit["status"] == "OPEN" and visit["confirmed_at"] is not None and visit["confirmed_by_id"] is None
    assert len(staff.kitchen_queue(alpha.outlet_id)) == 1
    assert event_types(alpha) == ["order.placed"]


def test_accept_first_order_holds_the_order_until_staff_confirm_the_table(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    order = scan_and_order(Client(), alpha)
    assert order["held"] is True and order["expected_ready_at"] is None
    visit = visit_of(alpha)
    assert visit["status"] == "PENDING" and visit["confirmed_at"] is None
    assert staff.kitchen_queue(alpha.outlet_id) == []
    assert eta.line_estimates(alpha.outlet_id) == {}
    assert event_types(alpha) == ["visit.pending", "order.held"]
    table = staff.tables_snapshot(alpha.outlet_id)["tables"][0]
    assert table["status"] == "PENDING" and table["unseen_orders"] == 0


def test_a_pending_table_may_send_five_orders_and_no_more(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    guest = Client()
    csrf = scan(guest, alpha)
    for index in range(5):
        held = post(guest, "/api/v1/orders", order_body(alpha), csrf, HTTP_IDEMPOTENCY_KEY=f"held-order-{index}")
        assert held.status_code == 201 and held.json()["held"] is True, held.content
    refused = post(guest, "/api/v1/orders", order_body(alpha), csrf, HTTP_IDEMPOTENCY_KEY="held-order-5")
    assert refused.status_code == 409 and refused.json()["code"] == "TOO_MANY_PENDING"
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM orders")["n"] == 5 and one("SELECT count(*) AS n FROM dining_visit")["n"] == 1


def test_an_order_stays_held_while_the_visit_is_pending_even_after_the_gate_is_switched_off(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    guest = Client()
    scan_and_order(guest, alpha)
    set_gate(alpha, "NONE")
    second = post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="second-held-order")
    assert second.status_code == 201 and second.json()["held"] is True
    assert event_types(alpha)[-1] == "order.held"


def test_staff_opens_refuses_an_order_until_the_table_is_open(alpha):
    set_gate(alpha, "STAFF_OPENS")
    guest = Client()
    csrf = scan(guest, alpha)
    refused = post(guest, "/api/v1/orders", order_body(alpha), csrf, HTTP_IDEMPOTENCY_KEY="blocked-order")
    assert refused.status_code == 409 and refused.json()["code"] == "TABLE_NOT_OPEN"
    assert visit_of(alpha) is None and event_types(alpha) == []


def test_a_held_line_cannot_be_progressed_and_a_pending_visit_cannot_be_checked_out(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for attempt in (lambda: staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 1, 1, ""),
                    lambda: staff.start_checkout(order["visit_id"], alpha.owner_id)):
        with pytest.raises(DomainError) as caught:
            attempt()
        assert caught.value.code == "VISIT_PENDING"
    assert one("SELECT revision FROM order_line WHERE id = %s", [order["lines"][0]["id"]])["revision"] == 1


def test_a_pending_visit_occupies_its_table(client, alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    order = scan_and_order(Client(), alpha)
    scan(Client(), alpha)  # a second phone joins the pending visit
    set_ctx(alpha.tenant_id)
    bound = all_rows("SELECT visit_id FROM browser_access WHERE table_id = %s", [alpha.table_id])
    assert [str(row["visit_id"]) for row in bound] == [order["visit_id"]] * 2
    csrf = login(client, alpha.owner_email)
    removed = client.delete(f"/api/v1/staff/tables/{alpha.table_id}", HTTP_X_CSRFTOKEN=csrf)
    assert removed.status_code == 409 and removed.json()["code"] == "TABLE_IN_USE"


def test_managers_choose_the_gate_on_the_ordering_route(client, alpha):
    csrf = login(client, alpha.owner_email)
    path = f"/api/v1/staff/outlets/{alpha.outlet_id}/ordering"
    saved = patch(client, path, {"visit_gate": "STAFF_OPENS"}, csrf)
    assert saved.status_code == 200 and saved.json()["visit_gate"] == "STAFF_OPENS", saved.content
    assert client.get(f"/api/v1/outlets/{alpha.outlet_id}/config").json()["visit_gate"] == "STAFF_OPENS"
    assert patch(client, path, {"visit_gate": "SOMETIMES"}, csrf).status_code == 400
    make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    assert patch(staff_client("waiter@alpha.invalid"), path, {"visit_gate": "NONE"}).status_code == 403


def test_the_queue_and_the_estimate_count_from_when_an_order_was_released(alpha):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE order_line SET estimate_min_minutes_snapshot = 25 WHERE order_id = %s", [order["id"]])
    # As if staff had accepted the table ten minutes after the order was sent.
    execute("UPDATE dining_visit SET confirmed_at = confirmed_at + interval '10 minutes' WHERE id = %s",
            [order["visit_id"]])
    timing = one("""SELECT o.placed_at + interval '10 minutes' AS released_at,
                           o.placed_at + interval '35 minutes' AS floor
                    FROM orders o WHERE o.id = %s""", [order["id"]])
    line = staff.kitchen_queue(alpha.outlet_id)[0]
    assert line["released_at"] == timing["released_at"] and line["source"] == "CUSTOMER"
    assert line["expected_ready_at"] == timing["floor"]


def test_the_database_refuses_impossible_visit_states(alpha):
    set_ctx(alpha.tenant_id, alpha.owner_id)
    insert = """INSERT INTO dining_visit(tenant_id, outlet_id, table_id, visit_number, status, confirmed_at)
                VALUES (%s, %s, %s, 1, %s, {})"""
    scope = [alpha.tenant_id, alpha.outlet_id, alpha.table_id]
    for status, confirmed in (("PENDING", "now()"), ("OPEN", "NULL")):
        with pytest.raises(DatabaseError), transaction.atomic():
            execute(insert.format(confirmed), [*scope, status])
    execute(insert.format("NULL"), [*scope, "PENDING"])
    with pytest.raises(DatabaseError), transaction.atomic():  # one active visit per table, pending included
        execute("INSERT INTO dining_visit(tenant_id, outlet_id, table_id, visit_number) VALUES (%s, %s, %s, 2)", scope)
