"""Server-sent event streams.

Events are signals: a client that receives one refetches the snapshot endpoints, which stay
authoritative. A stream relays the outlet's Redis channel (fed by the outbox worker) and also reads
domain_event itself, so it keeps working, more slowly, when Redis or the worker is down.
"""
import asyncio
import json
import logging
import random
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from uuid import UUID

import redis.asyncio
from django.conf import settings
from django.db import DatabaseError, connection
from django.http import StreamingHttpResponse

from api.db import all_rows, one
from api.security.context import TenantContext

logger = logging.getLogger(__name__)

LIFETIME_SECONDS = 300      # then the server ends the response and the browser reconnects
HEARTBEAT_SECONDS = 15
CATCHUP_SECONDS = 15        # database read while the live channel is healthy
FALLBACK_POLL_SECONDS = 3   # database read while it is not
REPLAY_LIMIT = 200         # events per database read
REPLAY_WINDOW = 500        # a client cursor further behind than this many events is not replayed
RETRY_MS = 2000
RETRY_AFTER_FAILURE_MS = 15000  # browser reconnect delay after a failed database read
JITTER = 0.2               # the periodic reads vary by this share, so streams do not read in lockstep
HEARTBEAT_FRAME = "event: hb\ndata: 1\n\n"  # a named event: JavaScript never sees an SSE comment

GUEST_VISIT_EVENTS = frozenset({
    "order.placed", "line.progress", "visit.checkout", "visit.checkout_cancelled", "visit.closed",
    "service_request.opened", "service_request.resolved",
    "visit.pending", "visit.opened", "visit.voided", "order.held",
    "service_request.updated", "service_request.acknowledged", "service_request.released",
    "line.reverted",
    "visit.moved",
    "bill.issued", "bill.voided", "bill.paid", "visit.adjustments_changed",
    "payment.upi_claimed", "payment.upi_not_received",
})
# Outlet-wide events that change what the public menu shows.
GUEST_MENU_PREFIXES = ("brand.", "catalogue.", "offering.", "outlet.", "outlet_modifier.")


@dataclass(frozen=True)
class Scope:
    """Whose stream this is. staff_id for a staff stream; guest=True (and the guest's current visit,
    if their table has one: services.guest_visit) for a guest stream.

    still_allowed(): whether the viewer may still watch. Authorization is otherwise checked only
    when a stream opens, and a stream lasts 5 minutes. fetch_events calls it on every read, under
    the stream's context and on the read's own connection; it must leave that context as it is."""
    tenant_id: UUID
    outlet_id: UUID
    staff_id: UUID | None = None
    guest: bool = False
    visit_id: UUID | None = None
    still_allowed: Callable[[], bool] | None = None


class AccessEnded(Exception):
    """The viewer of an open stream may no longer watch it: signed out, deactivated, access revoked."""


def replay_start(outlet_id, after):
    """Where a new stream starts: the client's cursor when it is one of the outlet's newest
    REPLAY_WINDOW events, otherwise the newest event (nothing is replayed). The caller has set the
    tenant context.

    A cursor from long ago, or one invented by the client, would otherwise page through the whole
    retained history. Starting at the newest event loses nothing: the screen refetches its
    snapshots whenever a stream opens.
    """
    recent = one(
        """SELECT coalesce(max(id), 0) AS newest, coalesce(min(id), 0) AS oldest, count(*) AS total
           FROM (SELECT id FROM domain_event WHERE outlet_id = %s ORDER BY id DESC LIMIT %s) newest_events""",
        [outlet_id, REPLAY_WINDOW])
    floor = recent["oldest"] if recent["total"] >= REPLAY_WINDOW else 1
    return after if floor <= after <= recent["newest"] else recent["newest"]


