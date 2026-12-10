"""What a guest sees of their table: every phone at the table sees the same orders and calls."""
import pytest
from django.test import Client

from api import services, staff, streams, visits
from api.db import all_rows, execute, one
from tests.factory import (go_on_duty, make_table, member, order_body, post, put, scan, scan_and_order, set_ctx,
                           set_gate, staff_client)
from tests.test_stream_routes import GUEST, event_ids, events_in, read_stream, sse

TABLE = "/api/v1/table"
BILL = {"external_bill_ref": "B-1", "external_total_paise": 59800, "payment_method_label": "cash"}


@pytest.fixture
def quick_streams(monkeypatch):
    monkeypatch.setattr(streams, "LIFETIME_SECONDS", 0.2)
    monkeypatch.setattr(streams, "CATCHUP_SECONDS", 0.05)
    monkeypatch.setattr(streams, "FALLBACK_POLL_SECONDS", 0.05)


def test_two_phones_at_one_table_see_the_same_orders_each_marking_its_own(alpha):
    first, second = Client(), Client()
    mine = scan_and_order(first, alpha, key="first-phone-order")
    theirs = scan_and_order(second, alpha, key="second-phone-order")
    assert mine["placed_from_this_phone"] is True
    for phone, own in ((first, mine), (second, theirs)):
        view = phone.get(TABLE).json()
        assert {order["id"] for order in view["orders"]} == {mine["id"], theirs["id"]}
        assert {order["id"]: order["placed_from_this_phone"] for order in view["orders"]} == {
            mine["id"]: own is mine, theirs["id"]: own is theirs}
        assert view["table_subtotal_paise"] == 2 * 59800 and view["table_label"] == "T1"
        assert view["visit"]["status"] == "OPEN" and view["visit_gate"] == "NONE"
        listed = phone.get("/api/v1/orders").json()["orders"]
        assert [order["id"] for order in listed] == [order["id"] for order in view["orders"]]
    other_phones_order = first.get(f"/api/v1/orders/{theirs['id']}")
    assert other_phones_order.status_code == 200 and other_phones_order.json()["placed_from_this_phone"] is False


def test_a_phone_that_scanned_before_the_first_order_sees_the_table_without_ordering(alpha):
    early, late = Client(), Client()
    scan(early, alpha)
    empty = early.get(TABLE).json()
    assert (empty["visit"], empty["orders"], empty["requests"], empty["table_subtotal_paise"]) == (None, [], [], 0)
    order = scan_and_order(late, alpha)
    view = early.get(TABLE).json()
    assert [(entry["id"], entry["placed_from_this_phone"]) for entry in view["orders"]] == [(order["id"], False)]
    set_ctx(alpha.tenant_id)
    unbound = all_rows("SELECT visit_id FROM browser_access WHERE table_id = %s AND visit_id IS NULL", [alpha.table_id])
    assert len(unbound) == 1  # seeing the table does not bind the access


def test_another_tables_guest_and_an_earlier_visits_guest_see_nothing(alpha):
    mine, lurker, neighbour = Client(), Client(), Client()
    scan(lurker, alpha)  # scans, never orders: stays unbound
    order = scan_and_order(mine, alpha)
    _, second_qr = make_table(alpha, "T2")
    scan(neighbour, alpha, second_qr)
    view = neighbour.get(TABLE).json()
    assert (view["table_label"], view["visit"], view["orders"]) == ("T2", None, [])
    assert neighbour.get("/api/v1/orders").json()["orders"] == []
    assert neighbour.get(f"/api/v1/orders/{order['id']}").status_code == 404

    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    staff.complete_billing(order["visit_id"], alpha.owner_id, BILL)
    # Closing revokes every access of the visit's generation, bound or not.
    assert lurker.get(TABLE).status_code == 401 and mine.get(TABLE).status_code == 401
    newcomer = Client()
    scan(newcomer, alpha)
    assert newcomer.get(TABLE).json()["orders"] == []
    assert newcomer.get(f"/api/v1/orders/{order['id']}").status_code == 404


