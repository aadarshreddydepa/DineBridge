"""Where live game state is kept: JSON documents with a version, written only by compare-and-set.

    get(key)                                   the document, or None
    cas(key, expected, doc, ttl, signal=None)  store doc if the stored version is `expected`
                                               (None: only if there is no document); doc["v"] is
                                               the new version; signal=(channel, message) is
                                               published in the same step
    delete(key)
    publish(channel, message)
    subscribe(channel)                         awaitable; an object with `await get(timeout)`
                                               (a message dict or None) and `await close()`

RedisStore is used when REDIS_URL is set. MemoryStore is for tests and a single development
process: one process, one dict. Both raise StoreUnavailable when the state cannot be reached.
"""
import asyncio
import functools
import json
import queue
import threading
from contextlib import suppress

import redis
import redis.asyncio
from django.conf import settings

from api.games import clock

MAX_BYTES = 16 * 1024   # a match is under 4 KB; nothing a game stores comes near this


class StoreUnavailable(Exception):
    """Redis cannot be reached. Games answer 503; ordering does not depend on any of this."""


def _encode(doc):
    text = json.dumps(doc, separators=(",", ":"), ensure_ascii=False)
    if len(text.encode()) > MAX_BYTES:
        raise ValueError("a game document may not exceed 16 KB")
    return text


class _MemorySubscription:
    def __init__(self, store, channels):
        self._store, self._channels, self._queue = store, channels, queue.SimpleQueue()

    def put(self, message):
        self._queue.put(message)

    async def get(self, timeout):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            with suppress(queue.Empty):
                return json.loads(self._queue.get_nowait())
            if loop.time() >= deadline:
                return None
            await asyncio.sleep(min(0.02, max(0.0, deadline - loop.time())))

    async def close(self):
        for channel in self._channels:
            self._store._leave(channel, self)


class MemoryStore:
    url = ""

    def __init__(self):
        self._lock = threading.Lock()
        self._docs = {}    # key -> (expires_at, text)
        self._listeners = {}   # channel -> set of subscriptions

    def _text(self, key):
        entry = self._docs.get(key)
        if entry is None:
            return None
        if entry[0] <= clock.now():
            del self._docs[key]
            return None
        return entry[1]

    def get(self, key):
        with self._lock:
            text = self._text(key)
        return None if text is None else json.loads(text)

    def cas(self, key, expected, doc, ttl, signal=None):
        text = _encode(doc)
        with self._lock:
            current = self._text(key)
            if (None if current is None else json.loads(current)["v"]) != expected:
                return False
            self._docs[key] = (clock.now() + ttl, text)
            if signal:
                self._send(*signal)
        return True

    def delete(self, key):
        with self._lock:
            self._docs.pop(key, None)

    def swap(self, changes):
        """Compare every version before setting any document."""
        prepared = [(key, version, _encode(doc), ttl) for key, version, doc, ttl in changes]
        with self._lock:
            for key, version, _, _ in prepared:
                current = self._text(key)
                if (json.loads(current)["v"] if current else None) != version:
                    return False
            for key, _, encoded, ttl in prepared:
                self._docs[key] = (clock.now() + ttl, encoded)
            return True

    def _send(self, channel, message):
        text = json.dumps(message, separators=(",", ":"))
        for listener in list(self._listeners.get(channel, ())):
            listener.put(text)

    def publish(self, channel, message):
        with self._lock:
            self._send(channel, message)

    async def subscribe(self, channel, *extra):
        subscription = _MemorySubscription(self, (channel, *extra))
        with self._lock:
            for name in (channel, *extra):
                self._listeners.setdefault(name, set()).add(subscription)
        return subscription

    def _leave(self, channel, subscription):
        with self._lock:
            self._listeners.get(channel, set()).discard(subscription)


