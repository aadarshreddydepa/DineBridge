"""Who is responsible for what on the floor: duty, table sections, waiter calls and delivery tasks.

A task is a service_request (a guest's call) or a delivery_task (ready food for one visit). Both
have the same lifecycle, written once here:

    OPEN (maybe assigned, nobody has reacted) -> ACKNOWLEDGED (one named person) -> closed

Lock order for every task action: the dining_table row, then the task row, events last.
"""
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction

from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.context import TenantContext
from api.security.policy import MANAGERS
from api.services import append_event, audit

DUTY_ROLES = frozenset({"OWNER", "MANAGER", "WAITER"})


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


# Filled in by the tasks that add each kind of task: calls (service_request), deliveries (delivery_task).
KINDS = {}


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


def go_on_duty(tenant_id, outlet_id, user_id):
    with transaction.atomic():
        execute(
            """INSERT INTO floor_duty(tenant_id, outlet_id, user_id, on_duty_until)
               VALUES (%s, %s, %s, now() + make_interval(hours => %s))
               ON CONFLICT (outlet_id, user_id)
               DO UPDATE SET on_duty_until = EXCLUDED.on_duty_until, updated_at = now()""",
            [tenant_id, outlet_id, user_id, settings.SERVICE_TIMINGS["DUTY_HOURS"]],
        )
        audit(tenant_id, outlet_id, user_id, "duty.on", "staff_user", user_id)
        append_event(tenant_id, outlet_id, "duty.changed", {"user_id": str(user_id), "on_duty": True})


def go_off_duty(tenant_id, outlet_id, user_id, actor_id):
    """Their tables lose their waiter and the tasks they have not answered return to the pool.
    Tasks they acknowledged stay with them and show on the manager's attention list.
    Tables are locked before tasks, in ID order. Returns False for someone who was not on duty."""
    with transaction.atomic():
        if not on_duty(outlet_id, user_id):
            return False
        all_rows("SELECT id FROM dining_table WHERE outlet_id = %s AND waiter_id = %s ORDER BY id FOR UPDATE",
                 [outlet_id, user_id])
        execute("UPDATE dining_table SET waiter_id = NULL, updated_at = now() WHERE outlet_id = %s AND waiter_id = %s",
                [outlet_id, user_id])
        for kind in KINDS.values():
            execute(f"""UPDATE {kind.table} SET assigned_to_id = NULL, assigned_by_id = NULL, assigned_at = NULL
                        WHERE outlet_id = %s AND assigned_to_id = %s AND status = 'OPEN'""", [outlet_id, user_id])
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
    """Sign-out: off duty in every outlet of the account. The caller has set app.staff_id to user_id,
    which makes the member's own memberships readable. Leaves a staff-only context behind."""
    tenants = all_rows("SELECT DISTINCT tenant_id FROM staff_membership WHERE user_id = %s AND active", [user_id])
    for tenant in tenants:
        TenantContext.set(tenant_id=tenant["tenant_id"], staff_id=user_id)
        outlets = all_rows("""SELECT outlet_id FROM floor_duty WHERE user_id = %s AND on_duty_until > now()
                              ORDER BY outlet_id""", [user_id])
        for row in outlets:
            go_off_duty(tenant["tenant_id"], row["outlet_id"], user_id, user_id)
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
