"""Billing under real concurrency: every test commits and runs its work on real threads, each with
its own connection and its own context. The races are made by race() of the service-flow suite:
the jobs queue behind one row (the table's, the first lock of every billing transaction, or the
outlet's event mutex, the last) and are released together, or in a stated order where the outcome
depends on it. Every connection carries a lock and a statement timeout, and a database error in a
job (a deadlock, a hang, a failed consistency check) fails the test with the database's message.

Lock order of every billing transaction: the dining_table row, the dining_visit row, order_line
rows, the bill row, the invoice_series row, and the outlet's event mutex last.

Every bill these tests commit is a real one, issued by service.issue: the last test checks them all.
"""
import uuid
import warnings

import pytest
from django.core.management import call_command

from api import services, staff, visits
from api.billing import integrity, service
from api.billing.payments import PaymentService
from api.db import all_rows, one
from tests import billing
from tests.factory import make_restaurant, make_table, set_ctx
from tests.test_service_concurrency import BOTH_ORDERS, OWNER, events, gate_of, key, line_state, mutex_of, ordered_line
from tests.test_service_concurrency import payload, race

pytestmark = [pytest.mark.concurrency, pytest.mark.django_db(transaction=True)]
TOTAL = billing.BASE["total_paise"]
CROWD = 50              # bills issued at once in the numbering test
SPARE_CONNECTIONS = 12  # left for everything else on the server while the crowd runs
MADE = []               # every restaurant of this file, for the last test


def restaurant(**settings_columns):
    """A restaurant that bills from DineBridge, with a slug no other test uses: its rows are really committed."""
    r = make_restaurant(f"bill-{uuid.uuid4().hex[:8]}")
    billing.enable_billing(r, **settings_columns)
    MADE.append(r)
    return r


def ctx(r):
    """The context of a racing job: the owner, signed in."""
    return r.tenant_id, r.owner_id


def ready_visit(r, table_id=None):
    """One order of 2 x Biryani at a table, every unit served, the visit in checkout.
    Returns (visit_id, line_id)."""
    line_id, visit_id = ordered_line(r, "SERVED", table_id)
    staff.start_checkout(visit_id, r.owner_id)
    return visit_id, line_id


def issued(r, table_id=None):
    """ready_visit() and its bill. Returns (visit_id, line_id, bill_id)."""
    visit_id, line_id = ready_visit(r, table_id)
    return visit_id, line_id, service.issue(visit_id, r.owner_id, TOTAL)[0]


def cash(amount=TOTAL):
    return [{"method": "CASH", "amount_paise": amount, "reference": ""}]


def bills(r):
    """(serial, status) of every bill of the outlet, in number order."""
    set_ctx(*ctx(r))
    return [(row["serial_no"], row["status"]) for row in all_rows(
        "SELECT serial_no, status FROM bill WHERE outlet_id = %s ORDER BY serial_no", [r.outlet_id])]


def next_serial(r, doc_kind="BILL"):
    row = one("SELECT next_serial FROM invoice_series WHERE outlet_id = %s AND doc_kind = %s", [r.outlet_id, doc_kind])
    return row["next_serial"] if row else 1


def money(bill_id):
    """What the ledger says about a bill: its state, the net of its payments and how many rows that is."""
    return one("""SELECT b.status, coalesce(sum(p.amount_paise), 0)::bigint AS paid, count(p.id) AS payments
                  FROM bill b LEFT JOIN payment p ON p.bill_id = b.id WHERE b.id = %s GROUP BY b.id""", [bill_id])


def closed_once(r, visit_id):
    """The visit closed, and closed once: one generation consumed, one event of each kind, one audit row."""
    table = one("""SELECT dv.status, dt.next_visit_number FROM dining_visit dv JOIN dining_table dt ON dt.id = dv.table_id
                   WHERE dv.id = %s""", [visit_id])
    audits = one("SELECT count(*) AS n FROM audit_event WHERE entity_id = %s AND action = 'visit.closed'", [visit_id])["n"]
    return (table["status"], table["next_visit_number"], events(r, "bill.paid"), events(r, "visit.closed"), audits) == (
        "CLOSED", 2, 1, 1, 1)


