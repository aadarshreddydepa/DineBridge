"""Who is on the floor and which tables are theirs (floor_duty, dining_table.waiter_id)."""
from datetime import timedelta

import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import dispatch
from api.db import all_rows, execute, one
from tests.factory import go_on_duty, login, member, patch, post, put, scan, set_ctx, staff_client


def duty_path(restaurant):
    return f"/api/v1/staff/outlets/{restaurant.outlet_id}/duty"


def waiter_path(table_id):
    return f"/api/v1/staff/tables/{table_id}/waiter"


def table_waiter(restaurant):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return one("SELECT waiter_id FROM dining_table WHERE id = %s", [restaurant.table_id])["waiter_id"]


def end_duty(restaurant, user_id):
    """As if twelve hours had passed since they went on duty."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    execute("UPDATE floor_duty SET on_duty_until = now() - interval '1 second' WHERE user_id = %s", [user_id])


def test_owners_managers_and_waiters_go_on_duty_and_everyone_sees_who_is(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    _, cook = member(alpha, "KITCHEN", "cook")
    _, cashier = member(alpha, "CASHIER", "cashier")
    on = put(ravi, duty_path(alpha), {"on_duty": True})
    assert on.status_code == 200, on.content
    assert [(row["user_id"], row["full_name"], row["table_ids"]) for row in on.json()["duty"]] == [
        (str(ravi_id), "Ravi Tester", [])]
    for other in (cook, cashier):
        assert put(other, duty_path(alpha), {"on_duty": True}).status_code == 403
        assert other.get(duty_path(alpha)).status_code == 200
    go_on_duty(staff_client(alpha.owner_email), alpha)
    assert len(cook.get(duty_path(alpha)).json()["duty"]) == 2


def test_duty_lasts_twelve_hours_and_then_ends_by_itself(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    assert put(ravi, waiter_path(alpha.table_id), {"user_id": str(ravi_id)}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT on_duty_until - now() AS left FROM floor_duty WHERE user_id = %s", [ravi_id])["left"] == \
        timedelta(hours=12)
    assert dispatch.route(alpha.table_id) == ravi_id
    end_duty(alpha, ravi_id)
    assert dispatch.route(alpha.table_id) is None and dispatch.duty_snapshot(alpha.outlet_id) == []
    assert dispatch.on_duty(alpha.outlet_id, ravi_id) is False


def test_a_waiter_takes_a_free_table_and_drops_it_but_never_touches_a_colleagues(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    path = waiter_path(alpha.table_id)
    off_duty = put(ravi, path, {"user_id": str(ravi_id)})
    assert off_duty.status_code == 409 and off_duty.json()["code"] == "NOT_ON_DUTY"
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    assert put(ravi, path, {"user_id": str(ravi_id)}).status_code == 200
    assert table_waiter(alpha) == ravi_id

    taken = put(asha, path, {"user_id": str(asha_id)})
    assert taken.status_code == 409 and taken.json()["code"] == "TABLE_TAKEN"
    assert put(asha, path, {"user_id": None}).status_code == 403           # not her table to drop
    assert put(asha, path, {"user_id": str(ravi_id)}).status_code == 403   # nor to give away
    assert table_waiter(alpha) == ravi_id

    assert put(ravi, path, {"user_id": None}).status_code == 200
    assert table_waiter(alpha) is None
    assert put(asha, path, {"user_id": str(asha_id)}).status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'table.waiter_changed'")["n"] == 3
    assert one("SELECT count(*) AS n FROM domain_event WHERE event_type = 'table.waiter_changed'")["n"] == 3


def test_a_waiter_takes_over_a_table_whose_waiter_has_gone_off_duty(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    put(ravi, waiter_path(alpha.table_id), {"user_id": str(ravi_id)})
    end_duty(alpha, ravi_id)
    assert put(asha, waiter_path(alpha.table_id), {"user_id": str(asha_id)}).status_code == 200
    assert table_waiter(alpha) == asha_id


def test_a_manager_moves_a_table_to_anyone_on_duty_and_to_nobody_else(alpha, beta):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    asha_id, asha = member(alpha, "WAITER", "asha")
    cook_id, _ = member(alpha, "KITCHEN", "cook")
    owner = staff_client(alpha.owner_email)
    path = waiter_path(alpha.table_id)
    go_on_duty(ravi, alpha)
    go_on_duty(asha, alpha)
    assert put(ravi, path, {"user_id": str(ravi_id)}).status_code == 200
    assert put(owner, path, {"user_id": str(asha_id)}).status_code == 200
    assert table_waiter(alpha) == asha_id
    for stranger in (cook_id, beta.owner_id):  # not on duty here; the second is not even of this restaurant
        refused = put(owner, path, {"user_id": str(stranger)})
        assert refused.status_code == 409 and refused.json()["code"] == "NOT_ON_DUTY"
    assert table_waiter(alpha) == asha_id
    assert put(owner, path, {"user_id": None}).status_code == 200


def test_going_off_duty_empties_the_section(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    put(ravi, waiter_path(alpha.table_id), {"user_id": str(ravi_id)})
    off = put(ravi, duty_path(alpha), {"on_duty": False})
    assert off.status_code == 200 and off.json()["duty"] == []
    assert table_waiter(alpha) is None and dispatch.route(alpha.table_id) is None
    events = all_rows("""SELECT payload FROM domain_event WHERE outlet_id = %s AND event_type = 'duty.changed'
                         ORDER BY id""", [alpha.outlet_id])
    assert [event["payload"] for event in events] == [{"user_id": str(ravi_id), "on_duty": True},
                                                      {"user_id": str(ravi_id), "on_duty": False}]
    actions = all_rows("SELECT action FROM audit_event WHERE action IN ('duty.on', 'duty.off')")
    assert sorted(row["action"] for row in actions) == ["duty.off", "duty.on"]
    # The row stays: tables and tasks reference it.
    assert one("SELECT count(*) AS n FROM floor_duty WHERE user_id = %s", [ravi_id])["n"] == 1


def test_a_manager_switches_someone_off_duty_but_nobody_switches_another_person_on(alpha, beta):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    _, asha = member(alpha, "WAITER", "asha")
    owner = staff_client(alpha.owner_email)
    go_on_duty(ravi, alpha)
    assert put(asha, duty_path(alpha), {"on_duty": False, "user_id": str(ravi_id)}).status_code == 403
    assert put(owner, duty_path(alpha), {"on_duty": True, "user_id": str(ravi_id)}).status_code == 403
    assert put(owner, duty_path(alpha), {"on_duty": False, "user_id": str(ravi_id)}).json()["duty"] == []
    # Someone unknown here: nothing to do, nothing revealed.
    assert put(owner, duty_path(alpha), {"on_duty": False, "user_id": str(beta.owner_id)}).json()["duty"] == []


def test_signing_out_goes_off_duty(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    put(ravi, waiter_path(alpha.table_id), {"user_id": str(ravi_id)})
    assert post(ravi, "/api/v1/staff/logout", {}).status_code == 200
    assert table_waiter(alpha) is None
    assert dispatch.on_duty(alpha.outlet_id, ravi_id) is False
    assert ravi.get("/api/v1/staff/me").status_code == 401


def waiter_with_work(restaurant):
    """Ravi on duty with the table in his section and a guest's unanswered call routed to him.
    Returns (user_id, client, request_id)."""
    ravi_id, ravi = member(restaurant, "WAITER", "ravi")
    go_on_duty(ravi, restaurant)
    assert put(ravi, waiter_path(restaurant.table_id), {"user_id": str(ravi_id)}).status_code == 200
    guest = Client()
    scan(guest, restaurant)
    request_id = post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    assert one("SELECT assigned_to_id FROM service_request WHERE id = %s", [request_id])["assigned_to_id"] == ravi_id
    return ravi_id, ravi, request_id


def assert_off_duty_and_pooled(restaurant, user_id, request_id):
    assert table_waiter(restaurant) is None
    assert dispatch.on_duty(restaurant.outlet_id, user_id) is False
    assert one("SELECT status, assigned_to_id, assigned_at FROM service_request WHERE id = %s", [request_id]) == {
        "status": "OPEN", "assigned_to_id": None, "assigned_at": None}


def test_signing_out_of_every_device_ends_duty_and_returns_unanswered_work(alpha):
    ravi_id, ravi, request_id = waiter_with_work(alpha)
    assert ravi.delete("/api/v1/staff/sessions").status_code == 200
    assert_off_duty_and_pooled(alpha, ravi_id, request_id)
    assert ravi.get("/api/v1/staff/me").status_code == 401


def test_changing_the_password_ends_duty_and_returns_unanswered_work(alpha):
    ravi_id, ravi, request_id = waiter_with_work(alpha)
    changed = post(ravi, "/api/v1/staff/password/change",
                   {"current": "correct-horse-battery", "new": "a-much-longer-passphrase"})
    assert changed.status_code == 200, changed.content
    assert_off_duty_and_pooled(alpha, ravi_id, request_id)


def test_a_reset_link_ends_duty_too_though_nobody_is_signed_in_when_it_is_used(alpha):
    ravi_id, ravi, request_id = waiter_with_work(alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    membership = one("SELECT id FROM staff_membership WHERE user_id = %s", [ravi_id])["id"]
    link = post(staff_client(alpha.owner_email), f"/api/v1/staff/memberships/{membership}/reset-link", {})
    assert link.status_code == 200, link.content
    token = link.json()["reset_url"].split("token=")[1]
    done = post(Client(), "/api/v1/staff/password/setup", {"token": token, "password": "a-much-longer-passphrase"})
    assert done.status_code == 200, done.content
    assert ravi.get("/api/v1/staff/me").status_code == 401
    assert_off_duty_and_pooled(alpha, ravi_id, request_id)


def test_duty_ends_with_the_last_session_and_not_before(alpha):
    ravi_id, laptop, request_id = waiter_with_work(alpha)
    phone = Client()
    login(phone, "ravi@alpha.invalid")
    assert post(laptop, "/api/v1/staff/logout", {}).status_code == 200
    # The phone is still signed in: he is still on the floor, with his table and his call.
    assert table_waiter(alpha) == ravi_id and dispatch.on_duty(alpha.outlet_id, ravi_id) is True
    assert one("SELECT assigned_to_id FROM service_request WHERE id = %s", [request_id])["assigned_to_id"] == ravi_id
    assert post(phone, "/api/v1/staff/logout", {}).status_code == 200
    assert_off_duty_and_pooled(alpha, ravi_id, request_id)


def test_a_session_that_has_expired_does_not_keep_someone_on_duty_at_sign_out(alpha):
    ravi_id, laptop, request_id = waiter_with_work(alpha)
    login(Client(), "ravi@alpha.invalid")  # a second device, forgotten until its session ran out
    listed = laptop.get("/api/v1/staff/sessions").json()["sessions"]
    assert len(listed) == 2
    other = next(row["id"] for row in listed if not row["current"])
    set_ctx(staff_id=ravi_id)
    execute("""UPDATE staff_session SET created_at = now() - interval '2 days', expires_at = now() - interval '1 day'
               WHERE id = %s""", [other])
    assert post(laptop, "/api/v1/staff/logout", {}).status_code == 200
    assert_off_duty_and_pooled(alpha, ravi_id, request_id)


def test_duty_never_outlasts_the_session_it_was_started_from(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    set_ctx(staff_id=ravi_id)
    session = one("""UPDATE staff_session SET expires_at = now() + interval '1 hour' WHERE user_id = %s
                     RETURNING expires_at""", [ravi_id])
    go_on_duty(ravi, alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT on_duty_until FROM floor_duty WHERE user_id = %s", [ravi_id])["on_duty_until"] == session["expires_at"]


def test_a_duty_that_ran_out_does_not_hand_yesterdays_section_back(alpha):
    ravi_id, ravi, request_id = waiter_with_work(alpha)
    end_duty(alpha, ravi_id)  # nobody signed out: the tables still name him
    assert table_waiter(alpha) == ravi_id
    go_on_duty(ravi, alpha)
    assert table_waiter(alpha) is None and dispatch.route(alpha.table_id) is None
    assert dispatch.on_duty(alpha.outlet_id, ravi_id) is True
    assert one("SELECT status, assigned_to_id, assigned_at FROM service_request WHERE id = %s", [request_id]) == {
        "status": "OPEN", "assigned_to_id": None, "assigned_at": None}
    assert one("SELECT reason FROM audit_event WHERE action = 'duty.off' AND entity_id = %s", [ravi_id])["reason"] == \
        "Duty ran out"
    # Going on duty again while on duty takes nothing away.
    assert put(ravi, waiter_path(alpha.table_id), {"user_id": str(ravi_id)}).status_code == 200
    go_on_duty(ravi, alpha)
    assert table_waiter(alpha) == ravi_id


@pytest.mark.parametrize("change", [{"active": False}, {"role": "KITCHEN"}])
def test_losing_the_role_ends_the_duty(alpha, change):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    put(ravi, waiter_path(alpha.table_id), {"user_id": str(ravi_id)})
    set_ctx(alpha.tenant_id, alpha.owner_id)
    membership = one("SELECT id FROM staff_membership WHERE user_id = %s", [ravi_id])["id"]
    changed = patch(staff_client(alpha.owner_email), f"/api/v1/staff/memberships/{membership}", change)
    assert changed.status_code == 200, changed.content
    assert table_waiter(alpha) is None
    assert dispatch.on_duty(alpha.outlet_id, ravi_id) is False


def test_a_guest_context_reads_duty_for_routing_but_only_staff_change_it(alpha):
    ravi_id, ravi = member(alpha, "WAITER", "ravi")
    go_on_duty(ravi, alpha)
    set_ctx(alpha.tenant_id)  # what a guest's request has: a tenant and no staff member
    assert dispatch.on_duty(alpha.outlet_id, ravi_id) is True
    assert execute("UPDATE floor_duty SET on_duty_until = NULL WHERE user_id = %s", [ravi_id]) == 0
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("INSERT INTO floor_duty(tenant_id, outlet_id, user_id) VALUES (%s, %s, %s)",
                [alpha.tenant_id, alpha.outlet_id, alpha.owner_id])
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DatabaseError), transaction.atomic():  # nobody deletes: the privilege is revoked
        execute("DELETE FROM floor_duty WHERE user_id = %s", [ravi_id])
    assert one("SELECT has_table_privilege('dinebridge_worker', 'floor_duty', 'SELECT') AS ok")["ok"] is False


def test_a_section_needs_a_duty_row_and_duty_is_private_to_the_restaurant(alpha, beta):
    _, ravi = member(beta, "WAITER", "ravi")
    go_on_duty(ravi, beta)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DatabaseError), transaction.atomic():
        # The owner has never been on duty here, so has no floor_duty row: the foreign key refuses.
        execute("UPDATE dining_table SET waiter_id = %s WHERE id = %s", [alpha.owner_id, alpha.table_id])
    assert Client().get(duty_path(alpha)).status_code == 401
    assert ravi.get(duty_path(alpha)).status_code == 403
