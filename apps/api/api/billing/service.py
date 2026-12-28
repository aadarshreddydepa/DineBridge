"""The bill of a visit.

While a visit is open there is no bill row: the preview is computed on every request from the
order lines, the visit's adjustments, the outlet's settings and its legal profile. Issuing writes
the bill once, complete, in one transaction; after that only its state moves (ISSUED -> PAID or
VOID), and everything a screen or a PDF shows of it is read back from its own rows.

Lock order of every billing transaction: the dining_table row, the dining_visit row
(staff.locked_visit), order_line and service_request rows, the bill row, the invoice_series row,
and the outlet's event mutex last (services.emit).
"""
import uuid
from dataclasses import asdict, dataclass

from django.db import transaction
from psycopg.types.json import Jsonb

from api.billing import document, guard, integrity, numbering, tax
from api.catalog import _asset_url
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.policy import MANAGERS
from api.services import audit, emit
from api.staff import locked_visit

TEMPLATE_VERSION = 2   # the version of templates/billing/ a bill issued now is printed with

DOCUMENT_TYPE = {"REGULAR": "TAX_INVOICE", "COMPOSITION": "BILL_OF_SUPPLY", "UNREGISTERED": "BILL"}
# Rule 46: the buyer's name and address are needed where the value of the supply is Rs 50,000 or more.
BUYER_DETAILS_FROM_PAISE = 5_000_000
LINE_KINDS = ("LINE_DISCOUNT", "COMPLIMENTARY")
LINE_KEYS = ("line_no", "order_line_id", "item_name", "variant_name", "modifiers_text", "hsn_sac", "tax_rate_bp",
             "unit_price_paise", "quantity", "complimentary_qty", "gross_paise", "line_discount_paise",
             "bill_discount_share_paise", "net_paise")
GROUP_KEYS = ("rate_bp", "hsn_sac", "base_paise", "service_charge_share_paise", "taxable_paise", "cgst_paise",
              "sgst_paise", "utgst_paise")
ADJUSTMENT_KEYS = ("kind", "method", "value_bp", "value_paise", "units")
SNAPSHOT_KEYS = ("state_name", "address_line1", "address_line2", "city", "pincode", "phone", "email", "pan",
                 "certificates", "bill_header", "bill_footer", "bill_words")
SCREEN_SETTINGS = ("service_charge_enabled", "service_charge_bp", "tip_enabled", "cashier_discount_limit_bp",
                   "default_bill_template")


# --- what a bill is computed from --------------------------------------------------------------

# The logo a bill prints: the profile's own, else the outlet's, else the brand's.
LOGO_KEY = """(SELECT coalesce(own.storage_key, logo.storage_key)
    FROM outlet o JOIN brand b ON b.id = o.brand_id
    LEFT JOIN outlet_brand_override obo ON obo.outlet_id = o.id
    LEFT JOIN media_asset own ON own.id = {own} AND own.status = 'READY'
    LEFT JOIN media_asset logo ON logo.id = coalesce(obo.logo_asset_id, b.logo_asset_id) AND logo.status = 'READY'
    WHERE o.id = {outlet})"""


def seller_of(outlet_id):
    """The outlet's legal profile as the seller of a bill, with the state's name, whether it charges
    UTGST, and the storage key of the logo a bill prints. None while the outlet has no profile."""
    return one(
        f"""SELECT p.*, s.name AS state_name, s.uses_utgst,
                   {LOGO_KEY.format(own='p.bill_logo_asset_id', outlet='p.outlet_id')} AS logo_key
            FROM outlet_legal_profile p JOIN gst_state s ON s.code = p.state_code WHERE p.outlet_id = %s""", [outlet_id])


def _seller_columns(seller):
    """What a bill's own row says about its seller."""
    return {"document_type": DOCUMENT_TYPE[seller["registration_type"]],
            "seller_registration_type": seller["registration_type"], "seller_legal_name": seller["legal_name"],
            "seller_trade_name": seller["trade_name"], "seller_gstin": seller["gstin"],
            "seller_fssai_number": seller["fssai_number"], "seller_state_code": seller["state_code"],
            "uses_utgst": seller["uses_utgst"]}


def order_lines(visit_id, default_category_id):
    """Every order line of the visit in the order a bill lists them. Only legacy lines need
    the live category fallback."""
    return all_rows(
        """SELECT ol.id, ol.item_name_snapshot AS item_name, ol.variant_name_snapshot AS variant_name,
                  ol.base_unit_paise + ol.modifier_unit_paise AS unit_price_paise,
                  ol.quantity - ol.cancelled_qty AS quantity,
                  ol.queued_qty + ol.preparing_qty + ol.ready_qty AS outstanding,
                  coalesce(ol.tax_category_id_snapshot, mi.tax_category_id, %s) AS tax_category_id,
                  coalesce((SELECT string_agg(lm.option_name_snapshot, ', ' ORDER BY lm.id)
                            FROM line_modifier lm WHERE lm.line_id = ol.id), '') AS modifiers_text
           FROM order_line ol JOIN orders o ON o.id = ol.order_id
           JOIN outlet_offering oo ON oo.id = ol.offering_id
           JOIN item_variant iv ON iv.id = oo.variant_id
           JOIN menu_item mi ON mi.id = iv.item_id
           WHERE o.visit_id = %s
           ORDER BY o.placed_at, o.id, ol.created_at, ol.id""", [default_category_id, visit_id])


def active_adjustments(visit_id):
    return all_rows(
        """SELECT a.id, a.kind, a.order_line_id, a.method, a.value_bp, a.value_paise, a.units, a.reason,
                  a.created_by_id, u.full_name AS created_by_name, a.created_at
           FROM visit_adjustment a LEFT JOIN staff_user u ON u.id = a.created_by_id
           WHERE a.visit_id = %s AND a.removed_at IS NULL ORDER BY a.created_at, a.id""", [visit_id])


