"""Store one anonymous summary per finished match."""
from datetime import UTC, datetime
import logging
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import DatabaseError, transaction

from api.db import all_rows, execute

logger = logging.getLogger(__name__)


def record(match):
    if match["started_at"] is None or len(match["rooms"]) != 1:
        return
    try:
        visit_id = UUID(match["rooms"][0])
    except ValueError:
        return
    state = match["state"] or {}
    winners = set((state.get("outcome") or {}).get("winners", []))
    outcome = "DRAW" if match["end_reason"] == "FINISHED" and not winners else "NONE"
    for side, rotation in state.get("rotation", {}).items():
        if winners and winners <= set(rotation["players"]):
            outcome = side
    try:
        # A failed history insert must leave an existing request transaction usable.
        with transaction.atomic():
            execute("""
                INSERT INTO game_match(id, tenant_id, outlet_id, game, mode, table_id, visit_id,
                                       players, started_at, ended_at, end_reason, ended_by_id, outcome)
                SELECT %s, tenant_id, outlet_id, %s, 'TABLE', table_id, id, %s, %s, %s, %s, %s, %s
                FROM dining_visit WHERE tenant_id = %s AND outlet_id = %s AND id = %s
                ON CONFLICT (id) DO NOTHING
                """, [uuid5(NAMESPACE_URL, f"dinebridge/game/{match['match_id']}"), match["game"],
                      match.get("players_at_start", len(match["players"])),
                      datetime.fromtimestamp(match["started_at"], UTC), datetime.fromtimestamp(match["ended_at"], UTC),
                      match["end_reason"], match.get("ended_by_id"), outcome,
                      match["tenant_id"], match["outlet_id"], visit_id])
    except DatabaseError as exc:
        logger.warning("Could not record game history (%s)", type(exc).__name__)


def counts(outlet_id):
    rows = all_rows("""SELECT game, count(*) AS count FROM game_match
                       WHERE outlet_id = %s AND started_at >= now() - interval '30 days'
                       GROUP BY game""", [outlet_id])
    return {row["game"]: row["count"] for row in rows}
