"""An outlet-scoped, opt-in challenge board. Accept reserves both visit rooms in one swap."""
import secrets

from api.db import all_rows
from api.errors import DomainError
from api.games import clock, players, service
from api.games.content import quiz
from api.games.engines import duel
from api.games.store import get_store

CHALLENGE_SECONDS = 180
LOBBY_TTL = 240
MAX_CHALLENGES = 40


def _key(room):
    return f"g:lobby:{room.tenant_id}:{room.outlet_id}"


def _board(doc, generation, now):
    if not doc or doc["generation"] != generation:
        return {}
    return {key: row for key, row in doc["challenges"].items() if row["expires_at"] > now}


def _version(doc):
    return doc["v"] if doc else None


def _document(previous, generation, challenges):
    return {"v": (_version(previous) or 0) + 1, "generation": generation, "challenges": challenges}


def _active(store, room, doc, now):
    match = store.get(service._match_key(doc["match_id"])) if doc.get("match_id") else None
    return bool(match and match["status"] != "ENDED" and service._current(store, room, match["match_id"], now)["status"] != "ENDED")


def _present(doc, now):
    return max(1, min(duel.MAX_PLAYERS, sum(value >= now - 20 for value in doc.get("duel_seen", {}).values())))


def _touch(store, room, now):
    for _ in range(service.ATTEMPTS):
        doc = service._enter(room, store)
        me = service._me(doc, room)["id"]
        if now - doc.get("duel_seen", {}).get(me, -100) < 5:
            return doc
        new = {**doc, "v": doc["v"] + 1, "duel_seen": {**doc.get("duel_seen", {}), me: now}}
        if store.cas(room.key, doc["v"], new, service.ROOM_SECONDS):
            return new
    raise service._busy()


def _valid_visits(room, ids):
    if not ids:
        return set()
    return {str(row["id"]) for row in all_rows("""
        SELECT id FROM dining_visit WHERE tenant_id = %s AND outlet_id = %s AND id = ANY(%s::uuid[])
          AND status IN ('OPEN','CHECKOUT')
        """, [room.tenant_id, room.outlet_id, list(ids)])}


def _public(challenge):
    return {key: challenge[key] for key in ("id", "team_name", "players", "expires_at")}


def read(room, generation, *, available=True):
    store, now = get_store(), clock.now()
    doc = _touch(store, room, now)
    challenges = _board(store.get(_key(room)), generation, now)
    mine = next((row for row in challenges.values() if row["visit_id"] == room.visit_id), None)
    others = []
    if available and not _active(store, room, doc, now):
        hidden = set(doc.get("duel_hidden", ()))
        candidates = [row for row in challenges.values()
                      if row["visit_id"] != room.visit_id and row["visit_id"] not in hidden]
        active_visits = _valid_visits(room, {row["visit_id"] for row in candidates})
        for row in candidates:
            other = service.Room(room.tenant_id, room.outlet_id, row["visit_id"])
            other_doc = store.get(other.key)
            if row["visit_id"] in active_visits and other_doc and not other_doc.get("blocked") and not _active(store, other, other_doc, now):
                others.append(_public(row))
    return {"enabled": True, "challenge": _public(mine) if mine else None, "challenges": others}


def _change_board(room, generation, create):
    store, now = get_store(), clock.now()
    for _ in range(service.ATTEMPTS):
        doc = _touch(store, room, now)
        previous = store.get(_key(room))
        challenges = _board(previous, generation, now)
        mine = next((row for row in challenges.values() if row["visit_id"] == room.visit_id), None)
        if create:
            if _active(store, room, doc, now):
                raise DomainError("TABLE_IN_MATCH", "Your table already has a game going.", 409)
            if mine:
                return _public(mine)
            if len(challenges) >= MAX_CHALLENGES:
                raise service._busy()
            label = doc.get("duel_name") or f"Team {players.generate({players.key(row['team_name'][5:]) for row in challenges.values()})}"
            mine = {"id": secrets.token_urlsafe(16), "visit_id": room.visit_id, "team_name": label,
                    "players": _present(doc, now), "expires_at": now + CHALLENGE_SECONDS}
            challenges[mine["id"]] = mine
        else:
            if not mine:
                return None
            del challenges[mine["id"]]
        changes = [(_key(room), _version(previous), _document(previous, generation, challenges), LOBBY_TTL),
                   (room.key, doc["v"], {**doc, "v": doc["v"] + 1, "duel_name": mine["team_name"]}, service.ROOM_SECONDS)]
        if store.swap(changes):
            store.publish(room.lobby_channel, {"t": "lobby"})
            return _public(mine) if create else None
    raise service._busy()