@dataclass
class Draft:
    """A visit's bill as it would be issued now."""
    settings: dict
    seller: dict | None
    lines: list          # the order lines with billable units, numbered, each with its rate and HSN/SAC
    adjustments: list    # the visit's active adjustments
    outstanding: int     # units still queued, being prepared or ready
    blockers: list       # what stops an issue
    figures: tax.BillFigures | None


def draft_of(visit, settings=None):
    """visit: a dining_visit row. settings: the outlet_billing_settings row if the caller holds it."""
    settings = settings or one("SELECT * FROM outlet_billing_settings WHERE outlet_id = %s", [visit["outlet_id"]])
    seller = seller_of(visit["outlet_id"])
    rows = order_lines(visit["id"], settings["default_tax_category_id"])
    lines = [row for row in rows if row["quantity"] > 0]
    outstanding = sum(row["outstanding"] for row in rows)
    adjustments = active_adjustments(visit["id"])
    untaxed = any(row["tax_category_id"] is None for row in lines)
    blockers = [code for code, applies in (
        ("BILLING_MODE_EXTERNAL", settings["billing_mode"] != "DINEBRIDGE"),
        ("LEGAL_PROFILE_MISSING", seller is None),
        ("TAX_SETTINGS_MISSING", untaxed),
        ("VISIT_NOT_IN_CHECKOUT", visit["status"] != "CHECKOUT"),
        ("OUTSTANDING_UNITS", outstanding > 0),
        ("NO_BILLABLE_UNITS", not lines)) if applies]
    figures = None
    if seller and lines and not untaxed:
        categories = {row["id"]: row for row in all_rows(
            "SELECT id, rate_bp, hsn_sac FROM tax_category WHERE tenant_id = %s", [visit["tenant_id"]])}
        for number, row in enumerate(lines, start=1):
            category = categories[row["tax_category_id"]]
            row.update(line_no=number, rate_bp=category["rate_bp"], hsn_sac=category["hsn_sac"])
        figures = tax.compute(
            [tax.Line(row["line_no"], row["id"], row["unit_price_paise"], row["quantity"], row["rate_bp"],
                      row["hsn_sac"]) for row in lines],
            [tax.Adjustment(row["kind"], row["order_line_id"], row["method"], row["value_bp"], row["value_paise"],
                            row["units"], row["id"]) for row in adjustments],
            tax.Settings(settings["prices_include_tax"], settings["round_to_rupee"]),
            tax.Seller(seller["registration_type"], seller["uses_utgst"]))
    return Draft(settings, seller, lines, adjustments, outstanding, blockers, figures)


def figures_json(draft):
    """A preview in the shape of a bill's figures (the `Figures` type of docs/api.md)."""
    figures, rows = draft.figures, {row["id"]: row for row in draft.lines}
    return {
        "document_type": DOCUMENT_TYPE[draft.seller["registration_type"]],
        "prices_include_tax": figures.prices_include_tax, "round_to_rupee": figures.round_to_rupee,
        "uses_utgst": draft.seller["uses_utgst"],
        "lines": [{"line_no": line.line_no, "order_line_id": line.key, "item_name": rows[line.key]["item_name"],
                   "variant_name": rows[line.key]["variant_name"], "modifiers_text": rows[line.key]["modifiers_text"],
                   "hsn_sac": line.hsn_sac, "tax_rate_bp": line.tax_rate_bp, "unit_price_paise": line.unit_price_paise,
                   "quantity": line.quantity, "complimentary_qty": line.complimentary_qty,
                   "gross_paise": line.gross_paise, "line_discount_paise": line.line_discount_paise,
                   "bill_discount_share_paise": line.bill_discount_share_paise, "net_paise": line.net_paise}
                  for line in figures.lines],
        "tax_groups": [asdict(group) for group in figures.groups],
        "adjustments": [{"kind": entry.adjustment.kind, "order_line_id": entry.adjustment.line_key,
                         "method": entry.adjustment.method, "value_bp": entry.adjustment.value_bp,
                         "value_paise": entry.adjustment.value_paise, "units": entry.adjustment.units,
                         "amount_paise": entry.amount_paise} for entry in figures.adjustments],
        **{name: getattr(figures, name) for name in integrity.MONEY}}


SAMPLE_DISHES = (("Paneer Tikka", 2, 28900), ("Butter Naan", 3, 6000), ("Sweet Lassi", 1, 12200))


def sample_bill(outlet_id, profile, cashier):
    """A made-up paid bill in the shape load_bill returns, for an owner to see on paper what a
    profile prints. profile: what config.checked_profile returns. Nothing is stored, no number is
    used, and SAMPLE stands where the number goes."""
    settings = one("""SELECT s.prices_include_tax, s.round_to_rupee, coalesce(c.rate_bp, 500) AS rate_bp,
                             coalesce(c.hsn_sac, '996331') AS hsn_sac, o.timezone
                      FROM outlet_billing_settings s JOIN outlet o ON o.id = s.outlet_id
                      LEFT JOIN tax_category c ON c.id = s.default_tax_category_id WHERE s.outlet_id = %s""", [outlet_id])
    seller = {**profile, **one(f"""SELECT name AS state_name, uses_utgst, {LOGO_KEY.format(own='%s', outlet='%s')} AS logo_key
                                   FROM gst_state WHERE code = %s""",
                               [profile["bill_logo_asset_id"], outlet_id, profile["state_code"]])}
    figures = tax.compute(
        [tax.Line(number, number, price, quantity, settings["rate_bp"], settings["hsn_sac"])
         for number, (_, quantity, price) in enumerate(SAMPLE_DISHES, start=1)], [],
        tax.Settings(settings["prices_include_tax"], settings["round_to_rupee"]),
        tax.Seller(seller["registration_type"], seller["uses_utgst"]))
    now = clock()
    return {
        "bill": {**_seller_columns(seller), "status": "PAID", "invoice_number": "SAMPLE", "table_label": "T4",
                 "issued_at": now, "paid_at": now, "buyer_name": None, "buyer_gstin": None, "buyer_address": None,
                 "prices_include_tax": figures.prices_include_tax, "template_version": TEMPLATE_VERSION,
                 "seller_snapshot": {**{key: seller[key] for key in SNAPSHOT_KEYS}, "logo_key": seller["logo_key"]},
                 **{name: getattr(figures, name) for name in integrity.MONEY}},
        "lines": [{**asdict(line), "item_name": dish[0], "variant_name": "Regular", "modifiers_text": ""}
                  for line, dish in zip(figures.lines, SAMPLE_DISHES)],
        "groups": [asdict(group) for group in figures.groups], "adjustments": [],
        "payments": [{"id": 1, "method": "CASH", "amount_paise": figures.total_paise, "reference": "",
                      "reverses_payment_id": None, "credit_note_id": None}],
        "credit_note": None, "replaces_invoice_number": None, "timezone": settings["timezone"],
        "issued_by_name": (cashier.split() or [""])[0][:40]}