# One step: read, compare the version, write, publish. The new document is computed in Python
# from the document that was read, so the rules stay in Python and the swap is atomic.
_CAS = """
local current = redis.call('GET', KEYS[1])
if ARGV[1] == '' then
  if current then return 0 end
else
  if not current then return 0 end
  local ok, doc = pcall(cjson.decode, current)
  if not ok or tostring(doc['v']) ~= ARGV[1] then return 0 end
end
redis.call('SET', KEYS[1], ARGV[2], 'EX', tonumber(ARGV[3]))
if ARGV[4] ~= '' then redis.call('PUBLISH', ARGV[4], ARGV[5]) end
return 1
"""

_SWAP = """
for i, key in ipairs(KEYS) do
  local current = redis.call('GET', key)
  local expected = ARGV[i * 3 - 2]
  if current then
    local ok, doc = pcall(cjson.decode, current)
    if not ok or tostring(doc['v']) ~= expected then return 0 end
  elseif expected ~= '' then return 0 end
end
for i, key in ipairs(KEYS) do
  redis.call('SET', key, ARGV[i * 3 - 1], 'EX', tonumber(ARGV[i * 3]))
end
return 1
"""


def _guarded(method):
    @functools.wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except (redis.RedisError, OSError) as exc:
            raise StoreUnavailable(str(exc)) from exc
    return call


class _RedisSubscription:
    def __init__(self, client, pubsub):
        self._client, self._pubsub = client, pubsub

    async def get(self, timeout):
        """The next message, or None after timeout seconds. Raises when the connection is lost."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            # None also when what arrived was the subscription's own confirmation: look again.
            raw = await self._pubsub.get_message(ignore_subscribe_messages=True,
                                                 timeout=max(0.0, deadline - loop.time()))
            if raw is not None:
                try:
                    return json.loads(raw["data"])
                except (TypeError, ValueError):
                    return None
            if loop.time() >= deadline:
                return None

    async def close(self):
        with suppress(Exception):
            await self._pubsub.aclose()
        with suppress(Exception):
            await self._client.aclose()


class RedisStore:
    def __init__(self, url):
        self.url = url
        self._client = redis.Redis.from_url(url, socket_connect_timeout=0.5, socket_timeout=0.5,
                                            decode_responses=True)
        self._cas = self._client.register_script(_CAS)
        self._swap = self._client.register_script(_SWAP)

    @_guarded
    def get(self, key):
        text = self._client.get(key)
        return None if text is None else json.loads(text)

    @_guarded
    def cas(self, key, expected, doc, ttl, signal=None):
        channel, message = signal or ("", None)
        return self._cas(keys=[key], args=["" if expected is None else str(expected), _encode(doc), int(ttl), channel,
                                           json.dumps(message, separators=(",", ":")) if signal else ""]) == 1

    @_guarded
    def delete(self, key):
        self._client.delete(key)

    @_guarded
    def swap(self, changes):
        return self._swap(keys=[key for key, _, _, _ in changes], args=[
            value for _, version, doc, ttl in changes
            for value in ("" if version is None else str(version), _encode(doc), int(ttl))
        ]) == 1

    @_guarded
    def publish(self, channel, message):
        self._client.publish(channel, json.dumps(message, separators=(",", ":")))

    async def subscribe(self, channel, *extra):
        client = redis.asyncio.Redis.from_url(self.url, socket_connect_timeout=1)
        pubsub = client.pubsub()
        try:
            await pubsub.subscribe(channel, *extra)
        except Exception as exc:
            await _RedisSubscription(client, pubsub).close()
            raise StoreUnavailable(str(exc)) from exc
        return _RedisSubscription(client, pubsub)


_store = None


def get_store():
    """The process's store: Redis when REDIS_URL is set, otherwise memory."""
    global _store
    if _store is None or _store.url != settings.REDIS_URL:
        _store = RedisStore(settings.REDIS_URL) if settings.REDIS_URL else MemoryStore()
    return _store


def reset():
    """Forget the process's store (tests: a new MemoryStore for each test)."""
    global _store
    _store = None
