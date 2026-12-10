"""Store one anonymous summary per finished match."""
from datetime import UTC, datetime
import logging
from uuid import NAMESPACE_URL, UUID, uuid5

from django.db import DatabaseError, transaction

from api.db import all_rows, execute

logger = logging.getLogger(__name__)


def record(match):
    if match["started_at"] is None:
        return
    try:
        visit_id = UUID(match["rooms"][0])
        opponent = UUID(match["rooms"][1]) if match["mode"] == "VERSUS" else None
    except ValueError:
        return
    state = match["state"] or {}
    winners = set((state.get("outcome") or {}).get("winners", []))
    outcome = "DRAW" if match["end_reason"] == "FINISHED" and not winners else "NONE"
    for side, rotation in state.get("rotation", {}).items():
        if winners and winners <= set(rotation["players"]):
            outcome = side
    if opponent and (state.get("outcome") or {}).get("team"):
        outcome = state["outcome"]["team"]
    try:
        # A failed history insert must leave an existing request transaction usable.
        with transaction.atomic():
            execute("""
                INSERT INTO game_match(id, tenant_id, outlet_id, game, mode, table_id, visit_id,
                                       opponent_table_id, opponent_visit_id, opponent_players,
                                       players, started_at, ended_at, end_reason, ended_by_id, outcome)
                SELECT %s, v.tenant_id, v.outlet_id, %s, %s, v.table_id, v.id,
                       opponent.table_id, opponent.id, %s, %s, %s, %s, %s, %s, %s
                FROM dining_visit v LEFT JOIN dining_visit opponent ON opponent.id = %s
                    AND opponent.tenant_id = v.tenant_id AND opponent.outlet_id = v.outlet_id
                WHERE v.tenant_id = %s AND v.outlet_id = %s AND v.id = %s
                  AND (%s::uuid IS NULL OR opponent.id IS NOT NULL)
                ON CONFLICT (id) DO NOTHING
                """, [uuid5(NAMESPACE_URL, f"dinebridge/game/{match['match_id']}"), match["game"],
                      match["mode"], match.get("opponent_players_at_start"),
                      match.get("players_at_start", len(match["players"])),
                      datetime.fromtimestamp(match["started_at"], UTC), datetime.fromtimestamp(match["ended_at"], UTC),
                      match["end_reason"], match.get("ended_by_id"), outcome,
                      opponent, match["tenant_id"], match["outlet_id"], visit_id, opponent])
    except DatabaseError as exc:
        logger.warning("Could not record game history (%s)", type(exc).__name__)


def counts(outlet_id):
    rows = all_rows("""SELECT game, count(*) AS count FROM game_match
                       WHERE outlet_id = %s AND started_at >= now() - interval '30 days'
                       GROUP BY game""", [outlet_id])
    return {row["game"]: row["count"] for row in rows}