# --- reading a stored bill ---------------------------------------------------------------------

def load_bill(bill_id):
    """A bill with everything a screen, the PDF or the integrity check needs, as plain rows.
    Nothing here reads a current setting: every value comes from the bill's own rows. None if
    the bill does not exist (or is another tenant's)."""
    bill = one("SELECT * FROM bill WHERE id = %s", [bill_id])
    if not bill:
        return None
    replaced = one("SELECT invoice_number FROM bill WHERE id = %s", [bill["replaces_bill_id"]]) if bill["replaces_bill_id"] else None
    return {
        "bill": bill,
        "lines": all_rows("SELECT * FROM bill_line WHERE bill_id = %s ORDER BY line_no", [bill_id]),
        "groups": all_rows("SELECT * FROM bill_tax_group WHERE bill_id = %s ORDER BY rate_bp, hsn_sac", [bill_id]),
        "adjustments": all_rows("SELECT * FROM bill_adjustment WHERE bill_id = %s ORDER BY granted_at, id", [bill_id]),
        "payments": all_rows("SELECT * FROM payment WHERE bill_id = %s ORDER BY received_at, tender_no, id", [bill_id]),
        "credit_note": one("SELECT * FROM credit_note WHERE bill_id = %s", [bill_id]),
        "replaces_invoice_number": replaced["invoice_number"] if replaced else None,
        # Both frozen at issue: the printed time of an old bill never moves, and a guest's copy can
        # name the cashier without reading staff accounts.
        "timezone": bill["seller_snapshot"].get("timezone") or "Asia/Kolkata",
        "issued_by_name": bill["seller_snapshot"].get("cashier_name"),
    }


def paid_paise(bill_id):
    """What has been received for a bill, net of reversals and refunds."""
    return one("SELECT coalesce(sum(amount_paise), 0)::bigint AS paid FROM payment WHERE bill_id = %s", [bill_id])["paid"]


def bill_json(loaded, staff=False):
    """A stored bill as the `Bill` type of docs/api.md. staff=False leaves out what a guest must not
    read: why a bill was voided or credited."""
    bill, snapshot, note = loaded["bill"], loaded["bill"]["seller_snapshot"], loaded["credit_note"]
    order_line_of = {row["id"]: row["order_line_id"] for row in loaded["lines"]}
    reversed_ids = {row["reverses_payment_id"] for row in loaded["payments"]}
    paid = sum(row["amount_paise"] for row in loaded["payments"])
    body = {
        "id": bill["id"], "visit_id": bill["visit_id"], "status": bill["status"],
        "invoice_number": bill["invoice_number"], "sequence_in_visit": bill["sequence_in_visit"],
        "replaces_invoice_number": loaded["replaces_invoice_number"], "table_label": bill["table_label"],
        "issued_at": bill["issued_at"], "timezone": loaded["timezone"], "business_date": bill["business_date"],
        "document_type": bill["document_type"], "prices_include_tax": bill["prices_include_tax"],
        "round_to_rupee": bill["round_to_rupee"], "uses_utgst": bill["uses_utgst"],
        "lines": [{key: row[key] for key in LINE_KEYS} for row in loaded["lines"]],
        "tax_groups": [{key: row[key] for key in GROUP_KEYS} for row in loaded["groups"]],
        "adjustments": [{**{key: row[key] for key in ADJUSTMENT_KEYS}, "order_line_id": order_line_of.get(row["bill_line_id"]),
                         "amount_paise": row["amount_paise"]} for row in loaded["adjustments"]],
        **{name: bill[name] for name in integrity.MONEY}, "total_words": document.amount_in_words(bill["total_paise"]),
        "seller": {"registration_type": bill["seller_registration_type"], "legal_name": bill["seller_legal_name"],
                   "trade_name": bill["seller_trade_name"], "gstin": bill["seller_gstin"],
                   "fssai_number": bill["seller_fssai_number"], "state_code": bill["seller_state_code"],
                   **{key: snapshot.get(key) for key in SNAPSHOT_KEYS},
                   "logo_url": _asset_url(snapshot.get("logo_key"))},
        "buyer": {"name": bill["buyer_name"], "gstin": bill["buyer_gstin"], "address": bill["buyer_address"]},
        "paid_paise": paid, "due_paise": bill["total_paise"] - paid if bill["status"] == "ISSUED" else 0,
        "paid_at": bill["paid_at"], "voided_at": bill["voided_at"],
        "payments": [{"id": row["id"], "method": row["method"], "amount_paise": row["amount_paise"],
                      "reference": row["reference"], "received_at": row["received_at"],
                      "reverses_payment_id": row["reverses_payment_id"], "credit_note_id": row["credit_note_id"],
                      "reversed": row["id"] in reversed_ids} for row in loaded["payments"]],
        "credit_note": note and {"id": note["id"], "credit_note_number": note["credit_note_number"],
                                 "issued_at": note["issued_at"], "total_paise": note["total_paise"]},
    }
    if staff:
        body["void_reason"] = bill["void_reason"]
        if note:
            body["credit_note"]["reason"] = note["reason"]
    return body


