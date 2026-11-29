"""Who is responsible for what on the floor: duty, table sections, waiter calls and delivery tasks.

A task is a service_request (a guest's call) or a delivery_task (ready food for one visit). Both
have the same lifecycle, written once here:

    OPEN (maybe assigned, nobody has reacted) -> ACKNOWLEDGED (one named person) -> closed

Lock order for every task action: the dining_table row, then the task row, events last.
"""
import logging
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from api import lines, services
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.context import TenantContext
from api.security.policy import MANAGERS
from api.services import append_event, audit, emit

logger = logging.getLogger(__name__)

DUTY_ROLES = frozenset({"OWNER", "MANAGER", "WAITER"})
DESK_ROLES = frozenset({"OWNER", "MANAGER", "CASHIER"})  # may resolve any call


@dataclass(frozen=True)
class Kind:
    """One kind of task. Every string here is fixed in this file and safe to put into SQL."""
    table: str
    event: str       # prefix of its events and audit actions
    id_key: str      # name of the task's ID in event payloads
    escalate: str    # SERVICE_TIMINGS key: when another waiter may take an unanswered task
    label: str
    not_found: str
    columns: str     # kind-specific columns of the staff snapshot
    names: bool      # whether the row keeps the acknowledging waiter's first name for guests
    visits: tuple    # visit states in which the staff snapshot lists the task


KINDS = {
    "request": Kind("service_request", "service_request", "request_id", "CALL_ESCALATE_SECONDS",
                    "Service request", "REQUEST_NOT_FOUND",
                    "t.kind, t.reasons, t.note, t.requested_at AS created_at", True,
                    ("PENDING", "OPEN", "CHECKOUT")),
    "delivery": Kind("delivery_task", "delivery", "task_id", "DELIVERY_ESCALATE_SECONDS",
                     "Delivery task", "DELIVERY_NOT_FOUND", "t.created_at", False, ("OPEN", "CHECKOUT")),
}


def first_name(full_name):
    """What a guest is told about the waiter who answered: the first word of their name, no more.
    Not a title ("Dr. Asha Rao" is Asha), and never a word without a letter in it: a name made of
    emoji or invisible characters would read as nobody."""
    words = (full_name or "").split()
    while len(words) > 1 and words[0].endswith("."):
        words.pop(0)
    word = words[0][:40] if words else ""
    return word if any(char.isalpha() for char in word) else "Your waiter"


# --- duty and sections -------------------------------------------------------------------------

def on_duty(outlet_id, user_id):
    return one("SELECT 1 AS yes FROM floor_duty WHERE outlet_id = %s AND user_id = %s AND on_duty_until > now()",
               [outlet_id, user_id]) is not None


def route(table_id):
    """Who a new task at this table goes to: the table's waiter while on duty, otherwise nobody.
    Reads floor_duty and never staff_membership, so it also works inside a guest's transaction."""
    row = one(
        """SELECT dt.waiter_id FROM dining_table dt
           JOIN floor_duty fd ON fd.outlet_id = dt.outlet_id AND fd.user_id = dt.waiter_id
           WHERE dt.id = %s AND fd.on_duty_until > now()""",
        [table_id],
    )
    return row["waiter_id"] if row else None


def _give_up_section(outlet_id, user_id):
    """Their tables lose their waiter and the tasks they have not answered return to the pool.
    Tables are locked before tasks, in ID order. Returns how many rows that changed."""
    all_rows("SELECT id FROM dining_table WHERE outlet_id = %s AND waiter_id = %s ORDER BY id FOR UPDATE",
             [outlet_id, user_id])
    changed = execute("UPDATE dining_table SET waiter_id = NULL, updated_at = now() WHERE outlet_id = %s AND waiter_id = %s",
                      [outlet_id, user_id])
    for kind in KINDS.values():
        changed += execute(f"""UPDATE {kind.table} SET assigned_to_id = NULL, assigned_by_id = NULL, assigned_at = NULL
                               WHERE outlet_id = %s AND assigned_to_id = %s AND status = 'OPEN'""", [outlet_id, user_id])
    return changed


