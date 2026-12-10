"""Races of the service flow, on real concurrent connections. Every test commits, so each uses a
restaurant with a slug no other test uses and the `committed` fixture.

How a race is made to overlap, and to fail fast: see race()."""
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import DatabaseError, connection, connections

from api import dispatch, services, staff, visits
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.principals import StaffPrincipal
from tests.factory import make_restaurant, make_staff, make_table, set_ctx

pytestmark = [pytest.mark.concurrency, pytest.mark.django_db(transaction=True)]
WAITER = frozenset({"WAITER"})
OWNER = frozenset({"OWNER"})
# A deadlock is reported by PostgreSQL after one second (deadlock_timeout). Anything else that
# waits this long for a lock, or runs this long, is a hang: the statement is cancelled and the
# test fails with the database's own message instead of stalling the suite.
LOCK_TIMEOUT = "10s"
STATEMENT_TIMEOUT = "20s"
GATE_SECONDS = 3


def restaurant():
    return make_restaurant(f"flow-{uuid.uuid4().hex[:8]}")


def _waiting(cursor):
    """How many connections to this database are waiting for a lock right now."""
    cursor.execute("SELECT pg_stat_clear_snapshot()")  # the activity view is otherwise frozen for the transaction
    cursor.execute("""SELECT count(DISTINCT l.pid) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
                      WHERE NOT l.granted AND a.datname = current_database()""")
    return cursor.fetchone()[0]


def _until_waiting(cursor, count, required):
    deadline = time.monotonic() + GATE_SECONDS
    while _waiting(cursor) < count:
        if time.monotonic() > deadline:
            assert not required, f"fewer than {count} racing job(s) reached the gate within {GATE_SECONDS}s"
            return
        time.sleep(0.02)  # the main thread polling the lock table; no test waits on a clock


def race(*jobs, gate=None, lead=None, queue=None):
    """Run every (context, work) job on its own thread, and so its own connection. context: the
    arguments of set_ctx for that connection. Returns one result per job: "ok", or the code of the
    DomainError it raised. A database error (deadlock, lock or statement timeout, a constraint)
    fails the test.

    gate: (tenant_id, table, key column, id) of a row the main thread locks on a connection of its
    own before the jobs start, and lets go of once `queue` of them (all, unless given) are waiting
    for a lock. Every job has then done whatever it does before that lock and is stuck behind the
    same row: the jobs overlap for certain, at the worst moment, instead of probably. gate_of() is
    a table row, the first lock of every state change; mutex_of() is the outlet's event mutex, the
    last one, so a job waiting there still holds every lock it took.

    lead: the index of the job that must reach the gate first. PostgreSQL hands a row lock to its
    waiters in the order they arrived, so the lead goes first and the others act on what it left.
    A test that takes `lead` as a parameter proves both orders. Without it the jobs are released
    together and either order may happen."""
    assert lead is None or gate, "a lead needs a gate to queue at"
    barrier = Barrier(len(jobs), timeout=30) if lead is None else None

    def run(job):
        context, work = job
        try:
            set_ctx(*context)
            execute("SELECT set_config('lock_timeout', %s, false), set_config('statement_timeout', %s, false)",
                    [LOCK_TIMEOUT, STATEMENT_TIMEOUT])
            if barrier:
                barrier.wait()
            work()
            return "ok"
        except DomainError as error:
            return error.code
        except DatabaseError as error:
            raise AssertionError(f"a racing job failed in the database (deadlock, hang or constraint): {error}") from error
        finally:
            connections.close_all()

    held = None
    if gate:
        tenant_id, table, column, row_id = gate  # names from gate_of / mutex_of below, never from data
        held = connection.copy()
        held.set_autocommit(False)
        with held.cursor() as cursor:
            cursor.execute("SELECT set_config('app.tenant_id', %s, false)", [str(tenant_id)])
            cursor.execute(f"SELECT 1 FROM {table} WHERE {column} = %s FOR UPDATE", [row_id])
            assert cursor.fetchone() is not None, "the gate found no row to hold"
    try:
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futures = {}
            try:
                if lead is not None:
                    futures[lead] = pool.submit(run, jobs[lead])
                    with held.cursor() as cursor:
                        _until_waiting(cursor, 1, required=True)
                for index, job in enumerate(jobs):
                    if index != lead:
                        futures[index] = pool.submit(run, job)
                if held:
                    with held.cursor() as cursor:
                        _until_waiting(cursor, queue or len(jobs), required=lead is not None)
            finally:
                if held:
                    held.rollback()  # open the gate, whatever happened: the threads must be able to finish
            return [futures[index].result(timeout=60) for index in range(len(jobs))]
    finally:
        if held:
            held.close()


