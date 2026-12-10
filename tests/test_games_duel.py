from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.test import Client

from api.db import one
from api.games.engines import duel
from api.games.store import get_store
from tests.factory import enable_games, login, make_table, patch, post, set_ctx
from tests.games_helpers import GAMES, act, join_table, seat, stored


def _challenge(guest):
    result = post(guest, f"{GAMES}/challenges", {"game": "QUIZ_DUEL"})
    assert result.status_code == 201, result.content
    return result.json()


def _accept(guest, challenge):
    return post(guest, f"{GAMES}/challenges/{challenge['id']}/accept", {})


def test_duel_opt_in_room_isolation_votes_and_staff_moderation(alpha, beta, game_clock):
    enable_games(alpha, versus_enabled=True, games=["QUIZ_DUEL"])
    enable_games(beta, versus_enabled=True, games=["QUIZ_DUEL"])
    table_two, qr_two = make_table(alpha, "T2")
    _, qr_three = make_table(alpha, "T3")
    host, _ = seat(alpha)
    partner = join_table(alpha)
    opponent, _ = seat(alpha, qr_two, key="second-table")
    observer, _ = seat(alpha, qr_three, key="third-table")
    other_outlet, _ = seat(beta)
    for guest in (host, partner, opponent, observer):
        assert guest.get(GAMES).json()["versus"]["enabled"]
    p_host = host.get(GAMES).json()["me"]
    p_opponent = opponent.get(GAMES).json()["me"]
    challenge = _challenge(host)
    assert set(challenge) == {"id", "team_name", "players", "expires_at"}
    assert challenge["players"] == 2
    assert opponent.get(f"{GAMES}/lobby").json()["challenges"] == [challenge]
    assert other_outlet.get(f"{GAMES}/lobby").json()["challenges"] == []
    assert _accept(other_outlet, challenge).json()["code"] == "CHALLENGE_GONE"
    assert _accept(partner, challenge).json()["code"] == "CHALLENGE_GONE"
    accepted = _accept(opponent, challenge)
    assert accepted.status_code == 201, accepted.content
    match_id = accepted.json()["match_id"]
    assert accepted.json()["ready_counts"] == {"A": 0, "B": 0}
    assert _accept(observer, challenge).json()["code"] == "CHALLENGE_GONE"
    assert observer.get(f"{GAMES}/matches/{match_id}").status_code == 403
    assert host.get(GAMES).json()["match"]["match_id"] == match_id

    assert act(host, match_id, "join").json()["status"] == "LOBBY"
    assert act(opponent, match_id, "join").json()["status"] == "LOBBY"
    started = act(partner, match_id, "join").json()
    assert started["status"] == "PLAYING"
    assert started["rounds"] == 5
    correct = stored(match_id)["state"]["questions"][0]["answer"]
    wrong = (correct + 1) % 4
    seq = started["seq"]
    assert act(host, match_id, "moves", {"seq": seq, "move": {"round": 1, "answer": correct}}).status_code == 200
    opposing = opponent.get(f"{GAMES}/matches/{match_id}").json()
    assert opposing["choices"] == {} and opposing["teams"]["A"]["answered"] == 1
    assert opposing["your_choice"] is None and "correct" not in opposing and "team_choices" not in opposing
    assert p_host["player_id"] not in repr(opposing) and p_host["nickname"] not in repr(opposing)
    teammate = partner.get(f"{GAMES}/matches/{match_id}").json()
    assert teammate["choices"] == {p_host["player_id"]: correct}
    assert p_opponent["player_id"] not in repr(teammate)
    assert act(partner, match_id, "moves", {"seq": seq, "move": {"round": 1, "answer": wrong}}).status_code == 200
    revealed = act(opponent, match_id, "moves", {"seq": seq, "move": {"round": 1, "answer": wrong}}).json()
    assert revealed["phase"] == "REVEAL" and revealed["correct"] == correct
    assert revealed["team_choices"] == {"A": correct, "B": wrong}
    assert revealed["teams"]["A"]["score"] == 1 and revealed["teams"]["B"]["score"] == 0

    owner = Client()
    login(owner, alpha.owner_email)
    games_root = f"/api/v1/staff/outlets/{alpha.outlet_id}/games"
    live, = owner.get(games_root).json()["live"]
    assert live["tables"] == ["T1", "T2"] and len(live["players"]) == 3 and live["table_ids"][1] == str(table_two)
    assert post(owner, f"/api/v1/staff/tables/{table_two}/games/block", {}).status_code == 200
    assert host.get(GAMES).json()["match"]["result"]["reason"] == "STAFF_ENDED"
    assert opponent.get(GAMES).json()["reason"] == "TABLE_BLOCKED"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    row = one("SELECT mode, players, opponent_players, end_reason FROM game_match")
    assert row == {"mode": "VERSUS", "players": 2, "opponent_players": 1, "end_reason": "STAFF_ENDED"}


