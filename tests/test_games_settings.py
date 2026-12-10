"""Games are off until switched on: the deployment switch, the outlet's switches, quiet hours."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api.db import all_rows, execute, one
from api.games import config
from tests.factory import (enable_games, event_types, member, patch, scan_and_order, set_ctx,
                           sibling_outlet, staff_client)

FRIDAY_EVENING = [{"days": [5], "from": "19:30", "to": "22:30"}]


def games_url(restaurant):
    return f"/api/v1/staff/outlets/{restaurant.outlet_id}/games"


def public(restaurant):
    return Client().get(f"/api/v1/outlets/{restaurant.outlet_id}/config").json()["games"]


def at(text, zone="Asia/Kolkata"):
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone)).timestamp()


def settings_row(restaurant):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return one("SELECT * FROM outlet_games_settings WHERE outlet_id = %s", [restaurant.outlet_id])


def test_every_outlet_has_a_settings_row_with_everything_off(alpha):
    second = sibling_outlet(alpha)
    for restaurant in (alpha, second):
        row = settings_row(restaurant)
        assert (row["enabled"], row["versus_enabled"], row["quiet_hours"], row["paused_until"]) == (False, False, [], None)
        assert row["games"] == ["PAIRS", "QUICK_QUIZ", "QUIZ_DUEL", "FOUR_IN_A_ROW"]
        assert public(restaurant) == {"enabled": False, "versus": False}


def test_a_manager_switches_games_on_and_the_public_config_follows(alpha):
    owner = staff_client(alpha.owner_email)
    before = owner.get(games_url(alpha)).json()
    assert before["settings"]["enabled"] is False and before["available"] == {"enabled": False, "reason": "DISABLED"}
    changed = patch(owner, games_url(alpha) + "/settings", {"enabled": True})
    assert changed.status_code == 200, changed.content
    assert changed.json()["settings"]["enabled"] is True and changed.json()["settings"]["version"] == 2
    assert changed.json()["available"] == {"enabled": True, "reason": None}
    assert public(alpha) == {"enabled": True, "versus": False}
    set_ctx(alpha.tenant_id, alpha.owner_id)
    audit = one("SELECT before_state, after_state, actor_id FROM audit_event WHERE action = 'games_settings.updated'")
    assert (audit["before_state"]["enabled"], audit["after_state"]["enabled"], audit["actor_id"]) == (False, True, alpha.owner_id)
    assert event_types(alpha)[-1] == "outlet.games_settings_updated"
    assert settings_row(alpha)["updated_by_id"] == alpha.owner_id
    # ...and off again, at once: the cached settings are dropped by the change.
    assert patch(owner, games_url(alpha) + "/settings", {"enabled": False}).status_code == 200
    assert public(alpha) == {"enabled": False, "versus": False}


def test_the_deployment_switch_overrides_the_outlet(alpha, settings):
    enable_games(alpha, versus_enabled=True)
    assert public(alpha) == {"enabled": True, "versus": True}
    settings.GAMES_ENABLED = False
    assert public(alpha) == {"enabled": False, "versus": False}
    owner = staff_client(alpha.owner_email)
    for response in (owner.get(games_url(alpha)), patch(owner, games_url(alpha) + "/settings", {"enabled": False})):
        assert (response.status_code, response.json()["code"]) == (404, "NOT_FOUND")
    assert settings_row(alpha)["enabled"] is True


def test_versus_needs_games_and_goes_off_with_them(alpha):
    owner = staff_client(alpha.owner_email)
    refused = patch(owner, games_url(alpha) + "/settings", {"versus_enabled": True})
    assert (refused.status_code, refused.json()["code"]) == (422, "VERSUS_NEEDS_GAMES")
    assert patch(owner, games_url(alpha) + "/settings", {"enabled": True, "versus_enabled": True}).status_code == 200
    assert public(alpha) == {"enabled": True, "versus": True}
    off = patch(owner, games_url(alpha) + "/settings", {"enabled": False}).json()["settings"]
    assert (off["enabled"], off["versus_enabled"]) == (False, False)
    # The database refuses the combination too.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("UPDATE outlet_games_settings SET versus_enabled = true WHERE outlet_id = %s", [alpha.outlet_id])


def test_pause_and_quiet_hours_switch_games_off_for_their_time(alpha, monkeypatch):
    owner = staff_client(alpha.owner_email)
    saved = patch(owner, games_url(alpha) + "/settings",
                  {"enabled": True, "quiet_hours": [{"days": [5, 5, 6], "from": "19:30", "to": "22:30"}],
                   "games": ["QUICK_QUIZ", "PAIRS"]})
    assert saved.status_code == 200, saved.content
    assert saved.json()["settings"]["quiet_hours"] == [{"days": [5, 6], "from": "19:30", "to": "22:30"}]
    assert saved.json()["settings"]["games"] == ["PAIRS", "QUICK_QUIZ"]
    # 2026-12-04 is a Friday. The outlet is in Asia/Kolkata.
    for moment, expected in (("2026-12-04T19:29", (True, None)), ("2026-12-04T19:30", (False, "QUIET_HOURS")),
                             ("2026-12-04T22:29", (False, "QUIET_HOURS")), ("2026-12-04T22:30", (True, None)),
                             ("2026-12-03T20:00", (True, None))):
        assert config.state(alpha.outlet_id, at(moment))[:2] == expected, moment
    monkeypatch.setattr("api.games.clock.now", lambda: at("2026-12-05T20:00"))
    assert public(alpha) == {"enabled": False, "versus": False}
    assert owner.get(games_url(alpha)).json()["available"] == {"enabled": False, "reason": "QUIET_HOURS"}
    monkeypatch.undo()

    paused = patch(owner, games_url(alpha) + "/settings", {"quiet_hours": [], "pause_minutes": 30}).json()
    assert paused["available"] == {"enabled": False, "reason": "PAUSED"} and paused["settings"]["paused_until"]
    assert public(alpha)["enabled"] is False
    resumed = patch(owner, games_url(alpha) + "/settings", {"pause_minutes": 0}).json()
    assert resumed["available"] == {"enabled": True, "reason": None} and resumed["settings"]["paused_until"] is None


def test_a_quiet_window_can_run_past_midnight_and_follows_the_local_day():
    late = [{"days": [6], "from": "22:00", "to": "01:00"}]  # Saturday night into Sunday
    zone = ZoneInfo("Asia/Kolkata")
    def quiet(text):
        return config.in_quiet_hours(late, datetime.fromisoformat(text).replace(tzinfo=zone))
    assert [quiet("2026-12-05T21:59"), quiet("2026-12-05T22:00"), quiet("2026-12-06T00:59"),
            quiet("2026-12-06T01:00"), quiet("2026-12-06T22:30"), quiet("2026-12-05T00:30")] == \
           [False, True, True, False, False, False]
    assert config.in_quiet_hours([], datetime(2026, 12, 5, 12, 0, tzinfo=zone)) is False


@pytest.mark.parametrize("quiet_hours", [
    [{"days": [], "from": "10:00", "to": "11:00"}],
    [{"days": [0], "from": "10:00", "to": "11:00"}],
    [{"days": [8], "from": "10:00", "to": "11:00"}],
    [{"days": [1], "from": "25:00", "to": "11:00"}],
    [{"days": [1], "from": "10:00", "to": "10:00"}],
    [{"days": [1], "from": "10am", "to": "11:00"}],
    [{"days": [1], "to": "11:00"}],
    [{"days": [1], "from": "10:00", "to": "11:00"}] * 7,
    "19:30-22:30",
])
def test_quiet_hours_are_validated(alpha, quiet_hours):
    owner = staff_client(alpha.owner_email)
    assert patch(owner, games_url(alpha) + "/settings", {"quiet_hours": quiet_hours}).status_code == 400
    assert settings_row(alpha)["version"] == 1


def test_other_inputs_are_validated_and_a_stale_version_is_refused(alpha):
    owner = staff_client(alpha.owner_email)
    for body in ({"games": ["CHESS"]}, {"pause_minutes": 45}, {"enabled": "perhaps"}):
        assert patch(owner, games_url(alpha) + "/settings", body).status_code == 400, body
    assert patch(owner, games_url(alpha) + "/settings", {"enabled": True, "expected_version": 1}).status_code == 200
    stale = patch(owner, games_url(alpha) + "/settings", {"enabled": False, "expected_version": 1})
    assert (stale.status_code, stale.json()["code"]) == (409, "REVISION_CONFLICT")
    assert settings_row(alpha)["enabled"] is True


def test_only_this_outlets_managers_reach_the_settings(alpha, beta):
    second = sibling_outlet(alpha)
    _, waiter = member(alpha, "WAITER", "ravi")
    _, kitchen = member(alpha, "KITCHEN", "kiran")
    _, cashier = member(alpha, "CASHIER", "chitra")
    _, elsewhere = member(second, "MANAGER", "meena")   # manager of the sibling outlet only
    _, manager = member(alpha, "MANAGER", "mohan")
    stranger = staff_client(beta.owner_email)
    anonymous = Client()
    assert waiter.get(games_url(alpha)).json() == {"live_count": 0}
    assert patch(waiter, games_url(alpha) + "/settings", {"enabled": True}).status_code == 403
    for client, status in ((kitchen, 403), (cashier, 403), (elsewhere, 403), (stranger, 403),
                           (anonymous, 401)):
        assert client.get(games_url(alpha)).status_code == status
        assert patch(client, games_url(alpha) + "/settings", {"enabled": True}).status_code == status
    assert settings_row(alpha)["version"] == 1 and public(alpha)["enabled"] is False
    assert "outlet.games_settings_updated" not in event_types(alpha)
    assert patch(manager, games_url(alpha) + "/settings", {"enabled": True}).status_code == 200
    # One outlet's switch is not the other's.
    assert public(alpha)["enabled"] is True and public(second)["enabled"] is False
    assert elsewhere.get(games_url(second)).status_code == 200


def test_changes_to_the_settings_are_rate_limited_per_person(alpha, frozen_limit_clock):
    owner = staff_client(alpha.owner_email)
    for _ in range(30):
        assert patch(owner, games_url(alpha) + "/settings", {"pause_minutes": 0}).status_code == 200
    assert patch(owner, games_url(alpha) + "/settings", {"pause_minutes": 0}).status_code == 429


def test_a_guest_context_cannot_change_a_switch_and_nobody_deletes_one(alpha, beta):
    scan_and_order(Client(), alpha)
    set_ctx(alpha.tenant_id)   # what a guest request runs under
    assert one("SELECT enabled FROM outlet_games_settings WHERE outlet_id = %s", [alpha.outlet_id]) == {"enabled": False}
    assert execute("UPDATE outlet_games_settings SET enabled = true WHERE outlet_id = %s", [alpha.outlet_id]) == 0
    assert one("SELECT count(*) AS n FROM outlet_games_settings")["n"] == 1   # never another tenant's
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert execute("UPDATE outlet_games_settings SET enabled = true WHERE outlet_id = %s", [beta.outlet_id]) == 0
    privileges = {name: one("SELECT has_table_privilege(current_user, 'outlet_games_settings', %s) AS ok", [name])["ok"]
                  for name in ("SELECT", "INSERT", "UPDATE", "DELETE")}
    assert privileges == {"SELECT": True, "INSERT": True, "UPDATE": True, "DELETE": False}
    assert settings_row(alpha)["enabled"] is False


def test_finished_matches_are_insert_only(alpha):
    privileges = {name: one("SELECT has_table_privilege(current_user, 'game_match', %s) AS ok", [name])["ok"]
                  for name in ("SELECT", "INSERT", "UPDATE", "DELETE")}
    assert privileges == {"SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": False}
    columns = {row["column_name"] for row in all_rows(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'game_match'")}
    # Counts and times only: no nickname, no score per player, no move.
    assert columns == {"id", "tenant_id", "outlet_id", "game", "mode", "table_id", "visit_id", "opponent_table_id",
                       "opponent_visit_id", "players", "opponent_players", "started_at", "ended_at", "end_reason",
                       "ended_by_id", "outcome"}
