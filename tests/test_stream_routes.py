"""The two stream routes: who may open one, how many, and exactly what comes out."""
import hashlib
import json
import uuid

import pytest
import redis
from asgiref.sync import async_to_sync, sync_to_async
from django.conf import settings
from django.core.signals import request_finished
from django.db import close_old_connections
from django.test import Client

from api import outbox, services, staff, streams
from api.db import all_rows, execute
from tests.factory import login, make_restaurant, post, scan_and_order, set_ctx

GUEST = "/api/v1/events/stream"
BILL = {"external_bill_ref": "B-1", "external_total_paise": 59800, "payment_method_label": "cash"}


def staff_stream(outlet_id):
    return f"/api/v1/staff/outlets/{outlet_id}/events/stream"


def read_stream(response):
    """Run the response's async body to its end and return it as text."""
    async def consume():
        return [chunk async for chunk in response.streaming_content]
    return b"".join(async_to_sync(consume)()).decode()


def close(response):
    """Close an unread stream the way the test client closes ordinary responses: request_finished
    would otherwise run close_old_connections, which closes the connection holding the test's
    transaction."""
    request_finished.disconnect(close_old_connections)
    try:
        response.close()
    finally:
        request_finished.connect(close_old_connections)


def events_in(body):
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


def event_ids(restaurant):
    set_ctx(restaurant.tenant_id)
    return {row["event_type"]: row["id"] for row in all_rows(
        "SELECT id, event_type FROM domain_event WHERE outlet_id = %s ORDER BY id", [restaurant.outlet_id])}


@pytest.fixture
def quick_streams(monkeypatch):
    monkeypatch.setattr(streams, "LIFETIME_SECONDS", 0.2)
    monkeypatch.setattr(streams, "CATCHUP_SECONDS", 0.05)
    monkeypatch.setattr(streams, "FALLBACK_POLL_SECONDS", 0.05)


def test_staff_stream_opens_for_a_member_only(client, alpha, beta):
    assert client.get(staff_stream(alpha.outlet_id)).status_code == 401
    login(client, alpha.owner_email)
    response = client.get(staff_stream(alpha.outlet_id))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/event-stream")
    assert response["Cache-Control"] == "no-cache, no-transform" and response["X-Accel-Buffering"] == "no"
    close(response)
    assert client.get(staff_stream(beta.outlet_id)).status_code == 403


def test_staff_stream_replays_after_the_cursor_and_is_live_only_without_one(client, alpha, quick_streams):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    ids = event_ids(alpha)
    login(client, alpha.owner_email)

    replayed = read_stream(client.get(staff_stream(alpha.outlet_id), HTTP_LAST_EVENT_ID=str(ids["order.placed"])))
    assert replayed.startswith("retry: 2000\n\n")
    assert events_in(replayed) == [{
        "id": ids["line.progress"], "type": "line.progress", "visit_id": order["visit_id"],
        "payload": {"line_id": order["lines"][0]["id"], "to_state": "PREPARING", "quantity": 2}}]
    assert f"id: {ids['line.progress']}\n" in replayed

    assert events_in(read_stream(client.get(staff_stream(alpha.outlet_id)))) == []


def _menu_events(restaurant, count):
    set_ctx(restaurant.tenant_id)
    return [services.append_event(restaurant.tenant_id, restaurant.outlet_id, "catalogue.item_created", {"n": n})
            for n in range(count)]


def test_a_cursor_outside_the_replay_window_replays_nothing_on_either_stream(client, alpha, quick_streams,
                                                                             monkeypatch):
    """A cursor from long ago, or an invented one, must not page through the outlet's history."""
    monkeypatch.setattr(streams, "REPLAY_WINDOW", 5)
    guest = Client()
    scan_and_order(guest, alpha)
    ids = _menu_events(alpha, 8)
    login(client, alpha.owner_email)
    for cursor in (1, ids[-6], ids[-1] + 1, 2**62):  # too old, just too old, ahead of the newest
        staff_body = read_stream(client.get(staff_stream(alpha.outlet_id), HTTP_LAST_EVENT_ID=str(cursor)))
        assert staff_body == "retry: 2000\n\n"
        assert read_stream(guest.get(GUEST, HTTP_LAST_EVENT_ID=str(cursor))) == "retry: 2000\n\n"
        assert read_stream(guest.get(f"{GUEST}?after={cursor}")) == "retry: 2000\n\n"


def test_a_cursor_inside_the_replay_window_replays_what_was_missed_in_order(client, alpha, quick_streams,
                                                                            monkeypatch):
    monkeypatch.setattr(streams, "REPLAY_WINDOW", 5)
    guest = Client()
    scan_and_order(guest, alpha)
    ids = _menu_events(alpha, 8)
    login(client, alpha.owner_email)
    for cursor, missed in ((ids[-3], ids[-2:]), (ids[-5], ids[-4:])):  # the second is the oldest allowed
        staff_body = read_stream(client.get(staff_stream(alpha.outlet_id), HTTP_LAST_EVENT_ID=str(cursor)))
        assert [event["id"] for event in events_in(staff_body)] == missed
        assert events_in(read_stream(guest.get(GUEST, HTTP_LAST_EVENT_ID=str(cursor)))) == [
            {"id": event_id, "type": "menu.changed"} for event_id in missed]


