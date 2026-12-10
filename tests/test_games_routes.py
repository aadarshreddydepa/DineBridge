"""The guest routes of games, through HTTP."""
import json

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from api import staff, visits
from api.db import one
from api.games import service
from api.games import store as stores
from api.games.engines import pairs
from tests.factory import (enable_games, make_restaurant, make_table, order_body, post, put, scan_and_order,
                           set_ctx, set_gate)
from tests.games_helpers import (GAMES, act, assert_nothing_hidden, join_table, next_cell, seat, start_pairs,
                                 stored)

BILL = {"external_bill_ref": "B-1", "external_total_paise": 59800, "payment_method_label": "cash"}
MATCH_ROUTES = [("get", ""), ("post", "/join"), ("post", "/leave"), ("post", "/start"), ("post", "/tick"),
                ("post", "/pause"), ("post", "/resume"), ("post", "/moves"), ("post", "/reactions")]
BODIES = {"/pause": {"seq": 1}, "/resume": {"seq": 1}, "/moves": {"seq": 1, "move": {"flip": 0}}, "/reactions": {"emoji": "clap"}}


def refused(response):
    body = response.json()
    return response.status_code, body.get("code"), (body.get("details") or {}).get("reason")


def every_route(client, match_id="x" * 22):
    """Every games route but the stream, called once. Returns the responses."""
    responses = [put(client, f"{GAMES}/me", {"suggest": True}), post(client, f"{GAMES}/matches", {"game": "PAIRS"})]
    for method, suffix in MATCH_ROUTES:
        path = f"{GAMES}/matches/{match_id}{suffix}"
        responses.append(client.get(path) if method == "get" else post(client, path, BODIES.get(suffix, {})))
    return responses


def test_two_phones_at_one_table_play_a_whole_game(alpha, game_clock):
    enable_games(alpha)
    first, _ = seat(alpha)
    second = join_table(alpha)
    lobby = first.get(GAMES).json()
    assert lobby["enabled"] is True and lobby["match"] is None and lobby["versus"] == {"enabled": False, "challenge": None}
    assert lobby["catalogue"] == [
        {"game": "PAIRS", "min": 1, "max": 6}, {"game": "FOUR_IN_A_ROW", "min": 2, "max": 6},
        {"game": "QUICK_QUIZ", "min": 1, "max": 8},
    ]
    assert put(first, f"{GAMES}/me", {"nickname": "Ravi"}).json() == {"player_id": lobby["me"]["player_id"], "nickname": "Ravi"}
    them = second.get(GAMES).json()
    assert [player["nickname"] for player in them["table"]["players"]] == ["Ravi", them["me"]["nickname"]]

    created = post(first, f"{GAMES}/matches", {"game": "PAIRS"})
    assert created.status_code == 201 and created.json()["status"] == "LOBBY"
    match_id = created.json()["match_id"]
    assert len(match_id) >= 22
    assert second.get(GAMES).json()["match"]["match_id"] == match_id          # "Ravi started Pairs — Join"
    assert second.get(GAMES).json()["match"]["you"]["joined"] is False
    assert act(second, match_id, "join", {"seq": 1}).json()["you"]["joined"] is True
    view = act(second, match_id, "start").json()
    assert (view["status"], [player["nickname"] for player in view["players"]]) == ("PLAYING", ["Ravi", them["me"]["nickname"]])
    phone = {lobby["me"]["player_id"]: first, them["me"]["player_id"]: second}
    seen = []
    while view["status"] == "PLAYING":
        game_clock.tick(1)
        response = act(phone[view["turn"]], match_id, "moves", {"seq": view["seq"], "move": {"flip": next_cell(match_id)}})
        assert response.status_code == 200, response.content
        view = response.json()
        seen.append(response.content.decode())
        if view["status"] == "PLAYING":
            for watcher in (first, second):
                text = watcher.get(f"{GAMES}/matches/{match_id}").content.decode()
                assert_nothing_hidden(text, match_id, alpha, first, second)
                assert_nothing_hidden(watcher.get(GAMES).content.decode(), match_id, alpha, first, second)
            assert_nothing_hidden(seen[-1], match_id, alpha, first, second)
    assert len(seen) == 16 and view["result"]["reason"] == "FINISHED"
    assert view["result"]["scores"] == {lobby["me"]["player_id"]: 8, them["me"]["player_id"]: 0}
    assert second.get(GAMES).json()["match"]["result"] == view["result"]
    assert refused(act(first, match_id, "moves", {"seq": view["seq"], "move": {"flip": 0}})) == (409, "MATCH_ENDED", None)
    # The table may play again.
    again = post(second, f"{GAMES}/matches", {"game": "PAIRS", "again": match_id})
    assert again.status_code == 201, again.content
    assert [player["player_id"] for player in again.json()["players"]] == list(view["result"]["scores"])
    assert again.json()["status"] == "LOBBY" and again.json()["match_id"] != match_id


