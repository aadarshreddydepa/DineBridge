"""A match of any game: its lobby, its start, its moves, its end, and what a player may see.

Pure, like the engines: every function takes the match and the time and returns a match, the same
object when nothing changed. Nothing here stores anything or raises a version: api/games/service.py
does both, once per stored change.
"""
from api.games.engines import pairs

ENGINES = {"PAIRS": pairs}
CATALOGUE = {"PAIRS": {"min": pairs.MIN_PLAYERS, "max": pairs.MAX_PLAYERS}}
LOBBY_SECONDS = 180      # a match nobody starts
IDLE_SECONDS = 300       # a match nobody touches
MAX_SECONDS = 1200       # any match
# What every engine's view has in common; the rest of an engine's view is the game's own fields.
_COMMON = ("deadline_at", "scores", "away", "order", "over", "outcome")


class Refused(Exception):
    """The match does not allow this now. Nothing has changed."""

    def __init__(self, code, message, status=409, why=None):
        super().__init__(message)
        self.code, self.message, self.status, self.why = code, message, status, why


def new(match_id, game, room, creator, now):
    """A match in LOBBY with its creator in it. room: {"tenant_id", "outlet_id", "visit_id"}."""
    if game not in ENGINES:
        raise Refused("ILLEGAL_MOVE", "That game is not offered here.", 422)
    return {"v": 0, "match_id": match_id, "game": game, "mode": "TABLE", "status": "LOBBY",
            "tenant_id": room["tenant_id"], "outlet_id": room["outlet_id"], "rooms": [room["visit_id"]],
            "players": [creator], "created_at": now, "changed_at": now, "started_at": None,
            "ended_at": None, "end_reason": None, "state": None}


def end(match, reason, now):
    if match["status"] == "ENDED":
        return match
    return {**match, "status": "ENDED", "end_reason": reason, "ended_at": now}


def _after(match, state, now):
    """The match with a new engine state, ended if the game is over."""
    changed = {**match, "state": state}
    return end(changed, state["outcome"]["reason"], now) if state["over"] else changed


def _open(match):
    if match["status"] == "ENDED":
        raise Refused("MATCH_ENDED", "That game has ended.")


def join(match, player, now):
    _open(match)
    if player in match["players"]:
        return match
    if match["status"] != "LOBBY":
        raise Refused("ILLEGAL_MOVE", "This game has already started.", 422, "STARTED")
    if len(match["players"]) >= CATALOGUE[match["game"]]["max"]:
        raise Refused("MATCH_FULL", "This game is full.")
    return {**match, "players": [*match["players"], player], "changed_at": now}


def leave(match, player, now):
    if match["status"] == "ENDED" or player not in match["players"]:
        return match
    remaining = [each for each in match["players"] if each != player]
    changed = {**match, "players": remaining, "changed_at": now}
    if match["status"] == "LOBBY":
        return changed if remaining else end(changed, "ABANDONED", now)
    return _after(changed, ENGINES[match["game"]].drop(match["state"], player, now), now)


def start(match, player, now, seed):
    _open(match)
    if player not in match["players"]:
        raise Refused("NOT_IN_MATCH", "Join the game first.", 403)
    if match["status"] != "LOBBY":
        return match
    if len(match["players"]) < CATALOGUE[match["game"]]["min"]:
        raise Refused("ILLEGAL_MOVE", "More players are needed to start.", 422, "TOO_FEW")
    state = ENGINES[match["game"]].new_game(match["players"], seed, now)
    return {**match, "status": "PLAYING", "state": state, "started_at": now, "changed_at": now}


def move(match, player, move, now):
    _open(match)
    if player not in match["players"]:
        raise Refused("NOT_IN_MATCH", "You are not in this game.", 403)
    if match["status"] != "PLAYING":
        raise Refused("ILLEGAL_MOVE", "The game has not started.", 422, "NOT_PLAYING")
    engine = ENGINES[match["game"]]
    try:
        state = engine.apply(match["state"], player, move, now)
    except engine.IllegalMove as illegal:
        raise Refused("ILLEGAL_MOVE", "That move is not allowed.", 422, illegal.why) from illegal
    return _after({**match, "changed_at": now}, state, now)


def back(match, player, now):
    """A player marked away is here again (they sent a request)."""
    if match["status"] != "PLAYING" or player not in match["players"]:
        return match
    state = ENGINES[match["game"]].back(match["state"], player, now)
    return match if state is match["state"] else {**match, "state": state}


def settle(match, now):
    """Apply whatever time has caused: expiry of the match, then the engine's own timers."""
    if match["status"] == "ENDED":
        return match
    if (now - match["created_at"] >= MAX_SECONDS or now - match["changed_at"] >= IDLE_SECONDS
            or (match["status"] == "LOBBY" and now - match["created_at"] >= LOBBY_SECONDS)):
        return end(match, "EXPIRED", now)
    if match["status"] != "PLAYING":
        return match
    state = ENGINES[match["game"]].advance(match["state"], now)
    return match if state is match["state"] else _after(match, state, now)


def view(match, player, nicknames, now):
    """What `player` may see of the match. Built from the engine's view_for, the single place
    hidden information is removed, and from nothing else of the state."""
    game = ENGINES[match["game"]].view_for(match["state"], player) if match["state"] is not None else {}
    scores, away = game.get("scores", {}), game.get("away", [])
    shown = {
        "match_id": match["match_id"], "game": match["game"], "mode": match["mode"], "status": match["status"],
        "seq": match["v"], "server_now": now,
        "deadline_at": (match["created_at"] + LOBBY_SECONDS if match["status"] == "LOBBY"
                        else game.get("deadline_at") if match["status"] == "PLAYING" else None),
        "players": [{"player_id": each, "nickname": nicknames.get(each, "Player"), "score": scores.get(each, 0),
                     "away": each in away} for each in match["players"]],
        "you": {"player_id": player, "joined": player in match["players"]},
        "limits": CATALOGUE[match["game"]],
    }
    if match["status"] == "ENDED":
        outcome = game.get("outcome") or {}
        shown["result"] = {"reason": match["end_reason"], "winners": outcome.get("winners", []),
                           "scores": {each: scores.get(each, 0) for each in match["players"]},
                           "turns": game.get("turns", 0)}
    shown.update({name: value for name, value in game.items() if name not in _COMMON})
    return shown
