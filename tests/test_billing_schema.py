"""The billing tables themselves: constraints, triggers, privileges and policies, by SQL alone.
What the API does with them is tested in the suites of the later tasks."""
import logging
import uuid

import pytest
from django.db import DatabaseError, transaction
from django.test import Client
from psycopg.types.json import Jsonb

from api import staff
from api.db import all_rows, execute, one
from api.errors import exception_handler
from tests import billing
from tests.factory import make_restaurant, make_staff, make_table, scan_and_order, set_ctx, sibling_outlet

READ_WRITE_NO_DELETE = {"SELECT": True, "INSERT": True, "UPDATE": True, "DELETE": False}
INSERT_ONLY = {"SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": False}


def refused(statement, params=()):
    """The statement fails, and the test's transaction survives it."""
    with pytest.raises(DatabaseError), transaction.atomic():
        execute(statement, params)


# --- tax categories, legal profile, billing settings (migration 022) ---------------------------

def test_every_tenant_starts_with_the_two_restaurant_rates(alpha):
    set_ctx(alpha.tenant_id)
    rows = all_rows("SELECT code, name, rate_bp, hsn_sac, active FROM tax_category ORDER BY rate_bp")
    assert rows == [
        {"code": "GST5", "name": "Restaurant service 5%", "rate_bp": 500, "hsn_sac": "996331", "active": True},
        {"code": "GST18", "name": "Restaurant service 18% (specified premises)", "rate_bp": 1800,
         "hsn_sac": "996331", "active": True}]


def test_a_tax_category_can_be_renamed_or_retired_but_its_rate_code_and_sac_never_change(alpha):
    category_id = billing.category(alpha)
    assert billing.privileges("tax_category") == INSERT_ONLY  # no table-wide UPDATE: three columns only
    assert billing.updatable_columns("tax_category") == {"name", "active", "updated_at"}
    assert execute("UPDATE tax_category SET name = 'Food 5%%', active = false, updated_at = now() WHERE id = %s",
                   [category_id]) == 1
    for assignment in ("rate_bp = 1200", "code = 'GST12'", "hsn_sac = '9963'", "tenant_id = gen_random_uuid()"):
        refused(f"UPDATE tax_category SET {assignment} WHERE id = %s", [category_id])
    refused("DELETE FROM tax_category WHERE id = %s", [category_id])
    refused("""INSERT INTO tax_category(tenant_id, code, name, rate_bp, hsn_sac)
               VALUES (%s, 'ODD', 'Odd rate', 501, '996331')""", [alpha.tenant_id])
    refused("""INSERT INTO tax_category(tenant_id, code, name, rate_bp, hsn_sac)
               VALUES (%s, 'GST5', 'Twice', 500, '996331')""", [alpha.tenant_id])
    # The trigger, not only the missing privilege, protects the columns: it is there and enabled.
    assert one("""SELECT tgenabled FROM pg_trigger WHERE tgrelid = 'tax_category'::regclass
                  AND tgname = 'tax_category_immutable'""")["tgenabled"] == "O"


def test_an_item_can_only_point_at_a_tax_category_of_its_own_tenant(alpha, beta):
    theirs = billing.category(beta, "GST18")
    ours = billing.category(alpha, "GST18")
    assert execute("UPDATE menu_item SET tax_category_id = %s WHERE id = %s", [ours, alpha.item_id]) == 1
    refused("UPDATE menu_item SET tax_category_id = %s WHERE id = %s", [theirs, alpha.item_id])


def test_every_outlet_has_billing_settings_and_starts_in_external_mode(raw_outlet):
    alpha = raw_outlet
    second = sibling_outlet(alpha, configured=False)
    set_ctx(alpha.tenant_id)
    rows = all_rows("""SELECT outlet_id, billing_mode, prices_include_tax, default_tax_category_id, round_to_rupee,
                              service_charge_enabled, service_charge_bp, tip_enabled, cashier_discount_limit_bp,
                              invoice_prefix, credit_note_prefix, default_bill_template, share_link_days,
                              day_start::text AS day_start, version
                       FROM outlet_billing_settings""")
    assert {row["outlet_id"] for row in rows} == {alpha.outlet_id, second.outlet_id}
    for row in rows:
        row.pop("outlet_id")
        assert row == {"billing_mode": "EXTERNAL", "prices_include_tax": False, "default_tax_category_id": None,
                       "round_to_rupee": True, "service_charge_enabled": False, "service_charge_bp": 0,
                       "tip_enabled": True, "cashier_discount_limit_bp": 0, "invoice_prefix": "INV",
                       "credit_note_prefix": "CRN", "default_bill_template": "THERMAL_80",
                       "share_link_days": 30, "day_start": "00:00:00", "version": 1}
    assert billing.privileges("outlet_billing_settings") == READ_WRITE_NO_DELETE
    assert billing.privileges("outlet_legal_profile") == READ_WRITE_NO_DELETE


def test_dinebridge_mode_needs_a_legal_profile_and_a_default_tax_category(raw_outlet):
    alpha = raw_outlet
    set_ctx(alpha.tenant_id, alpha.owner_id)
    switch = "UPDATE outlet_billing_settings SET billing_mode = 'DINEBRIDGE', default_tax_category_id = %s WHERE outlet_id = %s"
    refused(switch, [billing.category(alpha), alpha.outlet_id])           # no profile
    billing.profile_row(alpha)
    refused(switch, [None, alpha.outlet_id])                              # no default category
    assert execute(switch, [billing.category(alpha), alpha.outlet_id]) == 1
    for assignment in ("invoice_prefix = 'inv'", "invoice_prefix = 'TOOLONG'", "credit_note_prefix = 'INV'",
                       "service_charge_enabled = true", "service_charge_bp = 2001", "share_link_days = 0",
                       "cashier_discount_limit_bp = 10001", "default_bill_template = 'A5'"):
        refused(f"UPDATE outlet_billing_settings SET {assignment} WHERE outlet_id = %s", [alpha.outlet_id])


