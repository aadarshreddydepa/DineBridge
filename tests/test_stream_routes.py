"""The two stream routes: who may open one, how many, and exactly what comes out."""
import asyncio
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
from api.security import limits
from api.security.sessions import SessionStore
from tests.factory import login, make_restaurant, make_staff, post, scan_and_order, set_ctx

GUEST = "/api/v1/events/stream"
BILL = {"external_bill_ref": "B-1", "external_total_paise": 59800, "payment_method_label": "cash"}


def staff_stream(outlet_id):
    return f"/api/v1/staff/outlets/{outlet_id}/events/stream"


def sse(client, path, **extra):
    """Open a stream the way a browser's EventSource does. The test client sends no Accept header
    by default, which hides content-negotiation failures (a 406 for every real browser)."""
    return client.get(path, HTTP_ACCEPT="text/event-stream", **extra)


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


OPENING = "retry: 2000\n\n" + streams.HEARTBEAT_FRAME  # what every stream delivers at once


def events_in(body):
    """The data of every frame except heartbeats."""
    return [json.loads(frame.split("data: ", 1)[1]) for frame in body.split("\n\n")
            if "data: " in frame and not frame.startswith("event: hb")]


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
    assert sse(client, staff_stream(alpha.outlet_id)).status_code == 401
    login(client, alpha.owner_email)
    response = sse(client, staff_stream(alpha.outlet_id))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/event-stream")
    assert response["Cache-Control"] == "no-cache, no-transform" and response["X-Accel-Buffering"] == "no"
    close(response)
    assert sse(client, staff_stream(beta.outlet_id)).status_code == 403


ACCEPTS = pytest.mark.parametrize("accept", ["text/event-stream", "*/*", "text/event-stream, */*;q=0.1", None])


def get(client, path, accept):
    return client.get(path, **({} if accept is None else {"HTTP_ACCEPT": accept}))


def is_json_error(response, status, code):
    return (response.status_code == status and response["Content-Type"] == "application/json"
            and response.json()["code"] == code)


@ACCEPTS
def test_staff_stream_answers_an_eventsource_request_and_its_errors_are_json(client, alpha, beta, accept):
    """EventSource sends Accept: text/event-stream. Neither the stream nor a refusal may be a 406."""
    assert is_json_error(get(client, staff_stream(alpha.outlet_id), accept), 401, "AUTH_REQUIRED")
    login(client, alpha.owner_email)
    opened = [get(client, staff_stream(alpha.outlet_id), accept) for _ in range(4)]
    for response in opened:
        assert response.status_code == 200 and response["Content-Type"].startswith("text/event-stream")
    refused = get(client, staff_stream(alpha.outlet_id), accept)
    assert is_json_error(refused, 429, "TOO_MANY_STREAMS") and refused["Retry-After"] == "30"
    for response in opened:
        close(response)
    assert is_json_error(get(client, staff_stream(beta.outlet_id), accept), 403, "FORBIDDEN")
    assert is_json_error(get(client, staff_stream(uuid.uuid4()), accept), 404, "OUTLET_NOT_FOUND")


@ACCEPTS
def test_guest_stream_answers_an_eventsource_request_and_its_errors_are_json(alpha, accept):
    guest = Client()
    assert is_json_error(get(guest, GUEST, accept), 401, "ACCESS_REQUIRED")
    scan_and_order(guest, alpha)
    opened = [get(guest, GUEST, accept) for _ in range(3)]
    for response in opened:
        assert response.status_code == 200 and response["Content-Type"].startswith("text/event-stream")
    assert is_json_error(get(guest, GUEST, accept), 429, "TOO_MANY_STREAMS")
    for response in opened:
        close(response)


def test_stream_routes_refuse_a_client_that_accepts_neither_events_nor_json(client, alpha):
    login(client, alpha.owner_email)
    assert client.get(staff_stream(alpha.outlet_id), HTTP_ACCEPT="image/png").status_code == 406


