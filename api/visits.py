"""A visit's life outside ordering and billing: opened or accepted by staff, rejected, released, moved."""
from django.db import transaction

from api import dispatch, lines, services
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.services import append_event, audit, emit
from api.staff import locked_visit


def _event(visit_id, table_id):
    return {"visit_id": str(visit_id), "table_id": str(table_id)}


def open_table(table_id, actor_id):
    """Staff seat guests: an OPEN visit with no orders, so the first order goes straight to the
    kitchen under every visit gate. Returns (visit, created)."""
    with transaction.atomic():
        table = one("SELECT * FROM dining_table WHERE id = %s AND active FOR UPDATE", [table_id])
        if not table:
            raise DomainError("TABLE_NOT_FOUND", "Table not found.", 404)
        visit = services.active_visit(table_id)
        if visit and visit["status"] == "PENDING":
            # Never accept unseen what a guest sent a moment ago: the screen shows the accept dialog.
            raise DomainError("VISIT_PENDING", "Guests are waiting to be confirmed at this table.", 409,
                              {"visit_id": str(visit["id"])})
        if visit:
            return visit, False
        visit = services.start_visit(table, "OPEN", actor_id)
        audit(table["tenant_id"], table["outlet_id"], actor_id, "visit.opened_by_staff", "dining_visit", visit["id"])
        append_event(table["tenant_id"], table["outlet_id"], "visit.opened", _event(visit["id"], table_id), visit["id"])
        return visit, True


def accept_visit(visit_id, actor_id):
    """Confirm that the guests are at the table. Their held orders reach the kitchen now, oldest
    first, each announced as order.placed (which is what sounds the kitchen alert)."""
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        if visit["status"] in ("OPEN", "CHECKOUT"):
            return {"visit_id": visit_id, "status": visit["status"]}  # someone else accepted it first
        if visit["status"] != "PENDING":
            raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
        execute("""UPDATE dining_visit SET status = 'OPEN', confirmed_at = now(), confirmed_by_id = %s,
                          revision = revision + 1 WHERE id = %s""", [actor_id, visit_id])
        # Held orders arrive in the kitchen as new, whatever happened to them while they waited.
        execute("UPDATE orders SET seen_at = NULL, seen_by_id = NULL WHERE visit_id = %s AND seen_at IS NOT NULL",
                [visit_id])
        held = all_rows("SELECT id, display_ref FROM orders WHERE visit_id = %s ORDER BY placed_at, id", [visit_id])
        audit(target["tenant_id"], target["outlet_id"], actor_id, "visit.accepted", "dining_visit", visit_id,
              after={"orders": len(held)})
        events = [("visit.opened", _event(visit_id, table["id"]))]
        events += [("order.placed", {"order_id": str(order["id"]), "display_ref": order["display_ref"],
                                     "table_id": str(table["id"])}) for order in held]
        emit(target["tenant_id"], target["outlet_id"], events, visit_id)
    return {"visit_id": visit_id, "status": "OPEN"}


def void_visit(visit_id, actor_id, reason):
    """End a visit without a bill: reject a PENDING one ("Not our guest", reason required), or
    release an OPEN one that has nothing live on it. The table is free again and every phone of
    this visit has to scan again. No closure_record: a void visit has no bill."""
    reason = (reason or "").strip()
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        if visit["status"] == "CHECKOUT":
            raise DomainError("INVALID_VISIT_STATE", "Billing has started. Return the table to ordering first.", 409)
        if visit["status"] not in ("PENDING", "OPEN"):
            raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
        pending = visit["status"] == "PENDING"
        if pending and not reason:
            raise DomainError("REASON_REQUIRED", "Say why this table is being rejected.", 422)
        reason = reason or "Table released"
        rows = all_rows(
            """SELECT ol.* FROM order_line ol JOIN orders o ON o.id = ol.order_id
               WHERE o.visit_id = %s ORDER BY ol.id FOR UPDATE OF ol""",
            [visit_id],
        )
        if not pending and any(line["quantity"] != line["cancelled_qty"] for line in rows):
            raise DomainError("VISIT_HAS_ORDERS", "This table has orders. Close it through checkout.", 409)
        for line in rows:
            # Held lines cannot be progressed, so everything live on a PENDING visit is still queued.
            if line["queued_qty"]:
                lines.apply_move(line, actor_id, "QUEUED", "CANCELLED", line["queued_qty"], reason)
        execute("""UPDATE service_request SET status = 'RESOLVED', resolved_at = now(), resolved_by_id = %s
                   WHERE visit_id = %s AND status <> 'RESOLVED'""", [actor_id, visit_id])
        # Nothing is ready on a visit that can be voided, so this closes a delivery task if one is
        # still open. Table and lines are locked; the task row comes after them, events last.
        events = dispatch.sync_delivery(visit_id, actor_id, "CANCELLED")
        execute("UPDATE dining_visit SET status = 'VOID', closed_at = now(), revision = revision + 1 WHERE id = %s",
                [visit_id])
        execute("UPDATE dining_table SET next_visit_number = next_visit_number + 1, updated_at = now() WHERE id = %s",
                [table["id"]])
        execute("""UPDATE browser_access SET revoked_at = now()
                   WHERE table_id = %s AND expected_visit_number = %s AND revoked_at IS NULL""",
                [table["id"], visit["visit_number"]])
        audit(target["tenant_id"], target["outlet_id"], actor_id, "visit.voided", "dining_visit", visit_id,
              reason=reason, before={"status": visit["status"]}, after={"status": "VOID"})
        emit(target["tenant_id"], target["outlet_id"], events + [("visit.voided", _event(visit_id, table["id"]))], visit_id)
    return {"visit_id": visit_id, "status": "VOID"}


