"""The store contract. MemoryStore always; RedisStore too when TEST_REDIS_URL is set."""
import threading

import pytest
from asgiref.sync import async_to_sync
from django.conf import settings

from api.games import store as stores

KINDS = ["memory"] + (["redis"] if settings.REDIS_URL else [])


@pytest.fixture(params=KINDS)
def store(request):
    if request.param == "memory":
        return stores.MemoryStore()
    made = stores.RedisStore(settings.REDIS_URL)
    made._client.flushdb()   # the test database of TEST_REDIS_URL, never the one in .env (settings_test.py)
    return made


def test_a_document_is_created_only_if_absent_and_replaced_only_at_its_version(store):
    assert store.get("g:x") is None
    assert store.cas("g:x", 3, {"v": 4}, 60) is False                 # nothing to replace
    assert store.cas("g:x", None, {"v": 1, "name": "Mango Tiger 🍉"}, 60) is True
    assert store.cas("g:x", None, {"v": 1, "name": "other"}, 60) is False
    assert store.get("g:x") == {"v": 1, "name": "Mango Tiger 🍉"}
    assert store.cas("g:x", 2, {"v": 3}, 60) is False
    assert store.cas("g:x", 1, {"v": 2, "seed": "f" * 32, "at": 1800000000.125}, 60) is True
    assert store.get("g:x") == {"v": 2, "seed": "f" * 32, "at": 1800000000.125}
    store.delete("g:x")
    assert store.get("g:x") is None and store.cas("g:x", 2, {"v": 3}, 60) is False
    store.delete("g:x")                                                # deleting nothing is not an error


def test_of_fifty_concurrent_writers_exactly_one_wins_each_version(store):
    store.cas("g:m", None, {"v": 0, "by": None}, 60)
    for version in range(5):
        won = []
        barrier = threading.Barrier(50)

        def write(n, version=version, won=won, barrier=barrier):
            barrier.wait()
            if store.cas("g:m", version, {"v": version + 1, "by": n}, 60):
                won.append(n)

        threads = [threading.Thread(target=write, args=(n,)) for n in range(50)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(won) == 1
        assert store.get("g:m") == {"v": version + 1, "by": won[0]}


def test_a_document_over_16_kb_is_refused(store):
    with pytest.raises(ValueError):
        store.cas("g:big", None, {"v": 1, "blob": "x" * 17_000}, 60)
    assert store.get("g:big") is None


def test_the_signal_of_a_write_reaches_subscribers_and_a_refused_write_sends_none(store):
    async def scenario():
        mine = await store.subscribe("gt:t:o:v")
        other = await store.subscribe("gt:t:o:other")
        try:
            assert store.cas("g:m", None, {"v": 1}, 60, ("gt:t:o:v", {"t": "match", "m": "m", "seq": 1})) is True
            assert store.cas("g:m", 5, {"v": 6}, 60, ("gt:t:o:v", {"t": "match", "m": "m", "seq": 6})) is False
            store.publish("gt:t:o:v", {"t": "react", "e": "clap"})
            got = [await mine.get(1.0), await mine.get(1.0), await mine.get(0.05)]
            assert got == [{"t": "match", "m": "m", "seq": 1}, {"t": "react", "e": "clap"}, None]
            assert await other.get(0.05) is None          # a channel carries only its own room
        finally:
            await mine.close()
            await other.close()
    async_to_sync(scenario)()


def test_documents_expire(store, game_clock):
    store.cas("g:x", None, {"v": 1}, 30)
    if isinstance(store, stores.MemoryStore):
        game_clock.tick(29)
        assert store.get("g:x") == {"v": 1}
        game_clock.tick(1)
        assert store.get("g:x") is None
        assert store.cas("g:x", None, {"v": 1}, 30) is True     # expired is absent
    else:
        assert 0 < store._client.ttl("g:x") <= 30               # Redis keeps its own time


def test_redis_being_down_is_one_exception():
    store = stores.RedisStore("redis://127.0.0.1:1/0")     # nothing listens on port 1
    for call in (lambda: store.get("g:x"), lambda: store.cas("g:x", None, {"v": 1}, 60),
                 lambda: store.delete("g:x"), lambda: store.publish("c", {"t": "table"})):
        with pytest.raises(stores.StoreUnavailable):
            call()
    with pytest.raises(stores.StoreUnavailable):
        async_to_sync(store.subscribe)("c")


def test_the_process_store_follows_the_configuration(settings):
    stores.reset()
    assert isinstance(stores.get_store(), stores.RedisStore if settings.REDIS_URL else stores.MemoryStore)
    assert stores.get_store() is stores.get_store()
    settings.REDIS_URL = "redis://127.0.0.1:1/0"
    assert isinstance(stores.get_store(), stores.RedisStore)
    stores.reset()
