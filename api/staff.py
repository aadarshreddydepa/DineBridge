from django.conf import settings
from django.db import transaction

from api import dispatch, eta, lines
from api.billing import guard
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.policy import MANAGERS
from api.services import ACTIVE_VISIT, append_event, audit, emit

KITCHEN_MOVES = frozenset({"OWNER", "MANAGER", "KITCHEN"})
SERVING_MOVES = frozenset({"OWNER", "MANAGER", "WAITER"})
# Who may make, and so undo, a move into each state.
MAY_MOVE_TO = {"PREPARING": KITCHEN_MOVES, "READY": KITCHEN_MOVES, "SERVED": SERVING_MOVES}


def locked_visit(visit_id):
    """Lock the visit's table row, then the visit. Returns (target, table, visit)."""
    target = one("SELECT tenant_id, outlet_id, table_id FROM dining_visit WHERE id = %s", [visit_id])
    if not target:
        raise DomainError("VISIT_NOT_FOUND", "Visit not found.", 404)
    table = one("SELECT id, next_visit_number FROM dining_table WHERE id = %s FOR UPDATE", [target["table_id"]])
    visit = one("SELECT * FROM dining_visit WHERE id = %s FOR UPDATE", [visit_id])
    if visit["table_id"] != target["table_id"]:
        # The visit moved to another table between the unlocked read and the lock.
        raise DomainError("REVISION_CONFLICT", "This visit has just moved to another table. Refresh and try again.", 409)
    return target, table, visit


def tables_snapshot(outlet_id):
    snapshot = one(
        """SELECT (SELECT coalesce(max(id), 0) FROM domain_event WHERE outlet_id = %s) AS cursor,
                  coalesce((
                    SELECT jsonb_agg(to_jsonb(t) ORDER BY t.label)
                    FROM (
                      SELECT dt.id, dt.label, dt.seating_capacity, dt.active, dt.waiter_id,
                             dv.id AS visit_id, dv.status, dv.started_at, dv.confirmed_at, dv.checkout_at,
                             (SELECT count(*) FROM orders o WHERE o.visit_id = dv.id) AS order_count,
                             -- Held orders are not counted: nobody is asked to look at them before the table is accepted.
                             (SELECT count(*) FROM orders o WHERE o.visit_id = dv.id AND o.seen_at IS NULL
                                AND dv.status <> 'PENDING') AS unseen_orders,
                             (SELECT count(*) FROM service_request sr
                              WHERE sr.visit_id = dv.id AND sr.status <> 'RESOLVED') AS open_requests,
                             (SELECT count(*) FROM service_request sr
                              WHERE sr.visit_id = dv.id AND sr.status <> 'RESOLVED' AND sr.kind = 'BILL') AS bill_requests,
                             (SELECT coalesce(sum(ol.ready_qty), 0) FROM order_line ol
                              JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = dv.id) AS ready_units,
                             (SELECT min(sr.requested_at) FROM service_request sr
                              WHERE sr.visit_id = dv.id AND sr.status <> 'RESOLVED') AS waiting_since
                      FROM dining_table dt
                      LEFT JOIN dining_visit dv ON dv.table_id = dt.id AND dv.status = ANY(%s)
                      WHERE dt.outlet_id = %s AND dt.active
                    ) t
                  ), '[]'::jsonb) AS tables""",
        [outlet_id, ACTIVE_VISIT, outlet_id],
    )
    return {"outlet_id": outlet_id, **snapshot}


def kitchen_queue(outlet_id):
    # released_at: when the kitchen could first see the order (a held order is released when staff
    # accept its table). Same order as eta.ESTIMATES.
    rows = all_rows(
        """SELECT dt.id AS table_id, dt.label AS table_label,
                  dv.id AS visit_id, o.id AS order_id, o.display_ref, o.placed_at, o.source, o.seen_at,
                  greatest(o.placed_at, dv.confirmed_at) AS released_at,
                  ol.id AS line_id, ol.item_name_snapshot AS item_name,
                  ol.variant_name_snapshot AS variant_name,
                  ol.notes, ol.quantity, ol.queued_qty, ol.preparing_qty,
                  ol.ready_qty, ol.served_qty, ol.cancelled_qty, ol.revision,
                  ol.estimate_max_minutes_snapshot AS estimate_max_minutes
           FROM order_line ol JOIN orders o ON o.id = ol.order_id
           JOIN dining_visit dv ON dv.id = o.visit_id
           JOIN dining_table dt ON dt.id = dv.table_id
           WHERE o.outlet_id = %s AND dv.status IN ('OPEN','CHECKOUT')
             AND (ol.queued_qty + ol.preparing_qty + ol.ready_qty) > 0
           ORDER BY greatest(o.placed_at, dv.confirmed_at), o.placed_at, o.id, ol.created_at, ol.id""",
        [outlet_id],
    )
    line_ids = [row["line_id"] for row in rows]
    modifiers = all_rows(
        """SELECT line_id, group_name_snapshot AS group_name,
                  option_name_snapshot AS option_name FROM line_modifier
           WHERE line_id = ANY(%s) ORDER BY line_id, id""",
        [line_ids],
    ) if line_ids else []
    by_line = {row["line_id"]: row for row in rows}
    for row in rows:
        row["modifiers"] = []
    for modifier in modifiers:
        by_line[modifier.pop("line_id")]["modifiers"].append(modifier)
    estimates = eta.line_estimates(outlet_id)
    for row in rows:
        row["expected_ready_at"] = estimates.get(row["line_id"])
    return rows