def accesses(r, count, table_id=None):
    """count guest accesses at a table, as the rows authenticate_guest would hand to a view."""
    table_id = table_id or r.table_id
    set_ctx(r.tenant_id)
    for _ in range(count):
        execute("""INSERT INTO browser_access(tenant_id, outlet_id, table_id, expected_visit_number,
                                              token_hash, expires_at)
                   SELECT tenant_id, outlet_id, id, next_visit_number, sha256(%s::bytea), now() + interval '12 hours'
                   FROM dining_table WHERE id = %s""", [uuid.uuid4().hex.encode(), table_id])
    return all_rows("""SELECT id, tenant_id, outlet_id, table_id, visit_id, expected_visit_number,
                              expires_at, revoked_at FROM browser_access WHERE table_id = %s ORDER BY id""", [table_id])


def reread(access):
    """The access as the guest's next request would load it."""
    return one("""SELECT id, tenant_id, outlet_id, table_id, visit_id, expected_visit_number,
                         expires_at, revoked_at FROM browser_access WHERE id = %s""", [access["id"]])


def payload(r):
    return {"lines": [{"offering_id": r.offering_id, "quantity": 2, "expected_version": 1,
                       "expected_price_paise": 29900, "option_ids": [], "notes": ""}]}


def key():
    return f"race-{uuid.uuid4().hex}"


def waiter_on_duty(r, name):
    """A waiter on duty, as the principal a route would act for."""
    email = f"{name}-{uuid.uuid4().hex[:8]}@flow.invalid"
    user_id, _ = make_staff(r, "WAITER", email, full_name=f"{name.title()} Tester")
    set_ctx(r.tenant_id, r.owner_id)
    execute("""INSERT INTO floor_duty(tenant_id, outlet_id, user_id, on_duty_until)
               VALUES (%s, %s, %s, now() + interval '1 hour')""", [r.tenant_id, r.outlet_id, user_id])
    return StaffPrincipal(id=user_id, email=email, full_name=f"{name.title()} Tester", session_id=uuid.uuid4())


def staff_ctx(r):
    set_ctx(r.tenant_id, r.owner_id)


def gate_of(r, table_id=None):
    return r.tenant_id, "dining_table", "id", table_id or r.table_id


def mutex_of(r):
    return r.tenant_id, "outlet_event_mutex", "outlet_id", r.outlet_id


BOTH_ORDERS = pytest.mark.parametrize("lead", [0, 1])


def ordered_line(r, to_state=None, table_id=None):
    """One guest order of two units, moved by the owner as far as to_state. Returns (line_id, visit_id)."""
    order_id, _ = services.place_order(accesses(r, 1, table_id)[-1], payload(r), key())
    staff_ctx(r)
    line_id = one("SELECT id FROM order_line WHERE order_id = %s", [order_id])["id"]
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        if to_state is None or revision > ("PREPARING", "READY", "SERVED").index(to_state) + 1:
            break
        staff.progress_line(line_id, r.owner_id, state, 2, revision, "")
    return line_id, one("SELECT visit_id FROM orders WHERE id = %s", [order_id])["visit_id"]


def line_state(line_id):
    return one("""SELECT queued_qty, preparing_qty, ready_qty, served_qty, cancelled_qty, revision
                  FROM order_line WHERE id = %s""", [line_id])


def assert_ledger_matches(line_id):
    """Every change of the line's revision has exactly one ledger row, in order, and no row is extra."""
    revisions = [row["line_revision"] for row in all_rows(
        "SELECT line_revision FROM line_progress_event WHERE line_id = %s ORDER BY id", [line_id])]
    assert revisions == list(range(2, line_state(line_id)["revision"] + 1)), revisions


def active_tasks(r):
    return all_rows("""SELECT id, status, assigned_to_id FROM delivery_task
                       WHERE outlet_id = %s AND status IN ('OPEN','ACKNOWLEDGED')""", [r.outlet_id])


def events(r, event_type):
    return one("SELECT count(*) AS n FROM domain_event WHERE outlet_id = %s AND event_type = %s",
               [r.outlet_id, event_type])["n"]


# --- waiters and tasks ---------------------------------------------------------------------------

