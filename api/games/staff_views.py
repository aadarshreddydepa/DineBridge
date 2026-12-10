"""Staff routes for games. Changing the switches is business state: audit and event, one transaction."""
from datetime import UTC, datetime

from django.conf import settings
from django.db import transaction
from psycopg.types.json import Jsonb
from rest_framework.response import Response

from api.db import all_rows, one
from api.errors import DomainError
from api.games import config, history, service
from api.games.store import StoreUnavailable
from api.games.inputs import GamesSettingsInput
from api.security import limits
from api.security.policy import MANAGERS, staff_route
from api.services import append_event, audit

COLUMNS = "enabled, versus_enabled, games, quiet_hours, paused_until, version, updated_at"


def _require_deployment():
    if not settings.GAMES_ENABLED:
        raise DomainError("NOT_FOUND", "Not found.", 404)


def _body(outlet_id, row):
    playable, reason, _ = config.state(outlet_id)
    return {"outlet_id": outlet_id, "settings": row, "available": {"enabled": playable, "reason": reason}}


def _plain(row):
    """A settings row as JSON for the audit ledger."""
    return {**row, "paused_until": row["paused_until"].isoformat() if row["paused_until"] else None,
            "updated_at": row["updated_at"].isoformat()}


@staff_route(["GET"], entity="outlet", roles=MANAGERS | {"WAITER"})
def games(request, principal, target, outlet_id):
    _require_deployment()
    manager = bool(target.roles & MANAGERS)
    try:
        matches = list(service.outlet_matches(target.tenant_id, outlet_id))
        if not manager:
            return Response({"live_count": len(matches)})
        live = _labelled_matches(outlet_id, matches)
        available = True
    except StoreUnavailable:
        if not manager:
            return Response({"live_count": None})
        live, available = [], False
    row = one(f"SELECT {COLUMNS} FROM outlet_games_settings WHERE outlet_id = %s", [outlet_id])
    return Response({**_body(outlet_id, row), "live": live, "live_available": available,
                     "counts_30d": history.counts(outlet_id)})


def _labelled_matches(outlet_id, matches):
    visits = [visit for match in matches for visit in match["rooms"]]
    tables = {str(row["visit_id"]): row for row in all_rows("""
        SELECT v.id AS visit_id, t.id AS table_id, t.label FROM dining_visit v
        JOIN dining_table t ON t.id = v.table_id WHERE v.outlet_id = %s AND v.id = ANY(%s::uuid[])
        """, [outlet_id, visits])} if visits else {}
    return [{"match_id": match["match_id"], "game": match["game"], "mode": match["mode"],
             "status": match["status"], "table_id": tables[match["rooms"][0]]["table_id"],
             "tables": [tables[visit]["label"] for visit in match["rooms"]],
             "table_ids": [tables[visit]["table_id"] for visit in match["rooms"]], "players": service.live_players(match),
             "started_at": datetime.fromtimestamp(match["started_at"], UTC) if match["started_at"] else None}
            for match in matches if all(visit in tables for visit in match["rooms"])]


def _games_unavailable():
    return DomainError("GAMES_UNAVAILABLE", "Games are temporarily unavailable.", 503)


@staff_route(["PATCH"], entity="outlet", roles=MANAGERS, limit=limits.GAMES_CONFIG)
def games_settings(request, principal, target, outlet_id):
    _require_deployment()
    serializer = GamesSettingsInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    with transaction.atomic():
        before = one(f"SELECT {COLUMNS} FROM outlet_games_settings WHERE outlet_id = %s FOR UPDATE", [outlet_id])
        if "expected_version" in data and data["expected_version"] != before["version"]:
            raise DomainError("REVISION_CONFLICT", "Someone else changed these settings. Refresh and try again.", 409)
        enabled = data.get("enabled", before["enabled"])
        # Switching games off switches table-against-table off with them.
        versus = data.get("versus_enabled", before["versus_enabled"]) and (enabled or "versus_enabled" in data)
        if versus and not enabled:
            raise DomainError("VERSUS_NEEDS_GAMES", "Switch games on before table against table.", 422)
        pause = data.get("pause_minutes")
        after = one(
            f"""UPDATE outlet_games_settings
                SET enabled = %s, versus_enabled = %s, games = %s, quiet_hours = %s,
                    paused_until = CASE WHEN %s::int IS NULL THEN paused_until
                                        WHEN %s::int = 0 THEN NULL
                                        ELSE now() + make_interval(mins => %s::int) END,
                    version = version + 1, updated_at = now(), updated_by_id = %s
                WHERE outlet_id = %s RETURNING {COLUMNS}""",
            [enabled, versus, data.get("games", before["games"]),
             Jsonb(data.get("quiet_hours", before["quiet_hours"])), pause, pause, pause, principal.id, outlet_id])
        audit(target.tenant_id, outlet_id, principal.id, "games_settings.updated", "outlet", outlet_id,
              before=_plain(before), after=_plain(after))
        append_event(target.tenant_id, outlet_id, "outlet.games_settings_updated", {"outlet_id": str(outlet_id)})
    config.forget(outlet_id)
    return Response(_body(outlet_id, after))


@staff_route(["POST"], entity="outlet", roles=MANAGERS, limit=limits.GAMES_CONFIG)
def end_match(request, principal, target, outlet_id, match_id):
    _require_deployment()
    try:
        visit_id = service.end_by_staff(target.tenant_id, outlet_id, match_id, principal.id)
    except StoreUnavailable as exc:
        raise _games_unavailable() from exc
    visit = one("SELECT table_id FROM dining_visit WHERE id = %s", [visit_id])
    details = {"match_id": match_id, "table_id": str(visit["table_id"])}
    with transaction.atomic():
        audit(target.tenant_id, outlet_id, principal.id, "games.match_ended", "visit", visit_id, after=details)
        append_event(target.tenant_id, outlet_id, "games.match_ended_by_staff", details)
    return Response({"ended": True})


@staff_route(["POST"], entity="table", roles=MANAGERS, limit=limits.GAMES_CONFIG)
def block_table(request, principal, target, table_id):
    _require_deployment()
    visit = one("""SELECT id FROM dining_visit WHERE table_id = %s AND status IN ('OPEN','CHECKOUT')
                    AND outlet_id = %s""", [table_id, target.outlet_id])
    if not visit:
        raise DomainError("NO_VISIT", "This table has no active visit to remove from games.", 409)
    room = service.Room(str(target.tenant_id), str(target.outlet_id), str(visit["id"]))
    try:
        changed = service.block_room(room, principal.id)
    except StoreUnavailable as exc:
        raise _games_unavailable() from exc
    if changed:
        details = {"table_id": str(table_id)}
        with transaction.atomic():
            audit(target.tenant_id, target.outlet_id, principal.id, "games.table_blocked", "table", table_id, after=details)
            append_event(target.tenant_id, target.outlet_id, "games.table_blocked", details)
    return Response({"table_id": table_id, "blocked": True})