def go_on_duty(tenant_id, outlet_id, user_id, session_id=None):
    """On duty for DUTY_HOURS, and never past the end of the session it is started from (session_id).

    A duty that ran out by itself (nobody signed out or switched it off) left its section behind:
    the tables still name this person and their unanswered tasks are still theirs. Those are given
    up before the new duty starts, so nobody comes back to yesterday's tables."""
    with transaction.atomic():
        if not on_duty(outlet_id, user_id) and _give_up_section(outlet_id, user_id):
            audit(tenant_id, outlet_id, user_id, "duty.off", "staff_user", user_id, reason="Duty ran out")
        execute(
            """INSERT INTO floor_duty(tenant_id, outlet_id, user_id, on_duty_until)
               VALUES (%s, %s, %s, least(now() + make_interval(hours => %s),
                                         (SELECT expires_at FROM staff_session WHERE id = %s AND user_id = %s)))
               ON CONFLICT (outlet_id, user_id)
               DO UPDATE SET on_duty_until = EXCLUDED.on_duty_until, updated_at = now()""",
            [tenant_id, outlet_id, user_id, settings.SERVICE_TIMINGS["DUTY_HOURS"], session_id, user_id],
        )
        audit(tenant_id, outlet_id, user_id, "duty.on", "staff_user", user_id)
        append_event(tenant_id, outlet_id, "duty.changed", {"user_id": str(user_id), "on_duty": True})


def go_off_duty(tenant_id, outlet_id, user_id, actor_id):
    """Their tables lose their waiter and the tasks they have not answered return to the pool.
    Tasks they acknowledged stay with them and show on the manager's attention list.
    Returns False for someone who was not on duty."""
    with transaction.atomic():
        if not on_duty(outlet_id, user_id):
            return False
        _give_up_section(outlet_id, user_id)
        execute("UPDATE floor_duty SET on_duty_until = now(), updated_at = now() WHERE outlet_id = %s AND user_id = %s",
                [outlet_id, user_id])
        audit(tenant_id, outlet_id, actor_id, "duty.off", "staff_user", user_id)
        append_event(tenant_id, outlet_id, "duty.changed", {"user_id": str(user_id), "on_duty": False})
    return True


def end_duty_without_role(tenant_id, user_id, actor_id):
    """After a membership change: off duty wherever the person no longer holds a role that may be on
    duty. Guest transactions cannot read staff_membership, so routing trusts floor_duty; this hook
    and off_duty_everywhere are what keep it honest."""
    rows = all_rows(
        """SELECT fd.outlet_id FROM floor_duty fd
           WHERE fd.tenant_id = %s AND fd.user_id = %s AND fd.on_duty_until > now()
             AND NOT EXISTS (SELECT 1 FROM staff_membership m
                             WHERE m.user_id = fd.user_id AND m.tenant_id = fd.tenant_id AND m.active
                               AND m.role IN ('OWNER', 'MANAGER', 'WAITER')
                               AND (m.outlet_id IS NULL OR m.outlet_id = fd.outlet_id))
           ORDER BY fd.outlet_id""",
        [tenant_id, user_id],
    )
    for row in rows:
        go_off_duty(tenant_id, row["outlet_id"], user_id, actor_id)


def off_duty_everywhere(user_id):
    """Off duty in every outlet of the account: for when the person's last session has ended (the
    last sign-out, "sign out of all devices", a new password). The caller has set app.staff_id to
    user_id, which makes the member's own memberships readable. Leaves a staff-only context behind."""
    tenants = all_rows("SELECT DISTINCT tenant_id FROM staff_membership WHERE user_id = %s AND active", [user_id])
    for tenant in tenants:
        TenantContext.set(tenant_id=tenant["tenant_id"], staff_id=user_id)
        outlets = all_rows("""SELECT outlet_id FROM floor_duty WHERE user_id = %s AND on_duty_until > now()
                              ORDER BY outlet_id""", [user_id])
        for row in outlets:
            go_off_duty(tenant["tenant_id"], row["outlet_id"], user_id, user_id)
    TenantContext.set(staff_id=user_id)