def test_the_view_holds_no_access_or_staff_identifier(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    guest, other = Client(), Client()
    order = scan_and_order(guest, alpha)
    scan_and_order(other, alpha, key="other-phone-order")
    request_id = post(guest, "/api/v1/service-requests", {"kind": "WAITER", "reasons": ["WATER"]}).json()["id"]
    assert post(ravi, f"/api/v1/staff/service-requests/{request_id}/claim", {}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")

    response = guest.get(TABLE)
    view = response.json()
    assert set(view) == {"table_label", "visit_gate", "visit", "orders", "requests", "table_subtotal_paise"}
    assert set(view["visit"]) == {"id", "status", "started_at"}
    assert view["requests"] == [{"id": request_id, "kind": "WAITER", "status": "ACKNOWLEDGED", "reasons": ["WATER"],
                                 "note": "", "requested_at": view["requests"][0]["requested_at"],
                                 "acknowledged_name": "Ravi"}]
    assert not {"browser_access_id", "created_by_staff_id", "seen_by_id", "assigned_to_id"} & set(view["orders"][0])
    set_ctx(alpha.tenant_id, alpha.owner_id)
    secrets = [str(row["id"]) for row in all_rows("SELECT id FROM browser_access")]
    secrets += [str(ravi_id), str(alpha.owner_id), "Tester", "@alpha.invalid", str(alpha.table_id)]
    for secret in secrets:
        assert secret not in response.content.decode(), secret


def test_cancelled_units_leave_the_table_subtotal_and_held_orders_are_marked(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    guest = Client()
    order = scan_and_order(guest, alpha)
    held = guest.get(TABLE).json()
    assert held["visit"]["status"] == "PENDING" and held["visit_gate"] == "ACCEPT_FIRST_ORDER"
    assert [(entry["held"], entry["expected_ready_at"]) for entry in held["orders"]] == [(True, None)]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visits.accept_visit(order["visit_id"], alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "CANCELLED", 1, 1, "Out of stock", "QUEUED")
    view = guest.get(TABLE).json()
    assert view["orders"][0]["held"] is False and view["orders"][0]["expected_ready_at"] is not None
    assert view["table_subtotal_paise"] == 29900


def test_a_guest_who_never_ordered_hears_about_the_tables_visit_and_only_that(alpha, quick_streams):
    watcher, orderer, neighbour = Client(), Client(), Client()
    scan(watcher, alpha)
    order = scan_and_order(orderer, alpha)
    _, second_qr = make_table(alpha, "T2")
    theirs = scan_and_order(neighbour, alpha, key="neighbour-order", qr_raw=second_qr)
    cursor = event_ids(alpha)["order.placed"]  # the newest order.placed: the neighbour's

    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(theirs["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    request_id = post(orderer, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    mine = {row["event_type"]: row["id"] for row in all_rows(
        "SELECT id, event_type FROM domain_event WHERE visit_id = %s AND id > %s ORDER BY id", [order["visit_id"], cursor])}

    body = read_stream(sse(watcher, GUEST, HTTP_LAST_EVENT_ID=str(cursor)))
    assert events_in(body) == [{"id": mine["line.progress"], "type": "line.progress"},
                               {"id": mine["service_request.opened"], "type": "service_request.opened"}]
    for leaked in ("payload", "line_id", "request_id", request_id, theirs["id"], theirs["visit_id"]):
        assert leaked not in body
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM browser_access WHERE visit_id IS NULL")["n"] == 1  # still unbound


def test_a_guest_whose_table_has_no_visit_yet_hears_only_menu_changes(alpha, quick_streams):
    watcher = Client()
    scan(watcher, alpha)
    _, second_qr = make_table(alpha, "T2")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    cursor = services.append_event(alpha.tenant_id, alpha.outlet_id, "catalogue.item_created", {"entity_id": "x"})
    scan_and_order(Client(), alpha, qr_raw=second_qr)  # another table's visit: not this guest's business
    set_ctx(alpha.tenant_id, alpha.owner_id)
    menu_event = services.append_event(alpha.tenant_id, alpha.outlet_id, "offering.updated", {"offering_id": "x"})
    body = read_stream(sse(watcher, GUEST, HTTP_LAST_EVENT_ID=str(cursor)))
    assert events_in(body) == [{"id": menu_event, "type": "menu.changed"}]


def test_a_new_order_body_still_says_whose_phone_it_came_from(alpha):
    guest = Client()
    csrf = scan(guest, alpha)
    created = post(guest, "/api/v1/orders", order_body(alpha), csrf, HTTP_IDEMPOTENCY_KEY="flagged-order")
    assert created.status_code == 201 and created.json()["placed_from_this_phone"] is True
    assert "browser_access_id" not in created.json()


# --- added while implementing: the same walls, tested from the other side -------------------------

def _serve_and_close(restaurant, order):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], restaurant.owner_id, state, 2, revision, "")
    for request in all_rows("SELECT id FROM service_request WHERE visit_id = %s AND status <> 'RESOLVED'", [order["visit_id"]]):
        staff.resolve_request(request["id"], restaurant.owner_id)
    staff.start_checkout(order["visit_id"], restaurant.owner_id)
    staff.complete_billing(order["visit_id"], restaurant.owner_id, BILL)


def test_nothing_of_a_table_reaches_the_next_table_another_outlets_guest_or_another_restaurant(alpha, beta):
    """Orders, notes, calls and the waiter's name of table one, asked for from everywhere else."""
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    mine = Client()
    order = scan_and_order(mine, alpha)  # its line carries the note "Mild"
    request_id = post(mine, "/api/v1/service-requests", {"kind": "WAITER", "note": "Birthday candle"}).json()["id"]
    assert post(ravi, f"/api/v1/staff/service-requests/{request_id}/claim", {}).status_code == 200
    assert mine.get(TABLE).json()["requests"][0]["acknowledged_name"] == "Ravi"

    _, second_qr = make_table(alpha, "T2")
    neighbour, stranger = Client(), Client()
    scan(neighbour, alpha, second_qr)
    scan(stranger, beta)
    # The neighbour has a visit and a call of their own, so "nothing" is not merely "no visit".
    theirs = scan_and_order(neighbour, alpha, key="neighbour-order", qr_raw=second_qr)
    own_call = post(neighbour, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    secrets = (order["id"], order["visit_id"], order["display_ref"], request_id, "Birthday", "Ravi", str(ravi_id))
    for guest, own_orders, own_calls in ((neighbour, [theirs["id"]], [own_call]), (stranger, [], [])):
        view = guest.get(TABLE)
        assert view.status_code == 200
        assert [entry["id"] for entry in view.json()["orders"]] == own_orders
        assert [entry["id"] for entry in view.json()["requests"]] == own_calls
        listed = guest.get("/api/v1/orders")
        assert [entry["id"] for entry in listed.json()["orders"]] == own_orders
        refused = guest.get(f"/api/v1/orders/{order['id']}")
        assert refused.status_code == 404 and refused.json()["code"] == "ORDER_NOT_FOUND"
        for response in (view, listed, refused):
            for secret in secrets:
                assert secret not in response.content.decode(), secret
    assert neighbour.get(TABLE).json()["table_subtotal_paise"] == 59800  # their own order only


def test_an_earlier_visits_phone_reads_nothing_of_the_next_visit_even_if_its_access_were_still_valid(alpha, quick_streams):
    old, new = Client(), Client()
    first = scan_and_order(old, alpha, key="first-visit-order")
    post(old, "/api/v1/service-requests", {"kind": "WAITER", "note": "First party"})
    _serve_and_close(alpha, first)
    second = scan_and_order(new, alpha, key="second-visit-order")
    assert second["visit_id"] != first["visit_id"]
    post(new, "/api/v1/service-requests", {"kind": "WAITER", "note": "Second party"})

    # Closing revoked the first visit's phone: every guest read answers 401.
    for path in (TABLE, "/api/v1/orders", f"/api/v1/orders/{second['id']}", f"/api/v1/orders/{first['id']}"):
        assert old.get(path).status_code == 401, path
    assert sse(old, GUEST).status_code == 401
    # The phone of the second visit sees its visit only.
    view = new.get(TABLE)
    assert [entry["id"] for entry in view.json()["orders"]] == [second["id"]]
    assert [entry["note"] for entry in view.json()["requests"]] == ["Second party"]
    assert new.get(f"/api/v1/orders/{first['id']}").status_code == 404
    for secret in (first["id"], first["visit_id"], "First party"):
        assert secret not in view.content.decode() and secret not in new.get("/api/v1/orders").content.decode()

    # The table generation is a second wall behind revocation: un-revoke the old access by hand
    # (nothing in the API does this) and it still belongs to a visit number that is over.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    cursor = one("SELECT coalesce(max(id), 0) AS id FROM domain_event")["id"]
    assert execute("UPDATE browser_access SET revoked_at = NULL WHERE visit_id = %s", [first["visit_id"]]) == 1
    stale = old.get(TABLE)
    assert stale.status_code == 200
    assert (stale.json()["visit"], stale.json()["orders"], stale.json()["requests"]) == (None, [], [])
    assert old.get("/api/v1/orders").json()["orders"] == []
    for order_id in (first["id"], second["id"]):
        assert old.get(f"/api/v1/orders/{order_id}").status_code == 404
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(second["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    assert events_in(read_stream(sse(old, GUEST, HTTP_LAST_EVENT_ID=str(cursor)))) == []
    heard = events_in(read_stream(sse(new, GUEST, HTTP_LAST_EVENT_ID=str(cursor))))
    assert [event["type"] for event in heard] == ["line.progress"]  # the event was there to be heard


def test_the_table_view_names_staff_by_first_name_only_whatever_staff_did(alpha):
    """Every staff identifier the visit's rows hold: the table's waiter, who saw the order, who
    confirmed the visit, who was assigned the call and by whom, who answered and who resolved."""
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    assert put(ravi, f"/api/v1/staff/tables/{alpha.table_id}/waiter", {"user_id": str(ravi_id)}).status_code == 200
    guest = Client()
    order = scan_and_order(guest, alpha)
    assert post(ravi, f"/api/v1/staff/visits/{order['visit_id']}/accept", {}).status_code == 200
    resolved = post(guest, "/api/v1/service-requests", {"kind": "BILL"}).json()["id"]
    assert post(ravi, f"/api/v1/staff/service-requests/{resolved}/resolve", {}).status_code == 200
    answered = post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    owner_assigns = {"user_id": str(ravi_id)}
    assert post(staff_client(alpha.owner_email), f"/api/v1/staff/service-requests/{answered}/assign",
                owner_assigns).status_code == 200
    assert post(ravi, f"/api/v1/staff/service-requests/{answered}/claim", {}).status_code == 200

    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff_secrets = [str(ravi_id), str(alpha.owner_id), "Tester", "alpha owner", "@alpha.invalid"]
    staff_secrets += [str(row["id"]) for row in all_rows("SELECT id FROM staff_membership")]
    staff_secrets += [str(row["id"]) for row in all_rows("SELECT id FROM browser_access")]
    for staff_id in (alpha.owner_id, ravi_id):  # a session row is readable by its own account only
        set_ctx(alpha.tenant_id, staff_id)
        staff_secrets += [str(row["id"]) for row in all_rows("SELECT id FROM staff_session")]
    assert len(staff_secrets) == 10  # 5 above, 2 memberships, 1 access, 2 sessions
    responses = [guest.get(TABLE), guest.get("/api/v1/orders"), guest.get(f"/api/v1/orders/{order['id']}"),
                 post(guest, "/api/v1/service-requests", {"kind": "WAITER"})]
    assert [response.status_code for response in responses] == [200, 200, 200, 200]
    for response in responses:
        for secret in staff_secrets:
            assert secret not in response.content.decode(), secret
    view = responses[0].json()
    assert [(entry["id"], entry["acknowledged_name"]) for entry in view["requests"]] == [(answered, "Ravi")]
    forbidden_keys = {"assigned_to_id", "assigned_by_id", "assigned_at", "acknowledged_at", "resolved_by_id",
                      "browser_access_id", "seen_by_id", "created_by_staff_id", "confirmed_by_id", "waiter_id",
                      "tenant_id", "table_id"}
    def keys(value):
        if isinstance(value, dict):
            return set(value) | {key for item in value.values() for key in keys(item)}
        if isinstance(value, list):
            return {key for item in value for key in keys(item)}
        return set()
    for response in responses:
        assert not forbidden_keys & keys(response.json())


def test_the_table_view_takes_the_guest_limit_of_120_a_minute(alpha, frozen_limit_clock):
    guest, other = Client(), Client()
    scan(guest, alpha)
    scan(other, alpha)
    statuses = [guest.get(TABLE).status_code for _ in range(121)]
    assert statuses == [200] * 120 + [429]
    assert guest.get("/api/v1/orders").status_code == 429  # one budget for all of a phone's reads
    assert other.get(TABLE).status_code == 200            # counted per phone