def fetch_events(scope, cursor):
    """One page of events after cursor, oldest first.

    A stream outlives its request, so this sets and clears its own context. It also closes the
    connection: each stream runs in its own thread, and a connection kept open between reads
    would pin one PostgreSQL connection per open stream.

    Raises AccessEnded, having read nothing, when scope.still_allowed says the viewer lost access.
    """
    guest_filter = "AND (visit_id IS NULL OR visit_id = %s)" if scope.guest else ""
    params = [scope.outlet_id, cursor, *([scope.visit_id] if scope.guest else []), REPLAY_LIMIT]
    try:
        TenantContext.set(tenant_id=scope.tenant_id, staff_id=scope.staff_id)
        if scope.still_allowed is not None and not scope.still_allowed():
            raise AccessEnded()
        rows = all_rows(
            f"""SELECT id, event_type, visit_id, payload FROM domain_event
                WHERE outlet_id = %s AND id > %s AND created_at > now() - interval '7 days' {guest_filter}
                ORDER BY id LIMIT %s""",
            params,
        )
    finally:
        with suppress(DatabaseError):
            TenantContext.clear()
        if not connection.in_atomic_block:  # tests run inside one transaction; never close under it
            connection.close()
    return [{"id": row["id"], "type": row["event_type"],
             "visit_id": str(row["visit_id"]) if row["visit_id"] else None,
             "payload": row["payload"]} for row in rows]


def _frame(event_id, body):
    return f"id: {event_id}\ndata: {json.dumps(body, separators=(',', ':'))}\n\n"


def staff_frame(event):
    return _frame(event["id"], event)


def guest_frame(event, visit_id):
    """What a guest may see of an event: its id and a type from the allow-lists, or nothing.

    Never the payload: an order.placed payload names another phone's order and the table.
    """
    if event["visit_id"] is None:
        kind = "menu.changed" if event["type"].startswith(GUEST_MENU_PREFIXES) else None
    elif visit_id is not None and event["visit_id"] == str(visit_id) and event["type"] in GUEST_VISIT_EVENTS:
        kind = event["type"]
    else:
        kind = None
    return _frame(event["id"], {"id": event["id"], "type": kind}) if kind else None


class RedisSubscription:
    def __init__(self, client, pubsub):
        self.client, self.pubsub = client, pubsub

    async def get(self, timeout):
        """The next event, or None after timeout seconds. Raises when the connection is lost."""
        raw = await self.pubsub.get_message(ignore_subscribe_messages=True, timeout=timeout)
        if raw is None:
            return None
        try:
            event = json.loads(raw["data"])
        except (TypeError, ValueError):
            return None
        # Anything else on the channel is skipped: the renderers index into the event.
        if (isinstance(event, dict) and type(event.get("id")) is int and isinstance(event.get("type"), str)
                and "visit_id" in event and isinstance(event["visit_id"], (str, type(None)))):
            return event
        logger.warning("stream: ignored a malformed message on the live channel")
        return None

    async def close(self):
        with suppress(Exception):
            await self.pubsub.aclose()
        with suppress(Exception):
            await self.client.aclose()


async def open_subscription(channel_name):
    """Subscribe to one outlet's channel. Raises when Redis is not configured or unreachable."""
    if not settings.REDIS_URL:
        raise RuntimeError("REDIS_URL is not set")
    client = redis.asyncio.Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1)
    pubsub = client.pubsub()
    try:
        await pubsub.subscribe(channel_name)
    except Exception:
        await RedisSubscription(client, pubsub).close()
        raise
    return RedisSubscription(client, pubsub)


def jittered(seconds):
    return seconds * random.uniform(1 - JITTER, 1 + JITTER)