def off_duty_after_sign_out(user_id):
    """For the sign-out routes, after the sessions are revoked. Signing out must work even if this
    fails: duty also ends by itself, and a new duty gives up whatever an old one left behind."""
    try:
        off_duty_everywhere(user_id)
    except Exception:
        logger.exception("Could not take the member off duty at sign-out")
        TenantContext.set(staff_id=user_id)


def duty_snapshot(outlet_id):
    """Everyone on duty at the outlet, with the tables of their section."""
    return all_rows(
        """SELECT fd.user_id, u.full_name, fd.on_duty_until,
                  coalesce((SELECT jsonb_agg(dt.id ORDER BY dt.label) FROM dining_table dt
                            WHERE dt.outlet_id = fd.outlet_id AND dt.waiter_id = fd.user_id AND dt.active),
                           '[]'::jsonb) AS table_ids
           FROM floor_duty fd JOIN staff_user u ON u.id = fd.user_id
           WHERE fd.outlet_id = %s AND fd.on_duty_until > now()
           ORDER BY u.full_name, fd.user_id""",
        [outlet_id],
    )


def set_table_waiter(table_id, actor_id, roles, user_id):
    """Put a table into someone's section (user_id) or take it out of every section (None).
    A waiter may take a table nobody on duty holds and drop their own; a manager moves any table."""
    with transaction.atomic():
        table = one(
            """SELECT dt.id, dt.tenant_id, dt.outlet_id, dt.waiter_id,
                      (fd.on_duty_until > now()) IS TRUE AS waiter_on_duty
               FROM dining_table dt
               LEFT JOIN floor_duty fd ON fd.outlet_id = dt.outlet_id AND fd.user_id = dt.waiter_id
               WHERE dt.id = %s AND dt.active FOR UPDATE OF dt""",
            [table_id],
        )
        if not table:
            raise DomainError("TABLE_NOT_FOUND", "Table not found.", 404)
        if not roles & MANAGERS:
            if user_id is None and table["waiter_id"] != actor_id:
                raise DomainError("FORBIDDEN", "You can only drop a table of your own section.", 403)
            if user_id is not None and user_id != actor_id:
                raise DomainError("FORBIDDEN", "Only a manager gives a table to someone else.", 403)
            if user_id is not None and table["waiter_id"] not in (None, actor_id) and table["waiter_on_duty"]:
                raise DomainError("TABLE_TAKEN", "Another waiter has this table. Ask a manager to move it.", 409)
        if user_id is not None and not on_duty(table["outlet_id"], user_id):
            raise DomainError("NOT_ON_DUTY", "That person is not on duty at this outlet.", 409)
        execute("UPDATE dining_table SET waiter_id = %s, updated_at = now() WHERE id = %s", [user_id, table_id])
        audit(table["tenant_id"], table["outlet_id"], actor_id, "table.waiter_changed", "dining_table", table_id,
              before={"waiter_id": str(table["waiter_id"]) if table["waiter_id"] else None},
              after={"waiter_id": str(user_id) if user_id else None})
        append_event(table["tenant_id"], table["outlet_id"], "table.waiter_changed",
                     {"table_id": str(table_id), "waiter_id": str(user_id) if user_id else None})
    return {"table_id": table_id, "waiter_id": user_id}


# --- the guest's side of a call ----------------------------------------------------------------

