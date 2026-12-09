"""A match around the engine: lobby, start, moves, expiry, and the view."""
import json

import pytest

from api.games import match as rules
from api.games.engines import pairs
from api.games.match import Refused

ROOM = {"tenant_id": "t", "outlet_id": "o", "visit_id": "v"}
NAMES = {"a": "Mango Tiger", "b": "Spicy Panda"}
SEED = "5eed" * 8


def playing(players=("a", "b"), now=1000):
    match = rules.new("m1", "PAIRS", ROOM, players[0], now)
    for player in players[1:]:
        match = rules.join(match, player, now)
    return rules.start(match, players[0], now, SEED)


def refusal(call):
    with pytest.raises(Refused) as caught:
        call()
    return caught.value.code, caught.value.status, caught.value.why


def test_lobby_join_start():
    match = rules.new("m1", "PAIRS", ROOM, "a", 1000)
    assert (match["status"], match["players"], match["rooms"], match["state"]) == ("LOBBY", ["a"], ["v"], None)
    assert rules.join(match, "a", 1001) is match
    assert refusal(lambda: rules.start(match, "b", 1001, SEED)) == ("NOT_IN_MATCH", 403, None)
    assert refusal(lambda: rules.move(match, "a", {"flip": 0}, 1001)) == ("ILLEGAL_MOVE", 422, "NOT_PLAYING")
    both = rules.join(match, "b", 1002)
    started = rules.start(both, "b", 1003, SEED)
    assert (started["status"], started["started_at"], started["state"]["order"]) == ("PLAYING", 1003, ["a", "b"])
    assert rules.start(started, "a", 1004, "f" * 32) is started          # a second Start changes nothing
    assert refusal(lambda: rules.join(started, "c", 1004)) == ("ILLEGAL_MOVE", 422, "STARTED")
    assert refusal(lambda: rules.new("m2", "CHESS", ROOM, "a", 1000))[0] == "ILLEGAL_MOVE"


def test_a_match_takes_six_players_and_no_more():
    match = rules.new("m1", "PAIRS", ROOM, "p0", 1000)
    for n in range(1, 6):
        match = rules.join(match, f"p{n}", 1000)
    assert refusal(lambda: rules.join(match, "p6", 1000)) == ("MATCH_FULL", 409, None)
    started = rules.start(match, "p3", 1000, SEED)
    # Size: the whole stored match, six players and twenty cards, is well under 4 KB.
    assert len(json.dumps({**started, "match_id": "x" * 22, "tenant_id": "x" * 36, "outlet_id": "x" * 36,
                           "rooms": ["x" * 36], "players": ["x" * 16] * 6})) < 4096


def test_moves_go_to_the_engine_and_the_last_pair_ends_the_match():
    match = playing()
    assert refusal(lambda: rules.move(match, "b", {"flip": 0}, 1001)) == ("ILLEGAL_MOVE", 422, "NOT_YOUR_TURN")
    assert refusal(lambda: rules.move(match, "c", {"flip": 0}, 1001)) == ("NOT_IN_MATCH", 403, None)
    now = 1001
    while match["status"] == "PLAYING":
        state = match["state"]
        cell = next(cell for cell in range(16) if cell not in state["matched"] + state["open"]
                    and (not state["open"] or state["board"][cell] == state["board"][state["open"][0]]))
        match = rules.move(match, state["turn"], {"flip": cell}, now)
        now += 1
    assert (match["status"], match["end_reason"], match["ended_at"]) == ("ENDED", "FINISHED", now - 1)
    assert refusal(lambda: rules.move(match, "a", {"flip": 0}, now)) == ("MATCH_ENDED", 409, None)
    assert refusal(lambda: rules.join(match, "c", now))[0] == "MATCH_ENDED"
    assert rules.settle(match, now + 10_000) is match and rules.leave(match, "a", now) is match
    view = rules.view(match, "b", NAMES, now)
    assert view["result"] == {"reason": "FINISHED", "winners": ["a"], "scores": {"a": 8, "b": 0}, "turns": 8}
    assert view["deadline_at"] is None and view["turn"] is None


def test_time_ends_a_match_nobody_starts_touches_or_finishes():
    lobby = rules.new("m1", "PAIRS", ROOM, "a", 1000)
    assert rules.settle(lobby, 1179.9) is lobby
    assert rules.settle(lobby, 1180)["end_reason"] == "EXPIRED"
    match = playing(now=1000)
    assert rules.settle(match, 1019) is match
    assert rules.settle(match, 1021)["state"]["turn"] == "b"                       # the engine's own timer
    assert rules.settle(match, 1000 + 20 * 6)["end_reason"] == "ABANDONED"         # everyone away
    solo = playing(players=("a",), now=1000)
    busy = solo
    for at in range(1010, 2300, 10):   # a player who keeps flipping the same card and letting it time out…
        busy = rules.settle(busy, at)
        if busy["status"] == "ENDED":
            break
        state = busy["state"]
        if not state["open"] and state["reveal_until"] is None:
            busy = rules.move(busy, "a", {"flip": 0}, at)
    assert (busy["status"], busy["end_reason"]) == ("ENDED", "EXPIRED") and busy["ended_at"] <= 2200   # …is stopped at 20 minutes
    idle = {**match, "state": {**match["state"], "deadline_at": 99_999}}            # were an engine ever to stall
    assert rules.settle(idle, 1300)["end_reason"] == "EXPIRED"


