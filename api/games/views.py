"""Guest routes for games. Every one is a guest_route that first passes the games gate, so the
room a request acts on always comes from the caller's own access, never from the request."""
from contextlib import suppress
from functools import partial, wraps

from asgiref.sync import sync_to_async
from django.db import DatabaseError, connection
from rest_framework.response import Response

from api.db import one
from api.errors import DomainError
from api.games import config, lobby, match as rules, service, stream
from api.games.store import StoreUnavailable, get_store
from api.security import limits
from api.security.context import TenantContext
from api.security.policy import guest_route

SWITCHES = ("DISABLED", "PAUSED", "QUIET_HOURS", "TABLE_BLOCKED")


def _unavailable():
    return DomainError("GAMES_UNAVAILABLE", "Games are taking a break. Ordering is not affected.", 503)


def game_route(methods, *, limit=None, stream=False, versus=False):
    """guest_route, then the gate. View signature: view(request, principal, room, offered, **url_kwargs)."""

    def decorate(view):
        @wraps(view)
        def handler(request, principal, **kwargs):
            try:
                room, found = config.gate(principal.access)
                if versus:
                    if not config.versus(found):
                        raise DomainError("NOT_FOUND", "Not found.", 404)
                    return view(request, principal, room, found["version"], **kwargs)
                return view(request, principal, room, found["games"], **kwargs)
            except StoreUnavailable as exc:
                raise _unavailable() from exc

        return guest_route(methods, limit=limit, stream=stream)(handler)

    return decorate


def _body(request, *names):
    """The named fields of a JSON object body, and nothing else."""
    data = request.data
    if not isinstance(data, dict) or not set(data) <= set(names):
        raise DomainError("INVALID_REQUEST", "Unexpected request body.", 400)
    return [data.get(name) for name in names]


@guest_route(["GET"])
def games(request, principal):
    """The Play tab's snapshot. 200 also when games are off for this guest, so the screen can say why."""
    try:
        room, found = config.gate(principal.access)
        result = service.summary(room, found["games"])
        if config.versus(found):
            result["versus"] = lobby.read(room, found["version"], available=not result["match"] or result["match"]["status"] == "ENDED")
        return Response(result)
    except DomainError as off:
        if off.code != "GAMES_OFF":
            raise
        return Response({"enabled": False, "reason": off.details["reason"], "message": off.message})
    except StoreUnavailable as exc:
        raise _unavailable() from exc


@game_route(["PUT"], limit=limits.GAME_NICK)
def me(request, principal, room, offered):
    nickname, suggest = _body(request, "nickname", "suggest")
    if suggest is True and nickname is None:
        return Response(service.suggest_nickname(room))
    if suggest is not None:
        raise DomainError("INVALID_REQUEST", "Unexpected request body.", 400)
    return Response(service.set_nickname(room, nickname))


@game_route(["POST"], limit=limits.GAME_CREATE)
def matches(request, principal, room, offered):
    game, again = _body(request, "game", "again")
    if again is not None and (not isinstance(again, str) or len(again) > 32):
        raise DomainError("INVALID_REQUEST", "Choose a previous game to play again.", 400)
    return Response(service.create(room, game, offered, again), status=201)


@game_route(["GET"], versus=True)
def game_lobby(request, principal, room, generation):
    return Response(lobby.read(room, generation))


@game_route(["POST"], versus=True)
def challenges(request, principal, room, generation):
    (game,) = _body(request, "game")
    if game not in (None, "QUIZ_DUEL"):
        raise DomainError("INVALID_REQUEST", "Choose Quiz Duel for a challenge.", 400)
    limits.GAME_CHALLENGE.hit(room.visit_id)
    return Response(lobby.create(room, generation), status=201)


@game_route(["DELETE"], limit=limits.GAME_MOVE, versus=True)
def cancel_challenge(request, principal, room, generation):
    lobby.cancel(room, generation)
    return Response(status=204)


@game_route(["POST"], limit=limits.GAME_MOVE, versus=True)
def accept_challenge(request, principal, room, generation, challenge_id):
    _body(request)
    return Response(lobby.accept(room, generation, challenge_id), status=201)


@game_route(["POST"], limit=limits.GAME_MOVE, versus=True)
def hide_challenge(request, principal, room, generation, challenge_id):
    _body(request)
    lobby.hide(room, generation, challenge_id)
    return Response(status=204)


@game_route(["GET"])
def match_detail(request, principal, room, offered, match_id):
    return Response(service.read(room, match_id))


