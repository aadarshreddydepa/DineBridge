"""Event streams: the generator with fake sources, the frames, the database reader, stream caps."""
import asyncio
import json
import threading
from functools import partial
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.core.cache.backends.locmem import LocMemCache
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


def frames_until(generator, done):
    """Frames up to and including the first one done() accepts, then close the stream. What ends
    the test is the frame arriving, not time passing: the lifetime is only an upper bound."""
    async def consume():
        frames = []
        async for frame in generator:
            frames.append(frame)
            if done(frame):
                break
        await generator.aclose()
        return frames
    return async_to_sync(consume)()


OPENING = ["retry: 2000\n\n", "event: hb\ndata: 1\n\n"]  # delivered at once by every stream


def has_id(event_id):
    return lambda frame: frame.startswith(f"id: {event_id}\n")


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
    assert frames[:2] == OPENING
    assert frames[2] == 'id: 1\ndata: {"id":1,"type":"order.placed","visit_id":null,"payload":{}}\n\n'
    assert [data(frame)["id"] for frame in frames[2:]] == [1, 2, 3]
    assert subscription.closed


def test_replay_starts_after_the_cursor_and_reads_every_page():
    stored = [event(number) for number in range(1, 451)]
    frames = frames_of(streams.event_stream(
        "outlet:x", 2, reader(stored), streams.staff_frame, subscribe=subscriber(FakeSubscription()), **QUICK))
    assert [data(frame)["id"] for frame in frames[2:]] == list(range(3, 451))


def test_heartbeats_are_named_events_the_browser_can_see():
    """An SSE comment never reaches JavaScript; a named event does. No id: the cursor stays put."""
    beats = []
    frames = frames_until(streams.event_stream(
        "outlet:x", 0, reader([]), streams.staff_frame, subscribe=subscriber(FakeSubscription()),
        lifetime=5, heartbeat=0.02, catchup=5, fallback=5), lambda frame: beats.append(frame) or len(beats) == 3)
    # One at once, so a healthy connection proves itself without waiting; then one per interval.
    assert frames == OPENING + ["event: hb\ndata: 1\n\n"]


def test_without_redis_it_polls_the_database():
    calls = []

    async def fetch(cursor):
        calls.append(cursor)
        if cursor == 7:
            return [event(8)]
        return [event(7)] if len(calls) >= 2 else []

    frames = frames_until(streams.event_stream(
        "outlet:x", 0, fetch, streams.staff_frame, subscribe=no_redis,
        lifetime=5, heartbeat=5, catchup=5, fallback=0.02), has_id(8))
    assert [data(frame)["id"] for frame in frames[2:]] == [7, 8]
    assert calls == [0, 0, 7]  # each read starts where the last one ended


def test_when_the_live_channel_fails_it_is_closed_and_the_database_takes_over():
    subscription, subscribe_calls = FakeSubscription(fail=True), []
    frames = frames_of(streams.event_stream(
        "outlet:x", 0, reader([event(4)]), streams.staff_frame,
        subscribe=subscriber(subscription, subscribe_calls), lifetime=1, heartbeat=5, catchup=5, fallback=0.05))
    assert [data(frame)["id"] for frame in frames[2:]] == [4]
    assert subscription.closed
    # It retries the subscription once per fallback interval (about 20 times in this second), not
    # in a tight loop. The lower bound holds unless the runner stalls for most of the second.
    assert 2 <= len(subscribe_calls) <= 27


def test_a_new_subscription_is_followed_by_a_database_read_straight_away():
    """Events committed between the last read and the subscription must not wait a whole catch-up."""
    log = []

    async def subscribe(channel_name):
        log.append("subscribe")
        if log.count("subscribe") == 1:
            raise ConnectionError("redis is down")
        return FakeSubscription()

    async def fetch(cursor):
        log.append("fetch")
        return [event(9)] if log[-2] == "subscribe" and log.count("subscribe") == 2 and cursor < 9 else []

    frames = frames_until(streams.event_stream(
        "outlet:x", 0, fetch, streams.staff_frame, subscribe=subscribe,
        lifetime=1, heartbeat=5, catchup=5, fallback=0.02), has_id(9))
    assert [data(frame)["id"] for frame in frames[2:]] == [9]
    # However many reads came before it, the second subscription is followed at once by one more.
    assert log.count("subscribe") == 2 and log[-2:] == ["subscribe", "fetch"]