def test_two_waiters_claiming_one_call_leave_exactly_one_holder(committed):
    r = restaurant()
    ravi, asha = waiter_on_duty(r, "ravi"), waiter_on_duty(r, "asha")
    set_ctx(r.tenant_id)
    request, _ = dispatch.request_service(accesses(r, 1)[0], "WAITER", [], "")
    results = race(*[((r.tenant_id, waiter.id), lambda waiter=waiter: dispatch.claim("request", request["id"], waiter, WAITER))
                     for waiter in (ravi, asha)], gate=gate_of(r))
    assert sorted(results) == ["TASK_TAKEN", "ok"]
    staff_ctx(r)
    row = one("SELECT status, assigned_to_id, acknowledged_name FROM service_request WHERE id = %s", [request["id"]])
    winner = (ravi, asha)[results.index("ok")]
    assert row == {"status": "ACKNOWLEDGED", "assigned_to_id": winner.id, "acknowledged_name": winner.full_name.split()[0]}
    assert one("SELECT count(*) AS n FROM domain_event WHERE outlet_id = %s AND event_type = 'service_request.acknowledged'",
               [r.outlet_id])["n"] == 1
    assert one("SELECT count(*) AS n FROM audit_event WHERE outlet_id = %s AND action = 'service_request.acknowledged'",
               [r.outlet_id])["n"] == 1


def test_two_waiters_claiming_one_delivery_leave_exactly_one_holder(committed):
    r = restaurant()
    ravi, asha = waiter_on_duty(r, "ravi"), waiter_on_duty(r, "asha")
    line_id, _ = ordered_line(r, "READY")
    task_id = active_tasks(r)[0]["id"]
    results = race(*[((r.tenant_id, waiter.id), lambda waiter=waiter: dispatch.claim("delivery", task_id, waiter, WAITER))
                     for waiter in (ravi, asha)], gate=gate_of(r))
    assert sorted(results) == ["TASK_TAKEN", "ok"]
    staff_ctx(r)
    winner = (ravi, asha)[results.index("ok")]
    assert active_tasks(r) == [{"id": task_id, "status": "ACKNOWLEDGED", "assigned_to_id": winner.id}]
    assert events(r, "delivery.acknowledged") == 1 and events(r, "delivery.opened") == 1
    assert line_state(line_id)["ready_qty"] == 2  # claiming carries nothing: the food is still at the pass
    assert_ledger_matches(line_id)