def move_visit(visit_id, actor_id, to_table_id):
    """Move a party to a free table of the same outlet. Their phones follow without scanning again:
    migration 020 makes browser_access follow dining_visit.table_id and visit_number."""
    source = one("SELECT tenant_id, outlet_id, table_id FROM dining_visit WHERE id = %s", [visit_id])
    if not source:
        raise DomainError("VISIT_NOT_FOUND", "Visit not found.", 404)
    with transaction.atomic():
        # Both table rows, in ascending ID order: the same order any other two-table lock would use.
        tables = {row["id"]: row for row in all_rows(
            """SELECT id, tenant_id, outlet_id, label, active, next_visit_number FROM dining_table
               WHERE id = ANY(%s) ORDER BY id FOR UPDATE""",
            [[source["table_id"], to_table_id]])}
        destination = tables.get(to_table_id)
        if not destination or not destination["active"] or destination["outlet_id"] != source["outlet_id"]:
            raise DomainError("TABLE_NOT_FOUND", "Table not found.", 404)
        visit = one("SELECT * FROM dining_visit WHERE id = %s FOR UPDATE", [visit_id])
        if visit["table_id"] != source["table_id"]:
            raise DomainError("REVISION_CONFLICT", "This visit has just moved to another table. Refresh and try again.", 409)
        if visit["status"] == "CHECKOUT":
            raise DomainError("INVALID_VISIT_STATE", "Billing has started. Return the table to ordering first.", 409)
        if visit["status"] not in ("PENDING", "OPEN"):
            raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
        if to_table_id == source["table_id"] or services.active_visit(to_table_id):
            raise DomainError("TABLE_OCCUPIED", "That table is in use. Choose a free table.", 409)
        # Guests who scanned but have not ordered or called are not bound to the visit yet. Bind
        # them, so they move with their party.
        execute("""UPDATE browser_access SET visit_id = %s
                   WHERE table_id = %s AND expected_visit_number = %s AND visit_id IS NULL
                     AND revoked_at IS NULL AND expires_at > now()""",
                [visit_id, source["table_id"], visit["visit_number"]])
        # The cascades carry table_id and the visit number to every bound access.
        execute("UPDATE dining_visit SET table_id = %s, visit_number = %s, revision = revision + 1 WHERE id = %s",
                [to_table_id, destination["next_visit_number"], visit_id])
        # No access is left on the old generation, and a later visit there cannot reuse this one's
        # display references.
        execute("UPDATE dining_table SET next_visit_number = next_visit_number + 1, updated_at = now() WHERE id = %s",
                [source["table_id"]])
        # Tasks nobody has answered follow the new table's section; answered ones stay with their waiter.
        waiter_id = dispatch.route(to_table_id)
        for kind in dispatch.KINDS.values():
            execute(f"""UPDATE {kind.table} SET assigned_to_id = %s, assigned_by_id = NULL,
                               assigned_at = CASE WHEN %s::uuid IS NULL THEN NULL ELSE now() END
                        WHERE visit_id = %s AND status = 'OPEN'""", [waiter_id, waiter_id, visit_id])
        audit(source["tenant_id"], source["outlet_id"], actor_id, "visit.moved", "dining_visit", visit_id,
              before={"table_id": str(source["table_id"])}, after={"table_id": str(to_table_id)})
        append_event(source["tenant_id"], source["outlet_id"], "visit.moved",
                     {"visit_id": str(visit_id), "from_table_id": str(source["table_id"]),
                      "to_table_id": str(to_table_id)}, visit_id)
    return {"visit_id": visit_id, "table_id": to_table_id, "table_label": destination["label"]}