def tips_json(bill_id):
    """The tips recorded against a bill, each with who shares it. Staff only: guests never see tips."""
    tips = all_rows("""SELECT t.id, t.amount_paise, t.method, t.recorded_at, t.reverses_tip_id,
                              EXISTS (SELECT 1 FROM tip r WHERE r.reverses_tip_id = t.id) AS reversed
                       FROM tip t WHERE t.bill_id = %s ORDER BY t.recorded_at, t.id""", [bill_id])
    shares = all_rows("""SELECT s.tip_id, s.staff_user_id, u.full_name, s.amount_paise, s.basis
                         FROM tip_share s JOIN tip t ON t.id = s.tip_id
                         LEFT JOIN staff_user u ON u.id = s.staff_user_id
                         WHERE t.bill_id = %s ORDER BY s.amount_paise DESC, s.staff_user_id""", [bill_id])
    for tip in tips:
        tip["shares"] = [{key: share[key] for key in ("staff_user_id", "full_name", "amount_paise", "basis")}
                         for share in shares if share["tip_id"] == tip["id"]]
    return tips


def bill_detail(bill_id):
    """What every staff route that acts on a bill answers with (the `BillDetail` type)."""
    loaded = load_bill(bill_id)
    if not loaded:
        raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
    visit = one("SELECT status FROM dining_visit WHERE id = %s", [loaded["bill"]["visit_id"]])
    return {"bill": bill_json(loaded, staff=True), "tips": tips_json(bill_id), "visit_closed": visit["status"] == "CLOSED"}


def served_by(visit_id):
    """Who served this visit's food and how many units each, in the order of their first "Served".
    Moves that were undone do not count. This is what a tip is shared by."""
    return all_rows(
        """SELECT e.actor_id AS user_id, u.full_name, sum(e.quantity)::integer AS units
           FROM line_progress_event e
           JOIN order_line ol ON ol.id = e.line_id JOIN orders o ON o.id = ol.order_id
           LEFT JOIN staff_user u ON u.id = e.actor_id
           WHERE o.visit_id = %s AND e.to_state = 'SERVED' AND e.reverses_id IS NULL
             AND NOT EXISTS (SELECT 1 FROM line_progress_event undo WHERE undo.reverses_id = e.id)
           GROUP BY e.actor_id, u.full_name ORDER BY min(e.id)""", [visit_id])


def outlet_staff(tenant_id, outlet_id):
    """The active members of an outlet: the people a tip can be given to by name."""
    return all_rows(
        """SELECT DISTINCT u.id AS user_id, u.full_name FROM staff_membership m JOIN staff_user u ON u.id = m.user_id
           WHERE m.tenant_id = %s AND m.active AND u.is_active AND (m.outlet_id IS NULL OR m.outlet_id = %s)
           ORDER BY u.full_name, u.id""", [tenant_id, outlet_id])


def visit_bill(visit_id):
    """Everything the staff visit panel shows about a visit's bill (the `VisitBill` type)."""
    visit = one("""SELECT dv.id, dv.tenant_id, dv.outlet_id, dv.status, dt.label AS table_label
                   FROM dining_visit dv JOIN dining_table dt ON dt.id = dv.table_id WHERE dv.id = %s""", [visit_id])
    if not visit:
        raise DomainError("VISIT_NOT_FOUND", "Visit not found.", 404)
    draft = draft_of(visit)
    current = guard.bill_in_force(visit_id)
    estimating = current is None and visit["status"] in ("OPEN", "CHECKOUT")
    bill = bill_json(load_bill(current["id"]), staff=True) if current else None
    return {
        "visit_id": visit_id, "visit_status": visit["status"], "table_label": visit["table_label"],
        "mode": draft.settings["billing_mode"],
        "preview": figures_json(draft) if estimating and draft.figures else None,
        "bill": bill,
        "adjustments": draft.adjustments,
        "payments": bill["payments"] if bill else [],
        "online_pending_paise": one("""SELECT coalesce(sum(amount_paise), 0)::bigint AS amount FROM payment_attempt
                         WHERE bill_id = %s AND status IN ('CREATED','PENDING') AND expires_at > now()""",
                          [current["id"]])["amount"] if bill and bill["status"] == "ISSUED" else 0,
        "tips": tips_json(current["id"]) if current else [],
        "previous_bills": all_rows(
            """SELECT id, invoice_number, total_paise, issued_at, voided_at, void_reason FROM bill
               WHERE visit_id = %s AND status = 'VOID' ORDER BY sequence_in_visit""", [visit_id]),
        "blockers": draft.blockers if estimating else [],
        "buyer_details_required": bool(estimating and draft.figures
                                       and draft.figures.taxable_paise >= BUYER_DETAILS_FROM_PAISE),
        "settings": {key: draft.settings[key] for key in SCREEN_SETTINGS},
        "served_by": served_by(visit_id),
        "staff": outlet_staff(visit["tenant_id"], visit["outlet_id"]),
    }


# --- adjustments of an open visit --------------------------------------------------------------

def _changed(target, visit_id):
    emit(target["tenant_id"], target["outlet_id"], [("visit.adjustments_changed", {"visit_id": str(visit_id)})], visit_id)