@BOTH_ORDERS
def test_a_claim_racing_served_on_one_delivery_ends_in_one_consistent_state(committed, lead):
    r = restaurant()
    ravi, asha = waiter_on_duty(r, "ravi"), waiter_on_duty(r, "asha")
    set_ctx(r.tenant_id)
    order_id, _ = services.place_order(accesses(r, 1)[0], payload(r), f"serve-race-{uuid.uuid4().hex}")
    staff_ctx(r)
    line_id = one("SELECT id FROM order_line WHERE order_id = %s", [order_id])["id"]
    staff.progress_line(line_id, r.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(line_id, r.owner_id, "READY", 2, 2, "")
    task_id = one("SELECT id FROM delivery_task WHERE outlet_id = %s", [r.outlet_id])["id"]
    claimed, served = race(((r.tenant_id, ravi.id), lambda: dispatch.claim("delivery", task_id, ravi, WAITER)),
                           ((r.tenant_id, asha.id), lambda: dispatch.serve_delivery(task_id, asha.id, WAITER, {line_id: 2})),
                           gate=gate_of(r), lead=lead)
    staff_ctx(r)
    task = one("SELECT status, assigned_to_id FROM delivery_task WHERE id = %s", [task_id])
    line = one("SELECT ready_qty, served_qty FROM order_line WHERE id = %s", [line_id])
    assert (claimed, served, task, line) == [
        # Ravi answered first: the food is his, and still at the pass.
        ("ok", "TASK_TAKEN", {"status": "ACKNOWLEDGED", "assigned_to_id": ravi.id}, {"ready_qty": 2, "served_qty": 0}),
        # Asha served first: the task is finished and there is nothing left to claim.
        ("TASK_CLOSED", "ok", {"status": "DONE", "assigned_to_id": asha.id}, {"ready_qty": 0, "served_qty": 2})][lead]
    assert_ledger_matches(line_id)
    assert events(r, "delivery.done") == (1 if served == "ok" else 0)


@BOTH_ORDERS
@pytest.mark.parametrize("in_section", [True, False])
def test_going_off_duty_racing_a_claim_leaves_the_call_answered_or_in_the_pool(committed, in_section, lead):
    """in_section: the call's table is in the waiter's section, so both sides start with its row
    lock. Otherwise a manager gave them the call of a table that is not theirs: going off duty then
    changes the call without that table's lock, and the task's own row lock has to decide. That
    race is held at the event mutex instead, where the leader still holds the task row and the
    other is waiting for exactly that row."""
    r = restaurant()
    ravi = waiter_on_duty(r, "ravi")
    if in_section:
        execute("UPDATE dining_table SET waiter_id = %s WHERE id = %s", [ravi.id, r.table_id])
    set_ctx(r.tenant_id)
    request, _ = dispatch.request_service(accesses(r, 1)[0], "WAITER", [], "")
    staff_ctx(r)
    if not in_section:
        dispatch.assign("request", request["id"], r.owner_id, ravi.id)
    assert one("SELECT assigned_to_id FROM service_request WHERE id = %s", [request["id"]])["assigned_to_id"] == ravi.id

    off, claimed = race(((r.tenant_id, ravi.id), lambda: dispatch.go_off_duty(r.tenant_id, r.outlet_id, ravi.id, ravi.id)),
                        ((r.tenant_id, ravi.id), lambda: dispatch.claim("request", request["id"], ravi, WAITER)),
                        gate=gate_of(r) if in_section else mutex_of(r), lead=lead)
    staff_ctx(r)
    row = one("SELECT status, assigned_to_id, acknowledged_name FROM service_request WHERE id = %s", [request["id"]])
    assert off == "ok"
    assert (claimed, row) == [
        # He left first: the call is in the pool, and he can no longer take it.
        ("NOT_ON_DUTY", {"status": "OPEN", "assigned_to_id": None, "acknowledged_name": None}),
        # He answered just before leaving: it stays his, and shows on the manager's list.
        ("ok", {"status": "ACKNOWLEDGED", "assigned_to_id": ravi.id, "acknowledged_name": "Ravi"})][lead]
    assert dispatch.on_duty(r.outlet_id, ravi.id) is False
    assert one("SELECT waiter_id FROM dining_table WHERE id = %s", [r.table_id])["waiter_id"] is None
    assert events(r, "service_request.acknowledged") == (1 if claimed == "ok" else 0)


# --- guests ----------------------------------------------------------------------------------------

def test_two_guests_calling_at_once_at_an_empty_table_share_one_visit_and_one_call(committed):
    r = restaurant()
    first, second = accesses(r, 2)
    results = race(*[((r.tenant_id,), lambda access=access: dispatch.request_service(access, "WAITER", [], ""))
                     for access in (first, second)], gate=gate_of(r))
    assert results == ["ok", "ok"]
    staff_ctx(r)
    assert one("SELECT count(*) AS n FROM dining_visit WHERE table_id = %s", [r.table_id])["n"] == 1
    assert one("SELECT count(*) AS n FROM service_request WHERE outlet_id = %s", [r.outlet_id])["n"] == 1
    assert one("SELECT count(*) AS n FROM browser_access WHERE table_id = %s AND visit_id IS NOT NULL", [r.table_id])["n"] == 2
    assert one("SELECT count(*) AS n FROM domain_event WHERE outlet_id = %s AND event_type = 'service_request.opened'",
               [r.outlet_id])["n"] == 1


@BOTH_ORDERS
def test_an_order_racing_the_acceptance_of_its_table_is_neither_lost_nor_announced_twice(committed, lead):
    r = restaurant()
    staff_ctx(r)
    execute("UPDATE outlet SET visit_gate = 'ACCEPT_FIRST_ORDER' WHERE id = %s", [r.outlet_id])
    first, second = accesses(r, 2)
    set_ctx(r.tenant_id)
    services.place_order(first, payload(r), f"accept-race-{uuid.uuid4().hex}")
    visit_id = one("SELECT id FROM dining_visit WHERE table_id = %s", [r.table_id])["id"]
    second_key = f"accept-race-{uuid.uuid4().hex}"
    results = race(((r.tenant_id, r.owner_id), lambda: visits.accept_visit(visit_id, r.owner_id)),
                   ((r.tenant_id,), lambda: services.place_order(second, payload(r), second_key)),
                   gate=gate_of(r), lead=lead)
    assert results == ["ok", "ok"]
    staff_ctx(r)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"] == "OPEN"
    assert one("SELECT count(*) AS n FROM orders WHERE visit_id = %s", [visit_id])["n"] == 2
    placed = all_rows("""SELECT payload->>'order_id' AS order_id FROM domain_event
                         WHERE outlet_id = %s AND event_type = 'order.placed'""", [r.outlet_id])
    assert len(placed) == 2 and len({row["order_id"] for row in placed}) == 2  # each order announced exactly once
    assert len(staff.kitchen_queue(r.outlet_id)) == 2
    # Accepted first: the second order went straight to the kitchen. Ordered first: it was held, and released.
    assert events(r, "order.held") == [1, 2][lead]


@BOTH_ORDERS
def test_two_staff_deciding_one_pending_table_agree_on_the_outcome(committed, lead):
    r = restaurant()
    staff_ctx(r)
    execute("UPDATE outlet SET visit_gate = 'ACCEPT_FIRST_ORDER' WHERE id = %s", [r.outlet_id])
    set_ctx(r.tenant_id)
    order_id, _ = services.place_order(accesses(r, 1)[0], payload(r), f"decide-race-{uuid.uuid4().hex}")
    visit_id = one("SELECT visit_id FROM orders WHERE id = %s", [order_id])["visit_id"]
    accept, reject = race(((r.tenant_id, r.owner_id), lambda: visits.accept_visit(visit_id, r.owner_id)),
                          ((r.tenant_id, r.owner_id), lambda: visits.void_visit(visit_id, r.owner_id, "Nobody at the table")),
                          gate=gate_of(r), lead=lead)
    staff_ctx(r)
    status = one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"]
    line = one("SELECT queued_qty, cancelled_qty FROM order_line WHERE order_id = %s", [order_id])
    # Whoever got the table lock first decided; the other was told so.
    assert (accept, reject, status, line) == [
        ("ok", "VISIT_HAS_ORDERS", "OPEN", {"queued_qty": 2, "cancelled_qty": 0}),
        ("VISIT_CLOSED", "ok", "VOID", {"queued_qty": 0, "cancelled_qty": 2})][lead]
    # The kitchen heard about the order exactly when it was accepted, and the generation moved on
    # exactly when it was not.
    assert events(r, "order.placed") == (1 if accept == "ok" else 0)
    assert events(r, "visit.opened") + events(r, "visit.voided") == 1
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [r.table_id])["next_visit_number"] == (
        1 if accept == "ok" else 2)


