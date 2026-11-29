"""Moving a party to another table: their phones, orders and unanswered tasks follow."""
from django.test import Client

from api import dispatch, staff
from api.db import all_rows, execute, one
from tests.factory import (event_types, go_on_duty, make_table, member, order_body, post, put, scan,
                           scan_and_order, set_ctx, set_gate, staff_client)

BILL = {"external_bill_ref": "B-1", "external_total_paise": 119600, "payment_method_label": "cash"}


def move(client, visit_id, to_table_id):
    return post(client, f"/api/v1/staff/visits/{visit_id}/move", {"to_table_id": str(to_table_id)})


def test_a_moved_party_keeps_ordering_without_scanning_again(alpha):
    second_table, second_qr = make_table(alpha, "T2")
    orderer, watcher = Client(), Client()
    scan(watcher, alpha)  # scanned, never ordered: bound to no visit
    order = scan_and_order(orderer, alpha)
    owner = staff_client(alpha.owner_email)

    moved = move(owner, order["visit_id"], second_table)
    assert moved.status_code == 200 and moved.json()["table_label"] == "T2", moved.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visit = one("SELECT table_id, visit_number FROM dining_visit WHERE id = %s", [order["visit_id"]])
    assert visit == {"table_id": second_table, "visit_number": 1}
    accesses = all_rows("SELECT table_id, visit_id, expected_visit_number, revoked_at FROM browser_access")
    assert [(row["table_id"], str(row["visit_id"]), row["expected_visit_number"], row["revoked_at"])
            for row in accesses] == [(second_table, order["visit_id"], 1, None)] * 2
    # The old table moved on a generation: nothing can be left on, or reuse, the old one.
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [alpha.table_id])["next_visit_number"] == 2
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [second_table])["next_visit_number"] == 1
    assert event_types(alpha)[-1] == "visit.moved"
    payload = one("SELECT payload FROM domain_event WHERE event_type = 'visit.moved'")["payload"]
    assert payload == {"visit_id": order["visit_id"], "from_table_id": str(alpha.table_id),
                       "to_table_id": str(second_table)}
    assert one("SELECT before_state, after_state FROM audit_event WHERE action = 'visit.moved'") == {
        "before_state": {"table_id": str(alpha.table_id)}, "after_state": {"table_id": str(second_table)}}

    for phone in (orderer, watcher):
        view = phone.get("/api/v1/table").json()
        assert view["table_label"] == "T2" and [entry["id"] for entry in view["orders"]] == [order["id"]]
        assert phone.get("/api/v1/access").json()["table_label"] == "T2"
    again = post(watcher, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="after-the-move")
    assert again.status_code == 201 and again.json()["visit_id"] == order["visit_id"], again.content
    assert again.json()["display_ref"] == "T2-1-2" and order["display_ref"] == "T1-1-1"
    assert [line["table_label"] for line in staff_lines(alpha)] == ["T2", "T2"]

    # The old table is free for new guests, who start their own visit.
    newcomer = scan_and_order(Client(), alpha, key="new-guests-at-the-old-table")
    assert newcomer["visit_id"] != order["visit_id"] and newcomer["display_ref"] == "T1-2-1"
    # And the moved visit closes normally at its new table.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for line in all_rows("SELECT ol.id FROM order_line ol JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = %s",
                         [order["visit_id"]]):
        for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
            staff.progress_line(line["id"], alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    staff.complete_billing(order["visit_id"], alpha.owner_id, BILL)
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [second_table])["next_visit_number"] == 2
    assert orderer.get("/api/v1/table").status_code == 401


def staff_lines(restaurant):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return staff.kitchen_queue(restaurant.outlet_id)