def sound(r):
    """Nothing is wrong with the restaurant's books: the SQL report, and every bill's hash and figures."""
    set_ctx(*ctx(r))
    report = all_rows("SELECT bill_id, check_name FROM billing_integrity_report()")
    wrong = [(row["id"], problem) for row in all_rows("SELECT id FROM bill WHERE outlet_id = %s", [r.outlet_id])
             for problem in integrity.problems(service.load_bill(row["id"]))]
    return report == [] and wrong == []


# --- numbers ---------------------------------------------------------------------------------------

def crowd_size():
    """How many connections the numbering test may open at once. The server is shared: leave room."""
    spare = one("""SELECT current_setting('max_connections')::integer
                          - current_setting('superuser_reserved_connections')::integer
                          - (SELECT count(*) FROM pg_stat_activity) AS spare""")["spare"]
    size = min(CROWD, spare - SPARE_CONNECTIONS)
    if size < 10:
        pytest.fail(f"only {spare} connections are free on this server: too few to race the number series")
    if size < CROWD:
        warnings.warn(f"the number series was raced with {size} connections, not {CROWD}: the server had {spare} free")
    return size


def test_bills_issued_at_once_for_every_table_of_an_outlet_take_consecutive_numbers(committed):
    r = restaurant()
    size = crowd_size()
    visit_ids = [ready_visit(r, make_table(r, f"C{index}")[0])[0] for index in range(size)]
    # Held at the event mutex: one job has taken its number and waits to announce it, every other
    # one has computed its bill and waits for the series row. Then they all go.
    results = race(*[(ctx(r), lambda visit_id=visit_id: service.issue(visit_id, r.owner_id, TOTAL)) for visit_id in visit_ids],
                   gate=mutex_of(r))
    assert results == ["ok"] * size
    assert bills(r) == [(serial, "ISSUED") for serial in range(1, size + 1)]      # no gap, no duplicate
    rows = all_rows("SELECT visit_id, invoice_number, serial_no FROM bill WHERE outlet_id = %s", [r.outlet_id])
    assert {row["visit_id"] for row in rows} == set(visit_ids)                    # one bill for each table
    assert len({row["invoice_number"] for row in rows}) == size
    assert all(len(row["invoice_number"]) <= 16 and row["invoice_number"].endswith(f"/{row['serial_no']:06d}") for row in rows)
    assert next_serial(r) == size + 1 and events(r, "bill.issued") == size
    assert sound(r)


def test_an_issue_that_fails_after_taking_its_number_leaves_no_gap(committed, monkeypatch):
    r = restaurant()
    first, second = (ready_visit(r, table_id)[0] for table_id in (None, make_table(r, "T2")[0]))
    with monkeypatch.context() as patched:
        patched.setattr(integrity, "problems", lambda loaded: ["forced failure after the number was taken"])
        with pytest.raises(RuntimeError):
            service.issue(first, r.owner_id, TOTAL)
    assert bills(r) == [] and next_serial(r) == 1
    service.issue(second, r.owner_id, TOTAL)
    service.issue(first, r.owner_id, TOTAL)
    assert bills(r) == [(1, "ISSUED"), (2, "ISSUED")] and sound(r)


def test_two_cashiers_issuing_one_tables_bill_at_once_produce_one_bill(committed):
    r = restaurant()
    visit_id, _ = ready_visit(r)
    made = []
    results = race(*[(ctx(r), lambda: made.append(service.issue(visit_id, r.owner_id, TOTAL)))] * 2, gate=gate_of(r))
    assert results == ["ok", "ok"]
    assert made[0][0] == made[1][0] and sorted(created for _, created in made) == [False, True]   # the second gets the first one's bill
    assert bills(r) == [(1, "ISSUED")] and next_serial(r) == 2 and events(r, "bill.issued") == 1
    assert sound(r)


