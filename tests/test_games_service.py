"""Rooms, players and matches over the store. No HTTP and no database: the service touches neither."""
import threading

import pytest

from api.errors import DomainError
from api.games import service
from api.games.engines import pairs
from api.games.service import Room
from api.games.store import get_store

OFFERED = ["PAIRS"]


def room(visit="v1", access="a1", outlet="o1", tenant="t1"):
    return Room(tenant, outlet, visit, access)


def code(call):
    with pytest.raises(DomainError) as caught:
        call()
    return caught.value.code, caught.value.status


def stored(match_id):
    return get_store().get(f"g:match:{match_id}")


def started(game_clock, phones=("a1", "a2")):
    match_id = service.create(room(access=phones[0]), "PAIRS", OFFERED)["match_id"]
    for phone in phones[1:]:
        service.join(room(access=phone), match_id)
    return service.start(room(access=phones[0]), match_id)


def test_a_player_is_made_on_first_sight_with_a_generated_nickname_unique_at_the_table(game_clock):
    first = service.summary(room(access="a1"), OFFERED)
    again = service.summary(room(access="a1"), OFFERED)
    second = service.summary(room(access="a2"), OFFERED)
    assert first["me"] == again["me"] and first["me"]["player_id"] != second["me"]["player_id"]
    assert first["me"]["nickname"] != second["me"]["nickname"] and len(first["me"]["nickname"].split()) == 2
    assert second["table"]["players"] == [first["me"], second["me"]]
    assert second["catalogue"] == [{"game": "PAIRS", "min": 1, "max": 6}] and second["match"] is None
    assert service.summary(room(access="a1"), [])["catalogue"] == []
    # Nothing a client receives names the access.
    assert "a1" not in str(second) and "a2" not in str(second)


def test_rooms_are_per_visit_outlet_and_tenant(game_clock):
    here = service.create(room(), "PAIRS", OFFERED)
    for elsewhere in (room(visit="v2"), room(outlet="o2"), room(tenant="t2"), room(visit="v2", access="a1")):
        seen = service.summary(elsewhere, OFFERED)
        assert seen["match"] is None and len(seen["table"]["players"]) == 1
        for call in (service.read, service.join, service.leave, service.start, service.tick):
            assert code(lambda: call(elsewhere, here["match_id"])) == ("NOT_IN_MATCH", 403)
        assert code(lambda: service.move(elsewhere, here["match_id"], 1, {"flip": 0})) == ("NOT_IN_MATCH", 403)
        assert code(lambda: service.react(elsewhere, here["match_id"], "clap")) == ("NOT_IN_MATCH", 403)
    assert stored(here["match_id"])["players"] == [here["you"]["player_id"]] and stored(here["match_id"])["v"] == 1
    assert code(lambda: service.read(room(), "no-such-match")) == ("MATCH_ENDED", 409)


def test_nicknames_are_filtered_and_unique_at_the_table(game_clock):
    service.summary(room(access="a1"), OFFERED)
    assert service.set_nickname(room(access="a1"), "  Ravi ")["nickname"] == "Ravi"
    for bad in ("sh1t", "waiter", "x", "Ravi 12345", "<b>", None, 7):
        assert code(lambda: service.set_nickname(room(access="a2"), bad)) == ("NICKNAME_REJECTED", 422)
    clash = service.set_nickname(room(access="a2"), "RAVI")["nickname"]       # taken: a generated name instead
    assert clash != "RAVI" and len(clash.split()) == 2
    assert service.set_nickname(room(access="a1"), "ravi")["nickname"] == "ravi"   # one's own name can be restyled
    suggested = service.suggest_nickname(room(access="a2"))["nickname"]
    assert len(suggested.split()) == 2
    names = [player["nickname"] for player in service.summary(room(access="a1"), OFFERED)["table"]["players"]]
    assert names == ["ravi", suggested]
    assert service.set_nickname(room(visit="v2", access="b1"), "Ravi")["nickname"] == "Ravi"   # another table's Ravi


def test_a_room_holds_twelve_players(game_clock):
    for n in range(service.ROOM_MAX_PLAYERS):
        service.summary(room(access=f"a{n}"), OFFERED)
    assert code(lambda: service.summary(room(access="one-more"), OFFERED)) == ("GAMES_BUSY", 409)
    assert service.summary(room(access="a3"), OFFERED)["me"]            # those inside are not shut out