def add_adjustment(visit_id, actor_id, roles, data):
    """Add a discount, complimentary units or the voluntary service charge to a visit.
    data: AdjustmentInput.validated_data. roles: the caller's roles at the outlet.

    Who may: a service charge, anyone at the till. A bill discount, managers; a cashier only as a
    percentage up to the outlet's cashier_discount_limit_bp. Line discounts and complimentary
    units, managers only."""
    kind, reason = data["kind"], (data.get("reason") or "").strip()
    manager = bool(roles & MANAGERS)
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        if visit["status"] not in ("OPEN", "CHECKOUT"):
            raise DomainError("INVALID_VISIT_STATE", "Only a table that is being served or billed can be adjusted.", 409)
        guard.require_no_bill(visit_id)
        settings = one("""SELECT service_charge_enabled, service_charge_bp, cashier_discount_limit_bp
                          FROM outlet_billing_settings WHERE outlet_id = %s""", [target["outlet_id"]])
        row = {"tenant_id": target["tenant_id"], "outlet_id": target["outlet_id"], "visit_id": visit_id, "kind": kind,
               "order_line_id": data.get("order_line_id") if kind in LINE_KINDS else None,
               "method": None, "value_bp": None, "value_paise": None, "units": None, "reason": reason,
               "created_by_id": actor_id}
        if kind == "SERVICE_CHARGE":
            if not settings["service_charge_enabled"]:
                raise DomainError("SERVICE_CHARGE_DISABLED", "This outlet does not use a service charge.", 409)
            # The outlet's rate, copied now: a later change of the setting does not reach this visit.
            row.update(method="PERCENT", value_bp=settings["service_charge_bp"])
        else:
            within_limit = (kind == "BILL_DISCOUNT" and data.get("method") == "PERCENT"
                            and data["value_bp"] <= settings["cashier_discount_limit_bp"])
            if not manager and not within_limit:
                raise DomainError("FORBIDDEN", "A manager must give this discount.", 403)
            if len(reason) < 3:
                raise DomainError("REASON_REQUIRED", "Say why, in a few words.", 422)
            if kind == "COMPLIMENTARY":
                row["units"] = data["units"]
            else:
                row["method"] = data["method"]
                row["value_bp" if data["method"] == "PERCENT" else "value_paise"] = (
                    data["value_bp"] if data["method"] == "PERCENT" else data["value_paise"])
        if kind in LINE_KINDS:
            line = one("""SELECT ol.quantity - ol.cancelled_qty AS billable FROM order_line ol
                          JOIN orders o ON o.id = ol.order_id WHERE ol.id = %s AND o.visit_id = %s""",
                       [row["order_line_id"], visit_id])
            if not line or line["billable"] < 1:
                raise DomainError("INVALID_LINE", "That dish is not on this table's bill.", 422)
            if kind == "COMPLIMENTARY" and row["units"] > line["billable"]:
                raise DomainError("INVALID_UNITS", f"Only {line['billable']} of this dish can be complimentary.", 422)
        if one("""SELECT id FROM visit_adjustment WHERE visit_id = %s AND kind = %s AND removed_at IS NULL
                  AND order_line_id IS NOT DISTINCT FROM %s::uuid""", [visit_id, kind, row["order_line_id"]]):
            raise DomainError("ADJUSTMENT_EXISTS", "That is already applied. Remove it first to change it.", 409)
        columns = ", ".join(row)
        saved = one(f"INSERT INTO visit_adjustment({columns}) VALUES ({', '.join(['%s'] * len(row))}) RETURNING id",
                    list(row.values()))
        audit(target["tenant_id"], target["outlet_id"], actor_id, "visit.adjustment_added", "visit_adjustment", saved["id"],
              reason=reason or None,
              after={"kind": kind, "order_line_id": str(row["order_line_id"]) if row["order_line_id"] else None,
                     "method": row["method"], "value_bp": row["value_bp"], "value_paise": row["value_paise"],
                     "units": row["units"]})
        _changed(target, visit_id)
    return saved["id"]


def remove_adjustment(adjustment_id, actor_id, roles):
    """Take an adjustment off a visit: a manager, or the person who added it. Returns the visit ID."""
    found = one("SELECT visit_id FROM visit_adjustment WHERE id = %s", [adjustment_id])
    if not found:
        raise DomainError("ADJUSTMENT_NOT_FOUND", "Adjustment not found.", 404)
    with transaction.atomic():
        target, table, visit = locked_visit(found["visit_id"])
        row = one("SELECT * FROM visit_adjustment WHERE id = %s FOR UPDATE", [adjustment_id])
        if row["removed_at"] is None:
            guard.require_no_bill(row["visit_id"])
            if not roles & MANAGERS and row["created_by_id"] != actor_id:
                raise DomainError("FORBIDDEN", "Only a manager or the person who added this can remove it.", 403)
            execute("UPDATE visit_adjustment SET removed_at = now(), removed_by_id = %s WHERE id = %s",
                    [actor_id, adjustment_id])
            audit(target["tenant_id"], target["outlet_id"], actor_id, "visit.adjustment_removed", "visit_adjustment",
                  adjustment_id, reason=row["reason"] or None,
                  before={"kind": row["kind"], "method": row["method"], "value_bp": row["value_bp"],
                          "value_paise": row["value_paise"], "units": row["units"]})
            _changed(target, row["visit_id"])
    return found["visit_id"]


# --- issuing -----------------------------------------------------------------------------------

def clock():
    """The current transaction's time. Its own function so that a test can issue "on 1 April"."""
    return one("SELECT now() AS at")["at"]


def _insert(table, row):
    """INSERT one row given as {column: value}. Table and column names are fixed in this file."""
    execute(f"INSERT INTO {table}({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})", list(row.values()))


