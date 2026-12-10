"""Rooms, players and matches: the store I/O around the pure rules of api/games/match.py.

A table's room belongs to one visit. Its key holds the tenant, outlet and visit ID, all taken from
the authenticated access (api/games/config.py::gate), never from a request. A request names only a
match ID, and every function here checks that the caller's room is one of the match's.

Every write is a compare-and-set. A move is never retried: the loser of a race gets STALE_SEQ and
the current view. Finished matches are recorded separately from ordering.
"""
import secrets
from dataclasses import dataclass

from api.errors import DomainError
from api.games import clock, history, players
from api.games import match as rules
from api.games.content import quiz
from api.games.store import get_store

ROOM_SECONDS = 12 * 60 * 60     # the longest a browser access lives
MATCH_SECONDS = 30 * 60
ROOM_MAX_PLAYERS = 12
OUTLET_MAX_MATCHES = 40
REACTIONS = ("clap", "laugh", "wow", "party", "thumbs")
ATTEMPTS = 8


@dataclass(frozen=True)
class Room:
    """Who the caller is for games. Built only by config.gate, from the access and its visit."""
    tenant_id: str
    outlet_id: str
    visit_id: str
    access_id: str = ""

    @property
    def key(self):
        return f"g:room:{self.tenant_id}:{self.outlet_id}:{self.visit_id}"

    @property
    def channel(self):
        return f"gt:{self.tenant_id}:{self.outlet_id}:{self.visit_id}"

    @property
    def live_key(self):
        return f"g:live:{self.tenant_id}:{self.outlet_id}"

    @property
    def lobby_channel(self):
        return f"gl:{self.tenant_id}:{self.outlet_id}"

    @property
    def ref(self):
        return {"tenant_id": self.tenant_id, "outlet_id": self.outlet_id, "visit_id": self.visit_id}


def _match_key(match_id):
    return f"g:match:{match_id}"


def _busy(message="Games are busy. Try again in a few minutes."):
    return DomainError("GAMES_BUSY", message, 409)


# ---- the room and its players ----

def _enter(room, store):
    """The room's document, with the caller in it as a player (created with a generated nickname
    the first time)."""
    for _ in range(ATTEMPTS):
        doc = store.get(room.key)
        if doc and doc.get("blocked"):
            raise DomainError("GAMES_OFF", "Games are not available at this table.", 409, {"reason": "TABLE_BLOCKED"})
        if doc is not None and room.access_id in doc["players"]:
            return doc
        new = {"v": 1, "players": {}, "match_id": None} if doc is None else \
              {**doc, "v": doc["v"] + 1, "players": dict(doc["players"])}
        if len(new["players"]) >= ROOM_MAX_PLAYERS:
            raise _busy("This table already has as many players as games allow.")
        taken = {players.key(each["name"]) for each in new["players"].values()}
        new["players"][room.access_id] = {"id": players.new_player_id(), "name": players.generate(taken)}
        if store.cas(room.key, None if doc is None else doc["v"], new, ROOM_SECONDS, (room.channel, {"t": "table"})):
            return new
    raise _busy()


def _nicknames(doc):
    return {each["id"]: each["name"] for each in doc["players"].values()}


def _me(doc, room):
    return doc["players"][room.access_id]


def _rename(room, choose):
    """Give the caller the nickname choose(taken keys) returns."""
    store = get_store()
    for _ in range(ATTEMPTS):
        doc = _enter(room, store)
        taken = {players.key(each["name"]) for access, each in doc["players"].items() if access != room.access_id}
        me = {**_me(doc, room), "name": choose(taken)}
        new = {**doc, "v": doc["v"] + 1, "players": {**doc["players"], room.access_id: me}}
        if store.cas(room.key, doc["v"], new, ROOM_SECONDS, (room.channel, {"t": "table"})):
            return {"player_id": me["id"], "nickname": me["name"]}
    raise _busy()


def set_nickname(room, raw):
    """The caller's own choice, if the rules and the filter allow it. A name someone at the table
    already has gets a generated one instead."""
    try:
        name = players.clean(raw)
    except players.Rejected as exc:
        raise DomainError("NICKNAME_REJECTED", "Please pick a different name.", 422) from exc
    return _rename(room, lambda taken: players.generate(taken) if players.key(name) in taken else name)


def suggest_nickname(room):
    return _rename(room, players.generate)


# ---- matches ----

def _signal(old, new):
    if new["status"] == "ENDED" and old["status"] != "ENDED":
        return {"t": "end", "m": new["match_id"], "why": new["end_reason"]}
    return {"t": "match", "m": new["match_id"], "seq": new["v"]}


