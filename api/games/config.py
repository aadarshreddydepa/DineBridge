"""Whether games may be played: the deployment switch, the outlet's switches, quiet hours.

The outlet's settings are read through the cache (30 seconds, cleared when a manager changes
them), so a game request does not query them each time.
"""
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.cache import cache

from api import services
from api.db import one
from api.errors import DomainError
from api.games import clock, service
from api.games.store import StoreUnavailable

CACHE_SECONDS = 30
OFF = {"enabled": False, "versus_enabled": False, "games": [], "quiet_hours": [], "paused_until": None,
       "version": 0, "timezone": "UTC"}


def _key(outlet_id):
    return f"games:settings:{outlet_id}"


def load(outlet_id):
    """The outlet's settings and its time zone. The caller has set the tenant context."""
    key = _key(outlet_id)
    try:
        found = cache.get(key)
    except Exception:  # the cache is down: read the row; games themselves will answer 503
        found = None
    if found is None:
        row = one("""SELECT s.enabled, s.versus_enabled, s.games, s.quiet_hours, s.paused_until, s.version,
                            o.timezone
                     FROM outlet_games_settings s JOIN outlet o ON o.id = s.outlet_id
                     WHERE s.outlet_id = %s""", [outlet_id])
        found = dict(OFF) if row is None else {**row, "paused_until": row["paused_until"].timestamp()
                                               if row["paused_until"] else None}
        try:
            cache.set(key, found, CACHE_SECONDS)
        except Exception:
            pass
    return found


def forget(outlet_id):
    cache.delete(_key(outlet_id))


def _minutes(text):
    parsed = time.fromisoformat(text)
    return parsed.hour * 60 + parsed.minute


def in_quiet_hours(windows, local):
    """Whether the local date-time falls in a window. Day 1 is Monday; `from` is included, `to` is
    not; a window whose `to` is not after its `from` runs past midnight and belongs to the day it
    starts on."""
    day, minute = local.isoweekday(), local.hour * 60 + local.minute
    yesterday = 7 if day == 1 else day - 1
    for window in windows:
        start, end = _minutes(window["from"]), _minutes(window["to"])
        if start < end:
            if day in window["days"] and start <= minute < end:
                return True
        elif (day in window["days"] and minute >= start) or (yesterday in window["days"] and minute < end):
            return True
    return False


def state(outlet_id, at=None):
    """(playable, reason, settings): reason is None, DISABLED, PAUSED or QUIET_HOURS."""
    if not settings.GAMES_ENABLED:
        return False, "DISABLED", dict(OFF)
    found = load(outlet_id)
    at = clock.now() if at is None else at
    if not found["enabled"]:
        return False, "DISABLED", found
    if found["paused_until"] and at < found["paused_until"]:
        return False, "PAUSED", found
    try:
        zone = ZoneInfo(found["timezone"])
    except Exception:
        zone = UTC
    if in_quiet_hours(found["quiet_hours"], datetime.fromtimestamp(at, zone)):
        return False, "QUIET_HOURS", found
    return True, None, found


def public(outlet_id):
    """What the public outlet config says about games: whether they can be played right now."""
    playable, _, found = state(outlet_id)
    return {"enabled": playable, "versus": playable and found["versus_enabled"]}


def versus(found):
    return found["versus_enabled"] and "QUIZ_DUEL" in found["games"]


MESSAGES = {
    "NO_VISIT": "Games open once your table has ordered.",
    "DISABLED": "Games are not available here right now.",
    "PAUSED": "Games are taking a short break. Please try again later.",
    "QUIET_HOURS": "Games are resting at this hour. Please try again later.",
    "TABLE_BLOCKED": "Games are not available at this table.",
}


def games_off(reason):
    return DomainError("GAMES_OFF", MESSAGES[reason], 409, {"reason": reason})


def gate(access):
    """Who the caller is for games, or the refusal. Returns (room, settings).

    The room is the caller's own table's current visit: services.guest_visit matches the access's
    table and the visit generation it scanned, so another table's phone, or one from an earlier
    visit, can never be given this room. Only a confirmed visit plays: a PENDING one may be someone
    holding a photograph of the QR code.
    """
    if not settings.GAMES_ENABLED:
        raise DomainError("NOT_FOUND", "Not found.", 404)
    visit = services.guest_visit(access)
    if not visit or visit["status"] not in ("OPEN", "CHECKOUT"):
        raise games_off("NO_VISIT")
    room = service.Room(str(access["tenant_id"]), str(access["outlet_id"]), str(visit["id"]), str(access["id"]))
    playable, reason, found = state(access["outlet_id"])
    if not playable:
        # Switched off: the table's game ends with the first request (or stream check) that notices.
        try:
            service.close_room(room, "SWITCHED_OFF")
        except StoreUnavailable:
            pass
        raise games_off(reason)
    if service.is_blocked(room, end_versus=not versus(found)):
        raise games_off("TABLE_BLOCKED")
    return room, found