# --- payments --------------------------------------------------------------------------------------

@BOTH_ORDERS
def test_two_payments_that_would_each_settle_the_bill_settle_it_once(committed, lead):
    r = restaurant()
    visit_id, _, bill_id = issued(r)
    results = race(*[(ctx(r), lambda name=name: PaymentService.record(bill_id, cash(), None, r.owner_id, name))
                     for name in ("race-pay-0001", "race-pay-0002")], gate=gate_of(r), lead=lead)
    # Whoever came first settled the bill; the other found it paid. Nothing was received twice.
    assert results == [["ok", "BILL_NOT_ISSUED"], ["BILL_NOT_ISSUED", "ok"]][lead]
    set_ctx(*ctx(r))
    assert money(bill_id) == {"status": "PAID", "paid": TOTAL, "payments": 1}
    assert one("SELECT idempotency_key FROM payment WHERE bill_id = %s", [bill_id])["idempotency_key"] == (
        ("race-pay-0001", "race-pay-0002")[lead])
    assert closed_once(r, visit_id) and events(r, "payment.recorded") == 1
    assert sound(r)


@BOTH_ORDERS
def test_two_part_payments_at_once_cannot_add_up_to_more_than_the_bill(committed, lead):
    r = restaurant()
    visit_id, _, bill_id = issued(r)
    results = race(*[(ctx(r), lambda name=name: PaymentService.record(bill_id, cash(40000), None, r.owner_id, name))
                     for name in ("race-part-0001", "race-part-0002")], gate=gate_of(r), lead=lead)
    assert results == [["ok", "OVERPAYMENT"], ["OVERPAYMENT", "ok"]][lead]         # 400.00 twice is more than 628.00
    set_ctx(*ctx(r))
    assert money(bill_id) == {"status": "ISSUED", "paid": 40000, "payments": 1}
    assert one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"] == "CHECKOUT"
    assert events(r, "bill.paid") == 0 and sound(r)


def test_the_same_payment_sent_twice_at_once_is_recorded_once_and_closes_the_table_once(committed):
    r = restaurant()
    visit_id, _, bill_id = issued(r)
    made = []
    pay = lambda: made.append(PaymentService.record(bill_id, cash(), None, r.owner_id, "race-pay-same-key"))
    assert race((ctx(r), pay), (ctx(r), pay), gate=gate_of(r)) == ["ok", "ok"]
    assert sorted(created for _, created in made) == [False, True]                 # one wrote, the other was a retry
    set_ctx(*ctx(r))
    assert money(bill_id) == {"status": "PAID", "paid": TOTAL, "payments": 1}
    assert closed_once(r, visit_id) and events(r, "payment.recorded") == 1 and sound(r)


@BOTH_ORDERS
def test_one_key_sent_at_once_with_two_amounts_records_the_first_and_refuses_the_other(committed, lead):
    r = restaurant()
    _, _, bill_id = issued(r)
    amounts = (10000, 20000)
    results = race(*[(ctx(r), lambda amount=amount: PaymentService.record(bill_id, cash(amount), None, r.owner_id,
                                                                         "race-one-key-two-amounts"))
                     for amount in amounts], gate=gate_of(r), lead=lead)
    assert results == [["ok", "IDEMPOTENCY_CONFLICT"], ["IDEMPOTENCY_CONFLICT", "ok"]][lead]
    set_ctx(*ctx(r))
    assert money(bill_id) == {"status": "ISSUED", "paid": amounts[lead], "payments": 1} and sound(r)


# --- void ------------------------------------------------------------------------------------------