def _save(store, room, old, new, *, notify=True):
    """Store `new` in place of `old` (one version on). Returns what was stored, or None when
    another request got there first."""
    new = {**new, "v": old["v"] + 1}
    signal = _signal(old, new)
    if not store.cas(_match_key(new["match_id"]), old["v"], new, MATCH_SECONDS, (room.channel, signal) if notify else None):
        return None
    for visit_id in new["rooms"]:
        if notify and visit_id != room.visit_id:
            store.publish(Room(room.tenant_id, room.outlet_id, visit_id).channel, signal)
    if new["status"] == "ENDED":
        history.record(new)
        _live(store, room, remove=new["match_id"])
        # The table's summary changed too: it may start another game.
        store.publish(room.channel, {"t": "table"})
    return new


def _fetch(store, room, match_id):
    match = store.get(_match_key(match_id))
    if match is None:
        raise DomainError("MATCH_ENDED", "That game has ended.", 409)
    if match["tenant_id"] != room.tenant_id or match["outlet_id"] != room.outlet_id or room.visit_id not in match["rooms"]:
        raise DomainError("NOT_IN_MATCH", "That game is not at your table.", 403)
    return match


def _current(store, room, match_id, now):
    """The match with everything time has caused applied, and stored if that changed it."""
    for _ in range(ATTEMPTS):
        match = _fetch(store, room, match_id)
        settled = rules.settle(match, now)
        if settled is match:
            return match
        saved = _save(store, room, match, settled)
        if saved is not None:
            return saved
    raise _busy()


def _refuse(refused, view=None):
    details = {"why": refused.why} if refused.why else {}
    if view is not None:
        details["view"] = view
    return DomainError(refused.code, refused.message, refused.status, details or None)


def _side(match, room):
    return ("A" if room.visit_id == match["rooms"][0] else "B") if match["mode"] == "VERSUS" else None


def _view(match, room, player, names, now):
    return rules.view(match, player, names, now, _side(match, room))


def _live(store, room, add=None, remove=None):
    """The outlet's list of live matches: the per-outlet cap, and later the staff panel."""
    now = clock.now()
    for _ in range(ATTEMPTS):
        doc = store.get(room.live_key)
        matches = {each: at for each, at in (doc["matches"] if doc else {}).items()
                   if now - at < rules.MAX_SECONDS + 300 and each != remove}
        if add is not None:
            if len(matches) >= OUTLET_MAX_MATCHES:
                raise _busy()
            matches[add] = now
        elif doc is None or len(matches) == len(doc["matches"]):
            return
        new = {"v": (doc["v"] if doc else 0) + 1, "matches": matches}
        if store.cas(room.live_key, doc["v"] if doc else None, new, MATCH_SECONDS * 2):
            return
    if add is not None:
        raise _busy()


def summary(room, offered):
    """GET /games: who is at the table, what can be played, and the table's match if it has one."""
    store, now = get_store(), clock.now()
    doc = _enter(room, store)
    me = _me(doc, room)
    view = None
    if doc["match_id"]:
        try:
            view = _view(_current(store, room, doc["match_id"], now), room, me["id"], _nicknames(doc), now)
        except DomainError as gone:
            if gone.code != "MATCH_ENDED":
                raise
    return {"enabled": True, "server_now": now, "me": {"player_id": me["id"], "nickname": me["name"]},
            "table": {"players": [{"player_id": each["id"], "nickname": each["name"]} for each in doc["players"].values()]},
            "catalogue": [{"game": game, **limits} for game, limits in rules.CATALOGUE.items()
                          if game in offered and game != "QUIZ_DUEL"],
            "match": view, "versus": {"enabled": False, "challenge": None}}


