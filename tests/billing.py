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
    set_ctx(r.tenant_id, r.owner_id)
    if one("SELECT 1 FROM outlet_legal_profile WHERE outlet_id = %s", [r.outlet_id]):
        updates = {"registration_type": registration_type,
                   "gstin": None if registration_type == "UNREGISTERED" else GSTIN, **(profile or {})}
        assignments = ", ".join(f"{key} = %s" for key in updates)
        execute(f"UPDATE outlet_legal_profile SET {assignments} WHERE outlet_id = %s", [*updates.values(), r.outlet_id])
    else:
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


# --- rows written by SQL alone, for the tests of the tables themselves --------------------------
# 2 x 299.00 at 5%, prices before tax: 598.00 + 14.95 + 14.95 = 627.90, rounded to 628.00.
BASE = {"gross_paise": 59800, "line_discount_paise": 0, "bill_discount_paise": 0, "net_paise": 59800,
        "service_charge_paise": 0, "taxable_paise": 59800, "cgst_paise": 1495, "sgst_paise": 1495,
        "utgst_paise": 0, "round_off_paise": 10, "total_paise": 62800}
# The same with a fixed discount of 18.00: 580.00 + 14.50 + 14.50 = 609.00.
DISCOUNTED = {"gross_paise": 59800, "line_discount_paise": 0, "bill_discount_paise": 1800, "net_paise": 58000,
              "service_charge_paise": 0, "taxable_paise": 58000, "cgst_paise": 1450, "sgst_paise": 1450,
              "utgst_paise": 0, "round_off_paise": 0, "total_paise": 60900}


def next_number(r, doc_kind="BILL", prefix="INV", fy=2026, issuer_key=GSTIN):
    """Take the next serial of a series by SQL. Returns (series_id, serial, formatted number)."""
    key = [r.outlet_id, doc_kind, fy, issuer_key, prefix]
    execute("""INSERT INTO invoice_series(tenant_id, outlet_id, doc_kind, fy_start_year, issuer_key, prefix)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT ON CONSTRAINT invoice_series_outlet_key DO NOTHING""",
            [r.tenant_id, *key])
    series = one("""UPDATE invoice_series SET next_serial = next_serial + 1
                    WHERE outlet_id = %s AND doc_kind = %s AND fy_start_year = %s AND issuer_key = %s AND prefix = %s
                    RETURNING id, next_serial - 1 AS serial""", key)
    return series["id"], series["serial"], f"{prefix}/{fy % 100:02d}{(fy + 1) % 100:02d}/{series['serial']:06d}"


def raw_bill(r, visit_id, discount=False, **overrides):
    """A consistent ISSUED bill for the visit of served_visit(), written by SQL alone: one line,
    one tax group, and with discount=True one bill discount. Returns the bill ID.
    Never use it in a test that commits: its content_hash is not a real one."""
    from psycopg.types.json import Jsonb
    set_ctx(r.tenant_id, r.owner_id)
    scope = {"tenant_id": r.tenant_id, "outlet_id": r.outlet_id}
    line = one("""SELECT ol.id FROM order_line ol JOIN orders o ON o.id = ol.order_id
                  WHERE o.visit_id = %s AND ol.quantity > ol.cancelled_qty""", [visit_id])
    figures = DISCOUNTED if discount else BASE
    adjustment = None
    if discount:
        adjustment = insert("visit_adjustment", {
            **scope, "visit_id": visit_id, "kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 1800,
            "reason": "Regular guest", "created_by_id": r.owner_id}, returning="id, created_at")
    earlier = one("""SELECT count(*) AS n, (SELECT id FROM bill WHERE visit_id = %s
                                           ORDER BY sequence_in_visit DESC LIMIT 1) AS last
                     FROM bill WHERE visit_id = %s""", [visit_id, visit_id])
    series_id, serial, number = next_number(r)
    moment = one("SELECT now() AS at, outlet_business_date(%s, now()) AS day", [r.outlet_id])
    bill_id = insert("bill", {
        **scope, "visit_id": visit_id, "sequence_in_visit": earlier["n"] + 1, "replaces_bill_id": earlier["last"],
        "table_label": "T1", "document_type": "TAX_INVOICE", "series_id": series_id, "serial_no": serial,
        "invoice_number": number, "fy_start_year": 2026, "issuer_key": GSTIN, "issued_at": moment["at"],
        "issued_by_id": r.owner_id, "business_date": moment["day"], "seller_registration_type": "REGULAR",
        "seller_legal_name": "Smoke Foods Private Limited", "seller_trade_name": "Smoke Kitchen",
        "seller_gstin": GSTIN, "seller_fssai_number": FSSAI, "seller_state_code": "29", "uses_utgst": False,
        "seller_snapshot": Jsonb({}), "prices_include_tax": False, "round_to_rupee": True, "calc_version": 1,
        "template_version": 1, **figures, "content_hash": b"\x00" * 32, **overrides})["id"]
    insert("bill_line", {
        **scope, "bill_id": bill_id, "line_no": 1, "order_line_id": line["id"], "item_name": "Biryani",
        "variant_name": "Regular", "tax_category_id": category(r), "hsn_sac": "996331", "tax_rate_bp": 500,
        "unit_price_paise": 29900, "quantity": 2, "gross_paise": 59800, "line_discount_paise": 0,
        "bill_discount_share_paise": figures["bill_discount_paise"], "net_paise": figures["net_paise"]})
    insert("bill_tax_group", {
        **scope, "bill_id": bill_id, "rate_bp": 500, "hsn_sac": "996331", "base_paise": figures["taxable_paise"],
        "service_charge_share_paise": 0, "taxable_paise": figures["taxable_paise"],
        "cgst_paise": figures["cgst_paise"], "sgst_paise": figures["sgst_paise"], "utgst_paise": 0},
        returning="bill_id")
    if discount:
        insert("bill_adjustment", {
            **scope, "bill_id": bill_id, "kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 1800,
            "amount_paise": 1800, "reason": "Regular guest", "granted_by_id": r.owner_id,
            "granted_at": adjustment["created_at"], "visit_adjustment_id": adjustment["id"]})
    return bill_id