@BOTH_ORDERS
def test_a_guest_order_racing_the_rejection_of_its_table_leaves_nothing_live_on_a_void_visit(committed, lead):
    r = restaurant()
    staff_ctx(r)
    execute("UPDATE outlet SET visit_gate = 'ACCEPT_FIRST_ORDER' WHERE id = %s", [r.outlet_id])
    first, second = accesses(r, 2)
    set_ctx(r.tenant_id)
    services.place_order(first, payload(r), key())
    visit_id = one("SELECT id FROM dining_visit WHERE table_id = %s", [r.table_id])["id"]
    ordered, voided = race(((r.tenant_id,), lambda: services.place_order(second, payload(r), key())),
                           ((r.tenant_id, r.owner_id), lambda: visits.void_visit(visit_id, r.owner_id, "Nobody at the table")),
                           gate=gate_of(r), lead=lead)
    # The rejection always goes through; the order either got in before it (and was cancelled with
    # the rest) or came from a phone the rejection had just signed out ("scan again").
    assert (ordered, voided) == [("ok", "ok"), ("ACCESS_EXPIRED", "ok")][lead]
    staff_ctx(r)
    assert one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"] == "VOID"
    assert one("SELECT count(*) AS n FROM dining_visit WHERE table_id = %s", [r.table_id])["n"] == 1
    orders = one("SELECT count(*) AS n FROM orders WHERE outlet_id = %s", [r.outlet_id])["n"]
    assert orders == (2 if ordered == "ok" else 1)
    units = one("""SELECT coalesce(sum(queued_qty + preparing_qty + ready_qty + served_qty), 0) AS live,
                          coalesce(sum(cancelled_qty), 0) AS cancelled
                   FROM order_line WHERE outlet_id = %s""", [r.outlet_id])
    assert units == {"live": 0, "cancelled": 2 * orders}
    for line in all_rows("SELECT id FROM order_line WHERE outlet_id = %s", [r.outlet_id]):
        assert_ledger_matches(line["id"])
    assert one("SELECT count(*) AS n FROM browser_access WHERE table_id = %s AND revoked_at IS NULL", [r.table_id])["n"] == 0
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [r.table_id])["next_visit_number"] == 2
    assert events(r, "order.placed") == 0 and staff.kitchen_queue(r.outlet_id) == []