def test_leaving():
    lobby = rules.join(rules.new("m1", "PAIRS", ROOM, "a", 1000), "b", 1000)
    assert rules.leave(lobby, "b", 1001)["players"] == ["a"]
    assert rules.leave(rules.leave(lobby, "b", 1001), "a", 1002)["end_reason"] == "ABANDONED"
    assert rules.leave(lobby, "stranger", 1001) is lobby
    match = playing()
    one_left = rules.leave(match, "a", 1001)
    assert (one_left["players"], one_left["state"]["turn"], one_left["status"]) == (["b"], "b", "PLAYING")
    assert rules.leave(one_left, "b", 1002)["end_reason"] == "ABANDONED"


def test_a_player_marked_away_is_back_when_they_ask():
    match = rules.settle(playing(), 1000 + 20 * 5)       # a has timed out three times
    assert match["state"]["away"] == ["a"]
    assert rules.back(match, "b", 1101) is match and rules.back(match, "stranger", 1101) is match
    assert rules.back(match, "a", 1101)["state"]["away"] == []


def test_the_view_has_what_the_protocol_promises_and_nothing_of_the_server():
    match = {**playing(), "v": 7}
    view = rules.view(match, "b", NAMES, 1005.5)
    assert {key: view[key] for key in ("match_id", "game", "mode", "status", "seq", "server_now", "deadline_at")} == \
           {"match_id": "m1", "game": "PAIRS", "mode": "TABLE", "status": "PLAYING", "seq": 7, "server_now": 1005.5,
            "deadline_at": 1020}
    assert view["players"] == [{"player_id": "a", "nickname": "Mango Tiger", "score": 0, "away": False},
                               {"player_id": "b", "nickname": "Spicy Panda", "score": 0, "away": False}]
    assert view["you"] == {"player_id": "b", "joined": True} and view["turn"] == "a"
    assert rules.view(match, "c", NAMES, 1005.5)["you"] == {"player_id": "c", "joined": False}
    assert view["cards"] == [{"s": "down"}] * 16 and "result" not in view
    text = json.dumps(view, ensure_ascii=False)
    for hidden in (SEED, "board", "seed", "tenant_id", "outlet_id", "rooms", "visit", "misses", *pairs.FACES):
        assert hidden not in text, hidden
    lobby = rules.view(rules.new("m1", "PAIRS", ROOM, "a", 1000), "a", NAMES, 1001)
    assert (lobby["status"], lobby["deadline_at"], lobby["limits"]) == ("LOBBY", 1180, {"min": 1, "max": 6})
    assert "cards" not in lobby


def test_pause_freezes_turn_and_reveal_for_the_duration_of_the_pause():
    match = playing()
    first = 0
    second = next(cell for cell in range(1, 16) if match["state"]["board"][cell] != match["state"]["board"][first])
    match = rules.move(match, "a", {"flip": first}, 1001)
    match = rules.move(match, "a", {"flip": second}, 1002)
    paused = rules.pause(match, "b", 1003)
    view = rules.view(paused, "b", NAMES, 1010)
    assert view["status"] == "PAUSED" and view["paused_until"] == 1183
    assert view["deadline_at"] is None and view["pauses_left"] == 2
    assert rules.settle(paused, 1100) is paused
    assert refusal(lambda: rules.move(paused, "a", {"flip": 2}, 1100)) == ("ILLEGAL_MOVE", 422, "NOT_PLAYING")

    resumed = rules.resume(paused, "a", 1103)
    assert resumed["state"]["reveal_until"] == resumed["state"]["deadline_at"] == 1103.5
    assert rules.settle(resumed, 1104)["state"]["turn"] == "b"


def test_pause_auto_resume_limit_and_abandonment():
    match = playing()
    assert refusal(lambda: rules.pause(match, "spectator", 1001))[0] == "NOT_IN_MATCH"
    assert refusal(lambda: rules.pause({**match, "mode": "VERSUS"}, "a", 1001))[2] == "CANNOT_PAUSE"
    first = rules.pause(match, "a", 1005)
    resumed = rules.settle(first, 1185)
    assert resumed["status"] == "PLAYING" and resumed["state"]["deadline_at"] == 1200
    second = rules.pause(resumed, "b", 1186)
    third = rules.pause(rules.resume(second, "a", 1187), "a", 1188)
    assert rules.settle(third, 1368)["end_reason"] == "ABANDONED"
    assert refusal(lambda: rules.pause(rules.resume(third, "a", 1189), "a", 1190))[2] == "PAUSE_LIMIT"
