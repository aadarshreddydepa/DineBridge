"""The game stream: who may open one, how many, exactly what comes out, and when it ends itself."""
import asyncio
import json

import pytest
from asgiref.sync import async_to_sync, sync_to_async

from api import staff
from api.db import execute
from api.games import service, stream
from api.games.engines.pairs import FACES
from api.security import limits
from tests.factory import access_of, enable_games, make_table, post, put, set_ctx
from tests.games_helpers import GAMES, act, hidden_values, join_table, next_cell, seat, start_pairs, stored
from tests.test_stream_routes import ACCEPTS, close, get, is_json_error, read_stream, sse

STREAM = f"{GAMES}/stream"
ORDERING = "/api/v1/events/stream"
BILL = {"external_bill_ref": "B-1", "external_total_paise": 59800, "payment_method_label": "cash"}
OPENING = "retry: 2000\n\n" + stream.HEARTBEAT_FRAME


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(stream, "LIFETIME_SECONDS", 0.6)
    monkeypatch.setattr(stream, "HEARTBEAT_SECONDS", 0.1)


def signals(body):
    """The data of every frame except heartbeats."""
    return [json.loads(frame.split("data: ", 1)[1]) for frame in body.split("\n\n")
            if frame.startswith("data: ")]


def watch(response, meanwhile):
    """Read the stream to its end; once it is listening, run `meanwhile` (on the test's thread, so
    on the test's database connection). Returns the whole body as text."""
    async def scenario():
        frames = response.streaming_content.__aiter__()
        chunks = [await frames.__anext__(), await frames.__anext__()]       # retry, and the first heartbeat
        following = asyncio.ensure_future(frames.__anext__())               # already subscribed
        await asyncio.sleep(0.05)
        await sync_to_async(meanwhile, thread_sensitive=True)()
        try:
            chunks.append(await following)
            async for chunk in frames:
                chunks.append(chunk)
        except StopAsyncIteration:
            pass
        return b"".join(chunk if isinstance(chunk, bytes) else chunk.encode() for chunk in chunks).decode()
    return async_to_sync(scenario)()


@ACCEPTS
def test_the_stream_answers_an_eventsource_request_and_its_errors_are_json(client, alpha, game_clock, accept):
    """EventSource sends Accept: text/event-stream. Neither the stream nor a refusal may be a 406."""
    assert is_json_error(get(client, STREAM, accept), 401, "ACCESS_REQUIRED")
    guest, _ = seat(alpha)
    assert is_json_error(get(guest, STREAM, accept), 409, "GAMES_OFF")
    enable_games(alpha)
    opened = [get(guest, STREAM, accept) for _ in range(2)]
    for response in opened:
        assert response.status_code == 200 and response["Content-Type"].startswith("text/event-stream")
        assert response["Cache-Control"] == "no-cache, no-transform" and response["X-Accel-Buffering"] == "no"
    refused = get(guest, STREAM, accept)                       # two at once per phone
    assert is_json_error(refused, 429, "TOO_MANY_STREAMS") and refused["Retry-After"] == "30"
    for response in opened:
        close(response)


def test_the_stream_opens_with_retry_and_a_heartbeat_and_ends_by_itself(alpha, game_clock, quick):
    enable_games(alpha)
    guest, _ = seat(alpha)
    body = read_stream(sse(guest, STREAM))
    assert body.startswith(OPENING) and body.count(stream.HEARTBEAT_FRAME) >= 3
    assert "id:" not in body and signals(body) == []
    # Its slot was given back: two more can be opened.
    again = [sse(guest, STREAM) for _ in range(2)]
    assert [response.status_code for response in again] == [200, 200]
    for response in again:
        close(response)