def test_games_are_off_until_the_outlet_switches_them_on_and_each_switch_refuses(alpha, game_clock, settings):
    guest, _ = seat(alpha)
    off = guest.get(GAMES).json()
    assert off == {"enabled": False, "reason": "DISABLED", "message": off["message"]}
    assert {refused(response) for response in every_route(guest)} == {(409, "GAMES_OFF", "DISABLED")}
    assert refused(guest.get(f"{GAMES}/stream", HTTP_ACCEPT="text/event-stream")) == (409, "GAMES_OFF", "DISABLED")

    enable_games(alpha)
    match_id = start_pairs(guest)["match_id"]
    enable_games(alpha, paused_until="2099-01-01T00:00:00Z")
    assert {refused(response) for response in every_route(guest, match_id)} == {(409, "GAMES_OFF", "PAUSED")}
    assert guest.get(GAMES).json()["reason"] == "PAUSED"
    assert (stored(match_id)["status"], stored(match_id)["end_reason"]) == ("ENDED", "SWITCHED_OFF")   # at once
    enable_games(alpha, paused_until=None, quiet_hours=[{"days": [1, 2, 3, 4, 5, 6, 7], "from": "00:00", "to": "23:59"}])
    assert {refused(response) for response in every_route(guest, match_id)} == {(409, "GAMES_OFF", "QUIET_HOURS")}
    enable_games(alpha, quiet_hours=[])
    assert guest.get(GAMES).json()["enabled"] is True

    # The deployment switch: the routes are simply not there.
    settings.GAMES_ENABLED = False
    assert {refused(response) for response in [guest.get(GAMES), *every_route(guest, match_id)]} == {(404, "NOT_FOUND", None)}
    assert refused(guest.get(f"{GAMES}/stream", HTTP_ACCEPT="text/event-stream")) == (404, "NOT_FOUND", None)
    assert Client().get(f"/api/v1/outlets/{alpha.outlet_id}/config").json()["games"] == {"enabled": False, "versus": False}
    # Ordering never noticed any of it.
    assert post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="order-key-two").status_code == 201


def test_table_against_table_is_off_by_default_and_has_no_routes_yet(alpha, game_clock):
    enable_games(alpha)
    guest, _ = seat(alpha)
    assert guest.get(GAMES).json()["versus"] == {"enabled": False, "challenge": None}
    assert Client().get(f"/api/v1/outlets/{alpha.outlet_id}/config").json()["games"] == {"enabled": True, "versus": False}
    for path in ("/lobby", "/challenges"):
        assert guest.get(GAMES + path).status_code == 404 and post(guest, GAMES + path, {"game": "QUIZ_DUEL"}).status_code == 404
    # A game the outlet does not offer, or that does not exist, cannot be started.
    assert refused(post(guest, f"{GAMES}/matches", {"game": "QUIZ_DUEL"})) == (422, "ILLEGAL_MOVE", None)
    enable_games(alpha, games=["QUIZ_DUEL"])
    assert guest.get(GAMES).json()["catalogue"] == []
    assert refused(post(guest, f"{GAMES}/matches", {"game": "PAIRS"})) == (422, "ILLEGAL_MOVE", None)