def raw_payment(r, bill_id, amount_paise, key="raw-payment-1", tender_no=1, **columns):
    set_ctx(r.tenant_id, r.owner_id)
    return insert("payment", {
        "tenant_id": r.tenant_id, "outlet_id": r.outlet_id, "bill_id": bill_id, "method": "CASH",
        "amount_paise": amount_paise, "received_by_id": r.owner_id,
        "business_date": one("SELECT outlet_business_date(%s, now()) AS day", [r.outlet_id])["day"],
        "idempotency_key": key, "tender_no": tender_no, **columns})["id"]


def raw_settled_bill(r, visit_id):
    """Every billing table gets a row, by SQL alone: a discounted bill, paid in cash with a tip,
    the visit closed, then a full credit note with its refund, and a share link. Returns the bill ID."""
    bill_id = raw_bill(r, visit_id, discount=True)
    scope = {"tenant_id": r.tenant_id, "outlet_id": r.outlet_id}
    day = one("SELECT outlet_business_date(%s, now()) AS day", [r.outlet_id])["day"]
    payment_id = raw_payment(r, bill_id, DISCOUNTED["total_paise"])
    tip_id = insert("tip", {**scope, "bill_id": bill_id, "amount_paise": 5000, "method": "CASH",
                            "payment_id": payment_id, "recorded_by_id": r.owner_id, "business_date": day,
                            "idempotency_key": "raw-tip-1"})["id"]
    insert("tip_share", {**scope, "tip_id": tip_id, "staff_user_id": r.owner_id, "amount_paise": 5000,
                         "basis": "SERVED_UNITS"}, returning="tip_id")
    execute("UPDATE bill SET status = 'PAID', paid_at = now() WHERE id = %s", [bill_id])
    execute("UPDATE dining_visit SET status = 'CLOSED', closed_at = now(), revision = revision + 1 WHERE id = %s",
            [visit_id])
    series_id, serial, number = next_number(r, doc_kind="CREDIT_NOTE", prefix="CRN")
    note_id = insert("credit_note", {
        **scope, "bill_id": bill_id, "series_id": series_id, "serial_no": serial, "credit_note_number": number,
        "fy_start_year": 2026, "issuer_key": GSTIN, "business_date": day, "issued_by_id": r.owner_id,
        "reason": "Guest was charged twice",
        **{name: DISCOUNTED[name] for name in ("taxable_paise", "cgst_paise", "sgst_paise", "utgst_paise",
                                               "round_off_paise", "total_paise")}})["id"]
    raw_payment(r, bill_id, -DISCOUNTED["total_paise"], key="raw-refund-1", credit_note_id=note_id,
                reason="Guest was charged twice")
    execute("""INSERT INTO bill_share_link(tenant_id, outlet_id, bill_id, token_hash, created_by_id, expires_at)
               VALUES (%s, %s, %s, sha256(%s::bytea), %s, now() + interval '30 days')""",
            [r.tenant_id, r.outlet_id, bill_id, f"raw-share-{bill_id}".encode(), r.owner_id])
    return bill_id