def request_service(access, kind_code, reasons, note):
    """A guest calls the team: allowed as soon as they have scanned, even while ordering is paused.
    One active call per visit and kind: a second phone gets the first one's call back, with its
    reasons merged in. Returns (the request as the guest may see it, created)."""
    with transaction.atomic():
        table = one(services.TABLE_FOR_UPDATE, [access["table_id"]])
        guest = services.locked_access(table, access["id"])
        if not services.serving(table):
            raise DomainError("TABLE_UNAVAILABLE", "This table is not in use. Please ask a team member.", 409)
        visit = services.active_visit(table["id"])
        if guest["visit_id"] and (not visit or guest["visit_id"] != visit["id"]):
            raise DomainError("VISIT_CLOSED", "This table visit has ended. Scan the QR code again.", 409)
        if kind_code == "BILL":
            billable = visit and visit["status"] != "PENDING" and one(
                "SELECT 1 AS found FROM orders WHERE visit_id = %s LIMIT 1", [visit["id"]])
            if not billable:
                raise DomainError("NOTHING_TO_BILL", "There is nothing to bill at this table yet.", 409)
        events = []
        if not visit:
            # Under either gate a call cannot confirm the guests are really here: staff do that.
            visit = services.start_visit(table, "OPEN" if table["visit_gate"] == "NONE" else "PENDING")
            if visit["status"] == "PENDING":
                events.append(("visit.pending", {"visit_id": str(visit["id"]), "table_id": str(table["id"])}))
        services.bind_access(guest, visit["id"])
        existing = one(
            """SELECT id, reasons, note FROM service_request
               WHERE visit_id = %s AND kind = %s AND status <> 'RESOLVED' FOR UPDATE""",
            [visit["id"], kind_code],
        )
        if existing:
            request_id = existing["id"]
            merged = existing["reasons"] + [reason for reason in reasons if reason not in existing["reasons"]]
            kept_note = existing["note"] or note
            if merged != existing["reasons"] or kept_note != existing["note"]:
                execute("UPDATE service_request SET reasons = %s, note = %s WHERE id = %s",
                        [merged, kept_note, request_id])
                events.append(("service_request.updated", {"request_id": str(request_id)}))
        else:
            waiter_id = route(table["id"])
            request_id = one(
                """INSERT INTO service_request(tenant_id, outlet_id, visit_id, browser_access_id, kind,
                                               reasons, note, assigned_to_id, assigned_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CASE WHEN %s::uuid IS NULL THEN NULL ELSE now() END)
                   RETURNING id""",
                [table["tenant_id"], table["outlet_id"], visit["id"], access["id"], kind_code,
                 reasons, note, waiter_id, waiter_id],
            )["id"]
            events.append(("service_request.opened", {"request_id": str(request_id), "kind": kind_code}))
        emit(table["tenant_id"], table["outlet_id"], events, visit["id"])
        saved = one(
            """SELECT id, kind, status, reasons, note, requested_at,
                      CASE WHEN status = 'ACKNOWLEDGED' THEN acknowledged_name END AS acknowledged_name
               FROM service_request WHERE id = %s""",
            [request_id],
        )
    return saved, not existing


# --- staff actions on a task -------------------------------------------------------------------

def _locked(kind, task_id):
    """Find the task's table without a lock, lock the table row, then the task, and read it again."""
    found = one(f"SELECT dv.table_id FROM {kind.table} t JOIN dining_visit dv ON dv.id = t.visit_id WHERE t.id = %s",
                [task_id])
    if not found:
        raise DomainError(kind.not_found, f"{kind.label} not found.", 404)
    one("SELECT id FROM dining_table WHERE id = %s FOR UPDATE", [found["table_id"]])
    task = one(
        f"""SELECT t.*, dv.table_id, u.full_name AS assignee_name,
                   (fd.on_duty_until > now()) IS TRUE AS assignee_on_duty,
                   extract(epoch FROM now() - t.assigned_at) AS assigned_seconds
            FROM {kind.table} t JOIN dining_visit dv ON dv.id = t.visit_id
            LEFT JOIN staff_user u ON u.id = t.assigned_to_id
            LEFT JOIN floor_duty fd ON fd.outlet_id = t.outlet_id AND fd.user_id = t.assigned_to_id
            WHERE t.id = %s FOR UPDATE OF t""",
        [task_id],
    )
    if task["table_id"] != found["table_id"]:
        raise DomainError("REVISION_CONFLICT", "This visit has just moved to another table. Refresh and try again.", 409)
    return task


