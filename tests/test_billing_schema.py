"""The billing tables themselves: constraints, triggers, privileges and policies, by SQL alone.
What the API does with them is tested in the suites of the later tasks."""
import logging

import pytest
from django.db import DatabaseError, transaction
from django.test import Client
from psycopg.types.json import Jsonb

from api import staff
from api.db import all_rows, execute, one
from api.errors import exception_handler
from tests import billing
from tests.factory import make_staff, scan_and_order, set_ctx, sibling_outlet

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


def test_every_outlet_has_billing_settings_and_starts_in_external_mode(alpha):
    second = sibling_outlet(alpha)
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


def test_dinebridge_mode_needs_a_legal_profile_and_a_default_tax_category(alpha):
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


def test_the_legal_profile_refuses_numbers_that_cannot_be_right(alpha):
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
