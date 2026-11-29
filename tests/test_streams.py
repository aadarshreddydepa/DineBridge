"""Event streams: the generator with fake sources, the frames, the database reader, stream caps."""
import asyncio
import json
from functools import partial
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.test import Client

from api import services, streams
from api.db import one
from api.errors import DomainError
from api.security.limits import StreamCap
from tests.factory import scan_and_order, set_ctx

QUICK = {"lifetime": 0.3, "heartbeat": 5, "catchup": 5, "fallback": 0.05}


def frames_of(generator):
    async def consume():
        return [frame async for frame in generator]
    return async_to_sync(consume)()


def data(frame):
    return json.loads(frame.split("data: ", 1)[1])


def event(event_id, kind="order.placed", visit_id=None, payload=None):
    return {"id": event_id, "type": kind, "visit_id": visit_id, "payload": payload or {}}


class FakeSubscription:
    def __init__(self, events=(), fail=False):
        self.events, self.fail, self.closed = list(events), fail, False

    async def get(self, timeout):
        if self.fail:
            raise ConnectionError("redis went away")
        if self.events:
            return self.events.pop(0)
        await asyncio.sleep(timeout)
        return None

    async def close(self):
        self.closed = True


def subscriber(subscription, calls=None):
    async def subscribe(channel_name):
        if calls is not None:
            calls.append(channel_name)
        return subscription
    return subscribe


async def no_redis(channel_name):
    raise ConnectionError("redis is down")


def reader(stored):
    """Stands in for the database: one page of events after the cursor."""
    async def fetch(cursor):
        return [item for item in stored if item["id"] > cursor][:streams.REPLAY_LIMIT]
    return fetch


def test_replays_from_the_database_then_relays_live_without_duplicates():
    subscription = FakeSubscription([event(2), event(3)])
    frames = frames_of(streams.event_stream(
        "outlet:x", 0, reader([event(1), event(2)]), streams.staff_frame,
        subscribe=subscriber(subscription), **QUICK))
    assert frames[0] == "retry: 2000\n\n"
    assert frames[1] == 'id: 1\ndata: {"id":1,"type":"order.placed","visit_id":null,"payload":{}}\n\n'
    assert [data(frame)["id"] for frame in frames[1:]] == [1, 2, 3]
    assert subscription.closed


def test_replay_starts_after_the_cursor_and_reads_every_page():
    stored = [event(number) for number in range(1, 451)]
    frames = frames_of(streams.event_stream(
        "outlet:x", 2, reader(stored), streams.staff_frame, subscribe=subscriber(FakeSubscription()), **QUICK))
    assert [data(frame)["id"] for frame in frames[1:]] == list(range(3, 451))


def test_sends_heartbeats():
    frames = frames_of(streams.event_stream(
        "outlet:x", 0, reader([]), streams.staff_frame, subscribe=subscriber(FakeSubscription()),
        lifetime=0.25, heartbeat=0.1, catchup=5, fallback=5))
    assert frames.count(": heartbeat\n\n") >= 1


def test_without_redis_it_polls_the_database():
    calls = []

    async def fetch(cursor):
        calls.append(cursor)
        return [event(7)] if len(calls) >= 2 and cursor < 7 else []

    frames = frames_of(streams.event_stream("outlet:x", 0, fetch, streams.staff_frame, subscribe=no_redis, **QUICK))
    assert [data(frame)["id"] for frame in frames[1:]] == [7]
    assert len(calls) >= 3 and calls[-1] == 7


def test_when_the_live_channel_fails_it_is_closed_and_the_database_takes_over():
    subscription, subscribe_calls = FakeSubscription(fail=True), []
    frames = frames_of(streams.event_stream(
        "outlet:x", 0, reader([event(4)]), streams.staff_frame,
        subscribe=subscriber(subscription, subscribe_calls), **QUICK))
    assert [data(frame)["id"] for frame in frames[1:]] == [4]
    assert subscription.closed
    # It retries the subscription once per fallback interval, not in a tight loop.
    assert 2 <= len(subscribe_calls) <= 8


def test_catches_up_from_the_database_when_nothing_is_published():
    """The worker is down: Redis is reachable but silent. The periodic read still delivers."""
    calls = []

    async def fetch(cursor):
        calls.append(cursor)
        return [event(5)] if len(calls) >= 2 and cursor < 5 else []

    frames = frames_of(streams.event_stream(
        "outlet:x", 0, fetch, streams.staff_frame, subscribe=subscriber(FakeSubscription()),
        lifetime=0.3, heartbeat=5, catchup=0.05, fallback=5))
    assert [data(frame)["id"] for frame in frames[1:]] == [5]


def test_a_database_failure_ends_the_stream_and_releases_everything():
    subscription, closed = FakeSubscription(), []

    async def fetch(cursor):
        raise RuntimeError("database is down")

    frames = frames_of(streams.event_stream(
        "outlet:x", 0, fetch, streams.staff_frame, subscribe=subscriber(subscription),
        on_close=lambda: closed.append(1), **QUICK))
    assert frames == ["retry: 2000\n\n"]
    assert closed == [1] and subscription.closed