def test_catchup_and_fallback_intervals_are_jittered():
    with patch("api.streams.random.uniform", return_value=1.0) as uniform:
        assert streams.jittered(15) == 15
    uniform.assert_called_once_with(0.8, 1.2)
    assert all(12 <= streams.jittered(15) <= 18 for _ in range(200))
    assert len({streams.jittered(15) for _ in range(20)}) > 1


def test_catches_up_from_the_database_when_nothing_is_published():
    """The worker is down: Redis is reachable but silent. The periodic read still delivers."""
    calls = []

    async def fetch(cursor):
        calls.append(cursor)
        return [event(5)] if len(calls) >= 2 and cursor < 5 else []

    frames = frames_until(streams.event_stream(
        "outlet:x", 0, fetch, streams.staff_frame, subscribe=subscriber(FakeSubscription()),
        lifetime=5, heartbeat=5, catchup=0.02, fallback=5), has_id(5))
    assert [data(frame)["id"] for frame in frames[2:]] == [5]


def test_a_database_failure_ends_the_stream_and_releases_everything():
    subscription, closed = FakeSubscription(), []

    async def fetch(cursor):
        raise RuntimeError("database is down")

    frames = frames_of(streams.event_stream(
        "outlet:x", 0, fetch, streams.staff_frame, subscribe=subscriber(subscription),
        on_close=lambda: closed.append(1), **QUICK))
    # The second retry tells the browser to wait 15 s, not 2 s, before piling onto a struggling database.
    assert frames == OPENING + ["retry: 15000\n\n"]
    assert closed == [1] and subscription.closed


def test_a_viewer_who_lost_access_ends_the_stream_without_the_slow_reconnect():
    """Not a database failure: the browser should come back at once and be refused."""
    subscription, closed, calls = FakeSubscription(), [], []

    async def fetch(cursor):
        calls.append(cursor)
        if len(calls) == 3:
            raise streams.AccessEnded()
        return [event(1)] if cursor < 1 else []

    frames = frames_of(streams.event_stream(
        "outlet:x", 0, fetch, streams.staff_frame, subscribe=subscriber(subscription),
        on_close=lambda: closed.append(1), lifetime=30, heartbeat=30, catchup=0.02, fallback=30))
    assert frames[:2] == OPENING and [data(frame)["id"] for frame in frames[2:]] == [1]
    assert not any(frame.startswith("retry: 15000") for frame in frames)
    assert closed == [1] and subscription.closed


def test_on_close_runs_off_the_event_loop():
    """It talks to the cache: a dead Redis must block a worker thread, never the loop."""
    loop_threads, close_threads = [], []

    async def fetch(cursor):
        loop_threads.append(threading.current_thread())
        return []

    frames_of(streams.event_stream("outlet:x", 0, fetch, streams.staff_frame, subscribe=no_redis,
                                   on_close=lambda: close_threads.append(threading.current_thread()),
                                   lifetime=0.05, heartbeat=5, catchup=5, fallback=5))
    assert len(close_threads) == 1 and close_threads[0] is not loop_threads[0]


class FakePubSub:
    def __init__(self, *payloads):
        self.payloads = list(payloads)

    async def get_message(self, ignore_subscribe_messages, timeout):
        return {"type": "message", "data": self.payloads.pop(0)} if self.payloads else None