@BOTH_ORDERS
@pytest.mark.parametrize("amount", [10000, TOTAL])
def test_a_void_and_a_payment_of_one_bill_at_once_leave_it_void_or_paid_for_never_both(committed, amount, lead):
    r = restaurant()
    visit_id, _, bill_id = issued(r)
    voided, paid = race(
        (ctx(r), lambda: service.void_bill(bill_id, r.owner_id, "Wrong table")),
        (ctx(r), lambda: PaymentService.record(bill_id, cash(amount), None, r.owner_id, "race-void-pay-1")),
        gate=gate_of(r), lead=lead)
    set_ctx(*ctx(r))
    after_payment = ({"status": "PAID", "paid": TOTAL, "payments": 1} if amount == TOTAL
                     else {"status": "ISSUED", "paid": amount, "payments": 1})
    assert (voided, paid, money(bill_id)) == [
        # Voided first: the money was refused, and nothing of it was kept.
        ("ok", "BILL_NOT_ISSUED", {"status": "VOID", "paid": 0, "payments": 0}),
        # Paid first: a bill with money on it is not voided (a paid one never; a part-paid one after a reversal).
        ("BILL_NOT_ISSUED" if amount == TOTAL else "PAYMENTS_RECORDED", "ok", after_payment)][lead]
    assert one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"] == (
        "CLOSED" if paid == "ok" and amount == TOTAL else "CHECKOUT")
    assert events(r, "bill.voided") == (1 if voided == "ok" else 0)
    assert bills(r)[0][0] == 1 and sound(r)                                         # void or not, it keeps its number


@BOTH_ORDERS
def test_an_issue_racing_the_void_of_the_visits_bill_never_leaves_two_bills_in_force(committed, lead):
    r = restaurant()
    visit_id, _, bill_id = issued(r)
    made = []
    results = race((ctx(r), lambda: made.append(service.issue(visit_id, r.owner_id, TOTAL))),
                   (ctx(r), lambda: service.void_bill(bill_id, r.owner_id, "Wrong table")),
                   gate=gate_of(r), lead=lead)
    assert results == ["ok", "ok"]
    set_ctx(*ctx(r))
    # The issue came first: it was the bill that is there, and that bill was then voided.
    # The void came first: the issue wrote the replacement, with the next number.
    assert (made[0][1], bills(r)) == [(False, [(1, "VOID")]), (True, [(1, "VOID"), (2, "ISSUED")])][lead]
    if lead == 1:
        replacement = one("SELECT sequence_in_visit, replaces_bill_id FROM bill WHERE id = %s", [made[0][0]])
        assert replacement == {"sequence_in_visit": 2, "replaces_bill_id": bill_id}
    assert one("SELECT count(*) AS n FROM bill WHERE visit_id = %s AND status <> 'VOID'", [visit_id])["n"] == lead
    assert sound(r)


def test_voiding_one_bill_while_others_are_issued_keeps_the_series_whole(committed):
    r = restaurant()
    first, _, bill_id = issued(r)
    second, third = (ready_visit(r, make_table(r, label)[0])[0] for label in ("T2", "T3"))
    results = race((ctx(r), lambda: service.void_bill(bill_id, r.owner_id, "Wrong table")),
                   (ctx(r), lambda: service.issue(second, r.owner_id, TOTAL)),
                   (ctx(r), lambda: service.issue(third, r.owner_id, TOTAL)), gate=mutex_of(r))
    assert results == ["ok", "ok", "ok"]
    assert bills(r) == [(1, "VOID"), (2, "ISSUED"), (3, "ISSUED")]                 # the void bill keeps its number
    service.issue(first, r.owner_id, TOTAL)                                        # and the reissue takes the next one
    assert bills(r) == [(1, "VOID"), (2, "ISSUED"), (3, "ISSUED"), (4, "ISSUED")] and sound(r)


# --- credit notes ----------------------------------------------------------------------------------

def credit(r, bill_id, name):
    return PaymentService.credit_note(bill_id, r.owner_id, "Guest was charged twice", cash(), name)