def test_only_a_confirmed_visit_plays(alpha, game_clock):
    enable_games(alpha)
    assert refused(Client().get(GAMES)) == (401, "ACCESS_REQUIRED", None)
    assert {response.status_code for response in every_route(Client())} == {401}
    scanned = join_table(alpha)                               # nobody at the table has ordered
    assert scanned.get(GAMES).json() == {"enabled": False, "reason": "NO_VISIT",
                                         "message": "Games open once your table has ordered."}
    assert {refused(response) for response in every_route(scanned)} == {(409, "GAMES_OFF", "NO_VISIT")}
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    order = scan_and_order(scanned, alpha)
    assert order["held"] is True                              # PENDING: staff have not confirmed the table
    assert scanned.get(GAMES).json()["reason"] == "NO_VISIT"
    assert {refused(response) for response in every_route(scanned)} == {(409, "GAMES_OFF", "NO_VISIT")}
    assert refused(scanned.get(f"{GAMES}/stream", HTTP_ACCEPT="text/event-stream")) == (409, "GAMES_OFF", "NO_VISIT")
    assert stores.get_store().get(f"g:room:{alpha.tenant_id}:{alpha.outlet_id}:{order['visit_id']}") is None
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visits.accept_visit(order["visit_id"], alpha.owner_id)
    assert scanned.get(GAMES).json()["enabled"] is True


def test_another_tables_phone_can_neither_see_nor_join(alpha, game_clock):
    enable_games(alpha)
    first, _ = seat(alpha)
    second = join_table(alpha)
    _, qr_two = make_table(alpha, "T2")
    other, _ = seat(alpha, qr_two, key="order-key-two")
    view = start_pairs(first, second)
    match_id = view["match_id"]
    theirs = other.get(GAMES).json()
    assert theirs["match"] is None and len(theirs["table"]["players"]) == 1
    mine = first.get(GAMES).json()
    ours = json.dumps(mine)
    for player in theirs["table"]["players"]:
        assert player["player_id"] not in ours and player["nickname"] not in [each["nickname"] for each in mine["table"]["players"]]
    for method, suffix in MATCH_ROUTES:
        path = f"{GAMES}/matches/{match_id}{suffix}"
        body = {"seq": view["seq"], "move": {"flip": 0}} if suffix == "/moves" else BODIES.get(suffix, {})
        response = other.get(path) if method == "get" else post(other, path, body)
        assert refused(response) == (403, "NOT_IN_MATCH", None), path
        assert "view" not in json.dumps(response.json()) and "cards" not in response.content.decode()
    assert stored(match_id)["v"] == view["seq"] and len(stored(match_id)["players"]) == 2
    # Their own table can have its own game; the two never meet.
    assert start_pairs(other)["match_id"] != match_id
    assert first.get(GAMES).json()["match"]["match_id"] == match_id