def flush_constraints():
    """Run the deferred constraint triggers now, as a commit would. Raises if one fails."""
    execute("SET CONSTRAINTS ALL IMMEDIATE")
    execute("SET CONSTRAINTS ALL DEFERRED")


def violations(bill_id):
    """The names of the consistency checks a bill fails."""
    return {row["check_name"] for row in all_rows("SELECT check_name FROM billing_violations(%s)", [bill_id])}


# --- through the services (from Task 8 on) -----------------------------------------------------

def issue(r, visit_id, **buyer):
    """Issue the visit's bill at whatever the preview says, as the owner. Returns the bill ID."""
    from api.billing import service
    set_ctx(r.tenant_id, r.owner_id)
    total = service.visit_bill(visit_id)["preview"]["total_paise"]
    return service.issue(visit_id, r.owner_id, total, buyer or None)[0]


def billed_visit(r, qr_raw=None, key="bill-order"):
    """served_visit() and its issued bill. Returns (order, bill_id)."""
    order = served_visit(r, qr_raw=qr_raw, key=key)
    return order, issue(r, order["visit_id"])


def dish(r, name, price_paise):
    """A new dish on the outlet's menu. Returns its offering ID."""
    item = one("""INSERT INTO menu_item(tenant_id, brand_id, category_id, name) VALUES (%s, %s, %s, %s) RETURNING id""",
               [r.tenant_id, r.brand_id, r.category_id, name])["id"]
    variant = one("""INSERT INTO item_variant(tenant_id, brand_id, item_id, name)
                     VALUES (%s, %s, %s, 'Regular') RETURNING id""", [r.tenant_id, r.brand_id, item])["id"]
    return one("""INSERT INTO outlet_offering(tenant_id, brand_id, outlet_id, variant_id, price_paise,
                                              estimate_max_minutes)
                  VALUES (%s, %s, %s, %s, %s, 30) RETURNING id""",
               [r.tenant_id, r.brand_id, r.outlet_id, variant, price_paise])["id"]


def table_of(r, dishes, key="dishes-order"):
    """A visit ready to be billed whose one order has a line per dish: [(name, quantity, price_paise)].
    Every unit is served and the visit is in CHECKOUT. Returns {dish name: order line ID}, with the
    visit under "visit_id"."""
    from tests.factory import post, scan
    set_ctx(r.tenant_id, r.owner_id)
    lines = []
    for name, quantity, price_paise in dishes:
        lines.append({"offering_id": str(dish(r, name, price_paise)), "quantity": quantity, "expected_version": 1,
                      "expected_price_paise": price_paise, "option_ids": [], "notes": ""})
    guest = Client()
    placed = post(guest, "/api/v1/orders", {"lines": lines}, scan(guest, r), HTTP_IDEMPOTENCY_KEY=key)
    assert placed.status_code == 201, placed.content
    order = placed.json()
    set_ctx(r.tenant_id, r.owner_id)
    found = {"visit_id": order["visit_id"]}
    for line in all_rows("SELECT id, item_name_snapshot AS name, quantity FROM order_line WHERE order_id = %s", [order["id"]]):
        for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
            staff.progress_line(line["id"], r.owner_id, state, line["quantity"], revision, "")
        found[line["name"]] = str(line["id"])
    staff.start_checkout(order["visit_id"], r.owner_id)
    return found


def pay(r, bill_id, amount=None, method="CASH", key=None):
    """Record one tender as the owner: the whole amount due unless amount is given."""
    import uuid

    from api.billing import service
    from api.billing.payments import PaymentService
    set_ctx(r.tenant_id, r.owner_id)
    due = one("SELECT total_paise FROM bill WHERE id = %s", [bill_id])["total_paise"] - service.paid_paise(bill_id)
    PaymentService.record(bill_id, [{"method": method, "amount_paise": amount or due, "reference": ""}], None,
                          r.owner_id, key or f"pay-{uuid.uuid4().hex}")