def test_an_occupied_or_unknown_target_is_refused_and_nothing_moves(alpha, beta):
    second_table, second_qr = make_table(alpha, "T2")
    order = scan_and_order(Client(), alpha)
    scan_and_order(Client(), alpha, key="the-other-table", qr_raw=second_qr)
    owner = staff_client(alpha.owner_email)
    for target in (second_table, alpha.table_id):  # in use; and the table it is already at
        refused = move(owner, order["visit_id"], target)
        assert refused.status_code == 409 and refused.json()["code"] == "TABLE_OCCUPIED"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    sibling = one("""INSERT INTO outlet(tenant_id, brand_id, slug, name) VALUES (%s, %s, 'two', 'Two') RETURNING id""",
                  [alpha.tenant_id, alpha.brand_id])["id"]
    elsewhere = one("""INSERT INTO dining_table(tenant_id, outlet_id, label, qr_token_hash)
                       VALUES (%s, %s, 'S1', sha256('sibling-table'::bytea)) RETURNING id""",
                    [alpha.tenant_id, sibling])["id"]
    for target in (beta.table_id, elsewhere):  # another restaurant's table; a sibling outlet's table
        refused = move(owner, order["visit_id"], target)
        assert refused.status_code == 404 and refused.json()["code"] == "TABLE_NOT_FOUND"
    assert post(owner, f"/api/v1/staff/visits/{order['visit_id']}/move", {}).status_code == 400
    set_ctx(alpha.tenant_id)
    assert one("SELECT table_id FROM dining_visit WHERE id = %s", [order["visit_id"]])["table_id"] == alpha.table_id
    assert "visit.moved" not in event_types(alpha)


def test_only_managers_move_and_only_before_checkout(alpha):
    second_table, _ = make_table(alpha, "T2")
    order = scan_and_order(Client(), alpha)
    _, waiter = member(alpha, "WAITER", "ravi")
    assert move(waiter, order["visit_id"], second_table).status_code == 403
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    owner = staff_client(alpha.owner_email)
    in_checkout = move(owner, order["visit_id"], second_table)
    assert in_checkout.status_code == 409 and in_checkout.json()["code"] == "INVALID_VISIT_STATE"


