"""Orders that staff enter for the guests at a table."""
import pytest
from django.test import Client

from api.db import execute, one
from tests.factory import event_types, make_table, member, order_body, post, scan, scan_and_order, set_ctx, set_gate, staff_client


def place(client, table_id, body, key="staff-order-one"):
    return post(client, f"/api/v1/staff/tables/{table_id}/orders", body, HTTP_IDEMPOTENCY_KEY=key)


def test_a_waiter_enters_an_order_and_that_opens_the_table_under_any_gate(alpha):
    set_gate(alpha, "STAFF_OPENS")
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    created = place(ravi, alpha.table_id, order_body(alpha))
    assert created.status_code == 201, created.content
    order = created.json()
    assert (order["source"], order["held"], order["display_ref"]) == ("STAFF", False, "T1-1-1")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    saved = one("SELECT browser_access_id, created_by_staff_id, visit_id FROM orders WHERE id = %s", [order["id"]])
    assert saved["browser_access_id"] is None and saved["created_by_staff_id"] == ravi_id
    visit = one("SELECT status, confirmed_by_id FROM dining_visit WHERE id = %s", [saved["visit_id"]])
    assert visit == {"status": "OPEN", "confirmed_by_id": ravi_id}
    assert event_types(alpha) == ["visit.opened", "order.placed"]
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'order.placed_by_staff'")["n"] == 1

    # The guests see it in their table view, marked as entered by the team.
    guest = Client()
    scan(guest, alpha)
    seen = guest.get("/api/v1/table").json()["orders"]
    assert [(entry["id"], entry["source"], entry["placed_from_this_phone"]) for entry in seen] == [
        (order["id"], "STAFF", False)]
    assert str(ravi_id) not in guest.get("/api/v1/table").content.decode()


def test_a_repeated_key_returns_the_first_order_and_a_reused_key_is_a_conflict(alpha):
    _, ravi = member(alpha, "WAITER", "ravi")
    _, asha = member(alpha, "WAITER", "asha")
    first = place(ravi, alpha.table_id, order_body(alpha))
    retry = place(ravi, alpha.table_id, order_body(alpha))
    assert (first.status_code, retry.status_code) == (201, 200) and retry.json()["id"] == first.json()["id"]
    for client, body in ((ravi, order_body(alpha, quantity=1)), (asha, order_body(alpha))):
        conflict = place(client, alpha.table_id, body)
        assert conflict.status_code == 409 and conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    guest = Client()
    csrf = scan(guest, alpha)  # a guest cannot ride on a staff member's key either
    stolen = post(guest, "/api/v1/orders", order_body(alpha), csrf, HTTP_IDEMPOTENCY_KEY="staff-order-one")
    assert stolen.status_code == 409 and stolen.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert place(ravi, alpha.table_id, order_body(alpha), key="short").status_code == 400
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM orders")["n"] == 1


def test_staff_orders_ignore_the_ordering_pause_but_not_the_menu(alpha):
    owner = staff_client(alpha.owner_email)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet SET ordering_enabled = false WHERE id = %s", [alpha.outlet_id])
    assert place(owner, alpha.table_id, order_body(alpha)).status_code == 201
    stale = {"lines": [{**order_body(alpha)["lines"][0], "expected_price_paise": 100}]}
    changed = place(owner, alpha.table_id, stale, key="stale-price-order")
    assert changed.status_code == 409 and changed.json()["code"] == "PRICE_CHANGED"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet_offering SET available = false WHERE id = %s", [alpha.offering_id])
    gone = place(owner, alpha.table_id, order_body(alpha), key="unavailable-order")
    assert gone.status_code == 409 and gone.json()["code"] == "ITEM_UNAVAILABLE"


def test_staff_orders_wait_for_a_pending_table_to_be_decided_and_stop_at_checkout(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    held = scan_and_order(Client(), alpha)
    owner = staff_client(alpha.owner_email)
    pending = place(owner, alpha.table_id, order_body(alpha))
    assert pending.status_code == 409 and pending.json()["code"] == "VISIT_PENDING"
    assert pending.json()["details"] == {"visit_id": held["visit_id"]}
    assert post(owner, f"/api/v1/staff/visits/{held['visit_id']}/accept", {}).status_code == 200
    joined = place(owner, alpha.table_id, order_body(alpha))
    assert joined.status_code == 201 and joined.json()["visit_id"] == held["visit_id"]
    assert joined.json()["display_ref"] == "T1-1-2"
    assert post(owner, f"/api/v1/staff/visits/{held['visit_id']}/checkout", {}).status_code == 200
    late = place(owner, alpha.table_id, order_body(alpha), key="after-checkout")
    assert late.status_code == 409 and late.json()["code"] == "VISIT_IN_CHECKOUT"


@pytest.mark.parametrize("role, status", [("MANAGER", 201), ("WAITER", 201), ("KITCHEN", 403), ("CASHIER", 403)])
def test_only_the_people_at_the_tables_enter_orders(alpha, beta, role, status):
    _, person = member(alpha, role, "person")
    assert place(person, alpha.table_id, order_body(alpha)).status_code == status
    assert place(person, beta.table_id, order_body(beta), key="another-restaurant").status_code == 403
    set_ctx(beta.tenant_id)
    assert one("SELECT count(*) AS n FROM orders")["n"] == 0


def test_a_staff_member_enters_at_most_thirty_orders_a_minute(alpha, frozen_limit_clock):
    _, ravi = member(alpha, "WAITER", "ravi")
    for index in range(30):
        assert place(ravi, alpha.table_id, order_body(alpha, quantity=1), key=f"staff-order-{index:03d}").status_code == 201
    limited = place(ravi, alpha.table_id, order_body(alpha, quantity=1), key="staff-order-030")
    assert limited.status_code == 429 and limited.json()["code"] == "RATE_LIMITED"


def test_a_replayed_key_and_body_for_another_table_is_a_conflict(alpha):
    """A replay answers only for the table the order was entered at, never with another table's order."""
    _, ravi = member(alpha, "WAITER", "ravi")
    other_table, _ = make_table(alpha, "T2")
    first = place(ravi, alpha.table_id, order_body(alpha))
    assert first.status_code == 201, first.content
    elsewhere = place(ravi, other_table, order_body(alpha))
    assert elsewhere.status_code == 409 and elsewhere.json()["code"] == "IDEMPOTENCY_CONFLICT", elsewhere.content
    assert place(ravi, alpha.table_id, order_body(alpha)).json()["id"] == first.json()["id"]
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM orders")["n"] == 1