async def event_stream(channel_name, cursor, fetch, render, *, subscribe=open_subscription,
                       lifetime=None, heartbeat=None, catchup=None, fallback=None, on_close=None):
    """Async generator of SSE frames for one client.

    fetch(cursor): awaitable, one page of events after cursor from the database. It raises
        AccessEnded when the viewer may no longer watch, which ends the stream.
    render(event): the frame text, or None when this client must not see the event.
    subscribe(channel_name): awaitable returning an object with get(timeout) and close().
    on_close(): called once, on a worker thread, when the stream ends for any reason.
    """
    lifetime = LIFETIME_SECONDS if lifetime is None else lifetime
    heartbeat = HEARTBEAT_SECONDS if heartbeat is None else heartbeat
    catchup = CATCHUP_SECONDS if catchup is None else catchup
    fallback = FALLBACK_POLL_SECONDS if fallback is None else fallback
    loop = asyncio.get_running_loop()
    deadline = loop.time() + lifetime
    subscription = None
    told = False

    def degraded(reason, exc):
        # Once per stream at INFO: with Redis down, every open stream gets here every few seconds.
        nonlocal told
        logger.log(logging.DEBUG if told else logging.INFO,
                   "stream: %s (%s: %s); reading the database instead", reason, type(exc).__name__, exc)
        told = True

    async def try_subscribe():
        try:
            return await subscribe(channel_name)
        except Exception as exc:
            degraded("live channel unavailable", exc)
            return None

    try:
        yield f"retry: {RETRY_MS}\n\n"
        # At once: the client calls the stream live only when a frame arrives, so a connection
        # that works proves it immediately and one behind a buffering proxy never does.
        yield HEARTBEAT_FRAME
        # Subscribe before the first database read, so nothing published in between is missed.
        subscription = await try_subscribe()
        resubscribe_at = loop.time() + jittered(fallback)
        next_catchup = loop.time()
        next_beat = loop.time() + heartbeat
        while loop.time() < deadline:
            if loop.time() >= next_catchup:
                while True:
                    try:
                        page = await fetch(cursor)
                    except AccessEnded:
                        # No slower retry: the browser reconnects at once and is refused (401 or
                        # 403), which is how the screen learns that it is signed out.
                        logger.info("stream: the viewer's access has ended; closing")
                        return
                    except Exception:
                        logger.exception("stream: database read failed; ending so the client reconnects")
                        # Slowly: the default 2 s from every open stream would pile onto the database.
                        # The next stream that opens sets it back.
                        yield f"retry: {RETRY_AFTER_FAILURE_MS}\n\n"
                        return
                    for event in page:
                        cursor = event["id"]
                        frame = render(event)
                        if frame:
                            yield frame
                    if len(page) < REPLAY_LIMIT:
                        break
                if subscription is None and loop.time() >= resubscribe_at:
                    subscription = await try_subscribe()
                    resubscribe_at = loop.time() + jittered(fallback)
                    if subscription is not None:
                        # Read again now: what was committed between the read above and the
                        # subscription was neither read nor published to us.
                        next_catchup = loop.time()
                        continue
                next_catchup = loop.time() + jittered(catchup if subscription else fallback)
            if loop.time() >= next_beat:
                yield HEARTBEAT_FRAME
                next_beat = loop.time() + heartbeat
            wait = max(0.0, min(next_catchup, next_beat, deadline) - loop.time())
            if subscription is None:
                await asyncio.sleep(wait)
                continue
            try:
                event = await subscription.get(wait)
            except Exception as exc:
                degraded("live channel lost", exc)
                await subscription.close()
                subscription = None
                resubscribe_at = loop.time() + jittered(fallback)
                next_catchup = loop.time()
                continue
            # The database read may already have delivered it: ids only ever go up.
            if event is not None and event["id"] > cursor:
                cursor = event["id"]
                frame = render(event)
                if frame:
                    yield frame
    finally:
        if subscription is not None:
            await subscription.close()
        if on_close is not None:
            # It talks to the cache: a dead Redis must not block the event loop. Once handed to the
            # executor it runs even if this wait is cancelled.
            await loop.run_in_executor(None, on_close)


def sse_response(frames):
    response = StreamingHttpResponse(frames, content_type="text/event-stream")
    response["Cache-Control"] = "no-cache, no-transform"
    response["X-Accel-Buffering"] = "no"
    return response