def create(room, generation):
    return _change_board(room, generation, True)


def cancel(room, generation):
    _change_board(room, generation, False)


def _gone():
    return DomainError("CHALLENGE_GONE", "This challenge is no longer available.", 409)


def hide(room, generation, challenge_id):
    store, now = get_store(), clock.now()
    for _ in range(service.ATTEMPTS):
        challenge = _board(store.get(_key(room)), generation, now).get(challenge_id)
        if not challenge or challenge["visit_id"] == room.visit_id:
            raise _gone()
        doc = service._enter(room, store)
        hidden = list(doc.get("duel_hidden", ()))
        if challenge["visit_id"] in hidden:
            return
        new = {**doc, "v": doc["v"] + 1, "duel_hidden": [*hidden[-199:], challenge["visit_id"]]}
        if store.cas(room.key, doc["v"], new, service.ROOM_SECONDS):
            return
    raise service._busy()


def accept(room, generation, challenge_id):
    store = get_store()
    for _ in range(service.ATTEMPTS):
        now = clock.now()
        previous = store.get(_key(room))
        challenges = _board(previous, generation, now)
        challenge = challenges.get(challenge_id)
        if not challenge or challenge["visit_id"] == room.visit_id:
            raise _gone()
        host = service.Room(room.tenant_id, room.outlet_id, challenge["visit_id"])
        host_doc = store.get(host.key)
        guest_doc = _touch(store, room, now)
        if not host_doc or host_doc.get("blocked") or host.visit_id in guest_doc.get("duel_hidden", ()):
            raise _gone()
        if _active(store, room, guest_doc, now):
            raise DomainError("TABLE_IN_MATCH", "Your table already has a game going.", 409)
        if (_active(store, host, host_doc, now) or not _valid_visits(room, {host.visit_id})):
            raise _gone()
        pair = {room.visit_id, host.visit_id}
        remaining = {key: row for key, row in challenges.items() if row["visit_id"] not in pair}
        live = store.get(room.live_key)
        matches = {key: at for key, at in (live["matches"] if live else {}).items()
                   if now - at < service.rules.MAX_SECONDS + 300}
        if len(matches) >= service.OUTLET_MAX_MATCHES:
            raise service._busy()
        match_id = secrets.token_urlsafe(16)
        match = _new_match(match_id, host, host_doc, room, guest_doc, challenge, now)
        changes = [(_key(room), _version(previous), _document(previous, generation, remaining), LOBBY_TTL),
                   (room.live_key, _version(live), {"v": (_version(live) or 0) + 1, "matches": {**matches, match_id: now}},
                    service.MATCH_SECONDS * 2),
                   (service._match_key(match_id), None, match, service.MATCH_SECONDS),
                   *[(each.key, doc["v"], {**doc, "v": doc["v"] + 1, "match_id": match_id, "duel_match": True}, service.ROOM_SECONDS)
                     for each, doc in ((host, host_doc), (room, guest_doc))]]
        if store.swap(changes):
            for each in (host, room):
                store.publish(each.channel, {"t": "table"})
            store.publish(room.lobby_channel, {"t": "lobby"})
            return service._view(match, room, service._me(guest_doc, room)["id"], service._nicknames(guest_doc), now)
    raise service._busy()


def _new_match(match_id, host, host_doc, room, guest_doc, challenge, now):
    seed = secrets.token_hex(16)
    questions = quiz.pick(set(host_doc.get("quiz_seen", ())) | set(guest_doc.get("quiz_seen", ())), seed, duel.MAX_ROUNDS)
    return {**service.rules.new(match_id, "QUIZ_DUEL", host.ref, None, now),
            "v": 1, "mode": "VERSUS", "rooms": [host.visit_id, room.visit_id], "players": [],
            "ready": {"A": [], "B": []}, "expected": {"A": _present(host_doc, now), "B": _present(guest_doc, now)},
            "team_names": {"A": challenge["team_name"], "B": f"Team {players.generate({players.key(challenge['team_name'][5:])})}"},
            "seed": seed, "quiz_questions": [question.for_engine() for question in questions]}