@BOTH_ORDERS
def test_the_payment_that_settles_a_bill_racing_its_credit_note_is_refunded_or_stands(committed, lead):
    r = restaurant()
    visit_id, _, bill_id = issued(r)
    paid, credited = race((ctx(r), lambda: PaymentService.record(bill_id, cash(), None, r.owner_id, "race-pay-credit")),
                          (ctx(r), lambda: credit(r, bill_id, "race-credit-0001")), gate=gate_of(r), lead=lead)
    set_ctx(*ctx(r))
    notes = one("SELECT count(*) AS n FROM credit_note WHERE bill_id = %s", [bill_id])["n"]
    assert (paid, credited, money(bill_id), notes) == [
        # Paid, then credited: the refund takes the whole payment back.
        ("ok", "ok", {"status": "PAID", "paid": 0, "payments": 2}, 1),
        # The credit note came before there was anything to credit: refused, and the payment stands.
        ("ok", "BILL_NOT_PAID", {"status": "PAID", "paid": TOTAL, "payments": 1}, 0)][lead]
    assert closed_once(r, visit_id) and next_serial(r, "CREDIT_NOTE") == 1 + notes and sound(r)


def test_two_credit_notes_for_one_bill_at_once_leave_one_note_and_one_refund(committed):
    r = restaurant()
    _, _, bill_id = issued(r)
    PaymentService.record(bill_id, cash(), None, r.owner_id, "race-paid-before-credit")
    results = race(*[(ctx(r), lambda name=name: credit(r, bill_id, name)) for name in ("race-credit-0001", "race-credit-0002")],
                   gate=gate_of(r))
    assert sorted(results) == ["ALREADY_CREDITED", "ok"]
    set_ctx(*ctx(r))
    assert money(bill_id) == {"status": "PAID", "paid": 0, "payments": 2}          # the payment and one refund
    assert [row["serial_no"] for row in all_rows("SELECT serial_no FROM credit_note WHERE outlet_id = %s", [r.outlet_id])] == [1]
    assert next_serial(r, "CREDIT_NOTE") == 2 and events(r, "credit_note.issued") == 1 and sound(r)


@BOTH_ORDERS
def test_correcting_a_tender_of_a_paid_bill_racing_its_credit_note_never_leaves_money_unaccounted(committed, lead):
    r = restaurant()
    _, _, bill_id = issued(r)
    PaymentService.record(bill_id, cash(), None, r.owner_id, "race-paid-before-correction")
    payment_id = one("SELECT id FROM payment WHERE bill_id = %s", [bill_id])["id"]
    corrected, credited = race(
        (ctx(r), lambda: PaymentService.reverse(payment_id, r.owner_id, "It was UPI", {"method": "UPI_OFFLINE", "reference": "UPI 1"},
                                                "race-correct-0001")),
        (ctx(r), lambda: credit(r, bill_id, "race-credit-0003")), gate=gate_of(r), lead=lead)
    set_ctx(*ctx(r))
    assert (corrected, credited, money(bill_id)) == [
        # Corrected, then credited: cash, its reversal, the UPI replacement, the refund.
        ("ok", "ok", {"status": "PAID", "paid": 0, "payments": 4}),
        # Credited first: the payments were refunded, and there is nothing left to correct.
        ("BILL_CREDITED", "ok", {"status": "PAID", "paid": 0, "payments": 2})][lead]
    assert sound(r)


# --- the phase 3 paths against an issue ------------------------------------------------------------

@BOTH_ORDERS
def test_an_issue_racing_the_undo_of_the_last_served_bills_what_was_served_or_nothing(committed, lead):
    r = restaurant()
    visit_id, line_id = ready_visit(r)                                             # revision 4: served a moment ago
    issue, undone = race((ctx(r), lambda: service.issue(visit_id, r.owner_id, TOTAL)),
                         (ctx(r), lambda: staff.undo_line(line_id, r.owner_id, OWNER, 4, "")),
                         gate=gate_of(r), lead=lead)
    set_ctx(*ctx(r))
    line = line_state(line_id)
    assert (issue, undone, line["served_qty"], line["ready_qty"], line["revision"], bills(r), next_serial(r)) == [
        # Billed first: the plates are on the bill, and the undo is refused by name.
        ("ok", "BILL_ISSUED", 2, 0, 4, [(1, "ISSUED")], 2),
        # Undone first: two plates are back at the pass, there is nothing to bill yet, and no number was used.
        ("VISIT_NOT_READY", "ok", 0, 2, 5, [], 1)][lead]
    assert sound(r)