def test_a_pending_visit_can_be_moved_and_accepted_at_its_new_table(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    second_table, _ = make_table(alpha, "T2")
    guest = Client()
    order = scan_and_order(guest, alpha)
    owner = staff_client(alpha.owner_email)
    assert move(owner, order["visit_id"], second_table).status_code == 200
    assert post(owner, f"/api/v1/staff/visits/{order['visit_id']}/accept", {}).status_code == 200
    assert guest.get("/api/v1/table").json()["visit"]["status"] == "OPEN"
    assert staff_lines(alpha)[0]["table_label"] == "T2"


def test_unanswered_tasks_follow_the_new_tables_section_and_answered_ones_stay(alpha):
    second_table, _ = make_table(alpha, "T2")
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    for user_id, client, table_id in ((ravi_id, ravi, alpha.table_id), (asha_id, asha, second_table)):
        go_on_duty(client, alpha)
        assert put(client, f"/api/v1/staff/tables/{table_id}/waiter", {"user_id": str(user_id)}).status_code == 200
    guest = Client()
    order = scan_and_order(guest, alpha)
    waiter_call = post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    bill_call = post(guest, "/api/v1/service-requests", {"kind": "BILL"}).json()["id"]
    assert post(ravi, f"/api/v1/staff/service-requests/{bill_call}/claim", {}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "READY", 2, 2, "")
    assert one("SELECT assigned_to_id FROM delivery_task")["assigned_to_id"] == ravi_id

    assert move(staff_client(alpha.owner_email), order["visit_id"], second_table).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    calls = {str(row["id"]): (row["status"], row["assigned_to_id"], row["assigned_by_id"]) for row in all_rows(
        "SELECT id, status, assigned_to_id, assigned_by_id FROM service_request")}
    assert calls == {waiter_call: ("OPEN", asha_id, None), bill_call: ("ACKNOWLEDGED", ravi_id, None)}
    assert one("SELECT assigned_to_id FROM delivery_task")["assigned_to_id"] == asha_id
    assert dispatch.tasks_snapshot(alpha.outlet_id)["deliveries"][0]["table_label"] == "T2"


def test_a_phone_whose_access_had_ended_is_not_carried_along(alpha):
    second_table, _ = make_table(alpha, "T2")
    stale, orderer = Client(), Client()
    scan(stale, alpha)  # scanned, never ordered
    order = scan_and_order(orderer, alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE browser_access SET revoked_at = now() WHERE visit_id IS NULL")
    assert move(staff_client(alpha.owner_email), order["visit_id"], second_table).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    left = one("SELECT table_id, visit_id, expected_visit_number FROM browser_access WHERE revoked_at IS NOT NULL")
    assert left == {"table_id": alpha.table_id, "visit_id": None, "expected_visit_number": 1}
    assert stale.get("/api/v1/table").status_code == 401
    assert orderer.get("/api/v1/table").json()["table_label"] == "T2"


def test_after_a_move_the_partys_phones_work_at_the_new_table_and_a_new_scan_of_the_old_one_sees_nothing(alpha):
    second_table, _ = make_table(alpha, "T2")
    orderer, watcher = Client(), Client()
    scan(watcher, alpha)
    order = scan_and_order(orderer, alpha)
    made = post(orderer, "/api/v1/service-requests", {"kind": "WAITER", "note": "Window seat please"})
    assert made.status_code == 201
    assert move(staff_client(alpha.owner_email), order["visit_id"], second_table).status_code == 200

    # Both phones of the party, the one that ordered and the one that only scanned: same visit, new table.
    for phone in (orderer, watcher):
        view = phone.get("/api/v1/table").json()
        assert (view["table_label"], view["visit"]["id"]) == ("T2", order["visit_id"])
        assert [entry["id"] for entry in view["requests"]] == [made.json()["id"]]
        assert phone.get(f"/api/v1/orders/{order['id']}").status_code == 200
        assert [entry["id"] for entry in phone.get("/api/v1/orders").json()["orders"]] == [order["id"]]
    again = post(watcher, "/api/v1/service-requests", {"kind": "WAITER", "reasons": ["WATER"]})
    assert again.status_code == 200 and again.json()["id"] == made.json()["id"]  # the party's one call, at T2

    # Someone sits down at the old table and scans it: a later generation of that table, nothing of the party.
    newcomer = Client()
    scan(newcomer, alpha)
    view = newcomer.get("/api/v1/table")
    assert view.status_code == 200
    assert (view.json()["table_label"], view.json()["visit"], view.json()["orders"], view.json()["requests"]) == (
        "T1", None, [], [])
    assert newcomer.get("/api/v1/orders").json()["orders"] == []
    assert newcomer.get(f"/api/v1/orders/{order['id']}").status_code == 404
    for secret in (order["id"], order["visit_id"], made.json()["id"], "Window seat"):
        assert secret not in view.content.decode()
    own_call = post(newcomer, "/api/v1/service-requests", {"kind": "WAITER"})
    assert own_call.status_code == 201 and own_call.json()["id"] != made.json()["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visits_now = {row["table_id"]: row["id"] for row in all_rows(
        "SELECT id, table_id FROM dining_visit WHERE status IN ('PENDING','OPEN','CHECKOUT')")}
    assert str(visits_now[second_table]) == order["visit_id"] and visits_now[alpha.table_id] != visits_now[second_table]
    # And the party still sees only its own call.
    assert [entry["id"] for entry in orderer.get("/api/v1/table").json()["requests"]] == [made.json()["id"]]


def test_ready_food_moves_with_the_party_and_is_served_and_undone_at_the_new_table(alpha):
    second_table, _ = make_table(alpha, "T2")
    order = scan_and_order(Client(), alpha)
    line_id = order["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(line_id, alpha.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(line_id, alpha.owner_id, "READY", 2, 2, "")
    task_id = one("SELECT id FROM delivery_task")["id"]
    owner = staff_client(alpha.owner_email)
    assert move(owner, order["visit_id"], second_table).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    # The same task, still open, now shown at T2 and counted there on the tables screen.
    assert all_rows("SELECT id, status FROM delivery_task") == [{"id": task_id, "status": "OPEN"}]
    tables = {row["label"]: row for row in staff.tables_snapshot(alpha.outlet_id)["tables"]}
    assert (tables["T1"]["visit_id"], tables["T1"]["ready_units"]) == (None, 0)
    assert (tables["T2"]["visit_id"], tables["T2"]["ready_units"]) == (order["visit_id"], 2)
    assert post(owner, f"/api/v1/staff/deliveries/{task_id}/served", {"lines": {line_id: 2}}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT status FROM delivery_task WHERE id = %s", [task_id])["status"] == "DONE"
    assert post(owner, f"/api/v1/staff/lines/{line_id}/undo", {"expected_revision": 4}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    reopened = dispatch.tasks_snapshot(alpha.outlet_id)["deliveries"]
    assert [(task["table_label"], task["status"]) for task in reopened] == [("T2", "OPEN")]
