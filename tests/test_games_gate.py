"""config.gate: who may play, and which room they are given. Always from the access, never a request."""
import pytest
from django.test import Client

from api import staff, visits
from api.errors import DomainError
from api.games import config, service
from api.games.store import get_store
from tests.factory import access_of, enable_games, make_table, scan, scan_and_order, set_ctx, set_gate

BILL = {"external_bill_ref": "B-1", "external_total_paise": 59800, "payment_method_label": "cash"}


def refusal(access):
    with pytest.raises(DomainError) as caught:
        config.gate(access)
    return caught.value.status, caught.value.code, (caught.value.details or {}).get("reason")


def seated(restaurant, qr_raw=None, key="order-key-one"):
    """A phone at a table with an OPEN visit. Returns (client, order)."""
    client = Client()
    return client, scan_and_order(client, restaurant, key=key, qr_raw=qr_raw)


def test_the_room_is_the_callers_own_visit(alpha, game_clock):
    enable_games(alpha)
    first, order = seated(alpha)
    second = Client()
    scan(second, alpha)                                   # the same table, has only scanned
    table_two, qr_two = make_table(alpha, "T2")
    other, other_order = seated(alpha, qr_two, key="order-key-two")
    room, found = config.gate(access_of(first, alpha))
    assert (room.tenant_id, room.outlet_id, room.visit_id) == (str(alpha.tenant_id), str(alpha.outlet_id), order["visit_id"])
    assert room.access_id == str(access_of(first, alpha)["id"]) and found["enabled"] is True
    assert config.gate(access_of(second, alpha))[0].key == room.key        # the table's visit, without having ordered
    assert config.gate(access_of(second, alpha))[0].access_id != room.access_id
    elsewhere = config.gate(access_of(other, alpha))[0]
    assert elsewhere.visit_id == other_order["visit_id"] and elsewhere.key != room.key and elsewhere.channel != room.channel


def test_only_a_confirmed_visit_plays(alpha, game_clock):
    enable_games(alpha)
    scanned = Client()
    scan(scanned, alpha)
    assert refusal(access_of(scanned, alpha)) == (409, "GAMES_OFF", "NO_VISIT")          # nobody has ordered
    set_gate(alpha, "ACCEPT_FIRST_ORDER")
    guest, order = seated(alpha)
    assert order["held"] is True
    assert refusal(access_of(guest, alpha)) == (409, "GAMES_OFF", "NO_VISIT")            # PENDING: not confirmed
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visits.accept_visit(order["visit_id"], alpha.owner_id)
    assert config.gate(access_of(guest, alpha))[0].visit_id == order["visit_id"]
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    assert config.gate(access_of(guest, alpha))[0].visit_id == order["visit_id"]         # CHECKOUT still plays


def test_a_phone_of_a_previous_visit_is_never_given_the_new_visits_room(alpha, game_clock):
    enable_games(alpha)
    old, order = seated(alpha)
    old_access = access_of(old, alpha)
    old_room = config.gate(old_access)[0]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], alpha.owner_id, state, 2, revision, None)
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    staff.complete_billing(order["visit_id"], alpha.owner_id, BILL)
    new, new_order = seated(alpha, key="order-key-two")
    new_room = config.gate(access_of(new, alpha))[0]
    assert new_room.visit_id == new_order["visit_id"] != old_room.visit_id and new_room.key != old_room.key
    # guest_route refuses the old phone with 401 (its access is revoked). Even were its row handed
    # to the gate, the generation it scanned no longer matches the table's visit.
    stale = access_of(old, alpha)
    assert stale["revoked_at"] is not None
    assert refusal(stale) == (409, "GAMES_OFF", "NO_VISIT")
    assert refusal(old_access) == (409, "GAMES_OFF", "NO_VISIT")


def test_a_party_moved_to_another_table_keeps_its_room(alpha, game_clock):
    enable_games(alpha)
    guest, order = seated(alpha)
    before = config.gate(access_of(guest, alpha))[0]
    table_two, _ = make_table(alpha, "T2")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    visits.move_visit(order["visit_id"], alpha.owner_id, table_two)
    assert config.gate(access_of(guest, alpha))[0] == before


def test_each_switch_refuses_and_ends_the_tables_match(alpha, game_clock, settings):
    guest, order = seated(alpha)
    access = access_of(guest, alpha)
    assert refusal(access) == (409, "GAMES_OFF", "DISABLED")             # off by default
    enable_games(alpha)
    room = config.gate(access)[0]
    for change, reason in (({"enabled": False}, "DISABLED"),
                           ({"paused_until": "2099-01-01T00:00:00Z"}, "PAUSED"),
                           ({"quiet_hours": [{"days": [1, 2, 3, 4, 5, 6, 7], "from": "00:00", "to": "23:59"}]}, "QUIET_HOURS")):
        enable_games(alpha, paused_until=None, quiet_hours=[])
        match_id = service.create(room, "PAIRS", ["PAIRS"])["match_id"]
        service.start(room, match_id)
        enable_games(alpha, **{"enabled": True, **change})
        assert refusal(access) == (409, "GAMES_OFF", reason)
        ended = get_store().get(f"g:match:{match_id}")
        assert (ended["status"], ended["end_reason"]) == ("ENDED", "SWITCHED_OFF"), reason
    enable_games(alpha, paused_until=None, quiet_hours=[])
    assert config.gate(access)[0] == room
    settings.GAMES_ENABLED = False
    assert refusal(access) == (404, "NOT_FOUND", None)
