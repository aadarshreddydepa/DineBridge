from django.test import Client

from api.db import all_rows, one
from tests.factory import enable_games, login, make_staff, post, set_ctx
from tests.games_helpers import GAMES, seat, start_pairs


def test_manager_can_end_a_match_and_waiter_sees_only_the_count(alpha, beta, game_clock):
    enable_games(alpha)
    guest, _ = seat(alpha)
    match = start_pairs(guest)
    root = f"/api/v1/staff/outlets/{alpha.outlet_id}/games"
    owner, waiter, outsider = Client(), Client(), Client()
    make_staff(alpha, "WAITER", "games-floor@alpha.invalid")
    login(waiter, "games-floor@alpha.invalid")
    login(owner, alpha.owner_email)
    login(outsider, beta.owner_email)

    assert waiter.get(root).json() == {"live_count": 1}
    item, = owner.get(root).json()["live"]
    assert item["match_id"] == match["match_id"] and item["tables"] == ["T1"]
    assert len(item["players"]) == 1
    path = f"{root}/matches/{match['match_id']}/end"
    assert post(waiter, path, {}).status_code == 403
    assert post(outsider, path, {}).status_code == 403
    assert post(owner, f"/api/v1/staff/outlets/{beta.outlet_id}/games/matches/{match['match_id']}/end", {}).status_code == 403
    assert post(owner, path, {}).json() == {"ended": True}
    assert post(owner, path, {}).status_code == 404
    assert guest.get(GAMES).json()["match"]["result"]["reason"] == "STAFF_ENDED"
    assert waiter.get(root).json() == {"live_count": 0}
    set_ctx(alpha.tenant_id, alpha.owner_id)
    history = one("SELECT game, players, end_reason, ended_by_id FROM game_match")
    assert history == {"game": "PAIRS", "players": 1, "end_reason": "STAFF_ENDED", "ended_by_id": alpha.owner_id}
    assert one("SELECT count(*) n FROM audit_event WHERE action='games.match_ended'")["n"] == 1


def test_blocked_guest_can_still_use_ordering_and_block_is_idempotent(alpha, game_clock):
    enable_games(alpha)
    guest, _ = seat(alpha)
    owner = Client()
    login(owner, alpha.owner_email)
    route = f"/api/v1/staff/tables/{alpha.table_id}/games/block"
    assert post(owner, route, {}).json()["blocked"] is True
    assert post(owner, route, {}).json()["blocked"] is True
    assert guest.get(GAMES).json()["reason"] == "TABLE_BLOCKED"
    assert guest.get("/api/v1/table").status_code == 200
    set_ctx(alpha.tenant_id, alpha.owner_id)
    events = all_rows("SELECT event_type FROM domain_event WHERE event_type = 'games.table_blocked'")
    assert len(events) == 1