def test_a_phone_of_a_previous_visit_or_another_restaurant_is_refused(alpha, beta, game_clock):
    enable_games(alpha)
    enable_games(beta)
    old, order = seat(alpha)
    old_match = start_pairs(old)["match_id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], alpha.owner_id, state, 2, revision, None)
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    staff.complete_billing(order["visit_id"], alpha.owner_id, BILL)
    new, _ = seat(alpha, key="order-key-two")                  # the next party at the same table
    match_id = start_pairs(new)["match_id"]
    # The old phone's access was revoked with its visit: 401 before any games code runs.
    assert {refused(response) for response in [old.get(GAMES), *every_route(old, match_id)]} == {(401, "ACCESS_EXPIRED", None)}
    # The new party sees nothing of the old party's room: not its game, not its players.
    fresh = new.get(GAMES).json()
    assert len(fresh["table"]["players"]) == 1 and fresh["match"]["match_id"] == match_id
    assert refused(new.get(f"{GAMES}/matches/{old_match}")) == (403, "NOT_IN_MATCH", None)
    stranger, _ = seat(beta)
    assert stranger.get(GAMES).json()["match"] is None
    for method, suffix in MATCH_ROUTES:
        path = f"{GAMES}/matches/{match_id}{suffix}"
        response = stranger.get(path) if method == "get" else post(stranger, path, BODIES.get(suffix, {}))
        assert refused(response) == (403, "NOT_IN_MATCH", None), path


def test_a_stale_seq_is_409_and_an_illegal_move_422_each_with_the_current_view(alpha, game_clock):
    enable_games(alpha)
    first, _ = seat(alpha)
    second = join_table(alpha)
    view = start_pairs(first, second)
    match_id = view["match_id"]
    moved = act(first, match_id, "moves", {"seq": view["seq"], "move": {"flip": 3}}).json()
    replay = act(first, match_id, "moves", {"seq": view["seq"], "move": {"flip": 3}})       # the same request again
    assert refused(replay) == (409, "STALE_SEQ", None) and replay.json()["details"]["view"]["seq"] == moved["seq"]
    assert_nothing_hidden(replay.content.decode(), match_id, alpha, first, second)
    out_of_turn = act(second, match_id, "moves", {"seq": moved["seq"], "move": {"flip": 5}})
    assert refused(out_of_turn) == (422, "ILLEGAL_MOVE", None)
    assert out_of_turn.json()["details"]["why"] == "NOT_YOUR_TURN" and out_of_turn.json()["details"]["view"]["seq"] == moved["seq"]
    assert_nothing_hidden(out_of_turn.content.decode(), match_id, alpha, first, second)
    same_card = act(first, match_id, "moves", {"seq": moved["seq"], "move": {"flip": 3}})
    assert (same_card.status_code, same_card.json()["details"]["why"]) == (422, "CARD_TAKEN")
    assert stored(match_id)["v"] == moved["seq"] and stored(match_id)["state"]["open"] == [3]


@pytest.mark.parametrize("path, body", [
    ("/moves", {"move": {"flip": 0}}), ("/moves", {"seq": "3", "move": {"flip": 0}}),
    ("/moves", {"seq": True, "move": {"flip": 0}}), ("/moves", {"seq": -1, "move": {"flip": 0}}),
    ("/moves", {"seq": 3, "move": {"flip": 0}, "player": "someone-else"}), ("/moves", [3, {"flip": 0}]),
    ("/moves", "flip 0"), ("/reactions", {"emoji": "🖕"}), ("/reactions", {"emoji": "clap", "text": "you are slow"}),
    ("/reactions", {"text": "hello"}), ("/reactions", {}), ("/join", {"nickname": "x"}), ("/start", {"seed": "0" * 32}),
])
def test_malformed_bodies_are_refused_and_change_nothing(alpha, game_clock, path, body):
    enable_games(alpha)
    guest, _ = seat(alpha)
    view = start_pairs(guest)
    response = post(guest, f"{GAMES}/matches/{view['match_id']}{path}", body)
    assert (response.status_code, response.json()["code"]) == (400, "INVALID_REQUEST")
    assert stored(view["match_id"])["v"] == view["seq"]


def test_nicknames_through_the_route(alpha, game_clock):
    enable_games(alpha)
    guest, _ = seat(alpha)
    for body in ({"nickname": "sh1t"}, {"nickname": "Manager"}, {"nickname": "call 98765"}, {"nickname": "<script>"},
                 {"nickname": ""}, {"nickname": None}, {}):
        cache.clear()      # the limit of five changes in ten minutes is tested on its own
        response = put(guest, f"{GAMES}/me", body)
        assert (response.status_code, response.json()) == (422, {"code": "NICKNAME_REJECTED",
                                                               "message": "Please pick a different name."}), body
    cache.clear()
    assert put(guest, f"{GAMES}/me", {"nickname": "Ravi", "suggest": True}).status_code == 400
    assert put(guest, f"{GAMES}/me", {"nickname": "Ravi", "color": "red"}).status_code == 400
    assert put(guest, f"{GAMES}/me", {"suggest": True}).status_code == 200


def test_rate_limits_per_phone(alpha, game_clock, frozen_limit_clock):
    enable_games(alpha)
    guest, _ = seat(alpha)
    other = join_table(alpha)
    match_id = start_pairs(guest, other)["match_id"]
    # Nicknames: 5 in 10 minutes.
    assert [put(guest, f"{GAMES}/me", {"suggest": True}).status_code for _ in range(6)] == [200] * 5 + [429]
    # Reactions: one per 2 seconds (and 20 a minute).
    assert [act(guest, match_id, "reactions", {"emoji": "clap"}).status_code for _ in range(2)] == [204, 429]
    # Moves, ticks, joins and starts share 90 a minute; the other phone has its own allowance.
    done = [act(guest, match_id, "tick").status_code for _ in range(90)]     # one was used by Start
    assert done == [200] * 89 + [429]
    assert act(guest, match_id, "moves", {"seq": 1, "move": {"flip": 0}}).status_code == 429
    assert act(other, match_id, "tick").status_code == 200


def test_matches_are_rate_limited_per_phone(alpha, game_clock, frozen_limit_clock):
    enable_games(alpha)
    guest, _ = seat(alpha)
    statuses = []
    for _ in range(7):
        created = post(guest, f"{GAMES}/matches", {"game": "PAIRS"})
        statuses.append(created.status_code)
        if created.status_code == 201:
            act(guest, created.json()["match_id"], "leave")
    assert statuses == [201] * 6 + [429]


def test_a_move_reads_postgresql_three_times_and_writes_nothing(alpha, game_clock):
    enable_games(alpha)
    guest, _ = seat(alpha)
    view = start_pairs(guest)
    guest.get(GAMES)                                    # the outlet's settings are now cached
    set_ctx(alpha.tenant_id, alpha.owner_id)
    before = one("""SELECT (SELECT count(*) FROM domain_event) AS events, (SELECT count(*) FROM audit_event) AS audits,
                           (SELECT count(*) FROM game_match) AS matches""")
    with CaptureQueriesContext(connection) as captured:
        assert act(guest, view["match_id"], "moves", {"seq": view["seq"], "move": {"flip": 0}}).status_code == 200
    statements = [query["sql"] for query in captured.captured_queries if "set_config" not in query["sql"]]
    assert len(statements) == 3, statements
    assert "resolve_browser_access" in statements[0] and "FROM browser_access" in statements[1]
    assert "FROM dining_visit" in statements[2]
    for statement in statements:
        assert statement.lstrip().upper().startswith("SELECT") and "FOR UPDATE" not in statement.upper()
        for ordering in ("orders", "order_line", "domain_event", "outlet_event_mutex", "service_request", "delivery_task"):
            assert ordering not in statement
    # A whole game later, only its anonymous summary was written.
    while stored(view["match_id"])["status"] == "PLAYING":
        game_clock.tick(1)
        seq = stored(view["match_id"])["v"]
        assert act(guest, view["match_id"], "moves", {"seq": seq, "move": {"flip": next_cell(view["match_id"])}}).status_code == 200
    act(guest, view["match_id"], "reactions", {"emoji": "party"})
    put(guest, f"{GAMES}/me", {"nickname": "Ravi"})
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("""SELECT (SELECT count(*) FROM domain_event) AS events, (SELECT count(*) FROM audit_event) AS audits,
                         (SELECT count(*) FROM game_match) AS matches""") == {**before, "matches": before["matches"] + 1}
    assert one("SELECT count(*) AS n FROM outlet_games_settings WHERE version > 1")["n"] == 0


def test_with_redis_down_games_answer_503_and_ordering_carries_on(alpha, game_clock, settings):
    enable_games(alpha)
    guest, _ = seat(alpha)
    settings.REDIS_URL = "redis://127.0.0.1:1/0"       # nothing listens there
    stores.reset()
    try:
        for response in [guest.get(GAMES), *every_route(guest)]:
            assert (response.status_code, response.json()["code"]) == (503, "GAMES_UNAVAILABLE")
        stream = guest.get(f"{GAMES}/stream", HTTP_ACCEPT="text/event-stream")
        assert (stream.status_code, stream.json()["code"]) == (503, "GAMES_UNAVAILABLE")
        assert post(guest, "/api/v1/orders", order_body(alpha), HTTP_IDEMPOTENCY_KEY="order-key-two").status_code == 201
        assert guest.get("/api/v1/table").status_code == 200
        assert post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).status_code == 201
    finally:
        stores.reset()


