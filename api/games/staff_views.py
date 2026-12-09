"""Staff routes for games. Changing the switches is business state: audit and event, one transaction."""
from django.conf import settings
from django.db import transaction
from psycopg.types.json import Jsonb
from rest_framework.response import Response

from api.db import one
from api.errors import DomainError
from api.games import config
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


@staff_route(["GET"], entity="outlet", roles=MANAGERS)
def games(request, principal, target, outlet_id):
    _require_deployment()
    return Response(_body(outlet_id, one(f"SELECT {COLUMNS} FROM outlet_games_settings WHERE outlet_id = %s",
                                         [outlet_id])))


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