@BOTH_ORDERS
def test_a_first_order_racing_the_release_of_an_open_table_is_kept_or_refused_never_orphaned(committed, lead):
    r = restaurant()
    staff_ctx(r)
    visit, _ = visits.open_table(r.table_id, r.owner_id)
    access = accesses(r, 1)[0]
    ordered, released = race(((r.tenant_id,), lambda: services.place_order(access, payload(r), key())),
                             ((r.tenant_id, r.owner_id), lambda: visits.void_visit(visit["id"], r.owner_id, "")),
                             gate=gate_of(r), lead=lead)
    staff_ctx(r)
    status = one("SELECT status FROM dining_visit WHERE id = %s", [visit["id"]])["status"]
    orders = one("SELECT count(*) AS n FROM orders WHERE visit_id = %s", [visit["id"]])["n"]
    assert (ordered, released, status, orders) == [("ok", "VISIT_HAS_ORDERS", "OPEN", 1),
                                                   ("ACCESS_EXPIRED", "ok", "VOID", 0)][lead]  # the phone must scan again
    assert one("SELECT count(*) AS n FROM orders WHERE outlet_id = %s", [r.outlet_id])["n"] == orders
    assert one("SELECT count(*) AS n FROM dining_visit WHERE table_id = %s", [r.table_id])["n"] == 1


@BOTH_ORDERS
def test_a_staff_order_racing_a_guests_first_order_starts_one_visit_in_one_state(committed, lead):
    r = restaurant()
    staff_ctx(r)
    execute("UPDATE outlet SET visit_gate = 'ACCEPT_FIRST_ORDER' WHERE id = %s", [r.outlet_id])
    access = accesses(r, 1)[0]
    guest, team = race(((r.tenant_id,), lambda: services.place_order(access, payload(r), key())),
                       ((r.tenant_id, r.owner_id), lambda: services.place_staff_order(r.table_id, r.owner_id, payload(r), key())),
                       gate=gate_of(r), lead=lead)
    staff_ctx(r)
    visit_rows = all_rows("SELECT id, status FROM dining_visit WHERE table_id = %s", [r.table_id])
    assert len(visit_rows) == 1
    orders = one("SELECT count(*) AS n FROM orders WHERE visit_id = %s", [visit_rows[0]["id"]])["n"]
    assert (guest, team, visit_rows[0]["status"], orders, events(r, "order.held"), events(r, "order.placed")) == [
        # The guest was first: the table waits to be confirmed, and staff are pointed at that.
        ("ok", "VISIT_PENDING", "PENDING", 1, 1, 0),
        # Staff were first: the table is open, so the guest's order goes straight to the kitchen.
        ("ok", "ok", "OPEN", 2, 0, 2)][lead]


# --- the kitchen -----------------------------------------------------------------------------------

def test_two_lines_of_one_visit_becoming_ready_at_once_open_one_delivery_task(committed):
    r = restaurant()
    first, second = accesses(r, 2)
    line_ids = []
    for index, access in enumerate((first, second)):
        set_ctx(r.tenant_id)
        order_id, _ = services.place_order(access, payload(r), f"ready-race-{uuid.uuid4().hex}")
        staff_ctx(r)
        line_ids.append(one("SELECT id FROM order_line WHERE order_id = %s", [order_id])["id"])
        staff.progress_line(line_ids[index], r.owner_id, "PREPARING", 2, 1, "")
    results = race(*[((r.tenant_id, r.owner_id), lambda line_id=line_id: staff.progress_line(line_id, r.owner_id, "READY", 2, 2, ""))
                     for line_id in line_ids], gate=gate_of(r))
    assert results == ["ok", "ok"]
    staff_ctx(r)
    assert [row["status"] for row in all_rows("SELECT status FROM delivery_task WHERE outlet_id = %s", [r.outlet_id])] == ["OPEN"]
    assert one("SELECT count(*) AS n FROM domain_event WHERE outlet_id = %s AND event_type = 'delivery.opened'",
               [r.outlet_id])["n"] == 1


@BOTH_ORDERS
def test_kitchen_progress_racing_an_undo_of_the_same_line_lets_one_of_them_through(committed, lead):
    r = restaurant()
    line_id, _ = ordered_line(r, "PREPARING")  # revision 2: both sides act on what they saw then
    progressed, undone = race(
        ((r.tenant_id, r.owner_id), lambda: staff.progress_line(line_id, r.owner_id, "READY", 2, 2, "")),
        ((r.tenant_id, r.owner_id), lambda: staff.undo_line(line_id, r.owner_id, OWNER, 2, "")),
        gate=gate_of(r), lead=lead)
    staff_ctx(r)
    line = line_state(line_id)
    tasks = [task["status"] for task in active_tasks(r)]
    assert (progressed, undone, line["queued_qty"], line["preparing_qty"], line["ready_qty"], line["revision"], tasks) == [
        ("ok", "REVISION_CONFLICT", 0, 0, 2, 3, ["OPEN"]),   # ready: the undo was for a state that is gone
        ("REVISION_CONFLICT", "ok", 2, 0, 0, 3, [])][lead]   # back in the queue: nothing became ready
    assert_ledger_matches(line_id)
    assert one("SELECT count(*) AS n FROM line_progress_event WHERE line_id = %s AND reverses_id IS NOT NULL",
               [line_id])["n"] == (1 if undone == "ok" else 0)
    assert events(r, "line.reverted") == (1 if undone == "ok" else 0)
    assert events(r, "delivery.opened") == (1 if progressed == "ok" else 0)