@BOTH_ORDERS
def test_a_staff_order_racing_the_issue_of_the_tables_bill_adds_nothing_to_the_visit(committed, lead):
    r = restaurant()
    visit_id, _ = ready_visit(r)
    issue, ordered = race((ctx(r), lambda: service.issue(visit_id, r.owner_id, TOTAL)),
                          (ctx(r), lambda: services.place_staff_order(r.table_id, r.owner_id, payload(r), key())),
                          gate=gate_of(r), lead=lead)
    # Billing had started before either: the order is refused whichever came first, and the bill
    # is the bill of what was served.
    assert (issue, ordered) == ("ok", "VISIT_IN_CHECKOUT")
    set_ctx(*ctx(r))
    assert one("SELECT count(*) AS n FROM order_line WHERE outlet_id = %s", [r.outlet_id])["n"] == 1
    assert bills(r) == [(1, "ISSUED")] and events(r, "order.placed") == 1 and sound(r)


@BOTH_ORDERS
def test_an_issue_racing_the_return_to_ordering_leaves_a_bill_in_checkout_or_an_open_table_without_one(committed, lead):
    r = restaurant()
    visit_id, _ = ready_visit(r)
    issue, reopened = race((ctx(r), lambda: service.issue(visit_id, r.owner_id, TOTAL)),
                           (ctx(r), lambda: staff.cancel_checkout(visit_id, r.owner_id)),
                           gate=gate_of(r), lead=lead)
    set_ctx(*ctx(r))
    status = one("SELECT status FROM dining_visit WHERE id = %s", [visit_id])["status"]
    assert (issue, reopened, status, bills(r), next_serial(r)) == [
        ("ok", "BILL_ISSUED", "CHECKOUT", [(1, "ISSUED")], 2),          # billed first: the visit stays under its bill
        ("INVALID_VISIT_STATE", "ok", "OPEN", [], 1)][lead]             # reopened first: no bill, and no number used
    assert sound(r)


@BOTH_ORDERS
def test_a_move_racing_the_issue_of_the_tables_bill_leaves_the_party_and_the_bill_where_they_were(committed, lead):
    r = restaurant()
    free_table, _ = make_table(r, "T2")
    visit_id, _ = ready_visit(r)
    issue, moved = race((ctx(r), lambda: service.issue(visit_id, r.owner_id, TOTAL)),
                        (ctx(r), lambda: visits.move_visit(visit_id, r.owner_id, free_table)),
                        gate=gate_of(r), lead=lead)
    # A table in checkout does not move, whichever came first: the bill names the table it was issued for.
    assert (issue, moved) == ("ok", "INVALID_VISIT_STATE")
    set_ctx(*ctx(r))
    row = one("""SELECT b.table_label, dv.table_id, dv.status FROM bill b JOIN dining_visit dv ON dv.id = b.visit_id
                 WHERE b.visit_id = %s""", [visit_id])
    assert row == {"table_label": "T1", "table_id": r.table_id, "status": "CHECKOUT"}
    assert bills(r) == [(1, "ISSUED")] and events(r, "visit.moved") == 0 and sound(r)


# --- afterwards ------------------------------------------------------------------------------------

def test_after_all_of_this_the_books_of_every_restaurant_above_are_sound(committed):
    """Runs last in this file: every bill committed by the tests above is real, so each restaurant's
    report is empty and every hash and every recomputed figure agrees."""
    assert len(MADE) >= 10, "run the whole file: this test checks what the tests above committed"
    for r in MADE:
        assert sound(r), r.tenant_id
    # The command, as the API role: it sees the bills of the tenant in the context, and must not raise.
    # Over the whole database it runs as the owner, through ops and in CI (check_billing_integrity).
    set_ctx(*ctx(MADE[0]))
    call_command("check_billing_integrity")