def create(room, game, offered, again=None):
    """A new match in LOBBY with the caller in it. One live match a table, forty an outlet."""
    store, now = get_store(), clock.now()
    if not isinstance(game, str) or game not in rules.CATALOGUE or game not in offered or game == "QUIZ_DUEL":
        raise DomainError("ILLEGAL_MOVE", "That game is not offered here.", 422)
    for _ in range(ATTEMPTS):
        doc = _enter(room, store)
        me = _me(doc, room)
        previous = None
        if again is not None:
            previous = _current(store, room, again, now)
            if previous["status"] != "ENDED" or previous["game"] != game:
                raise DomainError("ILLEGAL_MOVE", "That game cannot be replayed.", 422)
        if doc["match_id"]:
            try:
                if _current(store, room, doc["match_id"], now)["status"] != "ENDED":
                    raise DomainError("TABLE_IN_MATCH", "Your table already has a game going.", 409)
            except DomainError as gone:
                if gone.code != "MATCH_ENDED":
                    raise
        match = {**rules.new(secrets.token_urlsafe(16), game, room.ref, me["id"], now), "v": 1}
        if previous and previous["players"]:
            match["players"] = list(previous["players"])
        updated = {**doc, "v": doc["v"] + 1, "match_id": match["match_id"], "duel_match": False}
        if game == "QUICK_QUIZ":
            seen = set(doc.get("quiz_seen", ()))
            questions = quiz.pick(seen, secrets.token_hex(16))
            selected = {question.id for question in questions}
            if selected & seen:
                seen.clear()
            updated["quiz_seen"] = sorted(seen | selected)
            match["quiz_questions"] = [question.for_engine() for question in questions]
        _live(store, room, add=match["match_id"])
        store.cas(_match_key(match["match_id"]), None, match, MATCH_SECONDS)
        if store.cas(room.key, doc["v"], updated, ROOM_SECONDS,
                     (room.channel, {"t": "table"})):
            return rules.view(match, me["id"], _nicknames(doc), now)
        # Someone at the table changed the room meanwhile (perhaps started a game): look again.
        store.delete(_match_key(match["match_id"]))
        _live(store, room, remove=match["match_id"])
    raise _busy()


def _change(room, match_id, change, *, notify=True):
    """Apply change(match, player_id, now) to the settled match and store it. Join, leave, start
    and tick are retried against a fresh copy when another request got in first."""
    store, now = get_store(), clock.now()
    doc = _enter(room, store)
    me, names = _me(doc, room)["id"], _nicknames(doc)
    for _ in range(ATTEMPTS):
        match = _current(store, room, match_id, now)
        try:
            new = change(match, me, now)
        except rules.Refused as refused:
            raise _refuse(refused, _view(match, room, me, names, now)) from refused
        saved = match if new is match else _save(store, room, match, new, notify=notify or match["mode"] == "TABLE")
        if saved is not None:
            return _view(saved, room, me, names, now)
    raise _busy()


def read(room, match_id):
    """The caller's view. Asking is being here: a player marked away is back."""
    return _change(room, match_id, rules.back, notify=False)


tick = read   # POST …/tick: the client's countdown reached zero; the server's clock decides what happened


def join(room, match_id):
    return _change(room, match_id, lambda match, member, now: rules.join(match, member, now, _side(match, room)))


def leave(room, match_id):
    return _change(room, match_id, rules.leave)


def start(room, match_id):
    # The seed comes from the system's random source and stays in the stored state.
    return _change(room, match_id, lambda match, me, now: rules.start(match, me, now, secrets.token_hex(16)))


def change_pause(room, match_id, seq, action):
    def change(match, player, now):
        if seq != match["v"]:
            raise rules.Refused("STALE_SEQ", "The game has moved on.")
        return action(match, player, now)

    return _change(room, match_id, change)


def _answer_round(match, player, now, seq, choice, round_number):
    state = match["state"]
    if match["game"] not in {"QUICK_QUIZ", "QUIZ_DUEL"} or state is None:
        raise rules.Refused("ILLEGAL_MOVE", "This game does not accept quiz answers.", 422)
    if seq > match["v"] or type(round_number) is not int or round_number != state["round"] + 1:
        raise rules.Refused("STALE_SEQ", "The game has moved on.")
    return rules.move(match, player, {"answer": choice}, now)


def move(room, match_id, seq, move):
    """Board moves use an exact version. Independent quiz answers can share a round."""
    if isinstance(move, dict) and set(move) == {"answer", "round"}:
        return _change(room, match_id, lambda match, me, now: _answer_round(
            match, me, now, seq, move["answer"], move["round"]))
    store, now = get_store(), clock.now()
    doc = _enter(room, store)
    me, names = _me(doc, room)["id"], _nicknames(doc)
    match = _fetch(store, room, match_id)
    if match["game"] in {"QUICK_QUIZ", "QUIZ_DUEL"}:
        raise DomainError("INVALID_REQUEST", "A quiz answer requires the round number.", 400)

    def stale():
        current = _current(store, room, match_id, now)
        return DomainError("STALE_SEQ", "The game has moved on.", 409, {"view": rules.view(current, me, names, now)})

    if match["status"] == "ENDED":
        raise DomainError("MATCH_ENDED", "That game has ended.", 409)
    if seq != match["v"]:
        raise stale()
    settled = rules.settle(match, now)
    try:
        new = rules.move(settled, me, move, now)
    except rules.Refused as refused:
        # What time caused is stored even though the move was refused.
        current = settled if settled is match else (_save(store, room, match, settled) or _current(store, room, match_id, now))
        raise _refuse(refused, rules.view(current, me, names, now)) from refused
    saved = _save(store, room, match, new)
    if saved is None:
        raise stale()
    return rules.view(saved, me, names, now)