def test_a_double_tapped_undo_reverses_the_move_once(committed):
    r = restaurant()
    line_id, _ = ordered_line(r, "READY")  # revision 3, one delivery task
    results = race(*[((r.tenant_id, r.owner_id), lambda: staff.undo_line(line_id, r.owner_id, OWNER, 3, ""))
                     for _ in range(2)], gate=gate_of(r))
    assert sorted(results) == ["REVISION_CONFLICT", "ok"]
    staff_ctx(r)
    line = line_state(line_id)
    assert (line["preparing_qty"], line["ready_qty"], line["revision"]) == (2, 0, 4)
    assert_ledger_matches(line_id)
    assert one("SELECT count(*) AS n FROM line_progress_event WHERE line_id = %s AND reverses_id IS NOT NULL",
               [line_id])["n"] == 1
    assert active_tasks(r) == [] and events(r, "delivery.cancelled") == 1


@BOTH_ORDERS
def test_an_undo_of_ready_racing_served_on_the_delivery_never_serves_food_that_went_back(committed, lead):
    r = restaurant()
    asha = waiter_on_duty(r, "asha")
    line_id, _ = ordered_line(r, "READY")
    task_id = active_tasks(r)[0]["id"]
    undone, served = race(((r.tenant_id, r.owner_id), lambda: staff.undo_line(line_id, r.owner_id, OWNER, 3, "")),
                          ((r.tenant_id, asha.id), lambda: dispatch.serve_delivery(task_id, asha.id, WAITER, {line_id: 2})),
                          gate=gate_of(r), lead=lead)
    staff_ctx(r)
    line = line_state(line_id)
    task = one("SELECT status FROM delivery_task WHERE id = %s", [task_id])["status"]
    assert (undone, served, line["preparing_qty"], line["ready_qty"], line["served_qty"], task) == [
        ("ok", "TASK_CLOSED", 2, 0, 0, "CANCELLED"),      # back on the stove: there was nothing left to carry
        ("REVISION_CONFLICT", "ok", 0, 0, 2, "DONE")][lead]  # served: the undo was for a state that is gone
    assert_ledger_matches(line_id)
    assert active_tasks(r) == []
    assert one("SELECT count(*) AS n FROM delivery_task WHERE outlet_id = %s", [r.outlet_id])["n"] == 1


# --- moving a party --------------------------------------------------------------------------------

def test_two_moves_into_the_same_free_table_let_one_party_in(committed):
    r = restaurant()
    second_table, _ = make_table(r, "T2")
    free_table, _ = make_table(r, "T3")
    visit_ids = []
    for table_id in (r.table_id, second_table):
        access = accesses(r, 1, table_id)[0]
        order_id, _ = services.place_order(access, payload(r), f"move-race-{uuid.uuid4().hex}")
        visit_ids.append(one("SELECT visit_id FROM orders WHERE id = %s", [order_id])["visit_id"])
    results = race(*[((r.tenant_id, r.owner_id), lambda visit_id=visit_id: visits.move_visit(visit_id, r.owner_id, free_table))
                     for visit_id in visit_ids], gate=gate_of(r, free_table))
    assert sorted(results) == ["TABLE_OCCUPIED", "ok"]
    staff_ctx(r)
    moved = visit_ids[results.index("ok")]
    assert [row["id"] for row in all_rows("SELECT id FROM dining_visit WHERE table_id = %s", [free_table])] == [moved]
    assert one("SELECT count(*) AS n FROM dining_visit WHERE outlet_id = %s AND status = 'OPEN'", [r.outlet_id])["n"] == 2
    # Each party's phone is at the table its visit is at, on that visit's generation.
    astray = all_rows("""SELECT ba.id FROM browser_access ba JOIN dining_visit dv ON dv.id = ba.visit_id
                         WHERE ba.outlet_id = %s AND (ba.table_id <> dv.table_id OR ba.expected_visit_number <> dv.visit_number)""",
                      [r.outlet_id])
    assert astray == [] and events(r, "visit.moved") == 1