def test_other_routes_negotiate_as_before(client, alpha):
    """The event-stream media type belongs to the two stream routes only."""
    login(client, alpha.owner_email)
    assert client.get("/api/v1/staff/me", HTTP_ACCEPT="text/event-stream").status_code == 406
    assert client.get("/api/v1/staff/me", HTTP_ACCEPT="application/json").status_code == 200
    assert client.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/events",
                      HTTP_ACCEPT="text/event-stream").status_code == 406


def test_the_guest_address_cap_leaves_room_for_a_full_dining_room():
    """Every guest on the restaurant's Wi-Fi shares one public address."""
    assert limits.GUEST_ADDRESS_STREAMS.limit == 150


@pytest.fixture
def small_address_cap(monkeypatch):
    """The real cap is 150: the same cap with 5 slots, so a test need not open 150 streams."""
    monkeypatch.setattr(limits, "GUEST_ADDRESS_STREAMS", limits.StreamCap(limits.GUEST_ADDRESS_STREAMS.scope, 5))


def test_one_address_holds_a_capped_number_of_guest_streams_across_accesses(alpha, small_address_cap):
    """One device can mint an access per scan: the per-access cap alone bounds nothing."""
    opened = []
    for _ in range(2):  # 2 accesses x 3 streams: the 6th stream is the last one
        guest = Client()
        assert guest.get(f"/q/{alpha.qr_raw}").status_code == 302
        opened += [sse(guest, GUEST) for _ in range(3)]
    assert [response.status_code for response in opened] == [200] * 5 + [429]
    assert is_json_error(opened[-1], 429, "TOO_MANY_STREAMS")
    # The refused request gave back its per-access slot: only the address is full.
    elsewhere = sse(guest, GUEST, REMOTE_ADDR="198.51.100.7")
    assert elsewhere.status_code == 200
    other = Client(REMOTE_ADDR="198.51.100.8")
    assert other.get(f"/q/{alpha.qr_raw}").status_code == 302
    more = [sse(other, GUEST) for _ in range(3)]
    assert [response.status_code for response in more] == [200] * 3
    for response in opened[:-1] + [elsewhere] + more:
        close(response)


def test_a_finished_guest_stream_gives_both_its_slots_back(alpha, quick_streams, small_address_cap):
    guest = Client()
    assert guest.get(f"/q/{alpha.qr_raw}").status_code == 302
    for _ in range(7):  # more than the cap per access (3) and per address (5 here), one after another
        response = sse(guest, GUEST)
        assert response.status_code == 200
        assert read_stream(response) == OPENING


@pytest.fixture
def lasting_streams(monkeypatch):
    """Streams that read the database every 50 ms and would stay open for 30 s: one that ends
    sooner was ended by the server for a reason."""
    monkeypatch.setattr(streams, "LIFETIME_SECONDS", 30)
    monkeypatch.setattr(streams, "CATCHUP_SECONDS", 0.05)
    monkeypatch.setattr(streams, "FALLBACK_POLL_SECONDS", 0.05)


def read_stream_that_ends(response, within=2):
    """The whole body of a stream the server is expected to end by itself, well before its lifetime."""
    async def consume():
        return [chunk async for chunk in response.streaming_content]

    async def bounded():
        return await asyncio.wait_for(consume(), within)
    return b"".join(async_to_sync(bounded)()).decode()


def after_reads(monkeypatch, count, action=lambda: None):
    """Run action once, right after a stream's count-th database read. Returns the list of reads."""
    reads, real = [], streams.fetch_events

    def fetch_events(scope, cursor):
        reads.append(cursor)
        try:
            return real(scope, cursor)
        finally:
            if len(reads) == count:
                action()
                set_ctx()  # the action may have needed a context: leave none behind
    monkeypatch.setattr(streams, "fetch_events", fetch_events)
    return reads