def _require_active(task):
    if task["status"] not in ("OPEN", "ACKNOWLEDGED"):
        raise DomainError("TASK_CLOSED", "This task is already finished.", 409)


def _taken(task):
    return DomainError("TASK_TAKEN", f"{first_name(task['assignee_name'])} has this one.", 409,
                       {"holder_name": first_name(task["assignee_name"])})


def _payload(kind, task, **extra):
    payload = {kind.id_key: str(task["id"]), **extra}
    if kind.table == "delivery_task":
        payload["table_id"] = str(task["table_id"])
    return payload


def _summary(kind, task_id):
    return one(f"SELECT id, status, assigned_to_id, assigned_at, acknowledged_at FROM {kind.table} WHERE id = %s",
               [task_id])


def _reset(kind, task_id, assignee_id, assigned_by_id):
    """Back to OPEN with this assignee, or with none. Whoever now holds it has not reacted yet."""
    clear_name = ", acknowledged_name = NULL" if kind.names else ""
    execute(
        f"""UPDATE {kind.table} SET status = 'OPEN', assigned_to_id = %s, assigned_by_id = %s,
                assigned_at = CASE WHEN %s::uuid IS NULL THEN NULL ELSE now() END,
                acknowledged_at = NULL{clear_name} WHERE id = %s""",
        [assignee_id, assigned_by_id, assignee_id, task_id],
    )


def _waiter_may_finish(task, actor_id):
    """A waiter finishes their own task, or one that nobody on duty holds while they are on duty
    themselves. Returns True when they must be recorded as its assignee."""
    if task["assigned_to_id"] == actor_id:
        return False
    if task["assigned_to_id"] is not None and task["assignee_on_duty"]:
        raise _taken(task)
    if not on_duty(task["outlet_id"], actor_id):
        raise DomainError("NOT_ON_DUTY", "Go on duty to take tasks.", 409)
    return True


def assign(kind_name, task_id, actor_id, user_id):
    """A manager gives a task to someone on duty, or returns it to the pool (user_id None).
    An acknowledged task becomes OPEN again: its new holder has to claim it."""
    kind = KINDS[kind_name]
    with transaction.atomic():
        task = _locked(kind, task_id)
        _require_active(task)
        if user_id is not None and not on_duty(task["outlet_id"], user_id):
            raise DomainError("NOT_ON_DUTY", "That person is not on duty at this outlet.", 409)
        _reset(kind, task_id, user_id, actor_id if user_id else None)
        assignee = str(user_id) if user_id else None
        audit(task["tenant_id"], task["outlet_id"], actor_id, f"{kind.event}.assigned", kind.table, task_id,
              before={"assigned_to_id": str(task["assigned_to_id"]) if task["assigned_to_id"] else None,
                      "status": task["status"]},
              after={"assigned_to_id": assignee, "status": "OPEN"})
        events = [(f"{kind.event}.assigned", _payload(kind, task, assigned_to_id=assignee))]
        if task["status"] == "ACKNOWLEDGED":
            # Guests were told a name. This event is on their allow-list; .assigned is not.
            events.append((f"{kind.event}.released", _payload(kind, task)))
        emit(task["tenant_id"], task["outlet_id"], events, task["visit_id"])
        return _summary(kind, task_id)