def _require_serving(status):
    """Kitchen work and checkout need a confirmed visit that has not ended."""
    if status == "PENDING":
        raise DomainError("VISIT_PENDING", "Accept this table before working on its orders.", 409)
    if status not in ("OPEN", "CHECKOUT"):
        raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)


def mark_seen(order_id, actor_id):
    """Acknowledge an order. Not a held one: it reaches the kitchen, as new, when its table is accepted."""
    with transaction.atomic():
        order = one("""SELECT o.outlet_id, dv.status FROM orders o JOIN dining_visit dv ON dv.id = o.visit_id
                       WHERE o.id = %s""", [order_id])
        if not order:
            raise DomainError("ORDER_NOT_FOUND", "Order not found.", 404)
        _require_serving(order["status"])
        lines.see_order(order_id, actor_id)
        return order["outlet_id"]


def _line_target(line_id):
    target = one(
        """SELECT ol.tenant_id, ol.outlet_id, ol.order_id, o.visit_id, dv.table_id
           FROM order_line ol JOIN orders o ON o.id = ol.order_id
           JOIN dining_visit dv ON dv.id = o.visit_id WHERE ol.id = %s""",
        [line_id],
    )
    if not target:
        raise DomainError("LINE_NOT_FOUND", "Order line not found.", 404)
    return target


def _lock_table_of(target):
    """The table row first: every change to a visit's lines takes that lock. Then the visit's state."""
    one("SELECT id FROM dining_table WHERE id = %s FOR UPDATE", [target["table_id"]])
    visit = one("SELECT status, table_id FROM dining_visit WHERE id = %s", [target["visit_id"]])
    if visit["table_id"] != target["table_id"]:
        raise DomainError("REVISION_CONFLICT", "This visit has just moved to another table. Refresh and try again.", 409)
    _require_serving(visit["status"])


def _locked_line(line_id, expected_revision):
    line = one("SELECT * FROM order_line WHERE id = %s FOR UPDATE", [line_id])
    if line["revision"] != expected_revision:
        raise DomainError("REVISION_CONFLICT", "Refresh the line and try again.", 409, {"revision": line["revision"]})
    return line


def _line_buckets(line_id):
    return one("""SELECT queued_qty, preparing_qty, ready_qty, served_qty, cancelled_qty, revision
                  FROM order_line WHERE id = %s""", [line_id])


def progress_line(line_id, actor_id, to_state, quantity, expected_revision, reason, from_state=None):
    target = _line_target(line_id)
    with transaction.atomic():
        _lock_table_of(target)
        line = _locked_line(line_id, expected_revision)
        if to_state == "CANCELLED":
            if not (reason or "").strip():
                raise DomainError("REASON_REQUIRED", "Cancellation requires a reason.", 422)
            if from_state not in {"QUEUED", "PREPARING", "READY"}:
                raise DomainError("INVALID_PROGRESS", "Choose the state to cancel from.", 422)
            source = from_state
        else:
            source = lines.FORWARD[to_state]
        lines.apply_move(line, actor_id, source, to_state, quantity, reason)
        if to_state != "CANCELLED":
            # Staff who cook or serve an order have seen it, whether or not anyone acknowledged it.
            # Table, then line, then order: mark_seen takes the order lock alone, so no cycle.
            lines.see_order(target["order_id"], actor_id)
        events = [lines.progress_event(line_id, to_state, quantity)] + dispatch.sync_delivery(target["visit_id"], actor_id, to_state)
        emit(target["tenant_id"], target["outlet_id"], events, target["visit_id"])
    return _line_buckets(line_id)


