"""Waiter calls: the guest's side, routing, and who may do what with a call."""
import json

import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import dispatch, staff, streams, visits
from api.db import all_rows, execute, one
from tests.factory import (event_types, go_on_duty, make_staff, make_table, member, post, put, scan,
                           scan_and_order, set_ctx, set_gate, staff_client)
from tests.test_stream_routes import GUEST, event_ids, events_in, read_stream, sse

CALL = "/api/v1/service-requests"


def call(guest, **body):
    return post(guest, CALL, {"kind": "WAITER", **body})


def action(client, request_id, name, body=None):
    return post(client, f"/api/v1/staff/service-requests/{request_id}/{name}", body or {})


def row(restaurant, request_id):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return one("""SELECT status, assigned_to_id, assigned_by_id, assigned_at, acknowledged_at, acknowledged_name,
                         resolved_by_id FROM service_request WHERE id = %s""", [request_id])


def waiter_with_table(restaurant, name="ravi", table_id=None):
    """A waiter on duty whose section holds the table. Returns (user_id, client)."""
    user_id, client = member(restaurant, "WAITER", name)
    go_on_duty(client, restaurant)
    taken = put(client, f"/api/v1/staff/tables/{table_id or restaurant.table_id}/waiter", {"user_id": str(user_id)})
    assert taken.status_code == 200, taken.content
    return user_id, client


def seated_guest(restaurant):
    guest = Client()
    scan(guest, restaurant)
    return guest


# --- the guest's side ---------------------------------------------------------------------------

def test_a_guest_who_has_only_scanned_can_call_and_that_starts_the_visit(alpha):
    guest = seated_guest(alpha)
    made = call(guest)
    assert made.status_code == 201, made.content
    assert made.json()["status"] == "OPEN" and made.json()["acknowledged_name"] is None
    assert set(made.json()) == {"id", "kind", "status", "reasons", "note", "requested_at", "acknowledged_name"}
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visit = one("SELECT id, status FROM dining_visit WHERE table_id = %s", [alpha.table_id])
    assert visit["status"] == "OPEN"
    assert one("SELECT visit_id FROM browser_access WHERE table_id = %s", [alpha.table_id])["visit_id"] == visit["id"]
    assert one("SELECT count(*) AS n FROM orders")["n"] == 0
    assert event_types(alpha) == ["service_request.opened"]


@pytest.mark.parametrize("gate", ["ACCEPT_FIRST_ORDER", "STAFF_OPENS"])
def test_under_a_gate_a_call_starts_a_pending_visit(alpha, gate):
    set_gate(alpha, gate)
    assert call(seated_guest(alpha)).status_code == 201
    set_ctx(alpha.tenant_id)
    assert one("SELECT status FROM dining_visit WHERE table_id = %s", [alpha.table_id])["status"] == "PENDING"
    assert event_types(alpha) == ["visit.pending", "service_request.opened"]


def test_a_second_phone_gets_the_same_call_back_with_its_reasons_merged(alpha):
    first, second = seated_guest(alpha), seated_guest(alpha)
    made = call(first, reasons=["WATER"])
    again = call(second, reasons=["CUTLERY", "WATER"], note="Two spoons please")
    assert (made.status_code, again.status_code) == (201, 200)
    assert again.json()["id"] == made.json()["id"]
    assert again.json()["reasons"] == ["WATER", "CUTLERY"] and again.json()["note"] == "Two spoons please"
    unchanged = call(first, reasons=["WATER"], note="A different note")
    assert unchanged.status_code == 200 and unchanged.json()["note"] == "Two spoons please"
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM service_request")["n"] == 1
    assert event_types(alpha) == ["service_request.opened", "service_request.updated"]


def test_reasons_and_note_are_validated(alpha):
    guest = seated_guest(alpha)
    assert call(guest, reasons=["COFFEE"]).status_code == 400
    assert call(guest, note="x" * 121).status_code == 400
    assert post(guest, CALL, {"kind": "MANAGER"}).status_code == 400