def claim(kind_name, task_id, principal, roles):
    """ "On my way" / "Got it": the task now has one named person. Allowed for its assignee; for
    anyone on duty when it is unassigned, its assignee is off duty (even one who had answered: the
    guest must not keep reading the name of someone who has left), or the assignee has not reacted
    within the escalation time; and for a manager on duty at any time while nobody has answered."""
    kind = KINDS[kind_name]
    with transaction.atomic():
        task = _locked(kind, task_id)
        _require_active(task)
        mine = task["assigned_to_id"] == principal.id
        if task["status"] == "ACKNOWLEDGED":
            if mine:
                return _summary(kind, task_id)
            if task["assignee_on_duty"]:
                raise _taken(task)
        if not on_duty(task["outlet_id"], principal.id):
            raise DomainError("NOT_ON_DUTY", "Go on duty to take tasks.", 409)
        # An answered task gets here only when its holder is off duty, which makes it free.
        free = (task["assigned_to_id"] is None or mine or not task["assignee_on_duty"]
                or task["assigned_seconds"] >= settings.SERVICE_TIMINGS[kind.escalate])
        if not free and not roles & MANAGERS:
            raise _taken(task)
        set_name, name = (", acknowledged_name = %s", [first_name(principal.full_name)]) if kind.names else ("", [])
        # The CASE expressions read the row as it was: a self-claim or take-over starts a new assignment.
        execute(
            f"""UPDATE {kind.table} SET status = 'ACKNOWLEDGED', assigned_to_id = %s,
                    assigned_by_id = CASE WHEN assigned_to_id = %s THEN assigned_by_id END,
                    assigned_at = CASE WHEN assigned_to_id = %s THEN assigned_at ELSE now() END,
                    acknowledged_at = now(){set_name} WHERE id = %s""",
            [principal.id, principal.id, principal.id, *name, task_id],
        )
        audit(task["tenant_id"], task["outlet_id"], principal.id, f"{kind.event}.acknowledged", kind.table, task_id,
              before={"assigned_to_id": str(task["assigned_to_id"]) if task["assigned_to_id"] else None})
        emit(task["tenant_id"], task["outlet_id"], [(f"{kind.event}.acknowledged", _payload(kind, task))],
             task["visit_id"])
        return _summary(kind, task_id)


def release(kind_name, task_id, actor_id):
    """ "Can't do it": the person holding a task hands it back to the pool."""
    kind = KINDS[kind_name]
    with transaction.atomic():
        task = _locked(kind, task_id)
        _require_active(task)
        if task["assigned_to_id"] != actor_id:
            raise DomainError("FORBIDDEN", "Only the person holding a task can release it.", 403)
        _reset(kind, task_id, None, None)
        audit(task["tenant_id"], task["outlet_id"], actor_id, f"{kind.event}.released", kind.table, task_id)
        emit(task["tenant_id"], task["outlet_id"], [(f"{kind.event}.released", _payload(kind, task))],
             task["visit_id"])
        return _summary(kind, task_id)


def resolve_request(request_id, actor_id, roles):
    """ "Done". Owners, managers and cashiers resolve any call. A waiter resolves their own, or one
    nobody on duty holds, and is then recorded as its assignee. Repeating it changes nothing."""
    kind = KINDS["request"]
    with transaction.atomic():
        task = _locked(kind, request_id)
        if task["status"] != "RESOLVED":
            take = False if roles & DESK_ROLES else _waiter_may_finish(task, actor_id)
            execute(
                """UPDATE service_request SET status = 'RESOLVED', resolved_at = now(), resolved_by_id = %s,
                       assigned_to_id = CASE WHEN %s THEN %s ELSE assigned_to_id END,
                       assigned_by_id = CASE WHEN %s THEN NULL ELSE assigned_by_id END,
                       assigned_at = CASE WHEN %s THEN now() ELSE assigned_at END
                   WHERE id = %s""",
                [actor_id, take, actor_id, take, take, request_id],
            )
            audit(task["tenant_id"], task["outlet_id"], actor_id, "service_request.resolved", "service_request", request_id)
            append_event(task["tenant_id"], task["outlet_id"], "service_request.resolved",
                         {"request_id": str(request_id)}, task["visit_id"])
        return {"id": request_id, "status": "RESOLVED"}


# --- delivery ----------------------------------------------------------------------------------