@BOTH_ORDERS
def test_a_move_racing_a_guest_order_at_the_old_table_keeps_the_order_with_its_party(committed, lead):
    r = restaurant()
    second_table, _ = make_table(r, "T2")
    first, second = accesses(r, 2)  # the second phone has scanned and not ordered: bound to no visit yet
    set_ctx(r.tenant_id)
    order_id, _ = services.place_order(first, payload(r), key())
    visit_id = one("SELECT visit_id FROM orders WHERE id = %s", [order_id])["visit_id"]
    ordered, moved = race(((r.tenant_id,), lambda: services.place_order(second, payload(r), key())),
                          ((r.tenant_id, r.owner_id), lambda: visits.move_visit(visit_id, r.owner_id, second_table)),
                          gate=gate_of(r), lead=lead)
    # The move always goes through. The order got in before it and moved along, or it met a table
    # its phone is no longer at and was told to try again.
    assert (ordered, moved) == [("ok", "ok"), ("REVISION_CONFLICT", "ok")][lead]
    staff_ctx(r)
    assert one("SELECT count(*) AS n FROM orders WHERE outlet_id = %s", [r.outlet_id])["n"] == (2 if ordered == "ok" else 1)
    if ordered != "ok":
        set_ctx(r.tenant_id)
        again, created = services.place_order(reread(second), payload(r), key())  # the phone's next request
        assert created
    staff_ctx(r)
    assert one("SELECT table_id, status FROM dining_visit WHERE id = %s", [visit_id]) == {
        "table_id": second_table, "status": "OPEN"}
    assert one("SELECT count(*) AS n FROM dining_visit WHERE outlet_id = %s", [r.outlet_id])["n"] == 1  # nothing started at the old table
    placed = all_rows("SELECT visit_id, display_ref FROM orders WHERE outlet_id = %s", [r.outlet_id])
    assert [row["visit_id"] for row in placed] == [visit_id] * 2 and len({row["display_ref"] for row in placed}) == 2
    phones = all_rows("SELECT table_id, visit_id, expected_visit_number, revoked_at FROM browser_access WHERE outlet_id = %s",
                      [r.outlet_id])
    assert phones == [{"table_id": second_table, "visit_id": visit_id, "expected_visit_number": 1, "revoked_at": None}] * 2
    assert one("SELECT next_visit_number FROM dining_table WHERE id = %s", [r.table_id])["next_visit_number"] == 2
    assert len(staff.kitchen_queue(r.outlet_id)) == 2 and events(r, "order.placed") == 2


@BOTH_ORDERS
def test_a_move_racing_the_kitchen_routes_the_ready_food_to_the_new_tables_waiter(committed, lead):
    r = restaurant()
    second_table, _ = make_table(r, "T2")
    asha = waiter_on_duty(r, "asha")
    execute("UPDATE dining_table SET waiter_id = %s WHERE id = %s", [asha.id, second_table])
    line_id, visit_id = ordered_line(r, "PREPARING")
    progressed, moved = race(
        ((r.tenant_id, r.owner_id), lambda: staff.progress_line(line_id, r.owner_id, "READY", 2, 2, "")),
        ((r.tenant_id, r.owner_id), lambda: visits.move_visit(visit_id, r.owner_id, second_table)),
        gate=gate_of(r), lead=lead)
    # The kitchen's tap lands before the move, or finds that the table it looked up is no longer
    # the visit's and is told to refresh.
    assert (progressed, moved) == [("ok", "ok"), ("REVISION_CONFLICT", "ok")][lead]
    staff_ctx(r)
    assert one("SELECT table_id FROM dining_visit WHERE id = %s", [visit_id])["table_id"] == second_table
    line = line_state(line_id)
    if progressed == "ok":
        # Opened at the old table, where nobody had the section, and re-routed by the move: Asha's.
        assert (line["ready_qty"], line["revision"]) == (2, 3)
        assert [(task["status"], task["assigned_to_id"]) for task in active_tasks(r)] == [("OPEN", asha.id)]
    else:
        assert (line["preparing_qty"], line["revision"]) == (2, 2) and active_tasks(r) == []
    assert_ledger_matches(line_id)
    assert one("SELECT count(*) AS n FROM delivery_task WHERE outlet_id = %s", [r.outlet_id])["n"] == (
        1 if progressed == "ok" else 0)