def react(room, match_id, emoji):
    """One of five fixed pictures, sent as a code word. Shown and forgotten: nothing is stored."""
    if not isinstance(emoji, str) or emoji not in REACTIONS:
        raise DomainError("INVALID_REQUEST", "Unknown reaction.", 400)
    store = get_store()
    doc = _enter(room, store)
    me = _me(doc, room)["id"]
    match = _fetch(store, room, match_id)
    if me not in match["players"]:
        raise DomainError("NOT_IN_MATCH", "You are not in this game.", 403)
    store.publish(room.channel, {"t": "react", "m": match_id, "p": me, "e": emoji})


def close_room(room, reason, actor_id=None, *, versus_only=False, document=None):
    """End the room's live match, if it has one: the visit closed, or games were switched off."""
    store, now = get_store(), clock.now()
    doc = document if document is not None else store.get(room.key)
    if doc is None or not doc["match_id"]:
        return False
    for _ in range(ATTEMPTS):
        match = store.get(_match_key(doc["match_id"]))
        if match is None or match["status"] == "ENDED" or (versus_only and match["mode"] != "VERSUS"):
            return False
        if _finish_room_match(store, room, match, reason, now, actor_id):
            return True
    return False


def _finish_room_match(store, room, match, reason, now, actor_id):
    ended = rules.end(match, reason, now)
    if actor_id:
        ended["ended_by_id"] = str(actor_id)
    return _save(store, room, match, ended) is not None


def outlet_matches(tenant_id, outlet_id):
    store, now = get_store(), clock.now()
    scope = Room(str(tenant_id), str(outlet_id), "")
    live = store.get(scope.live_key) or {"matches": {}}
    for match_id in live["matches"]:
        match = store.get(_match_key(match_id))
        if not match or match["status"] == "ENDED" or (match["tenant_id"], match["outlet_id"]) != (scope.tenant_id, scope.outlet_id):
            continue
        room = Room(scope.tenant_id, scope.outlet_id, match["rooms"][0])
        current = _current(store, room, match_id, now)
        if current["status"] != "ENDED":
            yield current


def live_players(match):
    store = get_store()
    names = {}
    for visit_id in match["rooms"]:
        doc = store.get(Room(match["tenant_id"], match["outlet_id"], visit_id).key)
        if doc:
            names.update(_nicknames(doc))
    return [names.get(player, "Player") for player in match["players"]]


def end_by_staff(tenant_id, outlet_id, match_id, actor_id):
    scope = Room(str(tenant_id), str(outlet_id), "")
    store, now = get_store(), clock.now()
    live = store.get(scope.live_key) or {"matches": {}}
    if match_id in live["matches"]:
        for _ in range(ATTEMPTS):
            state = store.get(_match_key(match_id))
            if (not state or state["status"] == "ENDED"
                    or (state["tenant_id"], state["outlet_id"]) != (scope.tenant_id, scope.outlet_id)):
                break
            room = Room(scope.tenant_id, scope.outlet_id, state["rooms"][0])
            if _finish_room_match(store, room, state, "STAFF_ENDED", now, actor_id):
                return room.visit_id
        else:
            raise _busy()
    raise DomainError("MATCH_NOT_FOUND", "This outlet has no live game with that ID.", 404)


def is_blocked(room, *, end_versus=False):
    doc = get_store().get(room.key)
    if doc and doc.get("duel_match") and end_versus:
        close_room(room, "SWITCHED_OFF", versus_only=True, document=doc)
    return bool(doc and doc.get("blocked"))


def block_room(room, actor_id):
    store = get_store()
    for _ in range(ATTEMPTS):
        doc = store.get(room.key)
        if doc and doc.get("blocked"):
            close_room(room, "STAFF_ENDED", actor_id)
            return False
        new = {**(doc or {"players": {}, "match_id": None}),
               "v": doc["v"] + 1 if doc else 1, "blocked": True}
        if store.cas(room.key, doc["v"] if doc else None, new, ROOM_SECONDS, (room.channel, {"t": "table"})):
            close_room(room, "STAFF_ENDED", actor_id)
            return True
    raise _busy()