def test_one_live_match_a_table_and_forty_an_outlet(game_clock):
    first = service.create(room(), "PAIRS", OFFERED)
    assert (first["status"], first["seq"], first["you"]["joined"]) == ("LOBBY", 1, True)
    assert code(lambda: service.create(room(access="a2"), "PAIRS", OFFERED)) == ("TABLE_IN_MATCH", 409)
    assert code(lambda: service.create(room(visit="v9"), "CHESS", OFFERED)) == ("ILLEGAL_MOVE", 422)
    assert code(lambda: service.create(room(visit="v9"), "PAIRS", [])) == ("ILLEGAL_MOVE", 422)
    assert code(lambda: service.create(room(visit="v9"), ["PAIRS"], OFFERED)) == ("ILLEGAL_MOVE", 422)
    for n in range(2, service.OUTLET_MAX_MATCHES + 1):
        service.create(room(visit=f"v{n}"), "PAIRS", OFFERED)
    assert code(lambda: service.create(room(visit="v99"), "PAIRS", OFFERED)) == ("GAMES_BUSY", 409)
    assert service.create(room(visit="v99", outlet="o2"), "PAIRS", OFFERED)["status"] == "LOBBY"   # per outlet
    # A finished match frees its table and its place in the outlet.
    service.leave(room(), first["match_id"])
    assert stored(first["match_id"])["end_reason"] == "ABANDONED"
    assert service.create(room(), "PAIRS", OFFERED)["match_id"] != first["match_id"]
    assert code(lambda: service.create(room(visit="v99"), "PAIRS", OFFERED)) == ("GAMES_BUSY", 409)
    # Abandoned lists do not hold places for ever: entries age out with the longest possible match.
    game_clock.tick(1500)
    assert service.create(room(visit="v99"), "PAIRS", OFFERED)["status"] == "LOBBY"


def test_a_whole_game_between_two_phones(game_clock):
    view = started(game_clock)
    match_id, players = view["match_id"], [player["player_id"] for player in view["players"]]
    phone = dict(zip(players, ("a1", "a2")))
    assert (view["status"], view["seq"], view["turn"]) == ("PLAYING", 3, players[0])
    board = stored(match_id)["state"]["board"]
    while view["status"] == "PLAYING":
        game_clock.tick(1)
        state = stored(match_id)["state"]
        cell = next(cell for cell in range(16) if cell not in state["matched"] + state["open"]
                    and (not state["open"] or board[cell] == board[state["open"][0]]))
        before = view["seq"]
        view = service.move(room(access=phone[view["turn"]]), match_id, view["seq"], {"flip": cell})
        assert view["seq"] == before + 1
    assert view["result"]["winners"] == [players[0]] and view["result"]["scores"] == {players[0]: 8, players[1]: 0}
    assert code(lambda: service.move(room(), match_id, view["seq"], {"flip": 0})) == ("MATCH_ENDED", 409)
    assert service.read(room(access="a2"), match_id)["result"] == view["result"]
    assert service.summary(room(access="a2"), OFFERED)["match"]["status"] == "ENDED"


def test_a_stale_or_illegal_move_changes_nothing_and_returns_the_current_view(game_clock):
    view = started(game_clock)
    match_id = view["match_id"]
    with pytest.raises(DomainError) as stale:
        service.move(room(), match_id, view["seq"] - 1, {"flip": 0})
    assert (stale.value.code, stale.value.status, stale.value.details["view"]["seq"]) == ("STALE_SEQ", 409, view["seq"])
    with pytest.raises(DomainError) as illegal:
        service.move(room(access="a2"), match_id, view["seq"], {"flip": 0})          # not a2's turn
    assert (illegal.value.code, illegal.value.status) == ("ILLEGAL_MOVE", 422)
    assert illegal.value.details["why"] == "NOT_YOUR_TURN" and illegal.value.details["view"]["seq"] == view["seq"]
    for move in ({"flip": 99}, {"flip": "0"}, {"peek": 0}, "flip", None, {"flip": 0, "seed": 1}):
        assert code(lambda: service.move(room(), match_id, view["seq"], move)) == ("ILLEGAL_MOVE", 422)
    assert stored(match_id)["v"] == view["seq"] and stored(match_id)["state"]["open"] == []
    # A third phone of the table that has not joined can watch, and cannot move.
    watching = service.read(room(access="a3"), match_id)
    assert watching["you"]["joined"] is False and watching["seq"] == view["seq"]
    assert code(lambda: service.move(room(access="a3"), match_id, view["seq"], {"flip": 0})) == ("NOT_IN_MATCH", 403)
    assert code(lambda: service.join(room(access="a3"), match_id)) == ("ILLEGAL_MOVE", 422)


