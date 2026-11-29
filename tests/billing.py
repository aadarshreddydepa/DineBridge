"""Billing helpers for tests. Like tests/factory.py, every helper sets the context it needs."""
from django.test import Client

from api import staff
from api.db import all_rows, execute, one
from tests.factory import scan_and_order, set_ctx

GSTIN = "29ABCDE1234F1ZW"   # Karnataka (29); the check character is right
FSSAI = "12345678901234"


def insert(table, row, returning="id"):
    """INSERT one row given as {column: value}. Column names come from the test, never from input."""
    columns = ", ".join(row)
    return one(f"INSERT INTO {table}({columns}) VALUES ({', '.join(['%s'] * len(row))}) RETURNING {returning}",
               list(row.values()))


def privileges(table):
    """What the API role may do to a table: {privilege: bool} for the four kinds of DML."""
    return {name: one("SELECT has_table_privilege(current_user, %s, %s) AS ok", [table, name])["ok"]
            for name in ("SELECT", "INSERT", "UPDATE", "DELETE")}


def updatable_columns(table):
    """The columns the API role may UPDATE, whether through a table grant or a column grant."""
    return {row["attname"] for row in all_rows(
        """SELECT a.attname FROM pg_attribute a
           WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
             AND has_column_privilege(current_user, a.attrelid, a.attnum, 'UPDATE')""", [table])}


def category(r, code="GST5"):
    set_ctx(r.tenant_id, r.owner_id)
    return one("SELECT id FROM tax_category WHERE tenant_id = %s AND code = %s", [r.tenant_id, code])["id"]


def profile_row(r, registration_type="REGULAR", **overrides):
    """The outlet's legal profile, written by SQL: a Bengaluru restaurant unless overridden."""
    set_ctx(r.tenant_id, r.owner_id)
    row = {"outlet_id": r.outlet_id, "tenant_id": r.tenant_id, "registration_type": registration_type,
           "legal_name": "Smoke Foods Private Limited", "trade_name": "Smoke Kitchen",
           "gstin": None if registration_type == "UNREGISTERED" else GSTIN, "pan": "ABCDE1234F",
           "fssai_number": FSSAI, "address_line1": "12 MG Road", "city": "Bengaluru", "state_code": "29",
           "pincode": "560001", "updated_by_id": r.owner_id, **overrides}
    insert("outlet_legal_profile", row, returning="outlet_id")


def enable_billing(r, registration_type="REGULAR", profile=None, **settings):
    """Put the outlet in DINEBRIDGE mode: a legal profile, GST5 as the default category, and any
    outlet_billing_settings columns given as keyword arguments."""
    profile_row(r, registration_type, **(profile or {}))
    values = {"billing_mode": "DINEBRIDGE", "default_tax_category_id": category(r), **settings}
    assignments = ", ".join(f"{column} = %s" for column in values)
    execute(f"UPDATE outlet_billing_settings SET {assignments} WHERE outlet_id = %s", [*values.values(), r.outlet_id])


def served_visit(r, qr_raw=None, key="bill-order"):
    """A visit ready to be billed: one order of 2 x Biryani at 299.00, every unit served, the
    visit in CHECKOUT. Returns the order as the guest API returned it (id, visit_id, lines)."""
    order = scan_and_order(Client(), r, key=key, qr_raw=qr_raw)
    set_ctx(r.tenant_id, r.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], r.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], r.owner_id)
    return order