def test_replay_start_honours_any_cursor_while_the_outlet_has_fewer_events_than_the_window(alpha, beta):
    set_ctx(alpha.tenant_id)
    assert streams.replay_start(alpha.outlet_id, 0) == 0  # no events yet
    assert streams.replay_start(alpha.outlet_id, 7) == 0
    ids = _menu_events(alpha, 3)
    assert streams.replay_start(alpha.outlet_id, 0) == ids[-1]  # no cursor: live only
    assert streams.replay_start(alpha.outlet_id, 1) == 1
    assert streams.replay_start(alpha.outlet_id, ids[0]) == ids[0]
    assert streams.replay_start(alpha.outlet_id, ids[-1] + 1) == ids[-1]
    assert streams.replay_start(beta.outlet_id, ids[0]) == 0  # another tenant's outlet: nothing is visible


def test_a_fifth_staff_stream_is_refused(client, alpha):
    login(client, alpha.owner_email)
    opened = [client.get(staff_stream(alpha.outlet_id)) for _ in range(4)]
    assert [response.status_code for response in opened] == [200] * 4
    refused = client.get(staff_stream(alpha.outlet_id))
    assert refused.status_code == 429 and refused.json()["code"] == "TOO_MANY_STREAMS"
    assert refused["Retry-After"] == "30"
    for response in opened:
        close(response)


def test_a_finished_stream_gives_its_slot_back(client, alpha, quick_streams):
    login(client, alpha.owner_email)
    for _ in range(6):  # more than the cap of 4, one after another
        response = client.get(staff_stream(alpha.outlet_id))
        assert response.status_code == 200
        read_stream(response)


def test_guest_stream_needs_table_access_and_ends_with_the_visit(alpha):
    guest = Client()
    assert guest.get(GUEST).status_code == 401
    order = scan_and_order(guest, alpha)
    response = guest.get(GUEST)
    assert response.status_code == 200 and response["Content-Type"].startswith("text/event-stream")
    close(response)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    staff.complete_billing(order["visit_id"], alpha.owner_id, BILL)
    assert guest.get(GUEST).status_code == 401  # billing revoked the access


def test_guest_stream_delivers_only_the_guests_own_visit_and_never_a_payload(alpha, quick_streams):
    mine, neighbour = Client(), Client()
    order = scan_and_order(mine, alpha)
    set_ctx(alpha.tenant_id)
    neighbour_qr = "second-table-qr-token-with-enough-entropy"
    execute("""INSERT INTO dining_table(tenant_id, outlet_id, label, qr_token_hash)
               VALUES (%s, %s, 'T2', %s)""",
            [alpha.tenant_id, alpha.outlet_id, hashlib.sha256(neighbour_qr.encode()).digest()])
    assert neighbour.get(f"/q/{neighbour_qr}").status_code == 302
    line = {"offering_id": str(alpha.offering_id), "quantity": 1, "expected_version": 1,
            "expected_price_paise": 29900, "option_ids": [], "notes": ""}
    theirs = post(neighbour, "/api/v1/orders", {"lines": [line]}, HTTP_IDEMPOTENCY_KEY="neighbour-order")
    assert theirs.status_code == 201, theirs.content
    cursor = event_ids(alpha)["order.placed"]  # the dict keeps the last id per type: the neighbour's order

    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(theirs.json()["lines"][0]["id"], alpha.owner_id, "PREPARING", 1, 1, "")
    menu_event = services.append_event(alpha.tenant_id, alpha.outlet_id, "catalogue.item_created", {"entity_id": "x"})
    services.append_event(alpha.tenant_id, alpha.outlet_id, "table.qr_rotated", {"table_id": "x"})
    set_ctx(alpha.tenant_id)
    my_progress = all_rows("""SELECT id FROM domain_event WHERE event_type = 'line.progress' AND visit_id = %s""",
                           [order["visit_id"]])[0]["id"]

    body = read_stream(mine.get(GUEST, HTTP_LAST_EVENT_ID=str(cursor)))
    assert events_in(body) == [{"id": my_progress, "type": "line.progress"},
                               {"id": menu_event, "type": "menu.changed"}]
    for leaked in ("payload", "order_id", "line_id", "table_id", theirs.json()["id"], theirs.json()["visit_id"]):
        assert leaked not in body


def test_a_fourth_guest_stream_is_refused(alpha):
    guest = Client()
    scan_and_order(guest, alpha)
    opened = [guest.get(GUEST) for _ in range(3)]
    assert [response.status_code for response in opened] == [200] * 3
    assert guest.get(GUEST).json()["code"] == "TOO_MANY_STREAMS"
    for response in opened:
        close(response)


@pytest.mark.skipif(not settings.TEST_REDIS_URL, reason="needs the real Redis in TEST_REDIS_URL (CI sets it)")
@pytest.mark.django_db(transaction=True)
def test_an_event_travels_from_the_outbox_through_redis_to_a_subscriber(worker_db, committed):
    restaurant = make_restaurant(f"relay-{uuid.uuid4().hex[:8]}")
    publisher = redis.Redis.from_url(settings.TEST_REDIS_URL)

    def emit_and_deliver():
        set_ctx(restaurant.tenant_id)
        event_id = services.append_event(restaurant.tenant_id, restaurant.outlet_id, "order.placed", {"n": 1})
        assert outbox.deliver_batch(worker_db, publisher.publish) == (1, 0)
        return event_id

    async def scenario():
        subscription = await streams.open_subscription(outbox.channel(restaurant.outlet_id))
        try:
            event_id = await sync_to_async(emit_and_deliver, thread_sensitive=True)()
            for _ in range(20):
                received = await subscription.get(0.25)
                if received is not None:
                    return event_id, received
            return event_id, None
        finally:
            await subscription.close()

    event_id, received = async_to_sync(scenario)()
    assert received == {"id": event_id, "type": "order.placed", "visit_id": None, "payload": {"n": 1}}