def test_abuse_bounds_through_the_routes(alpha, game_clock, monkeypatch):
    enable_games(alpha)
    guest, _ = seat(alpha)
    monkeypatch.setattr(service, "ROOM_MAX_PLAYERS", 3)
    monkeypatch.setattr(service, "OUTLET_MAX_MATCHES", 1)
    assert guest.get(GAMES).status_code == 200
    others = [join_table(alpha) for _ in range(3)]
    assert [phone.get(GAMES).status_code for phone in others] == [200, 200, 409]
    assert refused(others[2].get(GAMES)) == (409, "GAMES_BUSY", None)
    _, qr_two = make_table(alpha, "T2")
    elsewhere, _ = seat(alpha, qr_two, key="order-key-two")
    assert post(guest, f"{GAMES}/matches", {"game": "PAIRS"}).status_code == 201
    assert refused(post(elsewhere, f"{GAMES}/matches", {"game": "PAIRS"})) == (409, "GAMES_BUSY", None)
    assert refused(post(others[0], f"{GAMES}/matches", {"game": "PAIRS"})) == (409, "TABLE_IN_MATCH", None)
    # A full match: seven phones cannot be in one game of Pairs.
    monkeypatch.setattr(service, "ROOM_MAX_PLAYERS", 12)
    assert pairs.MAX_PLAYERS == 6
    restaurant = make_restaurant("gamma")
    enable_games(restaurant)
    host, _ = seat(restaurant)
    match_id = post(host, f"{GAMES}/matches", {"game": "PAIRS"}).json()["match_id"]
    joins = [act(join_table(restaurant), match_id, "join").status_code for _ in range(6)]
    assert joins == [200] * 5 + [409]