def test_on_close_runs_once_when_the_stream_reaches_its_lifetime():
    closed = []
    frames_of(streams.event_stream("outlet:x", 0, reader([]), streams.staff_frame, subscribe=no_redis,
                                   on_close=lambda: closed.append(1), **QUICK))
    assert closed == [1]


def test_guest_frames_carry_only_an_id_and_a_type():
    mine, other = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    secret = {"order_id": "another-phones-order", "table_id": "the-table"}
    assert streams.guest_frame(event(9, "order.placed", mine, secret), mine) == \
        'id: 9\ndata: {"id":9,"type":"order.placed"}\n\n'
    assert streams.guest_frame(event(10, "line.progress", other), mine) is None  # another table's visit
    assert streams.guest_frame(event(11, "order.placed", mine), None) is None    # not bound to a visit yet
    assert streams.guest_frame(event(12, "something.new", mine), mine) is None   # not on the allow-list
    assert streams.guest_frame(event(13, "table.qr_rotated"), mine) is None      # outlet-wide, not the menu
    for kind in ("brand.updated", "catalogue.item_created", "offering.updated",
                 "outlet.ordering_updated", "outlet_modifier.created"):
        assert data(streams.guest_frame(event(14, kind, None, secret), None)) == {"id": 14, "type": "menu.changed"}


def test_fetch_events_reads_under_its_own_context_and_clears_it(alpha, beta):
    order = scan_and_order(Client(), alpha)
    scope = streams.Scope(tenant_id=alpha.tenant_id, outlet_id=alpha.outlet_id, staff_id=alpha.owner_id)
    events = streams.fetch_events(scope, 0)
    assert [item["type"] for item in events] == ["order.placed"]
    assert events[0]["visit_id"] == order["visit_id"]
    assert events[0]["payload"]["order_id"] == order["id"]
    assert one("SELECT app_tenant() AS tenant, app_staff() AS staff") == {"tenant": None, "staff": None}
    assert streams.fetch_events(scope, events[0]["id"]) == []
    # Another tenant's context finds nothing, whichever outlet id it asks for.
    intruder = streams.Scope(tenant_id=beta.tenant_id, outlet_id=alpha.outlet_id, staff_id=beta.owner_id)
    assert streams.fetch_events(intruder, 0) == []
    set_ctx(alpha.tenant_id)
    assert streams.latest_event_id(alpha.outlet_id) == events[0]["id"]
    assert streams.latest_event_id(beta.outlet_id) == 0


def test_fetch_events_for_a_guest_leaves_out_other_visits(alpha):
    order = scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id)
    services.append_event(alpha.tenant_id, alpha.outlet_id, "catalogue.item_created", {})
    bound = streams.Scope(tenant_id=alpha.tenant_id, outlet_id=alpha.outlet_id, guest=True,
                          visit_id=order["visit_id"])
    unbound = streams.Scope(tenant_id=alpha.tenant_id, outlet_id=alpha.outlet_id, guest=True)
    assert [item["type"] for item in streams.fetch_events(bound, 0)] == ["order.placed", "catalogue.item_created"]
    assert [item["type"] for item in streams.fetch_events(unbound, 0)] == ["catalogue.item_created"]


def test_the_generator_reads_the_real_database_on_the_callers_thread(alpha):
    scan_and_order(Client(), alpha)
    scope = streams.Scope(tenant_id=alpha.tenant_id, outlet_id=alpha.outlet_id, staff_id=alpha.owner_id)
    fetch = sync_to_async(partial(streams.fetch_events, scope), thread_sensitive=True)
    frames = frames_of(streams.event_stream("outlet:x", 0, fetch, streams.staff_frame, subscribe=no_redis, **QUICK))
    assert [data(frame)["type"] for frame in frames[1:]] == ["order.placed"]


def test_stream_cap_counts_open_streams_and_gives_slots_back():
    cap = StreamCap("t_streams", 2)
    first, second = cap.acquire("session"), cap.acquire("session")
    with pytest.raises(DomainError) as caught:
        cap.acquire("session")
    assert caught.value.status == 429 and caught.value.code == "TOO_MANY_STREAMS"
    assert caught.value.details == {"retry_after": 30}
    cap.acquire("someone else")  # other keys are independent
    first()
    third = cap.acquire("session")
    for release in (second, third, third):  # a double release must not go below zero
        release()
    cap.acquire("session")
    cap.acquire("session")
    with pytest.raises(DomainError):
        cap.acquire("session")


def test_stream_cap_fails_open_when_the_cache_is_unreachable():
    with patch("api.security.limits.cache.add", side_effect=ConnectionError("redis down")):
        release = StreamCap("t_streams_open", 1).acquire("x")
        StreamCap("t_streams_open", 1).acquire("x")
    release()