def progress_order(order_id, actor_id, to_state):
    """The kitchen's ticket button: every queued unit of the order to preparing ("Start all"), or
    every unit being prepared to ready ("All ready"). One ledger row and one event per line."""
    target = one(
        """SELECT o.tenant_id, o.outlet_id, o.visit_id, dv.table_id
           FROM orders o JOIN dining_visit dv ON dv.id = o.visit_id WHERE o.id = %s""",
        [order_id],
    )
    if not target:
        raise DomainError("ORDER_NOT_FOUND", "Order not found.", 404)
    source = lines.FORWARD[to_state]
    column = lines.COLUMN[source]  # a fixed name, never from the request
    with transaction.atomic():
        _lock_table_of(target)
        rows = all_rows(f"SELECT * FROM order_line WHERE order_id = %s AND {column} > 0 ORDER BY id FOR UPDATE",
                        [order_id])
        if not rows:
            raise DomainError("INVALID_PROGRESS", "Nothing on this order is waiting for that step.", 409)
        lines.see_order(order_id, actor_id)
        moved, events = [], []
        for line in rows:
            revision = lines.apply_move(line, actor_id, source, to_state, line[column])
            moved.append({"line_id": line["id"], "quantity": line[column], "revision": revision})
            events.append(lines.progress_event(line["id"], to_state, line[column]))
        events += dispatch.sync_delivery(target["visit_id"], actor_id, to_state)
        emit(target["tenant_id"], target["outlet_id"], events, target["visit_id"])
    return {"order_id": order_id, "to_state": to_state, "moved": moved}


def undo_line(line_id, actor_id, roles, expected_revision, reason):
    """Take back the latest move of a line. Nothing is updated or deleted in the ledger: the undo is
    a new line_progress_event row that points at the one it reverses."""
    target = _line_target(line_id)
    timings = settings.SERVICE_TIMINGS
    with transaction.atomic():
        _lock_table_of(target)
        line = _locked_line(line_id, expected_revision)
        last = one(
            """SELECT id, from_state, to_state, quantity, line_revision, actor_id, reverses_id,
                      extract(epoch FROM now() - occurred_at) AS age_seconds
               FROM line_progress_event WHERE line_id = %s ORDER BY id DESC LIMIT 1""",
            [line_id],
        )
        if not last or last["line_revision"] != line["revision"] or last["reverses_id"] is not None:
            raise DomainError("UNDO_NOT_LATEST", "Only the latest move of a line can be undone, and only once.", 409)
        if last["to_state"] == "CANCELLED":
            raise DomainError("UNDO_NOT_ALLOWED", "A cancellation cannot be undone. Order the dish again.", 409)
        if not roles & MAY_MOVE_TO[last["to_state"]]:
            raise DomainError("FORBIDDEN", "No permitted role for this outlet.", 403)
        own = last["actor_id"] == actor_id
        manager = bool(roles & MANAGERS)
        if own and last["age_seconds"] <= timings["UNDO_OWN_SECONDS"]:
            reason = "Undo"
        elif manager and last["age_seconds"] <= timings["UNDO_MANAGER_SECONDS"]:
            reason = (reason or "").strip()
            if not reason:
                raise DomainError("REASON_REQUIRED", "Say why this move is being undone.", 422)
        elif own or manager:
            raise DomainError("UNDO_EXPIRED", "It is too late to undo this move.", 409)
        else:
            raise DomainError("FORBIDDEN", "Only the person who made this move, or a manager, can undo it.", 403)
        lines.apply_move(line, actor_id, last["to_state"], last["from_state"], last["quantity"], reason,
                         reverses_id=last["id"])
        reverted = ("line.reverted", {"line_id": str(line_id), "from_state": last["to_state"],
                                      "to_state": last["from_state"], "quantity": last["quantity"]})
        events = [reverted] + dispatch.sync_delivery(target["visit_id"], actor_id, "UNDO")
        emit(target["tenant_id"], target["outlet_id"], events, target["visit_id"])
    return _line_buckets(line_id)


def start_checkout(visit_id, actor_id):
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        _require_serving(visit["status"])
        if visit["status"] == "OPEN":
            execute("UPDATE dining_visit SET status = 'CHECKOUT', checkout_at = now(), revision = revision + 1 WHERE id = %s", [visit_id])
            audit(target["tenant_id"], target["outlet_id"], actor_id, "visit.checkout", "dining_visit", visit_id)
            append_event(target["tenant_id"], target["outlet_id"], "visit.checkout", {"visit_id": str(visit_id)}, visit_id)
    return reconciliation(visit_id)