def test_a_redis_message_of_the_wrong_shape_is_skipped():
    good = {"id": 7, "type": "order.placed", "visit_id": None, "payload": {}}
    wrong = ["not json", "[1,2]", "5", "null", '{"type":"order.placed"}', '{"id":"7","type":"x","visit_id":null}',
             '{"id":true,"type":"x","visit_id":null}', '{"id":7,"type":null,"visit_id":null}',
             '{"id":7,"type":"x","visit_id":5}', '{"id":7,"type":"x"}', None]
    subscription = streams.RedisSubscription(None, FakePubSub(*wrong, json.dumps(good)))

    async def read():
        return [await subscription.get(0) for _ in range(len(wrong) + 2)]

    assert async_to_sync(read)() == [None] * len(wrong) + [good, None]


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
    assert streams.replay_start(alpha.outlet_id, 0) == events[0]["id"]  # no cursor: the newest event
    assert streams.replay_start(beta.outlet_id, 0) == 0


def test_fetch_events_asks_whether_the_viewer_is_still_allowed_and_leaves_no_context_behind(alpha):
    scan_and_order(Client(), alpha)
    seen, answer = [], [True]

    def still_allowed():
        # Under the stream's own context, on the connection the read uses.
        seen.append(one("SELECT app_tenant() AS tenant, app_staff() AS staff"))
        return answer[0]

    scope = streams.Scope(tenant_id=alpha.tenant_id, outlet_id=alpha.outlet_id, staff_id=alpha.owner_id,
                          still_allowed=still_allowed)
    assert [item["type"] for item in streams.fetch_events(scope, 0)] == ["order.placed"]
    answer[0] = False
    with pytest.raises(streams.AccessEnded):
        streams.fetch_events(scope, 0)
    assert seen == [{"tenant": alpha.tenant_id, "staff": alpha.owner_id}] * 2
    assert one("SELECT app_tenant() AS tenant, app_staff() AS staff") == {"tenant": None, "staff": None}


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
    assert [data(frame)["type"] for frame in frames[2:]] == ["order.placed"]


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
    for release in (second, third, third):  # a double release gives back one slot, not two
        release()
    cap.acquire("session")
    cap.acquire("session")
    with pytest.raises(DomainError):
        cap.acquire("session")


def test_a_second_release_never_frees_a_slot_someone_else_has_since_taken():
    cap = StreamCap("t_streams_reuse", 1)
    release = cap.acquire("session")
    release()
    cap.acquire("session")  # the same slot, now another stream's
    release()
    with pytest.raises(DomainError):
        cap.acquire("session")


def test_a_leaked_stream_slot_expires_by_itself_while_other_slots_stay_busy(monkeypatch):
    """A killed process never releases. Its slot must come back `ttl` seconds after it was taken,
    however often the other tabs of the same session reconnect in the meantime."""
    clock = SimpleNamespace(now=1000.0)
    for module in ("base", "locmem"):  # one computes expiry times, the other checks them
        monkeypatch.setattr(f"django.core.cache.backends.{module}.time", SimpleNamespace(time=lambda: clock.now))
    monkeypatch.setattr("api.security.limits.cache", LocMemCache("stream-cap-clock", {}))
    cap = StreamCap("t_streams_leak", 2, ttl=360)
    cap.acquire("session")  # leaked: never released
    for _ in range(4):      # a healthy tab reconnecting every 100 s, always inside the ttl
        release = cap.acquire("session")
        with pytest.raises(DomainError):
            cap.acquire("session")
        clock.now += 100
        release()
    # 400 s on: the leaked slot is gone, so both slots can be taken again.
    cap.acquire("session")
    cap.acquire("session")
    with pytest.raises(DomainError):
        cap.acquire("session")


def test_stream_cap_fails_open_when_the_cache_is_unreachable():
    with patch("api.security.limits.cache.add", side_effect=ConnectionError("redis down")):
        release = StreamCap("t_streams_open", 1).acquire("x")
        StreamCap("t_streams_open", 1).acquire("x")
    release()
    taken = StreamCap("t_streams_open", 1).acquire("x")
    with patch("api.security.limits.cache.delete", side_effect=ConnectionError("redis down")):
        taken()  # a release that cannot reach the cache is swallowed; the slot expires by itself