def sync_delivery(visit_id, actor_id, cause):
    """Keep the visit's delivery task in step with its ready units. Call in every transaction that
    changes a bucket: after the line update, with the table row locked, before appending events.

    cause: the state the units moved to. Emptying the task by serving closes it DONE; emptying it
    any other way (cancel, undo) closes it CANCELLED. Returns the events for the caller to append.
    """
    visit = one("SELECT tenant_id, outlet_id, table_id FROM dining_visit WHERE id = %s", [visit_id])
    ready = one(
        """SELECT coalesce(sum(ol.ready_qty), 0) AS units
           FROM order_line ol JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = %s""",
        [visit_id],
    )["units"]
    task = one("SELECT id FROM delivery_task WHERE visit_id = %s AND status IN ('OPEN','ACKNOWLEDGED') FOR UPDATE",
               [visit_id])
    table_id = str(visit["table_id"])
    if ready > 0 and not task:
        waiter_id = route(visit["table_id"])
        task = one(
            """INSERT INTO delivery_task(tenant_id, outlet_id, visit_id, assigned_to_id, assigned_at)
               VALUES (%s, %s, %s, %s, CASE WHEN %s::uuid IS NULL THEN NULL ELSE now() END) RETURNING id""",
            [visit["tenant_id"], visit["outlet_id"], visit_id, waiter_id, waiter_id],
        )
        return [("delivery.opened", {"task_id": str(task["id"]), "table_id": table_id,
                                     "assigned_to_id": str(waiter_id) if waiter_id else None})]
    if ready == 0 and task:
        status = "DONE" if cause == "SERVED" else "CANCELLED"
        execute("UPDATE delivery_task SET status = %s, closed_at = now(), closed_by_id = %s WHERE id = %s",
                [status, actor_id, task["id"]])
        return [(f"delivery.{status.lower()}", {"task_id": str(task["id"]), "table_id": table_id})]
    return []


def serve_delivery(task_id, actor_id, roles, served):
    """ "Served" on a task: what the waiter was shown has reached the table. served is what their
    screen listed, {line_id: ready units}. Exactly those units move; food that became ready after
    the waiter left the pass stays ready and becomes a new task, routed like any other. A listed
    line that no longer has that many ready units (an undo, a cancellation) is a conflict: the
    screen refetches. Each line gets its own ledger row and line.progress event, exactly as if it
    had been tapped by itself."""
    kind = KINDS["delivery"]
    with transaction.atomic():
        task = _locked(kind, task_id)
        _require_active(task)
        take = False if roles & MANAGERS else _waiter_may_finish(task, actor_id)
        status = one("SELECT status FROM dining_visit WHERE id = %s", [task["visit_id"]])["status"]
        if status not in ("OPEN", "CHECKOUT"):
            raise DomainError("VISIT_CLOSED", "This visit is closed.", 409)
        ready = all_rows(
            """SELECT ol.* FROM order_line ol JOIN orders o ON o.id = ol.order_id
               WHERE o.visit_id = %s AND ol.id = ANY(%s) ORDER BY ol.id FOR UPDATE OF ol""",
            [task["visit_id"], list(served)],
        )
        if len(ready) != len(served) or any(line["ready_qty"] < served[line["id"]] for line in ready):
            raise DomainError("REVISION_CONFLICT", "The food at the pass has changed. Check the list and try again.", 409)
        if take:
            execute("UPDATE delivery_task SET assigned_to_id = %s, assigned_by_id = NULL, assigned_at = now() WHERE id = %s",
                    [actor_id, task_id])
        for order_id in sorted({line["order_id"] for line in ready}):
            lines.see_order(order_id, actor_id)
        events = []
        for line in ready:
            lines.apply_move(line, actor_id, "READY", "SERVED", served[line["id"]])
            events.append(lines.progress_event(line["id"], "SERVED", served[line["id"]]))
        # This delivery is done whatever else is at the pass by now: what is left opens a new task.
        execute("UPDATE delivery_task SET status = 'DONE', closed_at = now(), closed_by_id = %s WHERE id = %s",
                [actor_id, task_id])
        events.append(("delivery.done", _payload(kind, task)))
        events += sync_delivery(task["visit_id"], actor_id, "SERVED")
        audit(task["tenant_id"], task["outlet_id"], actor_id, "delivery.served", "delivery_task", task_id,
              after={"lines": len(ready)})
        emit(task["tenant_id"], task["outlet_id"], events, task["visit_id"])
        return _summary(kind, task_id)