def test_the_bill_can_be_asked_for_only_when_there_is_something_to_bill(alpha):
    guest = seated_guest(alpha)
    nothing = post(guest, CALL, {"kind": "BILL"})
    assert nothing.status_code == 409 and nothing.json()["code"] == "NOTHING_TO_BILL"
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM dining_visit")["n"] == 0  # a refused call starts no visit
    scan_and_order(guest, alpha)
    assert post(guest, CALL, {"kind": "BILL"}).status_code == 201
    assert call(guest).status_code == 201  # one active call per kind: the waiter call is separate


def test_the_bill_cannot_be_asked_for_while_the_table_is_not_confirmed(alpha):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    guest = Client()
    scan_and_order(guest, alpha)
    assert post(guest, CALL, {"kind": "BILL"}).json()["code"] == "NOTHING_TO_BILL"


def test_calls_work_while_ordering_is_paused_but_not_at_a_removed_table(alpha):
    guest = seated_guest(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE outlet SET ordering_enabled = false WHERE id = %s", [alpha.outlet_id])
    assert call(guest).status_code == 201
    other = seated_guest(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE dining_table SET active = false WHERE id = %s", [alpha.table_id])
    assert call(other).json()["code"] == "TABLE_UNAVAILABLE"


def test_the_database_allows_one_active_call_per_visit_and_kind(alpha):
    guest = seated_guest(alpha)
    made = call(guest).json()
    set_ctx(alpha.tenant_id)
    copy = """INSERT INTO service_request(tenant_id, outlet_id, visit_id, browser_access_id, kind)
              SELECT tenant_id, outlet_id, visit_id, browser_access_id, kind FROM service_request WHERE id = %s"""
    with pytest.raises(DatabaseError, match="service_request_active_visit_uq"), transaction.atomic():
        execute(copy, [made["id"]])
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.resolve_request(made["id"], alpha.owner_id)
    assert execute(copy, [made["id"]]) == 1  # a resolved call no longer blocks a new one


# --- routing and what the guest is told ---------------------------------------------------------

def test_a_call_goes_to_the_tables_waiter_while_they_are_on_duty(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    made = call(seated_guest(alpha)).json()
    assigned = row(alpha, made["id"])
    assert assigned["status"] == "OPEN" and assigned["assigned_to_id"] == ravi_id
    assert assigned["assigned_by_id"] is None and assigned["assigned_at"] is not None
    task = ravi.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()["requests"][0]
    assert (task["id"], task["assigned_to_id"], task["assigned_to_name"]) == (made["id"], str(ravi_id), "Ravi Tester")
    assert task["table_label"] == "T1" and task["assignee_on_duty"] is True and task["kind"] == "WAITER"


def test_with_nobody_on_duty_at_the_table_a_call_is_unassigned(alpha):
    ravi_id, _ = waiter_with_table(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE floor_duty SET on_duty_until = now() - interval '1 second' WHERE user_id = %s", [ravi_id])
    made = call(seated_guest(alpha)).json()
    assert row(alpha, made["id"])["assigned_to_id"] is None


def test_the_guest_sees_a_first_name_only_once_the_waiter_has_answered(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    guest = seated_guest(alpha)
    made = call(guest).json()
    assert made["acknowledged_name"] is None  # assigned, but Ravi has not reacted
    claimed = action(ravi, made["id"], "claim")
    assert claimed.status_code == 200 and claimed.json()["status"] == "ACKNOWLEDGED", claimed.content
    told = call(guest)
    assert told.status_code == 200 and told.json()["status"] == "ACKNOWLEDGED"
    assert told.json()["acknowledged_name"] == "Ravi"
    for secret in (str(ravi_id), "Tester", "ravi@", "assigned"):
        assert secret not in told.content.decode()
    assert action(ravi, made["id"], "release").status_code == 200
    assert call(guest).json()["acknowledged_name"] is None
    assert event_types(alpha)[-3:] == ["service_request.opened", "service_request.acknowledged",
                                       "service_request.released"]


def test_guests_hear_about_answers_and_never_about_assignment_or_duty():
    mine = "11111111-1111-1111-1111-111111111111"
    for kind in ("service_request.updated", "service_request.acknowledged", "service_request.released"):
        frame = streams.guest_frame({"id": 3, "type": kind, "visit_id": mine, "payload": {"request_id": "r"}}, mine)
        assert json.loads(frame.split("data: ", 1)[1]) == {"id": 3, "type": kind}
    assigned = {"id": 4, "type": "service_request.assigned", "visit_id": mine, "payload": {"assigned_to_id": "u"}}
    assert streams.guest_frame(assigned, mine) is None
    for kind in ("duty.changed", "table.waiter_changed"):
        assert streams.guest_frame({"id": 5, "type": kind, "visit_id": None, "payload": {"user_id": "u"}}, mine) is None


# --- who may do what ----------------------------------------------------------------------------

def test_claiming_needs_duty_and_assigning_needs_a_manager(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    made = call(seated_guest(alpha)).json()
    off_duty = action(ravi, made["id"], "claim")
    assert off_duty.status_code == 409 and off_duty.json()["code"] == "NOT_ON_DUTY"
    go_on_duty(ravi, alpha)
    assert action(ravi, made["id"], "assign", {"user_id": str(ravi_id)}).status_code == 403
    assert action(ravi, made["id"], "claim").status_code == 200
    assert action(ravi, made["id"], "claim").status_code == 200  # a double tap changes nothing
    claimed = row(alpha, made["id"])
    assert (claimed["status"], claimed["assigned_to_id"], claimed["acknowledged_name"]) == ("ACKNOWLEDGED", ravi_id, "Ravi")
    assert claimed["assigned_by_id"] is None  # self-claimed


def test_a_call_someone_answered_cannot_be_taken_or_resolved_by_another_waiter(alpha):
    _, ravi = waiter_with_table(alpha)
    _, asha = member(alpha, "WAITER", "asha")
    go_on_duty(asha, alpha)
    made = call(seated_guest(alpha)).json()
    action(ravi, made["id"], "claim")
    for name in ("claim", "resolve"):
        refused = action(asha, made["id"], name)
        assert refused.status_code == 409 and refused.json()["code"] == "TASK_TAKEN", name
        assert refused.json()["details"] == {"holder_name": "Ravi"}
    assert action(asha, made["id"], "release").status_code == 403
    assert row(alpha, made["id"])["status"] == "ACKNOWLEDGED"


def test_an_unanswered_call_can_be_taken_over_after_the_escalation_time_and_not_before(alpha):
    ravi_id, _ = waiter_with_table(alpha)
    asha_id, asha = member(alpha, "WAITER", "asha")
    go_on_duty(asha, alpha)
    made = call(seated_guest(alpha)).json()
    early = action(asha, made["id"], "claim")
    assert early.status_code == 409 and early.json()["code"] == "TASK_TAKEN"
    assert row(alpha, made["id"])["assigned_to_id"] == ravi_id
    execute("UPDATE service_request SET assigned_at = assigned_at - interval '120 seconds' WHERE id = %s", [made["id"]])
    assert action(asha, made["id"], "claim").status_code == 200
    taken = row(alpha, made["id"])
    assert (taken["status"], taken["assigned_to_id"], taken["acknowledged_name"]) == ("ACKNOWLEDGED", asha_id, "Asha")


def test_a_call_whose_waiter_went_off_duty_is_up_for_grabs(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    _, asha = member(alpha, "WAITER", "asha")
    go_on_duty(asha, alpha)
    second_table, second_qr = make_table(alpha, "T2")
    put(ravi, f"/api/v1/staff/tables/{second_table}/waiter", {"user_id": str(ravi_id)})
    unanswered = call(seated_guest(alpha)).json()
    other_guest = Client()
    scan(other_guest, alpha, second_qr)
    answered = call(other_guest).json()
    action(ravi, answered["id"], "claim")

    assert put(ravi, f"/api/v1/staff/outlets/{alpha.outlet_id}/duty", {"on_duty": False}).status_code == 200
    assert row(alpha, unanswered["id"])["assigned_to_id"] is None       # back in the pool
    kept = row(alpha, answered["id"])
    assert (kept["status"], kept["assigned_to_id"]) == ("ACKNOWLEDGED", ravi_id)  # the manager sees this one
    tasks = asha.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()["requests"]
    assert {task["id"]: task["assignee_on_duty"] for task in tasks} == {unanswered["id"]: False, answered["id"]: False}
    assert action(asha, unanswered["id"], "claim").status_code == 200


def test_a_manager_assigns_reassigns_and_unassigns(alpha, beta):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    cook_id, _ = member(alpha, "KITCHEN", "cook")
    owner = staff_client(alpha.owner_email)
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    made = call(seated_guest(alpha)).json()
    for stranger in (cook_id, beta.owner_id):
        refused = action(owner, made["id"], "assign", {"user_id": str(stranger)})
        assert refused.status_code == 409 and refused.json()["code"] == "NOT_ON_DUTY"

    assert action(owner, made["id"], "assign", {"user_id": str(ravi_id)}).status_code == 200
    given = row(alpha, made["id"])
    assert (given["status"], given["assigned_to_id"], given["assigned_by_id"]) == ("OPEN", ravi_id, alpha.owner_id)
    action(ravi, made["id"], "claim")
    assert row(alpha, made["id"])["assigned_by_id"] == alpha.owner_id  # still the manager's assignment

    assert action(owner, made["id"], "assign", {"user_id": str(asha_id)}).status_code == 200
    moved = row(alpha, made["id"])
    assert (moved["status"], moved["assigned_to_id"], moved["acknowledged_name"]) == ("OPEN", asha_id, None)
    assert event_types(alpha)[-2:] == ["service_request.assigned", "service_request.released"]

    assert action(owner, made["id"], "assign", {"user_id": None}).status_code == 200
    pooled = row(alpha, made["id"])
    assert (pooled["assigned_to_id"], pooled["assigned_by_id"], pooled["assigned_at"]) == (None, None, None)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'service_request.assigned'")["n"] == 3


def test_who_may_resolve_a_call(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    _, cook = member(alpha, "KITCHEN", "cook")
    _, cashier = member(alpha, "CASHIER", "cashier")
    guest = seated_guest(alpha)
    first = call(guest).json()
    assert action(cook, first["id"], "resolve").status_code == 403
    off_duty = action(ravi, first["id"], "resolve")
    assert off_duty.status_code == 409 and off_duty.json()["code"] == "NOT_ON_DUTY"
    go_on_duty(ravi, alpha)
    assert action(ravi, first["id"], "resolve").status_code == 200
    done = row(alpha, first["id"])
    # A waiter who resolves a call nobody held is recorded as the one who took it.
    assert (done["status"], done["assigned_to_id"], done["resolved_by_id"]) == ("RESOLVED", ravi_id, ravi_id)
    assert action(ravi, first["id"], "resolve").status_code == 200  # again: nothing changes
    closed = action(ravi, first["id"], "claim")
    assert closed.status_code == 409 and closed.json()["code"] == "TASK_CLOSED"

    second = call(guest).json()
    assert second["id"] != first["id"]
    action(ravi, second["id"], "claim")
    assert action(cashier, second["id"], "resolve").status_code == 200  # the cashier still may, as before
    assert row(alpha, second["id"])["assigned_to_id"] == ravi_id
    assert event_types(alpha).count("service_request.resolved") == 2


def test_an_answered_call_still_counts_as_unfinished(alpha):
    _, ravi = waiter_with_table(alpha)
    guest = Client()
    order = scan_and_order(guest, alpha)
    made = call(guest).json()
    action(ravi, made["id"], "claim")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert staff.reconciliation(order["visit_id"])["open_service_requests"] == 1
    assert staff.tables_snapshot(alpha.outlet_id)["tables"][0]["open_requests"] == 1
    listed = ravi.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/service-requests").json()["requests"]
    assert [(entry["id"], entry["status"]) for entry in listed] == [(made["id"], "ACKNOWLEDGED")]


def test_the_tasks_snapshot_lists_calls_tables_to_confirm_duty_and_the_timings(alpha, settings):
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    ravi_id, ravi = waiter_with_table(alpha)
    guest = Client()
    order = scan_and_order(guest, alpha)
    call(guest, reasons=["WATER"], note="No ice")
    snapshot = ravi.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/tasks").json()
    assert set(snapshot) == {"outlet_id", "requests", "deliveries", "pending_visits", "duty", "timings", "now",
                             "upi_claims"}
    assert snapshot["upi_claims"] == []  # and always empty for a waiter: see test_direct_upi
    assert snapshot["timings"] == settings.SERVICE_TIMINGS and snapshot["deliveries"] == []
    assert [(task["reasons"], task["note"], task["status"]) for task in snapshot["requests"]] == [(["WATER"], "No ice", "OPEN")]
    pending = snapshot["pending_visits"]
    assert [(visit["visit_id"], visit["table_label"], visit["waiter_id"]) for visit in pending] == [
        (order["visit_id"], "T1", str(ravi_id))]
    assert [(line["item_name"], line["quantity"], line["notes"]) for line in pending[0]["lines"]] == [("Biryani", 2, "Mild")]
    assert [(entry["user_id"], entry["table_ids"]) for entry in snapshot["duty"]] == [(str(ravi_id), [str(alpha.table_id)])]


def test_tasks_never_cross_restaurants(alpha, beta):
    made = call(seated_guest(beta)).json()
    owner = staff_client(alpha.owner_email)
    assert owner.get(f"/api/v1/staff/outlets/{beta.outlet_id}/tasks").status_code == 403
    for name in ("assign", "claim", "release", "resolve"):
        assert action(owner, made["id"], name, {"user_id": None}).status_code == 403
    set_ctx(alpha.tenant_id, alpha.owner_id)
    snapshot = dispatch.tasks_snapshot(beta.outlet_id)
    assert (snapshot["requests"], snapshot["pending_visits"], snapshot["duty"]) == ([], [], [])
    assert all_rows("SELECT id FROM service_request") == []


# --- what a guest can learn: nothing of another table, visit or restaurant, and of staff a first name ---
# (added while implementing; the plan's tests above cover the same rules less directly)

@pytest.fixture
def quick_streams(monkeypatch):
    monkeypatch.setattr(streams, "LIFETIME_SECONDS", 0.2)
    monkeypatch.setattr(streams, "CATCHUP_SECONDS", 0.05)
    monkeypatch.setattr(streams, "FALLBACK_POLL_SECONDS", 0.05)


def test_a_guest_never_gets_another_tables_call_or_its_waiters_name(alpha, beta):
    ravi_id, ravi = waiter_with_table(alpha)
    _, second_qr = make_table(alpha, "T2")
    theirs = call(seated_guest(alpha), reasons=["WATER"], note="Table one's note").json()
    assert action(ravi, theirs["id"], "claim").status_code == 200  # table one is now told "Ravi"
    neighbour, stranger = Client(), seated_guest(beta)
    scan(neighbour, alpha, second_qr)
    for guest in (neighbour, stranger):  # the next table of the same outlet; another restaurant
        made = call(guest, reasons=["CUTLERY"])
        assert made.status_code == 201, made.content  # a call of their own, never table one's row back
        own = made.json()
        assert own["id"] != theirs["id"]
        assert (own["status"], own["reasons"], own["note"], own["acknowledged_name"]) == ("OPEN", ["CUTLERY"], "", None)
        for secret in (theirs["id"], "Ravi", "Table one", "WATER", str(ravi_id)):
            assert secret not in made.content.decode(), secret
    set_ctx(alpha.tenant_id, alpha.owner_id)  # and nothing of theirs was merged into table one's call
    assert one("SELECT reasons, note, status FROM service_request WHERE id = %s", [theirs["id"]]) == {
        "reasons": ["WATER"], "note": "Table one's note", "status": "ACKNOWLEDGED"}


def test_a_phone_of_an_ended_visit_cannot_call_and_the_next_visit_starts_clean(alpha):
    _, ravi = waiter_with_table(alpha)
    old = seated_guest(alpha)
    first = call(old, reasons=["WATER"], note="From the first party").json()
    assert action(ravi, first["id"], "claim").status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visit_id = one("SELECT visit_id FROM service_request WHERE id = %s", [first["id"]])["visit_id"]
    visits.void_visit(visit_id, alpha.owner_id, "")  # the party left: the table is released

    refused = call(old)
    assert refused.status_code == 401 and refused.json()["code"] == "ACCESS_EXPIRED"
    # Even an access that was not revoked cannot act once its table has moved on to the next visit.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE browser_access SET revoked_at = NULL WHERE table_id = %s", [alpha.table_id])
    stale = call(old)
    assert stale.status_code == 409 and stale.json()["code"] == "VISIT_CLOSED"

    made = call(seated_guest(alpha))
    assert made.status_code == 201 and made.json()["id"] != first["id"]
    assert (made.json()["reasons"], made.json()["note"], made.json()["acknowledged_name"]) == ([], "", None)
    for secret in (first["id"], "Ravi", "first party", "WATER"):
        assert secret not in made.content.decode(), secret
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM service_request WHERE visit_id = %s AND status <> 'RESOLVED'", [visit_id])["n"] == 0
    assert one("SELECT count(*) AS n FROM dining_visit WHERE table_id = %s", [alpha.table_id])["n"] == 2


def test_the_name_a_guest_is_told_is_one_word_capped_with_a_fallback(alpha):
    assert dispatch.first_name("Ravi Kumar Tester") == "Ravi"
    assert dispatch.first_name("x" * 60 + " Tester") == "x" * 40
    assert dispatch.first_name("") == dispatch.first_name("   ") == dispatch.first_name(None) == "Your waiter"
    # Through the routes, for an account without a name: never the email in its place.
    make_staff(alpha, "WAITER", "nameless@alpha.invalid", full_name=" ")
    nameless = staff_client("nameless@alpha.invalid")
    go_on_duty(nameless, alpha)
    guest = seated_guest(alpha)
    made = call(guest).json()
    assert action(nameless, made["id"], "claim").status_code == 200
    told = call(guest)
    assert told.json()["acknowledged_name"] == "Your waiter"
    assert set(told.json()) == {"id", "kind", "status", "reasons", "note", "requested_at", "acknowledged_name"}
    assert "nameless" not in told.content.decode()


@pytest.mark.parametrize("full_name, told", [
    ("Dr. Asha Rao", "Asha"), ("Mr. Mrs. Ravi", "Ravi"), ("Dr.", "Dr."), ("J. Ravi Kumar", "Ravi"),
    ("\u200b\u200d \u2060", "Your waiter"), ("\u200b", "Your waiter"), ("\U0001F600 Asha", "Your waiter"),
    ("\U0001F600", "Your waiter"), ("... Ravi", "Ravi"), ("...", "Your waiter"), ("42", "Your waiter"),
    ("Dr. \U0001F600", "Your waiter"), ("\u0906\u0936\u093e \u0930\u093e\u0935", "\u0906\u0936\u093e"),
    ("O'Brien Tester", "O'Brien"), ("Zo\u00eb Tester", "Zo\u00eb"),
])
def test_the_name_a_guest_is_told_has_a_letter_in_it_and_is_not_a_title(full_name, told):
    assert dispatch.first_name(full_name) == told


def test_an_answered_call_whose_waiter_is_gone_can_be_claimed_and_the_guest_is_told_the_new_name(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    asha_id, asha = member(alpha, "WAITER", "asha")
    _, off = member(alpha, "WAITER", "kiran")
    go_on_duty(asha, alpha)
    guest = seated_guest(alpha)
    made = call(guest).json()
    assert action(ravi, made["id"], "claim").status_code == 200
    assert guest.get("/api/v1/table").json()["requests"][0]["acknowledged_name"] == "Ravi"
    assert action(asha, made["id"], "claim").json()["code"] == "TASK_TAKEN"  # Ravi is on the floor

    assert put(ravi, f"/api/v1/staff/outlets/{alpha.outlet_id}/duty", {"on_duty": False}).status_code == 200
    assert row(alpha, made["id"])["assigned_to_id"] == ravi_id               # still his, until someone takes it
    assert action(off, made["id"], "claim").json()["code"] == "NOT_ON_DUTY"  # only someone who is on the floor
    taken = action(asha, made["id"], "claim")
    assert taken.status_code == 200 and taken.json()["status"] == "ACKNOWLEDGED", taken.content
    now = row(alpha, made["id"])
    assert (now["status"], now["assigned_to_id"], now["assigned_by_id"], now["acknowledged_name"]) == (
        "ACKNOWLEDGED", asha_id, None, "Asha")
    assert guest.get("/api/v1/table").json()["requests"][0]["acknowledged_name"] == "Asha"
    assert event_types(alpha)[-1] == "service_request.acknowledged"  # on the guests' allow-list: the pill refetches


def test_an_answered_call_whose_waiters_duty_ran_out_can_be_claimed(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    asha_id, asha = member(alpha, "WAITER", "asha")
    go_on_duty(asha, alpha)
    made = call(seated_guest(alpha)).json()
    assert action(ravi, made["id"], "claim").status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE floor_duty SET on_duty_until = now() - interval '1 minute' WHERE user_id = %s", [ravi_id])
    assert action(asha, made["id"], "claim").status_code == 200
    assert row(alpha, made["id"])["assigned_to_id"] == asha_id


def test_a_manager_cannot_take_a_call_someone_on_duty_has_answered_but_can_reassign_it(alpha):
    ravi_id, ravi = waiter_with_table(alpha)
    owner = staff_client(alpha.owner_email)
    go_on_duty(owner, alpha)
    made = call(seated_guest(alpha)).json()
    assert action(ravi, made["id"], "claim").status_code == 200
    refused = action(owner, made["id"], "claim")
    assert refused.status_code == 409 and refused.json()["code"] == "TASK_TAKEN"
    assert refused.json()["details"] == {"holder_name": "Ravi"}
    assert row(alpha, made["id"])["assigned_to_id"] == ravi_id
    assert action(owner, made["id"], "assign", {"user_id": str(alpha.owner_id)}).status_code == 200
    assert action(owner, made["id"], "claim").status_code == 200
    assert row(alpha, made["id"])["acknowledged_name"] == "alpha"


def test_a_waiter_cannot_resolve_a_call_given_to_a_colleague_who_has_not_answered_yet(alpha):
    """Spec section 1: a waiter resolves their own call or an unassigned one."""
    ravi_id, _ = waiter_with_table(alpha)
    asha_id, asha = member(alpha, "WAITER", "asha")
    go_on_duty(asha, alpha)
    made = call(seated_guest(alpha)).json()
    refused = action(asha, made["id"], "resolve")
    assert refused.status_code == 409 and refused.json()["code"] == "TASK_TAKEN"
    assert refused.json()["details"] == {"holder_name": "Ravi"}
    unchanged = row(alpha, made["id"])
    assert (unchanged["status"], unchanged["assigned_to_id"]) == ("OPEN", ravi_id)


def test_the_stream_tells_only_the_calling_table_and_only_id_and_type(alpha, quick_streams):
    ravi_id, ravi = waiter_with_table(alpha)
    _, second_qr = make_table(alpha, "T2")
    guest, neighbour = seated_guest(alpha), Client()
    scan(neighbour, alpha, second_qr)
    made = call(guest).json()
    assert call(neighbour).status_code == 201  # the neighbour has a visit and a call of their own
    cursor = max(event_ids(alpha).values())

    owner = staff_client(alpha.owner_email)
    assert call(guest, reasons=["WATER"]).status_code == 200                                  # .updated
    assert action(owner, made["id"], "assign", {"user_id": str(ravi_id)}).status_code == 200  # .assigned
    assert action(ravi, made["id"], "claim").status_code == 200                               # .acknowledged
    assert action(ravi, made["id"], "release").status_code == 200                             # .released
    assert event_types(alpha)[-4:] == ["service_request.updated", "service_request.assigned",
                                       "service_request.acknowledged", "service_request.released"]

    mine = read_stream(sse(guest, GUEST, HTTP_LAST_EVENT_ID=str(cursor)))
    theirs = read_stream(sse(neighbour, GUEST, HTTP_LAST_EVENT_ID=str(cursor)))
    heard = events_in(mine)
    assert [event["type"] for event in heard] == ["service_request.updated", "service_request.acknowledged",
                                                  "service_request.released"]
    assert all(set(event) == {"id", "type"} for event in heard)
    assert events_in(theirs) == []
    for body in (mine, theirs):
        for leaked in (made["id"], str(ravi_id), "Ravi", "payload", "request_id", "assigned"):
            assert leaked not in body, leaked


def test_calls_are_limited_to_twelve_a_minute_per_table(alpha, frozen_limit_clock):
    """One address can mint a phone per scan, so the per-phone limit alone bounds nothing."""
    _, second_qr = make_table(alpha, "T2")
    statuses = []
    for _ in range(13):
        statuses.append(call(seated_guest(alpha)).status_code)  # a new phone every time
    assert statuses == [201] + [200] * 11 + [429]
    refused = call(seated_guest(alpha))
    assert refused.json()["code"] == "RATE_LIMITED" and refused.json()["details"]["retry_after"] > 0
    neighbour = Client()
    scan(neighbour, alpha, second_qr)
    assert call(neighbour).status_code == 201  # counted per table: the next table is not affected


def test_calls_are_limited_to_six_a_minute_per_phone(alpha, frozen_limit_clock):
    guest, other = seated_guest(alpha), seated_guest(alpha)
    statuses = [call(guest).status_code for _ in range(7)]
    assert statuses == [201] + [200] * 5 + [429]
    assert call(other).status_code == 200  # counted per phone, not per table


@pytest.mark.parametrize("how", ["signs out", "loses the role"])
def test_however_duty_ends_an_unanswered_call_returns_to_the_pool(alpha, how):
    ravi_id, ravi = waiter_with_table(alpha)
    made = call(seated_guest(alpha)).json()
    assert row(alpha, made["id"])["assigned_to_id"] == ravi_id
    if how == "signs out":
        assert post(ravi, "/api/v1/staff/logout", {}).status_code == 200
    else:
        set_ctx(alpha.tenant_id, alpha.owner_id)
        membership = one("SELECT id FROM staff_membership WHERE user_id = %s", [ravi_id])["id"]
        changed = staff_client(alpha.owner_email).patch(
            f"/api/v1/staff/memberships/{membership}", data=json.dumps({"active": False}), content_type="application/json")
        assert changed.status_code == 200, changed.content
    pooled = row(alpha, made["id"])
    assert (pooled["status"], pooled["assigned_to_id"], pooled["assigned_at"]) == ("OPEN", None, None)