def test_only_a_joined_player_with_the_current_view_can_pause(alpha, game_clock):
    enable_games(alpha)
    first, _ = seat(alpha)
    second = join_table(alpha)
    watcher = join_table(alpha)
    started = start_pairs(first, second)
    match_id, seq = started["match_id"], started["seq"]
    assert act(watcher, match_id, "pause", {"seq": seq}).status_code == 403
    assert act(first, match_id, "pause", {"seq": seq - 1}).json()["code"] == "STALE_SEQ"
    paused = act(first, match_id, "pause", {"seq": seq})
    assert paused.status_code == 200 and paused.json()["status"] == "PAUSED"
    assert act(second, match_id, "resume", {"seq": seq}).json()["code"] == "STALE_SEQ"
    resumed = act(second, match_id, "resume", {"seq": paused.json()["seq"]})
    assert resumed.status_code == 200 and resumed.json()["status"] == "PLAYING"


def test_four_in_a_row_is_playable_from_the_table_catalogue(alpha, game_clock):
    enable_games(alpha, games=["FOUR_IN_A_ROW"])
    first, _ = seat(alpha)
    second = join_table(alpha)
    catalogue = first.get(GAMES).json()["catalogue"]
    assert catalogue == [{"game": "FOUR_IN_A_ROW", "min": 2, "max": 6}]
    created = post(first, f"{GAMES}/matches", {"game": "FOUR_IN_A_ROW"})
    assert created.status_code == 201, created.content
    match_id = created.json()["match_id"]
    assert act(first, match_id, "start").status_code == 422
    other = act(second, match_id, "join").json()
    view = act(first, match_id, "start").json()
    phones = {view["you"]["player_id"]: first, other["you"]["player_id"]: second}
    for column in (0, 1, 0, 1, 0, 1, 0):
        move = act(phones[view["turn"]], match_id, "moves", {"seq": view["seq"], "move": {"drop": column}})
        assert move.status_code == 200, move.content
        view = move.json()
    assert view["status"] == "ENDED" and view["result"]["reason"] == "FINISHED"
    assert [row[0] for row in view["grid"]] == [None, None, "A", "A", "A", "A"]
    assert second.get(f"{GAMES}/matches/{match_id}").json()["result"] == view["result"]