def test_a_staff_stream_ends_at_the_next_database_read_after_the_sessions_are_revoked(
        client, alpha, lasting_streams, monkeypatch):
    """Sign out of all devices, a password change, a deactivation: an open stream must not go on
    delivering the outlet's orders until its five minutes are up."""
    login(client, alpha.owner_email)
    reads = after_reads(monkeypatch, 2, lambda: SessionStore.revoke_all(alpha.owner_id))
    response = sse(client, staff_stream(alpha.outlet_id))
    assert response.status_code == 200
    body = read_stream_that_ends(response)
    # Nothing after the opening: in particular no `retry: 15000`, which would keep the browser
    # from finding out for 15 more seconds. It reconnects at once and is refused.
    assert body == OPENING and "retry: 15000" not in body
    assert len(reads) == 3  # two reads while signed in; the third found the session gone
    assert is_json_error(sse(client, staff_stream(alpha.outlet_id)), 401, "AUTH_REQUIRED")


def test_a_staff_stream_ends_at_the_next_database_read_after_the_membership_is_deactivated(
        client, alpha, lasting_streams, monkeypatch):
    _, membership_id = make_staff(alpha, "KITCHEN", "cook@alpha.invalid")
    login(client, "cook@alpha.invalid")

    def deactivate():  # the row only: the session stays valid, so this is the membership check
        set_ctx(alpha.tenant_id, alpha.owner_id)
        execute("UPDATE staff_membership SET active = false WHERE id = %s", [membership_id])

    reads = after_reads(monkeypatch, 2, deactivate)
    response = sse(client, staff_stream(alpha.outlet_id))
    assert response.status_code == 200
    body = read_stream_that_ends(response)
    assert body == OPENING and "retry: 15000" not in body
    assert len(reads) == 3
    assert client.get("/api/v1/staff/me").status_code == 200  # still signed in
    assert is_json_error(sse(client, staff_stream(alpha.outlet_id)), 403, "FORBIDDEN")


def test_a_guest_stream_ends_at_the_next_database_read_after_the_access_is_revoked(
        alpha, lasting_streams, monkeypatch):
    guest = Client()
    scan_and_order(guest, alpha)

    def revoke():
        set_ctx(alpha.tenant_id)
        execute("UPDATE browser_access SET revoked_at = now() WHERE outlet_id = %s", [alpha.outlet_id])

    reads = after_reads(monkeypatch, 2, revoke)
    response = sse(guest, GUEST)
    assert response.status_code == 200
    body = read_stream_that_ends(response)
    assert body == OPENING and "retry: 15000" not in body
    assert len(reads) == 3
    assert is_json_error(sse(guest, GUEST), 401, "ACCESS_EXPIRED")


def test_a_guest_stream_ends_once_the_access_has_expired(alpha, lasting_streams, monkeypatch):
    guest = Client()
    scan_and_order(guest, alpha)

    def expire():
        set_ctx(alpha.tenant_id)
        execute("""UPDATE browser_access SET created_at = now() - interval '12 hours',
                                              expires_at = now() - interval '1 second'
                   WHERE outlet_id = %s""", [alpha.outlet_id])

    reads = after_reads(monkeypatch, 1, expire)
    assert read_stream_that_ends(sse(guest, GUEST)) == OPENING
    assert len(reads) == 2


def test_a_viewer_who_keeps_access_keeps_the_stream_through_every_database_read(client, alpha, monkeypatch):
    for name, seconds in (("LIFETIME_SECONDS", 0.3), ("CATCHUP_SECONDS", 0.05), ("FALLBACK_POLL_SECONDS", 0.05)):
        monkeypatch.setattr(streams, name, seconds)
    guest = Client()
    scan_and_order(guest, alpha)
    login(client, alpha.owner_email)
    # Something happens after the second read: a stream that delivers it was still open then.
    reads = after_reads(monkeypatch, 2, lambda: _menu_events(alpha, 1))
    for viewer, path, delivered in ((client, staff_stream(alpha.outlet_id), "catalogue.item_created"),
                                    (guest, GUEST, "menu.changed")):
        del reads[:]
        body = read_stream(sse(viewer, path))
        assert len(reads) >= 3 and "retry: 15000" not in body
        assert [event["type"] for event in events_in(body)] == [delivered]