def test_two_phones_sending_the_same_move_at_once_one_is_applied(game_clock, monkeypatch):
    """Real concurrent calls, held until every one of them has read version N: only the
    compare-and-set stands between them, and it lets exactly one write N+1."""
    view = started(game_clock)
    match_id, seq = view["match_id"], view["seq"]
    store = get_store()
    read, everyone_has_read, held = store.get, threading.Barrier(8), threading.local()

    def get(key):
        doc = read(key)
        if key == f"g:match:{match_id}" and not getattr(held, "done", False):
            held.done = True                 # this thread's first read of the match: wait for the others
            everyone_has_read.wait(timeout=10)
        return doc

    monkeypatch.setattr(store, "get", get)
    outcomes = []

    def flip():
        try:
            outcomes.append(service.move(room(), match_id, seq, {"flip": 4})["seq"])
        except DomainError as refused:
            outcomes.append((refused.code, refused.details["view"]["seq"]))

    threads = [threading.Thread(target=flip) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    monkeypatch.setattr(store, "get", read)
    assert sorted(map(str, outcomes)) == sorted([str(seq + 1)] + [str(("STALE_SEQ", seq + 1))] * 7)
    match = stored(match_id)
    assert match["v"] == seq + 1 and match["state"]["open"] == [4]


def test_time_is_applied_before_every_read_and_move(game_clock):
    view = started(game_clock)
    match_id, second = view["match_id"], view["players"][1]["player_id"]
    game_clock.tick(pairs.TURN_SECONDS + 0.1)
    with pytest.raises(DomainError) as late:                     # the first player's turn has run out
        service.move(room(), match_id, view["seq"], {"flip": 0})
    assert late.value.code == "ILLEGAL_MOVE" and late.value.details["view"]["turn"] == second
    assert late.value.details["view"]["seq"] == view["seq"] + 1                 # the timeout was stored
    ticked = service.tick(room(access="a2"), match_id)
    assert ticked["seq"] == view["seq"] + 1                                     # an early tick changes nothing
    # Nobody plays: first is marked away after three timeouts, and is back when their phone asks.
    game_clock.tick(pairs.TURN_SECONDS * 4)
    assert [player["away"] for player in service.read(room(access="a2"), match_id)["players"]] == [True, False]
    assert [player["away"] for player in service.read(room(access="a1"), match_id)["players"]] == [False, False]
    game_clock.tick(600)
    ended = service.read(room(), match_id)
    assert (ended["status"], ended["result"]["reason"]) == ("ENDED", "EXPIRED")


def test_a_lobby_nobody_starts_expires_and_frees_the_table(game_clock):
    match_id = service.create(room(), "PAIRS", OFFERED)["match_id"]
    game_clock.tick(181)
    assert service.summary(room(access="a2"), OFFERED)["match"]["result"]["reason"] == "EXPIRED"
    assert service.create(room(access="a2"), "PAIRS", OFFERED)["match_id"] != match_id
    # A match that is no longer in the store (expired after half an hour, evicted, Redis restarted)
    # is MATCH_ENDED, like any unknown ID, and the table simply has no match.
    newer = service.summary(room(), OFFERED)["match"]["match_id"]
    for gone in (match_id, newer):
        get_store().delete(f"g:match:{gone}")
        assert code(lambda: service.read(room(), gone)) == ("MATCH_ENDED", 409)
    assert service.summary(room(), OFFERED)["match"] is None
    assert service.create(room(), "PAIRS", OFFERED)["status"] == "LOBBY"


def test_reactions_are_a_fixed_set_from_players_of_the_match(game_clock):
    match_id = started(game_clock)["match_id"]
    for emoji in service.REACTIONS:
        assert service.react(room(), match_id, emoji) is None
    for bad in ("🖕", "hello there", "", None, 3, ["clap"], "CLAP", "clap "):
        assert code(lambda: service.react(room(), match_id, bad)) == ("INVALID_REQUEST", 400)
    assert code(lambda: service.react(room(access="a3"), match_id, "clap")) == ("NOT_IN_MATCH", 403)   # watching only


def test_closing_a_room_ends_its_match_once(game_clock):
    match_id = started(game_clock)["match_id"]
    assert service.close_room(Room("t1", "o1", "v2"), "VISIT_CLOSED") is False       # another room: nothing
    assert stored(match_id)["status"] == "PLAYING"
    assert service.close_room(Room("t1", "o1", "v1"), "VISIT_CLOSED") is True
    assert (stored(match_id)["status"], stored(match_id)["end_reason"]) == ("ENDED", "VISIT_CLOSED")
    assert service.close_room(Room("t1", "o1", "v1"), "SWITCHED_OFF") is False
    assert stored(match_id)["end_reason"] == "VISIT_CLOSED"
    assert service.read(room(), match_id)["result"]["reason"] == "VISIT_CLOSED"
