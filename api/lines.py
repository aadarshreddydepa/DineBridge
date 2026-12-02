"""Moving units of an order line between its quantity buckets, and recording each move.

The five buckets of an order_line (queued, preparing, ready, served, cancelled) always add up to
its quantity. Every move is one UPDATE of the line, one append-only line_progress_event row and
one audit row. Callers hold the table and line locks, check who may do what, and append the events.
"""
from api.billing import guard
from api.db import execute, one
from api.errors import DomainError
from api.services import audit

COLUMN = {"QUEUED": "queued_qty", "PREPARING": "preparing_qty", "READY": "ready_qty",
          "SERVED": "served_qty", "CANCELLED": "cancelled_qty"}
# The state a forward move comes from.
FORWARD = {"PREPARING": "QUEUED", "READY": "PREPARING", "SERVED": "READY"}


def buckets(line):
    return {column: line[column] for column in COLUMN.values()}


def apply_move(line, actor_id, from_state, to_state, quantity, reason=None, reverses_id=None):
    """Move quantity units of a locked order_line row (SELECT * ... FOR UPDATE) from one bucket to
    another. reverses_id: the line_progress_event this move undoes. Returns the line's new revision."""
    # No unit moves while the line's visit has a bill in force: the bill was computed from these
    # buckets. Every caller ends up here (progress, cancel, undo, the ticket button, "Served" on a
    # delivery, rejecting a table), so this is the one place the rule lives.
    guard.require_order_unbilled(line["order_id"])
    from_col, to_col = COLUMN[from_state], COLUMN[to_state]
    if line[from_col] < quantity:
        raise DomainError("INVALID_PROGRESS", "Not enough units in the source state.", 409)
    after = buckets(line)
    after[from_col] -= quantity
    after[to_col] += quantity
    undo = reverses_id is not None
    revision = line["revision"] + 1
    # Column names come only from COLUMN above. An undo takes back a timestamp it emptied.
    execute(
        f"""UPDATE order_line SET {from_col} = {from_col} - %s, {to_col} = {to_col} + %s,
                revision = revision + 1,
                ready_at = CASE WHEN %s THEN now() WHEN %s THEN NULL ELSE ready_at END,
                served_at = CASE WHEN %s THEN now() WHEN %s THEN NULL ELSE served_at END,
                updated_at = now() WHERE id = %s""",
        [quantity, quantity,
         to_state == "READY" and line["ready_at"] is None, undo and after["ready_qty"] + after["served_qty"] == 0,
         to_state == "SERVED" and line["served_at"] is None, undo and after["served_qty"] == 0,
         line["id"]],
    )
    columns = ["tenant_id", "outlet_id", "line_id", "from_state", "to_state", "quantity",
               "line_revision", "actor_id", "reason"]
    values = [line["tenant_id"], line["outlet_id"], line["id"], from_state, to_state, quantity,
              revision, actor_id, reason or None]
    if undo:  # the column exists from migration 019
        columns.append("reverses_id")
        values.append(reverses_id)
    execute(f"INSERT INTO line_progress_event({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})",
            values)
    before_state = {"revision": line["revision"]}
    after_state = {"revision": revision, "to_state": to_state, "quantity": quantity}
    if undo:
        before_state.update(buckets(line))
        after_state.update(after)
    audit(line["tenant_id"], line["outlet_id"], actor_id, "line.progress_undone" if undo else "line.progress",
          "order_line", line["id"], reason=reason or None, before=before_state, after=after_state)
    return revision


def progress_event(line_id, to_state, quantity):
    return "line.progress", {"line_id": str(line_id), "to_state": to_state, "quantity": quantity}


def see_order(order_id, actor_id):
    """Lock the order and, unless it already is, mark it seen by actor_id. Call inside a transaction."""
    order = one("SELECT id, tenant_id, outlet_id, visit_id, seen_at FROM orders WHERE id = %s FOR UPDATE", [order_id])
    if order and order["seen_at"] is None:
        execute("UPDATE orders SET seen_at = now(), seen_by_id = %s WHERE id = %s", [actor_id, order_id])
        audit(order["tenant_id"], order["outlet_id"], actor_id, "order.seen", "order", order_id)
    return order