# --- what the staff screens read ---------------------------------------------------------------

def _tasks(kind, outlet_id):
    """Active tasks of visits that are still going on: nobody can act on a task of an ended visit."""
    return all_rows(
        f"""SELECT t.id, t.visit_id, dv.table_id, dt.label AS table_label, t.status, {kind.columns},
                   t.assigned_to_id, u.full_name AS assigned_to_name, t.assigned_by_id, t.assigned_at,
                   t.acknowledged_at, (fd.on_duty_until > now()) IS TRUE AS assignee_on_duty
            FROM {kind.table} t JOIN dining_visit dv ON dv.id = t.visit_id
            JOIN dining_table dt ON dt.id = dv.table_id
            LEFT JOIN staff_user u ON u.id = t.assigned_to_id
            LEFT JOIN floor_duty fd ON fd.outlet_id = t.outlet_id AND fd.user_id = t.assigned_to_id
            WHERE t.outlet_id = %s AND t.status IN ('OPEN','ACKNOWLEDGED') AND dv.status = ANY(%s)
            ORDER BY created_at, t.id""",
        [outlet_id, list(kind.visits)],
    )


def _deliveries(outlet_id):
    """Active delivery tasks, each with what it contains now: the ready lines of its visit."""
    tasks = _tasks(KINDS["delivery"], outlet_id)
    ready = all_rows(
        """SELECT o.visit_id, ol.id AS line_id, ol.order_id, ol.item_name_snapshot AS item_name,
                  ol.variant_name_snapshot AS variant_name, ol.ready_qty, ol.revision
           FROM order_line ol JOIN orders o ON o.id = ol.order_id
           WHERE o.visit_id = ANY(%s) AND ol.ready_qty > 0 ORDER BY o.placed_at, o.id, ol.created_at, ol.id""",
        [[task["visit_id"] for task in tasks]],
    ) if tasks else []
    for task in tasks:
        task["lines"] = [line for line in ready if line["visit_id"] == task["visit_id"]]
    return tasks


def _pending_visits(outlet_id):
    """Tables waiting for staff to confirm their guests, with what those guests asked for."""
    visits = all_rows(
        """SELECT dv.id AS visit_id, dv.table_id, dt.label AS table_label, dt.waiter_id, dv.started_at
           FROM dining_visit dv JOIN dining_table dt ON dt.id = dv.table_id
           WHERE dv.outlet_id = %s AND dv.status = 'PENDING' ORDER BY dv.started_at, dv.id""",
        [outlet_id],
    )
    held = all_rows(
        """SELECT o.visit_id, o.id AS order_id, o.display_ref, ol.item_name_snapshot AS item_name,
                  ol.variant_name_snapshot AS variant_name, ol.quantity, ol.notes
           FROM order_line ol JOIN orders o ON o.id = ol.order_id
           WHERE o.visit_id = ANY(%s) ORDER BY o.placed_at, o.id, ol.created_at, ol.id""",
        [[visit["visit_id"] for visit in visits]],
    ) if visits else []
    for visit in visits:
        visit["lines"] = [line for line in held if line["visit_id"] == visit["visit_id"]]
    return visits


def tasks_snapshot(outlet_id):
    """One read for the kitchen, waiter and floor screens. timings and now let them colour ages
    exactly as the server judges them, whatever the device's clock says."""
    return {"outlet_id": outlet_id,
            "requests": _tasks(KINDS["request"], outlet_id),
            "deliveries": _deliveries(outlet_id),
            "pending_visits": _pending_visits(outlet_id),
            "duty": duty_snapshot(outlet_id),
            "timings": dict(settings.SERVICE_TIMINGS),
            "now": timezone.now()}