def _resolve_requests(visit_id, actor_id, only_bill):
    """Resolve the visit's unresolved calls (only the "bill, please" ones at issue). Returns events."""
    rows = all_rows(
        f"""UPDATE service_request SET status = 'RESOLVED', resolved_at = now(), resolved_by_id = %s,
                                        resolved_by_payment = %s
            WHERE visit_id = %s AND status <> 'RESOLVED' {"AND kind = 'BILL'" if only_bill else ""} RETURNING id""",
        [actor_id, actor_id is None, visit_id])
    return [("service_request.resolved", {"request_id": str(row["id"])}) for row in rows]


def close_visit(target, table, visit, actor_id, action="visit.closed", after=None):
    """End a visit the way staff.complete_billing ends it: CLOSED, the table's next generation,
    every phone of this visit signed out. The caller holds the table and visit locks and appends
    the returned events."""
    execute("UPDATE dining_visit SET status = 'CLOSED', closed_at = now(), revision = revision + 1 WHERE id = %s",
            [visit["id"]])
    execute("UPDATE dining_table SET next_visit_number = next_visit_number + 1, updated_at = now() WHERE id = %s",
            [table["id"]])
    execute("""UPDATE browser_access SET revoked_at = now()
               WHERE table_id = %s AND expected_visit_number = %s AND revoked_at IS NULL""",
            [table["id"], visit["visit_number"]])
    audit(target["tenant_id"], target["outlet_id"], actor_id, action, "dining_visit", visit["id"], after=after)
    return [("visit.closed", {"visit_id": str(visit["id"])})]


def settle(target, table, visit, bill, actor_id):
    """ISSUED -> PAID, and the visit closes in the same transaction. Call when the payments reach
    the bill's total (payments.record), or at issue for a bill of zero. bill: at least id,
    invoice_number and total_paise. The caller holds the table, visit and bill locks and appends
    the returned events."""
    execute("UPDATE bill SET status = 'PAID', paid_at = now() WHERE id = %s", [bill["id"]])
    events = _resolve_requests(visit["id"], actor_id, only_bill=False)
    events.append(("bill.paid", {"bill_id": str(bill["id"]), "visit_id": str(visit["id"]),
                                 "total_paise": bill["total_paise"]}))
    return events + close_visit(target, table, visit, actor_id,
                                after={"bill_id": str(bill["id"]), "invoice_number": bill["invoice_number"]})