def test_a_whole_game_reaches_the_stream_as_signals_and_never_as_state(alpha, game_clock, quick):
    enable_games(alpha)
    first, _ = seat(alpha)
    second = join_table(alpha)
    _, qr_two = make_table(alpha, "T2")
    other, _ = seat(alpha, qr_two, key="order-key-two")
    names = {}
    played = {}

    def play():
        names["first"] = put(first, f"{GAMES}/me", {"nickname": "Ravi"}).json()
        view = start_pairs(first, second)
        played["match_id"], played["seed"] = view["match_id"], stored(view["match_id"])["state"]["seed"]
        played["hidden"] = hidden_values(view["match_id"], alpha, first, second)
        phone = {player["player_id"]: client for player, client in zip(view["players"], (first, second))}
        assert act(second, view["match_id"], "reactions", {"emoji": "wow"}).status_code == 204
        while view["status"] == "PLAYING":
            game_clock.tick(1)
            view = act(phone[view["turn"]], view["match_id"], "moves",
                       {"seq": view["seq"], "move": {"flip": next_cell(view["match_id"])}}).json()
        played["last_seq"] = view["seq"]

    mine, theirs = sse(second, STREAM), sse(other, STREAM)
    elsewhere = {}

    def play_and_listen_elsewhere():
        play()

    body = watch(mine, play_and_listen_elsewhere)
    elsewhere["body"] = read_stream(theirs)
    got = signals(body)
    match_id = played["match_id"]
    kinds = [signal["t"] for signal in got]
    assert kinds.count("match") == 17 and kinds.count("react") == 1 and kinds[-2:] == ["end", "table"]
    assert {"t": "end", "m": match_id, "why": "FINISHED"} in got
    assert [signal["seq"] for signal in got if signal["t"] == "match"] == list(range(2, 19))
    react = next(signal for signal in got if signal["t"] == "react")
    assert set(react) == {"t", "m", "p", "e"} and react["e"] == "wow" and len(react["p"]) == 16
    # Every frame, searched for the hidden values themselves.
    assert "id:" not in body
    for signal in got:
        assert set(signal) <= {"t", "m", "seq", "p", "e", "why"}
    for face in FACES:
        assert face not in body
    for hidden in [*played["hidden"], played["seed"], "Ravi", "cards", "board", "nickname", "score"]:
        assert hidden not in body, hidden
    # The other table's stream was open the whole time and heard nothing.
    assert signals(elsewhere["body"]) == [] and match_id not in elsewhere["body"]


def test_only_well_formed_signals_are_forwarded_field_by_field():
    frame = stream.signal_frame
    assert frame({"t": "match", "m": "Qm3", "seq": 18}) == 'data: {"t":"match","m":"Qm3","seq":18}\n\n'
    assert frame({"t": "table", "board": [1, 2], "seed": "ff"}) == 'data: {"t":"table"}\n\n'
    assert frame({"t": "react", "m": "Qm3", "p": "a1B2", "e": "clap", "text": "hello"}) == \
        'data: {"t":"react","m":"Qm3","p":"a1B2","e":"clap"}\n\n'
    assert frame({"t": "end", "m": "Qm3", "why": "STAFF_ENDED"}) == 'data: {"t":"end","m":"Qm3","why":"STAFF_ENDED"}\n\n'
    for bad in (None, "table", ["t"], {}, {"t": "state"}, {"t": "match", "m": "Qm3"}, {"t": "match", "m": "Qm3", "seq": "18"},
                {"t": "match", "m": "Qm3", "seq": True}, {"t": "match", "m": {"board": []}, "seq": 1},
                {"t": "react", "m": "Qm3", "p": "a1B2", "e": "you are slow"}, {"t": "react", "m": "Qm3", "p": "a1B2", "e": "🍕"},
                {"t": "react", "m": "x" * 33, "p": "a1B2", "e": "clap"}, {"t": "end", "m": "Qm3", "why": "because I said so"},
                {"t": "end", "m": "Qm3", "why": "BORED"}, {"t": "match", "m": "a\n\ndata: x", "seq": 1}):
        assert frame(bad) is None, bad


def test_game_streams_and_ordering_streams_never_use_each_others_slots(alpha, game_clock, monkeypatch):
    enable_games(alpha)
    guest, _ = seat(alpha)
    assert {limits.GAME_STREAMS.scope, limits.GAME_ADDRESS_STREAMS.scope, limits.GAME_OUTLET_STREAMS.scope}.isdisjoint(
        {limits.GUEST_STREAMS.scope, limits.GUEST_ADDRESS_STREAMS.scope, limits.STAFF_STREAMS.scope})
    assert (limits.GAME_STREAMS.limit, limits.GAME_ADDRESS_STREAMS.limit, limits.GAME_OUTLET_STREAMS.limit) == (2, 150, 120)
    games = [sse(guest, STREAM)]
    ordering = [sse(guest, ORDERING) for _ in range(3)]          # every ordering slot is still free
    assert [response.status_code for response in ordering] == [200, 200, 200]
    assert sse(guest, ORDERING).status_code == 429
    games.append(sse(guest, STREAM))                              # a full ordering cap does not stop a game
    assert games[1].status_code == 200
    assert sse(guest, STREAM).status_code == 429                  # the game cap is its own: two a phone
    for response in [*ordering, *games]:
        close(response)

    # The outlet's cap on game streams: beyond it games are busy, and order tracking is untouched.
    monkeypatch.setattr(limits, "GAME_OUTLET_STREAMS", limits.StreamCap("game_outlet_streams_test", 1))
    late = join_table(alpha)
    held = sse(late, STREAM)
    assert held.status_code == 200
    late = join_table(alpha)
    busy = sse(late, STREAM)
    assert is_json_error(busy, 429, "GAMES_BUSY") and busy["Retry-After"] == "30"
    tracking = sse(late, ORDERING)
    assert tracking.status_code == 200
    for response in (tracking, held):
        close(response)