def test_hidden_expired_and_disabled_challenges_do_not_reappear(alpha, game_clock):
    enable_games(alpha, versus_enabled=True, games=["QUIZ_DUEL"])
    _, qr_two = make_table(alpha, "T2")
    host, _ = seat(alpha)
    guest, _ = seat(alpha, qr_two, key="second-table")
    challenge = _challenge(host)
    assert post(guest, f"{GAMES}/challenges/{challenge['id']}/hide", {}).status_code == 204
    assert guest.get(f"{GAMES}/lobby").json()["challenges"] == []
    assert _accept(guest, challenge).json()["code"] == "CHALLENGE_GONE"
    game_clock.tick(180)
    assert host.get(GAMES).json()["versus"]["challenge"] is None
    new = _challenge(host)
    assert new["id"] != challenge["id"]
    assert guest.get(f"{GAMES}/lobby").json()["challenges"] == []
    owner = Client()
    login(owner, alpha.owner_email)
    settings_path = f"/api/v1/staff/outlets/{alpha.outlet_id}/games/settings"
    assert patch(owner, settings_path, {"versus_enabled": False}).status_code == 200
    assert guest.get(f"{GAMES}/lobby").status_code == 404
    assert patch(owner, settings_path, {"versus_enabled": True}).status_code == 200
    assert host.get(f"{GAMES}/lobby").json()["challenge"] is None


def test_ready_room_expires_if_a_table_does_not_join(alpha, game_clock):
    enable_games(alpha, versus_enabled=True, games=["QUIZ_DUEL"])
    _, qr_two = make_table(alpha, "T2")
    host, _ = seat(alpha)
    guest, _ = seat(alpha, qr_two, key="second-table")
    match_id = _accept(guest, _challenge(host)).json()["match_id"]
    assert act(host, match_id, "join").json()["status"] == "LOBBY"
    game_clock.tick(30)
    assert act(host, match_id, "tick").json()["result"]["reason"] == "ABANDONED"


def test_duel_sudden_death_and_forfeit():
    cards = [{"text": str(i), "options": ["A", "B", "C", "D"], "answer": 0} for i in range(8)]
    state = duel.new_game({"A": ["a"], "B": ["b"]}, "fe", 0, questions=cards)
    for index in range(6):
        correct = state["questions"][index]["answer"]
        now = state["opened_at"] + 2
        state = duel.apply(state, "a", {"answer": correct}, now)
        state = duel.apply(state, "b", {"answer": correct if index < 5 else (correct + 1) % 4}, now)
        state = duel.advance(state, state["deadline_at"])
        assert state["over"] is (index == 5)
    assert state["outcome"] == {"reason": "FINISHED", "winners": ["a"], "team": "A"}

    state = duel.new_game({"A": ["a"], "B": ["b"]}, "fe", 0, questions=cards)
    state = duel.drop(state, "b", 3)
    state = duel.back(duel.advance(state, 24), "a", 24)
    assert not duel.advance(state, 32)["over"]
    assert duel.advance(state, 33)["outcome"] == {"reason": "FORFEIT", "winners": ["a"], "team": "A"}


def test_one_atomic_claim_wins_with_the_configured_store(game_clock):
    store = get_store()
    barrier = Barrier(2)
    assert store.cas("test:challenge", None, {"v": 1}, 60)

    def claim(label):
        barrier.wait(timeout=5)
        return store.swap([("test:challenge", 1, {"v": 2, "accepted": label}, 60),
                           (f"test:table:{label}", None, {"v": 1}, 60)])

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, ("A", "B"))) == [False, True]
    winner = store.get("test:challenge")["accepted"]
    assert store.get(f"test:table:{winner}") == {"v": 1}
    assert store.get(f"test:table:{'B' if winner == 'A' else 'A'}") is None