def issue(visit_id, actor_id, expected_total_paise, buyer=None):
    """Issue the visit's bill: compute it once more under the locks, take the next number, and write
    the bill with its lines, tax groups and adjustments. Returns (bill_id, created); a visit that
    already has an issued bill gets that bill back and nothing is written.

    expected_total_paise: the total of the preview the cashier confirmed. If the bill has changed
    since (an order line, an adjustment, a setting), the answer is 409 BILL_CHANGED with the new preview.
    buyer: optional {"name", "gstin", "address"}."""
    buyer = buyer or {}
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        current = guard.bill_in_force(visit_id)
        if current and current["status"] == "ISSUED":
            return current["id"], False
        if visit["status"] != "CHECKOUT":
            raise DomainError("INVALID_VISIT_STATE", "Start checkout before issuing the bill.", 409)
        # FOR SHARE: the owner's mode switch takes this row FOR UPDATE, so neither overtakes the other.
        settings = one("SELECT * FROM outlet_billing_settings WHERE outlet_id = %s FOR SHARE", [target["outlet_id"]])
        if settings["billing_mode"] != "DINEBRIDGE":
            raise DomainError("BILLING_MODE_EXTERNAL", "This outlet bills on its own system. Complete the external "
                              "bill instead.", 409)
        # No unit moves between the computation and the insert.
        all_rows("""SELECT ol.id FROM order_line ol JOIN orders o ON o.id = ol.order_id
                    WHERE o.visit_id = %s ORDER BY ol.id FOR UPDATE OF ol""", [visit_id])
        draft = draft_of(visit, settings)
        if draft.seller is None:
            raise DomainError("LEGAL_PROFILE_MISSING", "Complete the outlet's legal profile first.", 409)
        if draft.outstanding:
            raise DomainError("VISIT_NOT_READY", "Serve or cancel every unit before issuing the bill.", 409,
                              {"outstanding_units": draft.outstanding})
        if not draft.lines:
            raise DomainError("NO_BILLABLE_UNITS", "Nothing on this table can be billed. A manager can close it "
                              "without a bill.", 409)
        if draft.figures is None:
            raise DomainError("TAX_SETTINGS_MISSING", "Choose the outlet's default tax category in Settings.", 409)
        figures, seller = draft.figures, draft.seller
        if figures.total_paise != expected_total_paise:
            raise DomainError("BILL_CHANGED", "The bill has changed. Check the new total.", 409,
                              {"preview": figures_json(draft)})
        if settings["einvoice_applicable"] and buyer.get("gstin"):
            raise DomainError("EINVOICE_REQUIRED", "An invoice to a GST-registered buyer must come from your "
                              "e-invoicing system. Issue the bill without the buyer's GSTIN.", 409)
        if figures.taxable_paise >= BUYER_DETAILS_FROM_PAISE and not (buyer.get("name") and buyer.get("address")):
            raise DomainError("BUYER_DETAILS_REQUIRED", "A bill of ₹50,000 or more needs the buyer's name and address.", 422)

        events = _resolve_requests(visit_id, actor_id, only_bill=True)
        outlet = one("""SELECT o.timezone, dt.label FROM outlet o JOIN dining_table dt ON dt.outlet_id = o.id
                        WHERE dt.id = %s""", [table["id"]])
        issued_at = clock()
        fy = numbering.fy_start_year(issued_at, outlet["timezone"])
        issuer_key = seller["gstin"] or str(target["outlet_id"])
        series_id, serial, number = numbering.allocate(target["tenant_id"], target["outlet_id"], "BILL", fy,
                                                       issuer_key, settings["invoice_prefix"])
        earlier = one("""SELECT count(*) AS n, (SELECT id FROM bill WHERE visit_id = %s
                                                 ORDER BY sequence_in_visit DESC LIMIT 1) AS last
                         FROM bill WHERE visit_id = %s""", [visit_id, visit_id])
        cashier = one("SELECT full_name FROM staff_user WHERE id = %s", [actor_id])
        scope = {"tenant_id": target["tenant_id"], "outlet_id": target["outlet_id"]}
        bill_id = uuid.uuid4()
        snapshot = {
            **{key: seller[key] for key in SNAPSHOT_KEYS}, "logo_key": seller["logo_key"],
            "profile_version": seller["version"], "timezone": outlet["timezone"],
            # The first word of the cashier's name, for the footer of the document.
            "cashier_name": ((cashier["full_name"] if cashier else "").split() or [""])[0][:40]}
        bill = {
            "id": bill_id, **scope, "visit_id": visit_id, "sequence_in_visit": earlier["n"] + 1,
            "replaces_bill_id": earlier["last"], "table_label": outlet["label"],
            **_seller_columns(seller), "series_id": series_id, "serial_no": serial,
            "invoice_number": number, "fy_start_year": fy, "issuer_key": issuer_key, "issued_at": issued_at,
            "issued_by_id": actor_id,
            "business_date": one("SELECT outlet_business_date(%s, %s) AS day", [target["outlet_id"], issued_at])["day"],
            "seller_snapshot": Jsonb(snapshot),
            "buyer_name": buyer.get("name") or None, "buyer_gstin": buyer.get("gstin") or None,
            "buyer_address": buyer.get("address") or None,
            "prices_include_tax": figures.prices_include_tax, "round_to_rupee": figures.round_to_rupee,
            "calc_version": figures.calc_version, "template_version": TEMPLATE_VERSION,
            **{name: getattr(figures, name) for name in integrity.MONEY}}
        rows = {row["id"]: row for row in draft.lines}
        line_ids = {line.key: uuid.uuid4() for line in figures.lines}
        lines = [{
            "id": line_ids[line.key], **scope, "bill_id": bill_id, "line_no": line.line_no, "order_line_id": line.key,
            "item_name": rows[line.key]["item_name"], "variant_name": rows[line.key]["variant_name"],
            "modifiers_text": rows[line.key]["modifiers_text"], "tax_category_id": rows[line.key]["tax_category_id"],
            "hsn_sac": line.hsn_sac, "tax_rate_bp": line.tax_rate_bp, "unit_price_paise": line.unit_price_paise,
            "quantity": line.quantity, "complimentary_qty": line.complimentary_qty, "gross_paise": line.gross_paise,
            "line_discount_paise": line.line_discount_paise,
            "bill_discount_share_paise": line.bill_discount_share_paise, "net_paise": line.net_paise}
            for line in figures.lines]
        groups = [{"bill_id": bill_id, **scope, **asdict(group)} for group in figures.groups]
        granted = {row["id"]: row for row in draft.adjustments}
        adjustments = [{
            "id": uuid.uuid4(), **scope, "bill_id": bill_id, "kind": entry.adjustment.kind,
            "bill_line_id": line_ids.get(entry.adjustment.line_key), "method": entry.adjustment.method,
            "value_bp": entry.adjustment.value_bp, "value_paise": entry.adjustment.value_paise,
            "units": entry.adjustment.units, "amount_paise": entry.amount_paise,
            "reason": granted[entry.adjustment.ref]["reason"],
            "granted_by_id": granted[entry.adjustment.ref]["created_by_id"],
            "granted_at": granted[entry.adjustment.ref]["created_at"], "visit_adjustment_id": entry.adjustment.ref}
            for entry in figures.adjustments]
        bill["content_hash"] = integrity.content_hash(bill, lines, groups, adjustments)
        _insert("bill", bill)
        for table_name, written in (("bill_line", lines), ("bill_tax_group", groups), ("bill_adjustment", adjustments)):
            for row in written:
                _insert(table_name, row)
        # Read it back: what was stored must hash and recompute to what was meant, or nothing is issued.
        wrong = integrity.problems(load_bill(bill_id))
        if wrong:
            raise RuntimeError(f"bill {bill_id} failed its own integrity check: {'; '.join(wrong)}")
        audit(target["tenant_id"], target["outlet_id"], actor_id, "bill.issued", "bill", bill_id,
              after={"invoice_number": number, "total_paise": figures.total_paise,
                     "sequence_in_visit": bill["sequence_in_visit"]})
        events.append(("bill.issued", {"bill_id": str(bill_id), "visit_id": str(visit_id), "invoice_number": number,
                                       "total_paise": figures.total_paise,
                                       "sequence_in_visit": bill["sequence_in_visit"]}))
        if figures.total_paise == 0:
            # Nothing to collect (everything complimentary or discounted away): paid, and the table is free.
            events += settle(target, table, visit, bill, actor_id)
        # The same check the deferred triggers run at commit, here so that a failure names its bill.
        execute("SELECT bill_assert_consistent(%s)", [bill_id])
        emit(target["tenant_id"], target["outlet_id"], events, visit_id)
    return bill_id, True


def outlet_bills(outlet_id, business_date=None, status=None):
    """The bills of one business day (today's when no date is given), newest number first."""
    day = business_date or one("SELECT outlet_business_date(%s, now()) AS day", [outlet_id])["day"]
    bills = all_rows(
        """SELECT b.id, b.visit_id, b.invoice_number, b.status, b.table_label, b.total_paise, b.issued_at,
                  coalesce((SELECT sum(p.amount_paise) FROM payment p WHERE p.bill_id = b.id), 0)::bigint AS paid_paise,
                  (SELECT c.credit_note_number FROM credit_note c WHERE c.bill_id = b.id) AS credit_note_number
           FROM bill b
           WHERE b.outlet_id = %s AND b.business_date = %s AND (%s::text IS NULL OR b.status = %s)
           ORDER BY b.issued_at DESC, b.serial_no DESC""", [outlet_id, day, status, status])
    for bill in bills:
        bill["due_paise"] = bill["total_paise"] - bill["paid_paise"] if bill["status"] == "ISSUED" else 0
    return {"outlet_id": outlet_id, "business_date": day, "bills": bills}