def test_the_legal_profile_refuses_numbers_that_cannot_be_right(raw_outlet):
    alpha = raw_outlet
    for overrides in (
        {"gstin": "29ABCDE1234F1ZX"},                                  # wrong check character
        {"state_code": "27"},                                          # GSTIN of another state
        {"pan": "ABCDE1234G"},                                         # PAN is not inside the GSTIN
        {"gstin": None},                                               # REGULAR without a GSTIN
        {"fssai_number": "1234567890123"},                             # 13 digits
        {"pincode": "056001"},
        {"state_code": "99"},
        {"legal_name": "  "},
        {"certificates": Jsonb([{"label": "x", "number": "1"}] * 7)},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            billing.profile_row(alpha, **overrides)
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.profile_row(alpha, "UNREGISTERED", gstin=billing.GSTIN)  # unregistered sellers have none
    billing.profile_row(alpha, "COMPOSITION")
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.profile_row(alpha)                                       # one profile per outlet


def test_the_business_date_follows_the_outlets_clock_and_its_day_start(alpha):
    set_ctx(alpha.tenant_id, alpha.owner_id)
    late = "2026-03-31 20:00+00"   # 01:30 on 1 April in Asia/Kolkata

    def day():
        return str(one("SELECT outlet_business_date(%s, %s::timestamptz) AS day", [alpha.outlet_id, late])["day"])

    assert day() == "2026-04-01"
    execute("UPDATE outlet_billing_settings SET day_start = '04:00' WHERE outlet_id = %s", [alpha.outlet_id])
    assert day() == "2026-03-31"   # still last night's service


def test_a_guest_reads_the_three_settings_tables_and_only_staff_write_them(raw_outlet):
    alpha = raw_outlet
    """The public config and the guest's estimate read all three with the tenant alone. Writing
    needs a signed-in member of the tenant: a guest's request cannot create a tax category or
    touch the restaurant's legal profile or billing settings, even through a bug in a route."""
    billing.profile_row(alpha)
    category_id = billing.category(alpha)
    second = sibling_outlet(alpha, configured=False)   # an outlet without a legal profile yet
    new_category = """INSERT INTO tax_category(tenant_id, code, name, rate_bp, hsn_sac)
                      VALUES (%s, 'GST0', 'Free of tax', 0, '996331')"""
    new_profile = """INSERT INTO outlet_legal_profile(outlet_id, tenant_id, registration_type, legal_name, trade_name,
                                                      fssai_number, address_line1, city, state_code, pincode)
                     VALUES (%s, %s, 'UNREGISTERED', 'Guest Foods', 'Guest Foods', '12345678901234', '1 Nowhere',
                             'Bengaluru', '29', '560001')"""
    # Every outlet has its settings row already; the policy refuses before the primary key is looked at.
    new_settings = "INSERT INTO outlet_billing_settings(outlet_id, tenant_id) VALUES (%s, %s)"

    def refused_by_policy(statement, params):
        with pytest.raises(DatabaseError) as caught, transaction.atomic():
            execute(statement, params)
        assert caught.value.__cause__.sqlstate == "42501", statement   # insufficient_privilege: the policy

    set_ctx(alpha.tenant_id)   # a guest's or a public request: the tenant, no staff member
    assert one("SELECT count(*) AS n FROM tax_category")["n"] == 2
    assert one("SELECT count(*) AS n FROM outlet_legal_profile")["n"] == 1
    assert one("SELECT count(*) AS n FROM outlet_billing_settings")["n"] == 2
    assert str(one("SELECT outlet_business_date(%s, now()) AS day", [alpha.outlet_id])["day"])   # reads the settings
    refused_by_policy(new_category, [alpha.tenant_id])
    refused_by_policy(new_profile, [second.outlet_id, alpha.tenant_id])
    refused_by_policy(new_settings, [second.outlet_id, alpha.tenant_id])
    # The update policies hide every row from a context without a staff member.
    assert execute("UPDATE tax_category SET name = 'Hacked', active = false WHERE id = %s", [category_id]) == 0
    assert execute("UPDATE outlet_legal_profile SET legal_name = 'Hacked' WHERE outlet_id = %s", [alpha.outlet_id]) == 0
    assert execute("""UPDATE outlet_billing_settings SET prices_include_tax = true, tip_enabled = false
                      WHERE outlet_id = %s""", [alpha.outlet_id]) == 0
    # A signed-in account that is not a member of this tenant is no better off than a guest.
    stranger = make_restaurant("gamma").owner_id
    set_ctx(alpha.tenant_id, stranger)
    refused_by_policy(new_category, [alpha.tenant_id])
    refused_by_policy(new_profile, [second.outlet_id, alpha.tenant_id])
    assert execute("UPDATE outlet_billing_settings SET tip_enabled = false WHERE outlet_id = %s", [alpha.outlet_id]) == 0
    set_ctx(alpha.tenant_id, alpha.owner_id)   # a member writes all three
    assert execute(new_category, [alpha.tenant_id]) == 1
    assert execute(new_profile, [second.outlet_id, alpha.tenant_id]) == 1
    assert execute("UPDATE tax_category SET name = 'Food 5%%' WHERE id = %s", [category_id]) == 1
    assert execute("UPDATE outlet_legal_profile SET legal_name = 'Smoke Foods LLP' WHERE outlet_id = %s",
                   [alpha.outlet_id]) == 1
    assert execute("UPDATE outlet_billing_settings SET tip_enabled = false WHERE outlet_id = %s", [alpha.outlet_id]) == 1
    assert one("SELECT legal_name FROM outlet_legal_profile WHERE outlet_id = %s", [alpha.outlet_id])["legal_name"] == "Smoke Foods LLP"


def policies(table):
    """The row-level security policies of a table, from the catalog: {name: command}."""
    return {row["polname"]: row["polcmd"] for row in all_rows(
        "SELECT polname, polcmd FROM pg_policy WHERE polrelid = %s::regclass", [table])}


def test_every_billing_table_has_exactly_the_policies_it_should():
    """r: SELECT, a: INSERT, w: UPDATE, *: every command. No table has a DELETE policy."""
    read_staff_write = {"tenant_read": "r", "staff_insert": "a", "staff_update": "w"}
    gateway = {"bill": {"gateway_bill_update": "w"}, "payment": {"gateway_payment_insert": "a"},
               "tip": {"gateway_tip_read": "r", "gateway_tip_insert": "a"},
               "tip_share": {"gateway_tip_share_read": "r", "gateway_tip_share_insert": "a"}}
    for table in ("tax_category", "outlet_legal_profile", "outlet_billing_settings", "visit_adjustment", "bill",
                  "bill_line", "bill_tax_group", "bill_adjustment", "credit_note", "payment"):
        assert policies(table) == {**read_staff_write, **gateway.get(table, {})}, table
    for table in STAFF_ONLY:
        assert policies(table) == {"staff_only": "*", **gateway.get(table, {})}, table
    assert policies("gst_state") == {"read_all": "r"}


# --- bills, payments, tips (migration 023) -----------------------------------------------------

LEDGERS = ("bill_line", "bill_tax_group", "bill_adjustment", "credit_note", "payment", "tip", "tip_share")
COLUMN_GRANTS = {"visit_adjustment": {"removed_at", "removed_by_id"},
                 "invoice_series": {"next_serial"},
                 "bill": {"status", "paid_at", "voided_at", "voided_by_id", "void_reason"},
                 "bill_share_link": {"revoked_at"}}
STAFF_ONLY = ("invoice_series", "tip", "tip_share", "bill_share_link")
VOID = "UPDATE bill SET status = 'VOID', voided_at = now(), voided_by_id = %s, void_reason = 'Wrong table' WHERE id = %s"


def billed(r, **kwargs):
    """A served visit in checkout and its raw bill. Returns (visit_id, bill_id)."""
    order = billing.served_visit(r)
    return order["visit_id"], billing.raw_bill(r, order["visit_id"], **kwargs)


def test_the_api_role_may_insert_into_the_billing_ledgers_and_nothing_more():
    for table in LEDGERS:
        assert billing.privileges(table) == INSERT_ONLY, table
        assert billing.updatable_columns(table) == set(), table
    for table, columns in COLUMN_GRANTS.items():
        assert billing.privileges(table) == INSERT_ONLY, table   # no table-wide UPDATE
        assert billing.updatable_columns(table) == columns, table


def test_every_billing_table_has_its_guard_triggers_enabled():
    """The triggers fire for every role, the owner included. Each must exist and be enabled."""
    found = {(row["relname"], row["tgname"]) for row in all_rows(
        """SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
           WHERE NOT t.tgisinternal AND t.tgenabled = 'O'""")}
    expected = {(table, f"{table}_append_only") for table in LEDGERS} | {
        ("bill", "bill_insert"), ("bill", "bill_number"), ("bill", "bill_state"),
        ("bill_line", "bill_line_insert"), ("bill_tax_group", "bill_tax_group_insert"),
        ("bill_adjustment", "bill_adjustment_insert"), ("credit_note", "credit_note_insert"),
        ("credit_note", "credit_note_number"), ("payment", "payment_insert"), ("tip", "tip_insert"),
        ("invoice_series", "invoice_series_step"), ("visit_adjustment", "visit_adjustment_change"),
        ("bill_share_link", "bill_share_link_change"),
        ("bill", "bill_consistent"), ("bill_line", "bill_line_consistent"),
        ("bill_tax_group", "bill_tax_group_consistent"), ("bill_adjustment", "bill_adjustment_consistent"),
        ("payment", "payment_consistent"), ("credit_note", "credit_note_consistent")}
    assert expected - found == set()
    # The commit-time checks are deferred constraint triggers: they see the transaction's last word.
    deferred = {row["tgname"] for row in all_rows(
        "SELECT tgname FROM pg_trigger WHERE tgconstraint <> 0 AND tgdeferrable AND tginitdeferred AND NOT tgisinternal")}
    assert {name for _, name in expected if name.endswith("_consistent")} <= deferred


def test_a_bill_can_be_read_with_the_tenant_alone_but_written_only_by_staff(alpha):
    visit_id, bill_id = billed(alpha)
    billing.raw_payment(alpha, bill_id, 10000)
    set_ctx(alpha.tenant_id)   # a guest's request: the tenant, no staff member
    for table in ("bill", "bill_line", "bill_tax_group", "payment"):
        assert one(f"SELECT count(*) AS n FROM {table}")["n"] == 1, table
    for table in STAFF_ONLY:
        assert one(f"SELECT count(*) AS n FROM {table}")["n"] == 0, table
    assert execute(VOID, [alpha.owner_id, bill_id]) == 0                  # the update policy hides the row
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.insert("payment", {"tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "bill_id": bill_id,
                                   "method": "CASH", "amount_paise": 100, "received_by_id": alpha.owner_id,
                                   "business_date": "2026-12-02", "idempotency_key": "guest-payment",
                                   "tender_no": 1})
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT count(*) AS n FROM invoice_series")["n"] == 1


def test_numbers_are_formatted_and_fit_sixteen_characters():
    def number(*args):
        return one("SELECT format_document_number(%s, %s, %s) AS n", list(args))["n"]

    assert number("INV", 2026, 1) == "INV/2627/000001"
    assert number("ABCD", 2099, 999999) == "ABCD/9900/999999" and len(number("ABCD", 2099, 999999)) == 16
    assert number("A", 2009, 42) == "A/0910/000042"


def test_a_series_moves_by_one_and_a_document_takes_only_the_number_just_allocated(alpha):
    visit_id, bill_id = billed(alpha)
    series = one("SELECT id, next_serial FROM invoice_series")
    assert series["next_serial"] == 2
    assert one("SELECT invoice_number, serial_no FROM bill WHERE id = %s", [bill_id]) == {
        "invoice_number": "INV/2627/000001", "serial_no": 1}
    for assignment in ("next_serial = next_serial + 2", "next_serial = next_serial - 1", "next_serial = 1",
                       "prefix = 'XYZ'", "fy_start_year = 2027"):
        refused(f"UPDATE invoice_series SET {assignment} WHERE id = %s", [series["id"]])
    refused("DELETE FROM invoice_series WHERE id = %s", [series["id"]])
    refused("""INSERT INTO invoice_series(tenant_id, outlet_id, doc_kind, fy_start_year, issuer_key, prefix, next_serial)
               VALUES (%s, %s, 'BILL', 2027, %s, 'INV', 5)""", [alpha.tenant_id, alpha.outlet_id, billing.GSTIN])
    # A second bill for the visit is refused by the one-bill-in-force index; void the first one.
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.raw_bill(alpha, visit_id)
    execute(VOID, [alpha.owner_id, bill_id])
    for wrong in ({"serial_no": 5}, {"invoice_number": "INV/2627/000009"}, {"fy_start_year": 2027},
                  {"issuer_key": "27AAPFU0939F1ZV", "seller_gstin": "27AAPFU0939F1ZV"},
                  {"status": "PAID", "paid_at": "2026-12-02T10:00:00+00:00"}, {"sequence_in_visit": 3},
                  {"replaces_bill_id": None}):
        with pytest.raises(DatabaseError), transaction.atomic():
            billing.raw_bill(alpha, visit_id, **wrong)
    # A refused insert gives its number back: the allocation rolled back with it.
    assert one("SELECT next_serial FROM invoice_series")["next_serial"] == 2
    reissued = billing.raw_bill(alpha, visit_id)
    assert one("SELECT invoice_number, sequence_in_visit, replaces_bill_id FROM bill WHERE id = %s", [reissued]) == {
        "invoice_number": "INV/2627/000002", "sequence_in_visit": 2, "replaces_bill_id": bill_id}


def test_two_outlets_with_one_gstin_cannot_share_a_prefix_in_a_year(alpha):
    second = sibling_outlet(alpha)
    billing.next_number(alpha)
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.next_number(second)                       # same GSTIN, same prefix, same year
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.next_number(alpha, doc_kind="CREDIT_NOTE")  # a credit note cannot reuse the bill prefix
    assert billing.next_number(second, prefix="IN2")[2] == "IN2/2627/000001"
    assert billing.next_number(alpha, fy=2027)[2] == "INV/2728/000001"   # a new year starts at 1


def test_an_issued_bill_cannot_be_altered_by_any_statement_of_the_api_role(alpha):
    visit_id, bill_id = billed(alpha)
    for assignment in ("total_paise = 1", "taxable_paise = taxable_paise - 100", "invoice_number = 'INV/2627/000009'",
                       "seller_gstin = NULL", "buyer_name = 'Someone else'", "content_hash = sha256('x'::bytea)",
                       "issued_at = now()", "visit_id = gen_random_uuid()", "created_txid = '1'"):
        refused(f"UPDATE bill SET {assignment} WHERE id = %s", [bill_id])
    refused("DELETE FROM bill WHERE id = %s", [bill_id])
    for table in LEDGERS:
        refused(f"UPDATE {table} SET tenant_id = tenant_id")
        refused(f"DELETE FROM {table}")
    # State: ISSUED to PAID or VOID with the right companions, and nothing ever leaves PAID or VOID.
    refused("UPDATE bill SET status = 'PAID' WHERE id = %s", [bill_id])                    # paid_at missing
    refused("UPDATE bill SET status = 'VOID', voided_at = now() WHERE id = %s", [bill_id])  # who and why missing
    refused("UPDATE bill SET status = 'VOID', voided_at = now(), voided_by_id = %s WHERE id = %s",
            [alpha.owner_id, bill_id])                                                     # why missing
    refused("UPDATE bill SET paid_at = now() WHERE id = %s", [bill_id])                    # still ISSUED
    assert execute(VOID, [alpha.owner_id, bill_id]) == 1
    refused("""UPDATE bill SET status = 'ISSUED', voided_at = NULL, voided_by_id = NULL, void_reason = NULL
               WHERE id = %s""", [bill_id])
    refused("""UPDATE bill SET status = 'PAID', paid_at = now(), voided_at = NULL, voided_by_id = NULL,
                      void_reason = NULL WHERE id = %s""", [bill_id])
    refused("UPDATE bill SET void_reason = 'Another story' WHERE id = %s", [bill_id])


def test_a_paid_bill_never_becomes_void_or_issued_again(alpha):
    visit_id, bill_id = billed(alpha)
    billing.raw_payment(alpha, bill_id, billing.BASE["total_paise"])
    assert execute("UPDATE bill SET status = 'PAID', paid_at = now() WHERE id = %s", [bill_id]) == 1
    refused(VOID.replace("status = 'VOID'", "status = 'VOID', paid_at = NULL"), [alpha.owner_id, bill_id])
    refused("UPDATE bill SET status = 'ISSUED', paid_at = NULL WHERE id = %s", [bill_id])


def test_bill_rows_must_be_internally_consistent(alpha):
    visit_id = billing.served_visit(alpha)["visit_id"]
    for wrong in (
        {"net_paise": 59700},                                                   # net = gross - discounts
        {"taxable_paise": 59700},                                               # exclusive: taxable = net
        {"total_paise": 62900, "round_off_paise": 10},                          # the total is the sum
        {"round_off_paise": 110, "total_paise": 62900},                         # round-off out of range
        {"round_to_rupee": False},                                              # then no round-off at all
        {"sgst_paise": 1494},                                                   # the halves are equal
        {"uses_utgst": True},                                                   # then SGST must be zero
        {"seller_registration_type": "COMPOSITION", "document_type": "BILL_OF_SUPPLY"},   # tax on a bill of supply
        {"document_type": "BILL"},                                              # wrong title for a REGULAR seller
        {"seller_gstin": None, "issuer_key": str(alpha.outlet_id)},             # REGULAR without GSTIN
        {"issuer_key": "29AAACB7890K1Z4"},                                      # not the seller's GSTIN
        {"buyer_gstin": "29ABCDE1234F1ZX"},                                     # buyer check character
        {"content_hash": b"short"},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            billing.raw_bill(alpha, visit_id, **wrong)
    assert one("SELECT count(*) AS n FROM bill")["n"] == 0
    # Not in checkout: no bill.
    staff.cancel_checkout(visit_id, alpha.owner_id)
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.raw_bill(alpha, visit_id)


def adjustment(r, visit_id, **columns):
    row = {"tenant_id": r.tenant_id, "outlet_id": r.outlet_id, "visit_id": visit_id, "created_by_id": r.owner_id,
           "reason": "Regular guest", **columns}
    return billing.insert("visit_adjustment", row)["id"]


def test_visit_adjustments_have_one_shape_per_kind_and_one_active_row_per_target(alpha, beta):
    order = billing.served_visit(alpha)
    visit_id, line_id = order["visit_id"], order["lines"][0]["id"]
    other_line = billing.served_visit(beta)["lines"][0]["id"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for wrong in (
        {"kind": "BILL_DISCOUNT", "method": "PERCENT", "value_paise": 500},          # the value does not match the method
        {"kind": "BILL_DISCOUNT", "method": "PERCENT", "value_bp": 10001},
        {"kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 500, "reason": "x"},   # reason too short
        {"kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 500, "order_line_id": line_id},
        {"kind": "LINE_DISCOUNT", "method": "FIXED", "value_paise": 500},            # no line
        {"kind": "LINE_DISCOUNT", "method": "FIXED", "value_paise": 500, "order_line_id": other_line},
        {"kind": "COMPLIMENTARY", "order_line_id": line_id, "units": 0},
        {"kind": "COMPLIMENTARY", "order_line_id": line_id, "units": 1, "method": "PERCENT", "value_bp": 10000},
        {"kind": "SERVICE_CHARGE", "method": "PERCENT", "value_bp": 2001, "reason": ""},
        {"kind": "SERVICE_CHARGE", "method": "FIXED", "value_paise": 5000, "reason": ""},
        {"kind": "SERVICE_CHARGE", "reason": ""},                                    # no rate at all
        {"kind": "TIP", "method": "FIXED", "value_paise": 5000},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            adjustment(alpha, visit_id, **wrong)
    first = adjustment(alpha, visit_id, kind="BILL_DISCOUNT", method="PERCENT", value_bp=1000)
    adjustment(alpha, visit_id, kind="SERVICE_CHARGE", method="PERCENT", value_bp=1000, reason="")
    adjustment(alpha, visit_id, kind="COMPLIMENTARY", order_line_id=line_id, units=1)
    adjustment(alpha, visit_id, kind="LINE_DISCOUNT", order_line_id=line_id, method="FIXED", value_paise=500)
    with pytest.raises(DatabaseError), transaction.atomic():
        adjustment(alpha, visit_id, kind="BILL_DISCOUNT", method="FIXED", value_paise=500)   # one per target
    with pytest.raises(DatabaseError), transaction.atomic():
        adjustment(alpha, visit_id, kind="COMPLIMENTARY", order_line_id=line_id, units=2)
    # Removing is the only change, it happens once, and then the slot is free again.
    refused("UPDATE visit_adjustment SET value_bp = 5000 WHERE id = %s", [first])
    refused("UPDATE visit_adjustment SET removed_at = now() WHERE id = %s", [first])        # by whom?
    assert execute("UPDATE visit_adjustment SET removed_at = now(), removed_by_id = %s WHERE id = %s",
                   [alpha.owner_id, first]) == 1
    refused("UPDATE visit_adjustment SET removed_at = NULL, removed_by_id = NULL WHERE id = %s", [first])
    refused("DELETE FROM visit_adjustment WHERE id = %s", [first])
    adjustment(alpha, visit_id, kind="BILL_DISCOUNT", method="FIXED", value_paise=500)


def test_adjustments_are_frozen_while_the_visit_has_a_bill_in_force(alpha):
    visit_id, bill_id = billed(alpha, discount=True)
    applied = one("SELECT id FROM visit_adjustment")["id"]
    with pytest.raises(DatabaseError), transaction.atomic():
        adjustment(alpha, visit_id, kind="SERVICE_CHARGE", method="PERCENT", value_bp=1000, reason="")
    refused("UPDATE visit_adjustment SET removed_at = now(), removed_by_id = %s WHERE id = %s", [alpha.owner_id, applied])
    execute(VOID, [alpha.owner_id, bill_id])   # a void bill frees them for the reissue
    adjustment(alpha, visit_id, kind="SERVICE_CHARGE", method="PERCENT", value_bp=1000, reason="")
    assert execute("UPDATE visit_adjustment SET removed_at = now(), removed_by_id = %s WHERE id = %s",
                   [alpha.owner_id, applied]) == 1


def test_a_payment_row_is_a_receipt_a_reversal_or_a_refund_and_says_which(alpha):
    visit_id, bill_id = billed(alpha)
    paid = billing.raw_payment(alpha, bill_id, 20000)
    for wrong in (
        {"amount_paise": 0},
        {"amount_paise": -20000},                                                   # negative without a cause
        {"amount_paise": 5000, "reverses_payment_id": paid},                        # a reversal is negative
        {"amount_paise": -19999, "reverses_payment_id": paid, "reason": "Typo"},    # and exact
        {"amount_paise": -20000, "reverses_payment_id": paid},                      # and says why
        {"amount_paise": -20000, "reverses_payment_id": paid, "reason": "Typo", "method": "UPI_OFFLINE"},
        {"amount_paise": 5000, "method": "OTHER"},                                  # OTHER names the method
        {"amount_paise": 5000, "method": "CARD_ONLINE"},                            # phase 5
        {"amount_paise": 5000, "idempotency_key": "short"},
    ):
        with pytest.raises(DatabaseError), transaction.atomic():
            billing.raw_payment(alpha, bill_id, **{"key": "raw-payment-2", **wrong})
    with pytest.raises(DatabaseError), transaction.atomic():
        billing.raw_payment(alpha, bill_id, 5000)                                   # the key and tender number repeat
    billing.raw_payment(alpha, bill_id, -20000, key="raw-reversal-1", reverses_payment_id=paid, reason="Typo")
    with pytest.raises(DatabaseError), transaction.atomic():                        # a payment is reversed once
        billing.raw_payment(alpha, bill_id, -20000, key="raw-reversal-2", reverses_payment_id=paid, reason="Again")
    with pytest.raises(DatabaseError), transaction.atomic():                        # no credit note on an ISSUED bill
        billing.insert("credit_note", {
            "tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "bill_id": bill_id,
            "series_id": billing.next_number(alpha, doc_kind="CREDIT_NOTE", prefix="CRN")[0], "serial_no": 1,
            "credit_note_number": "CRN/2627/000001", "fy_start_year": 2026, "issuer_key": billing.GSTIN,
            "business_date": "2026-12-02", "issued_by_id": alpha.owner_id, "reason": "Too early",
            **{name: billing.BASE[name] for name in ("taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise",
                                                     "round_off_paise", "total_paise")}})


def test_tips_live_outside_the_bill_and_a_share_link_is_revoked_once(alpha):
    bill_id = billing.raw_settled_bill(alpha, billing.served_visit(alpha)["visit_id"])
    tip = one("SELECT id, amount_paise FROM tip")
    assert one("SELECT total_paise FROM bill WHERE id = %s", [bill_id])["total_paise"] == billing.DISCOUNTED["total_paise"]
    scope = {"tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "bill_id": bill_id, "method": "CASH",
             "recorded_by_id": alpha.owner_id, "business_date": "2026-12-02"}
    for wrong in ({"amount_paise": 0, "idempotency_key": "raw-tip-2"},
                  {"amount_paise": -5000, "idempotency_key": "raw-tip-2"},                       # negative without a cause
                  {"amount_paise": -4000, "reverses_tip_id": tip["id"], "idempotency_key": "raw-tip-2"},
                  {"amount_paise": 1000, "idempotency_key": "raw-tip-1"}):                       # the key repeats
        with pytest.raises(DatabaseError), transaction.atomic():
            billing.insert("tip", {**scope, **wrong})
    reversal = billing.insert("tip", {**scope, "amount_paise": -5000, "reverses_tip_id": tip["id"],
                                      "idempotency_key": "raw-tip-2"})["id"]
    billing.insert("tip_share", {"tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "tip_id": reversal,
                                 "staff_user_id": alpha.owner_id, "amount_paise": -5000, "basis": "SERVED_UNITS"},
                   returning="tip_id")
    link = one("SELECT id FROM bill_share_link")["id"]
    refused("UPDATE bill_share_link SET expires_at = now() + interval '10 years' WHERE id = %s", [link])
    assert execute("UPDATE bill_share_link SET revoked_at = now() WHERE id = %s", [link]) == 1
    refused("UPDATE bill_share_link SET revoked_at = NULL WHERE id = %s", [link])
    refused("DELETE FROM bill_share_link WHERE id = %s", [link])


def test_the_columns_and_indexes_that_phase_6_reports_will_read_are_there():
    """Day sales, tax by rate, payment methods, credit notes and tips are range scans on business_date."""
    indexes = {row["indexname"]: row["indexdef"] for row in all_rows(
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'")}
    assert "(outlet_id, business_date) INCLUDE (status, total_paise, taxable_paise, cgst_paise, sgst_paise, utgst_paise)" in indexes["bill_outlet_date_idx"]
    assert "(outlet_id, business_date, method) INCLUDE (amount_paise)" in indexes["payment_outlet_date_idx"]
    for name in ("credit_note_outlet_date_idx", "tip_outlet_date_idx", "tip_share_staff_idx", "bill_line_order_line_idx",
                 "bill_adjustment_bill_kind_idx", "bill_tax_group_pkey", "bill_active_visit_uq"):
        assert name in indexes, name
    dated = {row["table_name"] for row in all_rows(
        """SELECT table_name FROM information_schema.columns
           WHERE table_schema = 'public' AND column_name = 'business_date' AND data_type = 'date'""")}
    assert {"bill", "payment", "tip", "credit_note"} <= dated


# --- consistency, guards and resolvers (migration 024) -----------------------------------------

def test_new_entity_kinds_resolve_to_their_tenant_and_outlet(alpha):
    visit_id, bill_id = billed(alpha, discount=True)
    payment_id = billing.raw_payment(alpha, bill_id, 10000)
    adjustment_id = one("SELECT id FROM visit_adjustment")["id"]
    category_id = billing.category(alpha)
    set_ctx()   # resolvers work before any context exists
    at_outlet = {"tenant_id": alpha.tenant_id, "outlet_id": alpha.outlet_id, "brand_id": None}
    for kind, entity_id in (("bill", bill_id), ("payment", payment_id), ("adjustment", adjustment_id)):
        assert one("SELECT * FROM resolve_entity(%s, %s)", [kind, entity_id]) == at_outlet, kind
    assert one("SELECT * FROM resolve_entity('tax_category', %s)", [category_id]) == {
        "tenant_id": alpha.tenant_id, "outlet_id": None, "brand_id": None}
    # Every earlier kind is still there: the function is one CASE and was restated in full.
    assert one("SELECT * FROM resolve_entity('visit', %s)", [visit_id]) == at_outlet
    assert one("SELECT outlet_id FROM resolve_entity('table', %s)", [alpha.table_id])["outlet_id"] == alpha.outlet_id
    assert one("SELECT brand_id FROM resolve_entity('item', %s)", [alpha.item_id])["brand_id"] == alpha.brand_id
    assert one("SELECT * FROM resolve_entity('bill', %s)", [visit_id]) is None


def test_a_share_token_resolves_only_while_it_is_neither_expired_nor_revoked(alpha):
    visit_id, bill_id = billed(alpha)

    def link(token, created="now()", expires="now() + interval '30 days'"):
        return one(f"""INSERT INTO bill_share_link(tenant_id, outlet_id, bill_id, token_hash, created_by_id,
                                                   created_at, expires_at)
                       VALUES (%s, %s, %s, sha256(%s::bytea), %s, {created}, {expires}) RETURNING id""",
                   [alpha.tenant_id, alpha.outlet_id, bill_id, token, alpha.owner_id])["id"]

    def resolve(token):
        set_ctx()   # the public route has no context yet
        found = one("SELECT tenant_id, bill_id FROM resolve_bill_share(sha256(%s::bytea))", [token])
        set_ctx(alpha.tenant_id, alpha.owner_id)
        return found

    live = link(b"live-token")
    link(b"old-token", created="now() - interval '31 days'", expires="now() - interval '1 day'")
    assert resolve(b"live-token") == {"tenant_id": alpha.tenant_id, "bill_id": bill_id}
    assert resolve(b"old-token") is None and resolve(b"never-issued") is None
    execute("UPDATE bill_share_link SET revoked_at = now() WHERE id = %s", [live])
    assert resolve(b"live-token") is None
    row = one("""SELECT has_function_privilege('dinebridge_app', p.oid, 'EXECUTE') AS app,
                        has_function_privilege('public', p.oid, 'EXECUTE') AS everyone, p.prosecdef, p.proconfig
                 FROM pg_proc p WHERE p.oid = 'resolve_bill_share(bytea)'::regprocedure""")
    assert row == {"app": True, "everyone": False, "prosecdef": True, "proconfig": ["search_path=public, pg_temp"]}


def tampered(bill_id, expected, change):
    """Apply change() to a consistent bill: the named checks now fail, and so would the commit.
    Everything is rolled back, so the next case starts from the consistent bill again."""
    with pytest.raises(DatabaseError), transaction.atomic():
        change()
        assert expected <= billing.violations(bill_id), (expected, billing.violations(bill_id))
        billing.flush_constraints()
    assert billing.violations(bill_id) == set()


class Tamperable:
    """A consistent raw bill and the means to write one wrong child row of each kind to it."""

    def __init__(self, r):
        guest = Client()
        first = scan_and_order(guest, r, key="first-order")
        second = scan_and_order(guest, r, key="second-order")
        set_ctx(r.tenant_id, r.owner_id)
        self.r, line_id, self.cancelled_line = r, first["lines"][0]["id"], second["lines"][0]["id"]
        for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
            staff.progress_line(line_id, r.owner_id, state, 2, revision, "")
        staff.progress_line(self.cancelled_line, r.owner_id, "CANCELLED", 2, 1, "Ordered twice", "QUEUED")
        self.visit_id = first["visit_id"]
        staff.start_checkout(self.visit_id, r.owner_id)
        self.scope = {"tenant_id": r.tenant_id, "outlet_id": r.outlet_id}
        # Three adjustments that were removed again before the bill: the wrong rows point at them.
        self.spare = {}
        for kind, columns in (("LINE_DISCOUNT", {"order_line_id": line_id, "method": "FIXED", "value_paise": 100}),
                              ("BILL_DISCOUNT", {"method": "FIXED", "value_paise": 100}),
                              ("SERVICE_CHARGE", {"method": "PERCENT", "value_bp": 1000})):
            self.spare[kind] = adjustment(r, self.visit_id, kind=kind, **columns)
        execute("UPDATE visit_adjustment SET removed_at = now(), removed_by_id = %s WHERE visit_id = %s",
                [r.owner_id, self.visit_id])
        self.bill_id = None

    def bill(self):
        """Write the consistent bill. Returns its ID."""
        self.bill_id = billing.raw_bill(self.r, self.visit_id)
        return self.bill_id

    def line(self):
        """A second line, for an order line whose units were all cancelled."""
        billing.insert("bill_line", {
            **self.scope, "bill_id": self.bill_id, "line_no": 2, "order_line_id": self.cancelled_line,
            "item_name": "Biryani", "variant_name": "Regular", "tax_category_id": billing.category(self.r),
            "hsn_sac": "996331", "tax_rate_bp": 500, "unit_price_paise": 29900, "quantity": 1, "gross_paise": 29900,
            "line_discount_paise": 0, "bill_discount_share_paise": 0, "net_paise": 29900})

    def applied(self, kind, **columns):
        billing.insert("bill_adjustment", {
            **self.scope, "bill_id": self.bill_id, "kind": kind, "amount_paise": 100, "granted_by_id": self.r.owner_id,
            "granted_at": "2026-12-02T10:00:00+00:00", "visit_adjustment_id": self.spare[kind], **columns})

    def group(self, rate_bp, **amounts):
        billing.insert("bill_tax_group", {
            **self.scope, "bill_id": self.bill_id, "rate_bp": rate_bp, "hsn_sac": "996331", "base_paise": 0,
            "service_charge_share_paise": 0, "taxable_paise": 0, "cgst_paise": 0, "sgst_paise": 0,
            "utgst_paise": 0, **amounts}, returning="bill_id")

    def wrong_rows(self):
        """One wrong row for each child table of a bill: {table: a function that writes it}."""
        return {"bill_line": self.line, "bill_tax_group": lambda: self.group(1200),
                "bill_adjustment": lambda: self.applied("SERVICE_CHARGE", method="PERCENT", value_bp=1000)}


def test_a_hand_made_inconsistent_bill_cannot_commit(alpha):
    """C1 to C9 of the design, section 9: one deliberately wrong row each."""
    made = Tamperable(alpha)
    bill_id = made.bill()
    bill_line = one("SELECT id FROM bill_line WHERE bill_id = %s", [bill_id])["id"]
    assert billing.violations(bill_id) == set()
    # The consistent bill passes the commit-time check. This runs (and so uses up) the bill's own
    # deferred check; the wrong child rows below are caught by the deferred checks of their own tables.
    billing.flush_constraints()

    tampered(bill_id, {"C1", "C4", "C11"}, made.line)
    tampered(bill_id, {"C2"}, lambda: made.applied("LINE_DISCOUNT", bill_line_id=bill_line, method="FIXED", value_paise=100))
    tampered(bill_id, {"C3"}, lambda: made.applied("BILL_DISCOUNT", method="FIXED", value_paise=100))
    tampered(bill_id, {"C5"}, lambda: made.applied("SERVICE_CHARGE", method="PERCENT", value_bp=1000))
    tampered(bill_id, {"C6"}, lambda: made.group(1200))
    tampered(bill_id, {"C6", "C7", "C8"}, lambda: made.group(1800, cgst_paise=5, sgst_paise=5))
    tampered(bill_id, {"C7", "C8"}, lambda: made.group(1800, taxable_paise=100))
    tampered(bill_id, {"C9"}, lambda: billing.raw_payment(alpha, bill_id, billing.BASE["total_paise"] + 1))
    tampered(bill_id, {"C9"}, lambda: (execute(VOID, [alpha.owner_id, bill_id]),
                                       billing.raw_payment(alpha, bill_id, 100)))
    # Paying in full without marking the bill PAID is as wrong as marking it PAID without the money.
    tampered(bill_id, {"C9"}, lambda: billing.raw_payment(alpha, bill_id, billing.BASE["total_paise"]))
    tampered(bill_id, {"C9"}, lambda: execute("UPDATE bill SET status = 'PAID', paid_at = now() WHERE id = %s", [bill_id]))


def test_an_adjustment_can_only_point_at_a_line_of_its_own_bill(alpha):
    """The reference carries the bill: a line of another bill of the same outlet is no target."""
    made = Tamperable(alpha)
    made.bill()
    _, second_qr = make_table(alpha, "T2")
    other_bill = billing.raw_bill(alpha, billing.served_visit(alpha, qr_raw=second_qr, key="other-table")["visit_id"])
    own_line = one("SELECT id FROM bill_line WHERE bill_id = %s", [made.bill_id])["id"]
    other_line = one("SELECT id FROM bill_line WHERE bill_id = %s", [other_bill])["id"]
    with pytest.raises(DatabaseError) as caught, transaction.atomic():
        made.applied("LINE_DISCOUNT", bill_line_id=other_line, method="FIXED", value_paise=100)
    assert caught.value.__cause__.sqlstate == "23503"   # the foreign key, at the statement
    with transaction.atomic():   # its own line is a valid target (the sums are wrong: rolled back)
        made.applied("LINE_DISCOUNT", bill_line_id=own_line, method="FIXED", value_paise=100)
        transaction.set_rollback(True)


def test_a_wrong_child_row_is_caught_after_the_bills_own_check_has_already_run(alpha):
    """A transaction may run its deferred checks early (SET CONSTRAINTS ALL IMMEDIATE). The bill's
    check is then used up; a line, tax group or adjustment written afterwards has its own."""
    made = Tamperable(alpha)
    made.bill()
    for table, write in made.wrong_rows().items():
        # The checks stay immediate: the wrong row is refused by the statement that writes it.
        with pytest.raises(DatabaseError) as caught, transaction.atomic():
            execute("SET CONSTRAINTS ALL IMMEDIATE")
            write()
        assert caught.value.__cause__.sqlstate == "DB001", table
        # Deferred again: the wrong row is accepted for the moment and refused when the checks run.
        with pytest.raises(DatabaseError) as caught, transaction.atomic():
            billing.flush_constraints()
            write()
            assert billing.violations(made.bill_id), table
            billing.flush_constraints()
        assert caught.value.__cause__.sqlstate == "DB001", table
    assert billing.violations(made.bill_id) == set()


@pytest.mark.django_db(transaction=True)
def test_a_transaction_that_runs_the_bills_check_early_cannot_commit_a_wrong_child_row(committed):
    """On a real connection, with a real COMMIT: a consistent bill, SET CONSTRAINTS ALL IMMEDIATE,
    then one wrong row in bill_line, bill_tax_group or bill_adjustment. Nothing of it is kept."""
    made = Tamperable(make_restaurant(f"tamper-{uuid.uuid4().hex[:8]}"))
    for table, write in made.wrong_rows().items():
        with pytest.raises(DatabaseError) as caught, transaction.atomic():
            made.bill()
            execute("SET CONSTRAINTS ALL IMMEDIATE")
            write()                                    # refused here: the checks are immediate now
        assert caught.value.__cause__.sqlstate == "DB001", table
        with pytest.raises(DatabaseError) as caught:
            with transaction.atomic():
                made.bill()
                execute("SET CONSTRAINTS ALL IMMEDIATE")   # the bill's own check runs, and passes
                execute("SET CONSTRAINTS ALL DEFERRED")
                write()                                # accepted for now
            # ... and refused by the COMMIT that leaves the block
        assert caught.value.__cause__.sqlstate == "DB001", table
        set_ctx(made.r.tenant_id, made.r.owner_id)
        assert one("SELECT count(*) AS n FROM bill WHERE visit_id = %s", [made.visit_id])["n"] == 0, table
        assert one("SELECT count(*) AS n FROM invoice_series WHERE outlet_id = %s", [made.r.outlet_id])["n"] == 0, table


def test_the_failed_check_is_reported_without_figures_in_the_message(alpha, caplog):
    visit_id, bill_id = billed(alpha)
    with transaction.atomic():
        billing.raw_payment(alpha, bill_id, billing.BASE["total_paise"] + 1)
        with pytest.raises(DatabaseError) as caught, transaction.atomic():
            execute("SELECT bill_assert_consistent(%s)", [bill_id])
        transaction.set_rollback(True)
    error = caught.value.__cause__
    assert error.sqlstate == "DB001"
    assert error.diag.message_primary == f"billing consistency check C9 failed for bill {bill_id}"
    assert "62801" in error.diag.message_detail and "62801" not in error.diag.message_primary
    # The API answers 500 and logs it as critical: a bug, not a user error. The figures stay out of the log.
    caplog.set_level(logging.CRITICAL, logger="api.errors")
    assert exception_handler(caught.value, {}) is None
    assert f"check C9 failed for bill {bill_id}" in caplog.text and "62801" not in caplog.text


def test_no_unit_moves_and_none_is_added_while_a_bill_is_in_force(alpha):
    visit_id, bill_id = billed(alpha)
    line = one("SELECT ol.id, ol.order_id FROM order_line ol JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = %s",
               [visit_id])
    refused("UPDATE order_line SET served_qty = 1, ready_qty = 1 WHERE id = %s", [line["id"]])
    refused("UPDATE order_line SET cancelled_qty = 2, served_qty = 0 WHERE id = %s", [line["id"]])
    refused("UPDATE order_line SET base_unit_paise = 1 WHERE id = %s", [line["id"]])
    refused("""INSERT INTO order_line(tenant_id, outlet_id, order_id, offering_id, item_name_snapshot,
                                      variant_name_snapshot, dietary_type_snapshot, base_unit_paise, quantity,
                                      queued_qty, estimate_min_minutes_snapshot, estimate_max_minutes_snapshot)
               VALUES (%s, %s, %s, %s, 'Late dish', 'Regular', 'UNSPECIFIED', 100, 1, 1, 0, 10)""",
            [alpha.tenant_id, alpha.outlet_id, line["order_id"], alpha.offering_id])
    assert execute("UPDATE order_line SET notes = 'Extra plates', updated_at = now() WHERE id = %s", [line["id"]]) == 1
    execute(VOID, [alpha.owner_id, bill_id])   # with the bill void the order can change again
    assert execute("UPDATE order_line SET served_qty = 1, ready_qty = 1 WHERE id = %s", [line["id"]]) == 1


def test_a_visit_keeps_step_with_its_bill(alpha):
    visit_id, bill_id = billed(alpha)
    reopen = "UPDATE dining_visit SET status = 'OPEN', checkout_at = NULL, revision = revision + 1 WHERE id = %s"
    close = "UPDATE dining_visit SET status = 'CLOSED', closed_at = now(), revision = revision + 1 WHERE id = %s"
    for statement in (reopen, close):   # an issued bill holds the visit in checkout
        with pytest.raises(DatabaseError), transaction.atomic():
            execute(statement, [visit_id])
            billing.flush_constraints()
    execute(VOID, [alpha.owner_id, bill_id])
    with pytest.raises(DatabaseError), transaction.atomic():   # billable units, no paid bill, no external record
        execute(close, [visit_id])
        billing.flush_constraints()
    with transaction.atomic():   # back to ordering is fine once the bill is void
        execute(reopen, [visit_id])
        billing.flush_constraints()
        transaction.set_rollback(True)
    paid = billing.raw_bill(alpha, visit_id)
    billing.raw_payment(alpha, paid, billing.BASE["total_paise"], key="raw-payment-2")
    execute("UPDATE bill SET status = 'PAID', paid_at = now() WHERE id = %s", [paid])
    execute(close, [visit_id])
    billing.flush_constraints()   # a paid bill closes the visit


def test_the_integrity_report_is_empty_for_consistent_books_and_names_what_is_wrong(alpha):
    bill_id = billing.raw_settled_bill(alpha, billing.served_visit(alpha)["visit_id"])
    set_ctx(alpha.tenant_id, alpha.owner_id)
    report = "SELECT bill_id, check_name FROM billing_integrity_report()"
    assert all_rows(report) == []
    tip_id = one("SELECT id FROM tip")["id"]
    with transaction.atomic():
        execute("""INSERT INTO tip_share(tenant_id, outlet_id, tip_id, staff_user_id, amount_paise, basis)
                   SELECT tenant_id, outlet_id, id, %s, 1, 'MANUAL' FROM tip WHERE id = %s""",
                [make_staff(alpha, "WAITER", "extra@alpha.invalid")[0], tip_id])
        billing.raw_payment(alpha, bill_id, 100, key="raw-payment-3")
        assert sorted((row["bill_id"], row["check_name"]) for row in all_rows(report)) == [
            (bill_id, "C9"), (bill_id, "S4")]
        transaction.set_rollback(True)
    assert all_rows(report) == []