def test_staff_stream_replays_after_the_cursor_and_is_live_only_without_one(client, alpha, quick_streams):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.progress_line(order["lines"][0]["id"], alpha.owner_id, "PREPARING", 2, 1, "")
    ids = event_ids(alpha)
    login(client, alpha.owner_email)

    replayed = read_stream(sse(client, staff_stream(alpha.outlet_id), HTTP_LAST_EVENT_ID=str(ids["order.placed"])))
    assert replayed.startswith(OPENING)
    assert events_in(replayed) == [{
        "id": ids["line.progress"], "type": "line.progress", "visit_id": order["visit_id"],
        "payload": {"line_id": order["lines"][0]["id"], "to_state": "PREPARING", "quantity": 2}}]
    assert f"id: {ids['line.progress']}\n" in replayed

    assert events_in(read_stream(sse(client, staff_stream(alpha.outlet_id)))) == []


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
        staff_body = read_stream(sse(client, staff_stream(alpha.outlet_id), HTTP_LAST_EVENT_ID=str(cursor)))
        assert staff_body == OPENING
        assert read_stream(sse(guest, GUEST, HTTP_LAST_EVENT_ID=str(cursor))) == OPENING
        assert read_stream(sse(guest, f"{GUEST}?after={cursor}")) == OPENING


def test_a_cursor_inside_the_replay_window_replays_what_was_missed_in_order(client, alpha, quick_streams,
                                                                            monkeypatch):
    monkeypatch.setattr(streams, "REPLAY_WINDOW", 5)
    guest = Client()
    scan_and_order(guest, alpha)
    ids = _menu_events(alpha, 8)
    login(client, alpha.owner_email)
    for cursor, missed in ((ids[-3], ids[-2:]), (ids[-5], ids[-4:])):  # the second is the oldest allowed
        staff_body = read_stream(sse(client, staff_stream(alpha.outlet_id), HTTP_LAST_EVENT_ID=str(cursor)))
        assert [event["id"] for event in events_in(staff_body)] == missed
        assert events_in(read_stream(sse(guest, GUEST, HTTP_LAST_EVENT_ID=str(cursor)))) == [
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
    opened = [sse(client, staff_stream(alpha.outlet_id)) for _ in range(4)]
    assert [response.status_code for response in opened] == [200] * 4
    refused = sse(client, staff_stream(alpha.outlet_id))
    assert refused.status_code == 429 and refused.json()["code"] == "TOO_MANY_STREAMS"
    assert refused["Retry-After"] == "30"
    for response in opened:
        close(response)


def test_a_finished_stream_gives_its_slot_back(client, alpha, quick_streams):
    login(client, alpha.owner_email)
    for _ in range(6):  # more than the cap of 4, one after another
        response = sse(client, staff_stream(alpha.outlet_id))
        assert response.status_code == 200
        read_stream(response)


def test_guest_stream_needs_table_access_and_ends_with_the_visit(alpha):
    guest = Client()
    assert sse(guest, GUEST).status_code == 401
    order = scan_and_order(guest, alpha)
    response = sse(guest, GUEST)
    assert response.status_code == 200 and response["Content-Type"].startswith("text/event-stream")
    close(response)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    staff.complete_billing(order["visit_id"], alpha.owner_id, BILL)
    assert sse(guest, GUEST).status_code == 401  # billing revoked the access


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

    body = read_stream(sse(mine, GUEST, HTTP_LAST_EVENT_ID=str(cursor)))
    assert events_in(body) == [{"id": my_progress, "type": "line.progress"},
                               {"id": menu_event, "type": "menu.changed"}]
    for leaked in ("payload", "order_id", "line_id", "table_id", theirs.json()["id"], theirs.json()["visit_id"]):
        assert leaked not in body


def test_a_fourth_guest_stream_is_refused(alpha):
    guest = Client()
    scan_and_order(guest, alpha)
    opened = [sse(guest, GUEST) for _ in range(3)]
    assert [response.status_code for response in opened] == [200] * 3
    assert sse(guest, GUEST).json()["code"] == "TOO_MANY_STREAMS"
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