# --- void, and a visit with nothing to bill ----------------------------------------------------

def void_bill(bill_id, actor_id, reason):
    """ISSUED -> VOID, before any money is kept. The number stays used; the visit stays in checkout
    with its adjustments, ready for a corrected bill or for more orders. Voiding twice changes nothing."""
    reason = (reason or "").strip()
    found = one("SELECT visit_id FROM bill WHERE id = %s", [bill_id])
    if not found:
        raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
    with transaction.atomic():
        target, table, visit = locked_visit(found["visit_id"])
        bill = one("SELECT * FROM bill WHERE id = %s FOR UPDATE", [bill_id])
        if bill["status"] == "VOID":
            return
        if bill["status"] != "ISSUED":
            raise DomainError("BILL_NOT_ISSUED", "A paid bill cannot be voided. Issue a credit note instead.", 409)
        if not reason:
            raise DomainError("REASON_REQUIRED", "Say why this bill is being voided.", 422)
        if paid_paise(bill_id) != 0:
            raise DomainError("PAYMENTS_RECORDED", "Reverse the payments on this bill before voiding it.", 409)
        if one("""SELECT 1 AS active FROM payment_attempt WHERE bill_id = %s AND expires_at > now()
                   AND status IN ('CREATED','PENDING') LIMIT 1""", [bill_id]):
            raise DomainError("PAYMENT_IN_PROGRESS", "Wait for or cancel the online payment before voiding this bill.", 409)
        if one("SELECT id FROM upi_claim WHERE bill_id = %s AND received IS NULL", [bill_id]):
            raise DomainError("PAYMENT_IN_PROGRESS", "The guest says they have paid this bill by UPI. Answer that first.", 409)
        from api.billing import payments  # payments imports this module
        events = payments.reverse_tips(bill, actor_id, f"void-{bill_id}")
        execute("UPDATE bill SET status = 'VOID', voided_at = now(), voided_by_id = %s, void_reason = %s WHERE id = %s",
                [actor_id, reason, bill_id])
        execute("SELECT bill_assert_consistent(%s)", [bill_id])
        audit(target["tenant_id"], target["outlet_id"], actor_id, "bill.voided", "bill", bill_id, reason=reason,
              before={"status": "ISSUED"}, after={"status": "VOID", "invoice_number": bill["invoice_number"]})
        events.append(("bill.voided", {"bill_id": str(bill_id), "visit_id": str(bill["visit_id"]),
                                       "invoice_number": bill["invoice_number"]}))
        emit(target["tenant_id"], target["outlet_id"], events, bill["visit_id"])


def close_empty(visit_id, actor_id):
    """Close a visit in checkout that has nothing to bill (every unit cancelled, or no order at
    all), without a bill. Works in either billing mode."""
    with transaction.atomic():
        target, table, visit = locked_visit(visit_id)
        if visit["status"] == "CLOSED":
            return
        if visit["status"] != "CHECKOUT":
            raise DomainError("INVALID_VISIT_STATE", "Start checkout before closing the table.", 409)
        guard.require_no_bill(visit_id)
        left = one("""SELECT coalesce(sum(ol.quantity - ol.cancelled_qty), 0)::integer AS billable
                      FROM order_line ol JOIN orders o ON o.id = ol.order_id WHERE o.visit_id = %s""", [visit_id])
        if left["billable"]:
            raise DomainError("VISIT_HAS_ORDERS", "This table has dishes to bill. Issue its bill instead.", 409)
        events = _resolve_requests(visit_id, actor_id, only_bill=False)
        events += close_visit(target, table, visit, actor_id, action="visit.closed_empty")
        emit(target["tenant_id"], target["outlet_id"], events, visit_id)


# --- what a guest sees -------------------------------------------------------------------------

def guest_visit(access):
    """The visit a guest's bill belongs to: the visit of their table for the generation they
    scanned, in progress or closed (services.guest_visit knows only visits in progress). Another
    table's visit can never match, nor an earlier or later visit of this table."""
    return one("""SELECT id, tenant_id, outlet_id, status FROM dining_visit
                  WHERE table_id = %s AND visit_number = %s AND status IN ('OPEN','CHECKOUT','CLOSED')""",
               [access["table_id"], access["expected_visit_number"]])


def guest_bill(access):
    """The table's estimate before a bill is issued, the bill afterwards (the `GuestBill` type).
    The bill belongs to the table: every phone at it sees every line. Never a void bill, a reason,
    a tip or anything about staff."""
    settings = one("SELECT billing_mode FROM outlet_billing_settings WHERE outlet_id = %s", [access["outlet_id"]])
    table = one("SELECT label FROM dining_table WHERE id = %s", [access["table_id"]])
    visit = guest_visit(access)
    body = {"mode": settings["billing_mode"], "table_label": table["label"] if table else "",
            "visit_status": visit["status"] if visit else None, "estimate": None, "bill": None}
    if not visit:
        return body
    current = guard.bill_in_force(visit["id"])
    if current:
        body["bill"] = bill_json(load_bill(current["id"]))
    elif settings["billing_mode"] == "DINEBRIDGE" and visit["status"] != "CLOSED":
        draft = draft_of(visit)
        body["estimate"] = figures_json(draft) if draft.figures else None
    return body


def guest_bill_in_force(access):
    """The bill a guest may download: {id, status, invoice_number}, or None."""
    visit = guest_visit(access)
    return guard.bill_in_force(visit["id"]) if visit else None