def cancel_checkout(visit_id, actor_id):
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        if visit["status"] != "CHECKOUT":
            raise DomainError("INVALID_VISIT_STATE", "Only checkout visits can return to ordering.", 409)
        # An issued bill holds the visit in checkout. A manager voids it first.
        guard.require_no_bill(visit_id)
        execute("UPDATE dining_visit SET status = 'OPEN', checkout_at = NULL, revision = revision + 1 WHERE id = %s", [visit_id])
        audit(target["tenant_id"], target["outlet_id"], actor_id, "visit.checkout_cancelled", "dining_visit", visit_id)
        append_event(target["tenant_id"], target["outlet_id"], "visit.checkout_cancelled", {"visit_id": str(visit_id)}, visit_id)
    return reconciliation(visit_id)


def reconciliation(visit_id):
    visit = one("SELECT id, outlet_id, table_id, status, visit_number FROM dining_visit WHERE id = %s", [visit_id])
    if not visit:
        raise DomainError("VISIT_NOT_FOUND", "Visit not found.", 404)
    totals = one(
        """SELECT coalesce(sum(o.subtotal_paise), 0) AS submitted_subtotal_paise,
                  coalesce(sum(lines.effective_paise), 0) AS effective_subtotal_paise,
                  count(o.id) AS order_count
           FROM orders o LEFT JOIN LATERAL (
             SELECT sum((ol.base_unit_paise + ol.modifier_unit_paise) *
                        (ol.quantity - ol.cancelled_qty)) AS effective_paise
             FROM order_line ol WHERE ol.order_id = o.id
           ) lines ON true WHERE o.visit_id = %s""",
        [visit_id],
    )
    outstanding = one(
        """SELECT coalesce(sum(ol.queued_qty + ol.preparing_qty + ol.ready_qty), 0) AS units,
                  (SELECT count(*) FROM service_request WHERE visit_id = %s AND status <> 'RESOLVED') AS requests
           FROM order_line ol JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = %s""",
        [visit_id, visit_id],
    )
    return {**visit, **totals, "outstanding_units": outstanding["units"],
            "open_service_requests": outstanding["requests"]}


def complete_billing(visit_id, actor_id, billing):
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        mode = one("SELECT billing_mode FROM outlet_billing_settings WHERE outlet_id = %s", [target["outlet_id"]])
        if mode["billing_mode"] != "EXTERNAL":
            raise DomainError("BILLING_MODE_DINEBRIDGE", "This outlet bills from DineBridge. Issue the bill and "
                              "record its payment instead.", 409)
        if visit["status"] == "CLOSED":
            closure = one("SELECT * FROM closure_record WHERE visit_id = %s", [visit_id])
            if not closure:  # closed by a paid bill, before the outlet went back to its own system
                raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
            return closure, False
        if visit["status"] != "CHECKOUT":
            raise DomainError("INVALID_VISIT_STATE", "Start checkout before completing billing.", 409)
        summary = reconciliation(visit_id)
        if summary["outstanding_units"] or summary["open_service_requests"]:
            raise DomainError("VISIT_NOT_READY", "Serve or cancel every unit and resolve requests first.", 409,
                              {"outstanding_units": summary["outstanding_units"],
                               "open_service_requests": summary["open_service_requests"]})
        closure = one(
            """INSERT INTO closure_record(tenant_id, outlet_id, visit_id, external_bill_ref,
                                          external_total_paise, payment_method_label,
                                          payment_confirmed_by_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *""",
            [target["tenant_id"], target["outlet_id"], visit_id,
             billing["external_bill_ref"], billing["external_total_paise"],
             billing["payment_method_label"], actor_id],
        )
        execute("UPDATE dining_visit SET status = 'CLOSED', closed_at = now(), revision = revision + 1 WHERE id = %s", [visit_id])
        execute("UPDATE dining_table SET next_visit_number = next_visit_number + 1, updated_at = now() WHERE id = %s", [table["id"]])
        execute("""UPDATE browser_access SET revoked_at = now()
                   WHERE table_id = %s AND expected_visit_number = %s AND revoked_at IS NULL""",
                [table["id"], visit["visit_number"]])
        audit(target["tenant_id"], target["outlet_id"], actor_id, "visit.closed", "dining_visit", visit_id,
              after={"external_bill_ref": billing["external_bill_ref"], "external_total_paise": billing["external_total_paise"]})
        append_event(target["tenant_id"], target["outlet_id"], "visit.closed", {"visit_id": str(visit_id)}, visit_id)
        return closure, True


def resolve_request(request_id, actor_id):
    """Resolve a call with a manager's authority. Routes use dispatch.resolve_request with the caller's roles."""
    return dispatch.resolve_request(request_id, actor_id, MANAGERS)
