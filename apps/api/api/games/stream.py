"""The game stream: signals for one table's room, apart from the ordering stream.

It mirrors the shape of api/streams.py (retry, an immediate heartbeat, a heartbeat every 15
seconds, an end after 5 minutes so the browser reconnects and is authorised again) and shares no
code with it. There is nothing to replay, so frames carry no `id:`: a client that reconnects
fetches its view.

A signal never carries game state. Whatever arrives on the channel is rebuilt field by field from
an allow-list before it is sent; state is returned only by the requests that build a player's view.
"""
import asyncio
import json
import logging

from django.http import StreamingHttpResponse

logger = logging.getLogger(__name__)

LIFETIME_SECONDS = 300
HEARTBEAT_SECONDS = 15          # also how often the viewer's right to watch is checked again
RETRY_MS = 2000
RETRY_AFTER_FAILURE_MS = 15000
HEARTBEAT_FRAME = "event: hb\ndata: 1\n\n"
# Signal type -> the fields it may carry. `seq` is an integer; every other field is a short code.
SIGNALS = {"table": (), "lobby": (), "match": ("m", "seq"), "react": ("m", "p", "e"), "end": ("m", "why")}
END_REASONS = frozenset({"FINISHED", "FORFEIT", "ABANDONED", "VISIT_CLOSED", "STAFF_ENDED", "SWITCHED_OFF", "EXPIRED"})


def _frame(body):
    return f"data: {json.dumps(body, separators=(',', ':'))}\n\n"


def signal_frame(message):
    """The frame for a message from the room's channel, or None when it is not a well-formed
    signal. Only the allow-listed fields are copied."""
    if not isinstance(message, dict) or message.get("t") not in SIGNALS:
        return None
    body = {"t": message["t"]}
    for field in SIGNALS[message["t"]]:
        value = message.get(field)
        if field == "seq":
            if type(value) is not int:
                return None
        elif not isinstance(value, str) or not 0 < len(value) <= 32 or not value.replace("-", "").replace("_", "").isalnum():
            return None
        body[field] = value
    if body["t"] == "end" and body["why"] not in END_REASONS:
        return None
    return _frame(body)


async def game_stream(store, channel, check, *, lobby_channel=None, lifetime=None, heartbeat=None, on_close=None):
    """Async generator of SSE frames for one player.

    check(): awaitable; None while the viewer may still watch, otherwise why not (an end reason).
        It runs at every heartbeat. When it gives a reason the stream says so and ends.
    on_close(): called once, on a worker thread, when the stream ends for any reason.
    """
    lifetime = LIFETIME_SECONDS if lifetime is None else lifetime
    heartbeat = HEARTBEAT_SECONDS if heartbeat is None else heartbeat
    loop = asyncio.get_running_loop()
    deadline = loop.time() + lifetime
    subscription = None
    try:
        try:
            subscription = await store.subscribe(channel, *([lobby_channel] if lobby_channel else []))
        except Exception as exc:
            logger.info("game stream: signals unavailable (%s: %s)", type(exc).__name__, exc)
            yield f"retry: {RETRY_AFTER_FAILURE_MS}\n\n"
            return
        yield f"retry: {RETRY_MS}\n\n"
        yield HEARTBEAT_FRAME
        next_beat = loop.time() + heartbeat
        while loop.time() < deadline:
            if loop.time() >= next_beat:
                try:
                    ended = await check()
                except Exception:
                    logger.exception("game stream: the check failed; ending so the client reconnects")
                    yield f"retry: {RETRY_AFTER_FAILURE_MS}\n\n"
                    return
                if ended:
                    yield _frame({"t": "end", "why": ended})
                    return
                yield HEARTBEAT_FRAME
                next_beat = loop.time() + heartbeat
            try:
                message = await subscription.get(max(0.0, min(next_beat, deadline) - loop.time()))
            except Exception as exc:
                logger.info("game stream: signals lost (%s: %s)", type(exc).__name__, exc)
                yield f"retry: {RETRY_AFTER_FAILURE_MS}\n\n"
                return
            frame = signal_frame(message) if message is not None else None
            if frame:
                yield frame
    finally:
        if subscription is not None:
            await subscription.close()
        if on_close is not None:
            await loop.run_in_executor(None, on_close)


def sse_response(frames):
    response = StreamingHttpResponse(frames, content_type="text/event-stream")
    response["Cache-Control"] = "no-cache, no-transform"
    response["X-Accel-Buffering"] = "no"
    return response