def test_when_the_visit_closes_the_stream_ends_the_game_and_says_so(alpha, game_clock, quick):
    enable_games(alpha)
    first, order = seat(alpha)
    second = join_table(alpha)
    match_id = start_pairs(first, second)["match_id"]

    def close_the_visit():
        set_ctx(alpha.tenant_id, alpha.owner_id)
        for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
            staff.progress_line(order["lines"][0]["id"], alpha.owner_id, state, 2, revision, None)
        staff.start_checkout(order["visit_id"], alpha.owner_id)
        staff.complete_billing(order["visit_id"], alpha.owner_id, BILL)
        set_ctx()

    body = watch(sse(second, STREAM), close_the_visit)
    assert signals(body)[-1] == {"t": "end", "why": "VISIT_CLOSED"}
    assert (stored(match_id)["status"], stored(match_id)["end_reason"]) == ("ENDED", "VISIT_CLOSED")
    # Nothing in the closing transaction knew about games; and the phones are now refused everywhere.
    assert first.get(GAMES).status_code == 401 and sse(second, STREAM).status_code == 401
    assert act(first, match_id, "moves", {"seq": 3, "move": {"flip": 0}}).status_code == 401


def test_when_games_are_switched_off_the_stream_ends_the_game_and_says_so(alpha, game_clock, quick):
    enable_games(alpha)
    guest, _ = seat(alpha)
    match_id = start_pairs(guest)["match_id"]
    body = watch(sse(guest, STREAM), lambda: enable_games(alpha, enabled=False))
    assert signals(body)[-1] == {"t": "end", "why": "SWITCHED_OFF"}
    assert (stored(match_id)["status"], stored(match_id)["end_reason"]) == ("ENDED", "SWITCHED_OFF")
    assert guest.get("/api/v1/table").status_code == 200           # the visit, and ordering, carry on


def test_a_stream_that_stays_allowed_just_keeps_beating(alpha, game_clock, quick):
    enable_games(alpha)
    guest, _ = seat(alpha)
    match_id = start_pairs(guest)["match_id"]
    body = watch(sse(guest, STREAM), lambda: None)
    assert signals(body) == [] and body.count(stream.HEARTBEAT_FRAME) >= 3
    assert stored(match_id)["status"] == "PLAYING"


def test_closing_a_room_reaches_every_stream_of_that_room_only(alpha, game_clock, quick):
    enable_games(alpha)
    first, order = seat(alpha)
    second = join_table(alpha)
    match_id = start_pairs(first, second)["match_id"]
    room = service.Room(str(alpha.tenant_id), str(alpha.outlet_id), order["visit_id"])
    body = watch(sse(first, STREAM), lambda: service.close_room(room, "SWITCHED_OFF"))
    assert signals(body) == [{"t": "end", "m": match_id, "why": "SWITCHED_OFF"}, {"t": "table"}]
    assert post(second, f"{GAMES}/matches", {"game": "PAIRS"}).status_code == 201     # the table is free again


def test_losing_one_phone_does_not_end_an_open_tables_match(alpha, game_clock, quick):
    enable_games(alpha)
    first, _ = seat(alpha)
    second = join_table(alpha)
    match_id = start_pairs(first, second)["match_id"]
    access_id = access_of(second, alpha)["id"]

    def expire_second_phone():
        set_ctx(alpha.tenant_id, alpha.owner_id)
        execute("UPDATE browser_access SET revoked_at = now() WHERE id = %s", [access_id])
        set_ctx()

    body = watch(sse(second, STREAM), expire_second_phone)
    assert signals(body)[-1] == {"t": "end", "why": "VISIT_CLOSED"}
    assert first.get(f"{GAMES}/matches/{match_id}").json()["status"] == "PLAYING"