def _action(act):
    @game_route(["POST"], limit=limits.GAME_MOVE)
    def view(request, principal, room, offered, match_id):
        _body(request, "seq")   # accepted for symmetry with moves; these four are safe to repeat
        return Response(act(room, match_id))
    return view


match_join = _action(service.join)
match_leave = _action(service.leave)
match_start = _action(service.start)
match_tick = _action(service.tick)


def _pause_action(action):
    @game_route(["POST"], limit=limits.GAME_MOVE)
    def view(request, principal, room, offered, match_id):
        (seq,) = _body(request, "seq")
        if type(seq) is not int or seq < 0:
            raise DomainError("INVALID_REQUEST", "Use the current game version.", 400)
        return Response(service.change_pause(room, match_id, seq, action))
    return view


match_pause = _pause_action(rules.pause)
match_resume = _pause_action(rules.resume)


@game_route(["POST"], limit=limits.GAME_MOVE)
def match_moves(request, principal, room, offered, match_id):
    seq, move = _body(request, "seq", "move")
    if type(seq) is not int or seq < 0:
        raise DomainError("INVALID_REQUEST", "A move names the seq it was made against.", 400)
    return Response(service.move(room, match_id, seq, move))


@game_route(["POST"], limit=limits.GAME_REACT)
def match_reactions(request, principal, room, offered, match_id):
    (emoji,) = _body(request, "emoji")
    limits.GAME_REACT_GAP.hit(principal.id)
    service.react(room, match_id, emoji)
    return Response(status=204)


def _still_playing(tenant_id, access_id, room):
    """For an open stream, every 15 seconds: None while this phone may still watch its room,
    otherwise why not. On the way out the room's match is ended, which tells the other streams.

    A stream outlives its request, so this sets and clears its own context and closes its
    connection, as streams.fetch_events does."""
    try:
        TenantContext.set(tenant_id=tenant_id)
        # Read again, not kept from the request: a moved party's access follows it to its new table.
        access = one("""SELECT id, tenant_id, outlet_id, table_id, expected_visit_number FROM browser_access
                        WHERE id = %s AND revoked_at IS NULL AND expires_at > now()""", [access_id])
        reason = "VISIT_CLOSED"
        if access is not None:
            try:
                reason = None if config.gate(access)[0].key == room.key else "VISIT_CLOSED"
            except StoreUnavailable:
                return "SWITCHED_OFF"
            except DomainError as off:
                if off.code == "GAMES_OFF" and off.details["reason"] in SWITCHES or off.status == 404:
                    reason = "SWITCHED_OFF"
        # A single expired phone loses its stream. The other seats keep playing while the
        # visit itself remains open.
        if reason == "VISIT_CLOSED":
            active = one("""SELECT id FROM dining_visit WHERE id = %s AND outlet_id = %s
                             AND status IN ('OPEN', 'CHECKOUT')""", [room.visit_id, room.outlet_id])
            if active:
                return reason
        if reason:
            with suppress(StoreUnavailable):
                service.close_room(room, reason)
        return reason
    finally:
        with suppress(DatabaseError):
            TenantContext.clear()
        if not connection.in_atomic_block:  # tests run inside one transaction; never close under it
            connection.close()


@game_route(["GET"], stream=True)
def games_stream(request, principal, room, offered):
    """Signals for the caller's own room. Its caps are its own: a room full of players can never
    use up the stream slots that order tracking needs."""
    access = principal.access
    store = get_store()
    store.get(room.key)   # Redis down: 503 now, not a stream that opens and says nothing
    releases = []

    def release():
        for give_back in releases:
            give_back()

    try:
        releases.append(limits.GAME_STREAMS.acquire(principal.id))
        releases.append(limits.GAME_ADDRESS_STREAMS.acquire(limits.client_ip(request)))
        try:
            releases.append(limits.GAME_OUTLET_STREAMS.acquire(access["outlet_id"]))
        except DomainError as full:
            raise DomainError("GAMES_BUSY", "Games are busy. Try again in a few minutes.", 429,
                              {"retry_after": 30}) from full
    except DomainError:
        release()
        raise
    check = sync_to_async(partial(_still_playing, access["tenant_id"], access["id"], room), thread_sensitive=True)
    return stream.sse_response(stream.game_stream(store, room.channel, check, on_close=release,
        lobby_channel=room.lobby_channel if "QUIZ_DUEL" in offered else None))
