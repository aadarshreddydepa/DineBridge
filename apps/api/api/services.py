import hashlib
import json
import secrets
from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from psycopg.types.json import Jsonb

from api import eta
from api.billing import tax
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security.context import TenantContext
from api.security.policy import ACCESS_MAX_AGE


# A table is occupied while its visit is in one of these states. PENDING: started by a guest and not
# yet confirmed by staff; its orders are held (see place_order).
ACTIVE_VISIT = ["PENDING", "OPEN", "CHECKOUT"]


# The guest's table with everything that decides whether they may act there. Locks the table row:
# every change to a table's visit starts with that lock.
TABLE_FOR_UPDATE = """SELECT dt.*, o.brand_id, o.ordering_enabled, o.visit_gate, o.active AS outlet_active,
                             b.active AS brand_active, t.active AS tenant_active
                      FROM dining_table dt JOIN outlet o ON o.id = dt.outlet_id
                      JOIN brand b ON b.id = o.brand_id JOIN tenant t ON t.id = o.tenant_id
                      WHERE dt.id = %s FOR UPDATE OF dt FOR SHARE OF o"""


def access_expiry():
    return timezone.now() + timedelta(seconds=ACCESS_MAX_AGE)


def append_event(tenant_id, outlet_id, event_type, payload, visit_id=None):
    # Take this lock last. Holding it until commit makes IDs commit-ordered per outlet.
    one("SELECT outlet_id FROM outlet_event_mutex WHERE outlet_id = %s FOR UPDATE", [outlet_id])
    event = one(
        """INSERT INTO domain_event(tenant_id, outlet_id, visit_id, event_type, payload)
           VALUES (%s, %s, %s, %s, %s) RETURNING id""",
        [tenant_id, outlet_id, visit_id, event_type, Jsonb(payload)],
    )
    execute("INSERT INTO outbox_entry(event_id) VALUES (%s)", [event["id"]])
    return event["id"]


def emit(tenant_id, outlet_id, events, visit_id=None):
    """Append several (event_type, payload) pairs in order. Last in the transaction, like append_event."""
    for event_type, payload in events:
        append_event(tenant_id, outlet_id, event_type, payload, visit_id)


def audit(tenant_id, outlet_id, actor_id, action, entity_type, entity_id, reason=None, before=None, after=None):
    execute(
        """INSERT INTO audit_event(tenant_id, outlet_id, actor_id, action, entity_type,
                                   entity_id, reason, before_state, after_state)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        [tenant_id, outlet_id, actor_id, action, entity_type, entity_id, reason,
         Jsonb(before) if before is not None else None,
         Jsonb(after) if after is not None else None],
    )


def bootstrap_access(qr_token):
    try:
        token_hash = hashlib.sha256(qr_token.encode("ascii")).digest()
    except UnicodeEncodeError as exc:
        raise DomainError("QR_INVALID", "Invalid table QR code.", 404) from exc
    found = one("SELECT tenant_id FROM resolve_table_qr(%s)", [token_hash])
    if not found:
        raise DomainError("QR_INVALID", "Invalid table QR code.", 404)
    TenantContext.set(tenant_id=found["tenant_id"])
    with transaction.atomic():
        table = one(
            """SELECT dt.id, dt.tenant_id, dt.outlet_id, dt.label, dt.next_visit_number,
                      o.ordering_enabled, o.active AS outlet_active,
                      b.active AS brand_active, t.active AS tenant_active
               FROM dining_table dt
               JOIN outlet o ON o.id = dt.outlet_id
               JOIN brand b ON b.id = o.brand_id
               JOIN tenant t ON t.id = o.tenant_id
               WHERE dt.qr_token_hash = %s AND dt.active FOR UPDATE OF dt""",
            [token_hash],
        )
        if not table or not all(table[k] for k in ("outlet_active", "brand_active", "tenant_active")):
            raise DomainError("QR_INVALID", "Invalid table QR code.", 404)
        visit = active_visit(table["id"])
        raw = secrets.token_urlsafe(32)
        access = one(
            """INSERT INTO browser_access(tenant_id, outlet_id, table_id, visit_id,
                                          expected_visit_number, token_hash, expires_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            [table["tenant_id"], table["outlet_id"], table["id"],
             visit["id"] if visit else None, table["next_visit_number"],
             hashlib.sha256(raw.encode("ascii")).digest(), access_expiry()],
        )
    return raw, {"access_id": access["id"], "outlet_id": table["outlet_id"], "table_label": table["label"]}


def _canonical_hash(payload):
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).digest()


def _selected_modifiers(outlet_id, variant_id, option_ids, *, lock=True):
    groups = all_rows(
        """SELECT id, name, min_choices, max_choices FROM modifier_group
           WHERE variant_id = %s AND active ORDER BY id""",
        [variant_id],
    )
    selected = all_rows(
        """SELECT om.id AS outlet_modifier_id, om.option_id, om.price_delta_paise,
                  mo.name AS option_name, mg.id AS group_id, mg.name AS group_name
           FROM outlet_modifier om
           JOIN modifier_option mo ON mo.id = om.option_id AND mo.active
           JOIN modifier_group mg ON mg.id = mo.group_id AND mg.active
           WHERE om.outlet_id = %s AND om.option_id = ANY(%s)
             AND om.available AND mg.variant_id = %s
           ORDER BY om.id""" + (" FOR UPDATE OF om" if lock else ""),
        [outlet_id, option_ids, variant_id],
    ) if option_ids else []
    if len(selected) != len(option_ids):
        raise DomainError("INVALID_MODIFIERS", "An option is unavailable or belongs to another item.", 422)
    counts = Counter(row["group_id"] for row in selected)
    for group in groups:
        count = counts[group["id"]]
        if not group["min_choices"] <= count <= group["max_choices"]:
            raise DomainError("INVALID_MODIFIERS", f"Choose {group['min_choices']} to {group['max_choices']} options for {group['name']}.", 422)
    return selected


def active_visit(table_id):
    """The table's visit in progress, if any. Lock the table row first when the answer must hold."""
    return one("SELECT id, status, visit_number FROM dining_visit WHERE table_id = %s AND status = ANY(%s)",
               [table_id, ACTIVE_VISIT])


def start_visit(table, status, confirmed_by_id=None):
    """Insert the next visit of a locked dining_table row. A PENDING visit is not confirmed yet."""
    return one(
        """INSERT INTO dining_visit(tenant_id, outlet_id, table_id, visit_number, status,
                                    confirmed_at, confirmed_by_id)
           VALUES (%s, %s, %s, %s, %s, CASE WHEN %s = 'PENDING' THEN NULL ELSE now() END, %s)
           RETURNING id, status, visit_number""",
        [table["tenant_id"], table["outlet_id"], table["id"], table["next_visit_number"],
         status, status, confirmed_by_id],
    )


def serving(table):
    """Whether a row read with TABLE_FOR_UPDATE belongs to a table, outlet, brand and tenant in use."""
    return bool(table["active"] and table["outlet_active"] and table["brand_active"] and table["tenant_active"])


def locked_access(table, access_id):
    """Lock a guest's access (after the table row) and refuse one that can no longer act there."""
    access = one("SELECT * FROM browser_access WHERE id = %s FOR UPDATE", [access_id])
    if not access or access["revoked_at"] or access["expires_at"] <= timezone.now():
        raise DomainError("ACCESS_EXPIRED", "Scan the table QR code again.", 401)
    if access["table_id"] != table["id"]:
        # The party was moved to another table between this request's sign-in and its lock.
        raise DomainError("REVISION_CONFLICT", "Your table has just changed. Please try again.", 409)
    if table["next_visit_number"] != access["expected_visit_number"]:
        raise DomainError("VISIT_CLOSED", "This table visit has ended. Scan the QR code again.", 409)
    return access


def bind_access(access, visit_id):
    """Tie a locked access to the table's visit the first time its guest acts."""
    if access["visit_id"] is None:
        execute("UPDATE browser_access SET visit_id = %s, last_used_at = now() WHERE id = %s", [visit_id, access["id"]])
    else:
        execute("UPDATE browser_access SET last_used_at = now() WHERE id = %s", [access["id"]])


def _check_key(idempotency_key):
    if not 8 <= len(idempotency_key) <= 200:
        raise DomainError("IDEMPOTENCY_KEY_REQUIRED", "Provide an Idempotency-Key header of 8 to 200 characters.", 400)


def ordering_settings(outlet_id):
    settings = one(
        """SELECT s.default_tax_category_id, s.prices_include_tax, s.round_to_rupee,
                  p.registration_type, st.uses_utgst
           FROM outlet_billing_settings s
           JOIN outlet_legal_profile p USING (outlet_id)
           JOIN gst_state st ON st.code = p.state_code
           WHERE s.outlet_id = %s AND s.default_tax_category_id IS NOT NULL""", [outlet_id])
    if not settings:
        raise DomainError("BILLING_SETUP_REQUIRED",
                          "Complete the legal profile and select a default tax category in Billing before taking orders.", 409)
    return settings


def basket_quote(validated, settings):
    lines = [tax.Line(i, i, offer["price_paise"] + modifier_price, line["quantity"],
                      offer["rate_bp"], offer["hsn_sac"])
             for i, (line, offer, _, modifier_price) in enumerate(validated, 1)]
    figures = tax.compute(lines, [], tax.Settings(settings["prices_include_tax"], settings["round_to_rupee"]),
                          tax.Seller(settings["registration_type"], settings["uses_utgst"]))
    result = {"subtotal_paise": figures.gross_paise, "cgst_paise": figures.cgst_paise,
              "sgst_paise": figures.sgst_paise, "utgst_paise": figures.utgst_paise,
              "uses_utgst": settings["uses_utgst"], "prices_include_tax": figures.prices_include_tax,
              "round_off_paise": figures.round_off_paise, "total_paise": figures.total_paise,
              "rates_bp": sorted({g.rate_bp for g in figures.groups})}
    result["revision"] = _canonical_hash([result, [o["tax_id"] for _, o, _, _ in validated]]).hex()
    return result


def _validate_lines(outlet_id, lines, *, lock=True, expected_quote=None):
    settings = ordering_settings(outlet_id)

    validated = []
    for line in sorted(lines, key=lambda value: str(value["offering_id"])):
        offer = one(
            """SELECT oo.id, oo.variant_id, oo.price_paise, oo.version,
                      oo.estimate_min_minutes, oo.estimate_max_minutes,
                      oo.active, oo.available,
                      iv.name AS variant_name, iv.active AS variant_active,
                      mi.name AS item_name, mi.dietary_type, mi.allergens, tc.id AS tax_id, tc.rate_bp, tc.hsn_sac,
                      mi.active AS item_active, c.active AS category_active
               FROM outlet_offering oo
               JOIN item_variant iv ON iv.id = oo.variant_id
               JOIN menu_item mi ON mi.id = iv.item_id
               JOIN menu_category c ON c.id = mi.category_id
               JOIN tax_category tc ON tc.id = coalesce(mi.tax_category_id, %s)
               WHERE oo.id = %s AND oo.outlet_id = %s""" + (" FOR UPDATE OF oo" if lock else ""),
            [settings["default_tax_category_id"], line["offering_id"], outlet_id],
        )
        if not offer or not all(offer[k] for k in ("active", "available", "variant_active", "item_active", "category_active")):
            raise DomainError("ITEM_UNAVAILABLE", "An item is no longer available.", 409)
        if offer["version"] != line["expected_version"] or offer["price_paise"] != line["expected_price_paise"]:
            raise DomainError("PRICE_CHANGED", "Review the updated menu price before ordering.", 409,
                              {"offering_id": str(offer["id"]), "price_paise": offer["price_paise"], "version": offer["version"]})
        selected = _selected_modifiers(outlet_id, offer["variant_id"], line["option_ids"], lock=lock)
        modifier_price = sum(option["price_delta_paise"] for option in selected)
        validated.append((line, offer, selected, modifier_price))
    quote = basket_quote(validated, settings)
    if expected_quote is not None and expected_quote != quote["revision"]:
        raise DomainError("QUOTE_CHANGED", "The bill changed. Review the updated total before ordering.", 409)
    return validated, quote


def _insert_order(table, visit, validated, subtotal, idempotency_key, request_hash, *,
                  browser_access_id=None, staff_id=None):
    """Write the order and its lines. Exactly one of browser_access_id and staff_id is given.
    Returns (order_id, display_ref)."""
    next_ref = one("SELECT count(*) + 1 AS n FROM orders WHERE visit_id = %s", [visit["id"]])["n"]
    display_ref = f"{table['label']}-{table['next_visit_number']}-{next_ref}"
    order = one(
        """INSERT INTO orders(tenant_id, outlet_id, visit_id, browser_access_id, created_by_staff_id,
                              source, display_ref, idempotency_key, request_hash, subtotal_paise)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        [table["tenant_id"], table["outlet_id"], visit["id"], browser_access_id, staff_id,
         "STAFF" if staff_id else "CUSTOMER", display_ref, idempotency_key, request_hash, subtotal],
    )
    for line, offer, selected, modifier_price in validated:
        saved_line = one(
            """INSERT INTO order_line(tenant_id, outlet_id, order_id, offering_id,
                                      item_name_snapshot, variant_name_snapshot,
                                      dietary_type_snapshot, allergens_snapshot,
                                      base_unit_paise, modifier_unit_paise,
                                      quantity, queued_qty, notes,
                                      estimate_min_minutes_snapshot, estimate_max_minutes_snapshot, tax_category_id_snapshot)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING id""",
            [table["tenant_id"], table["outlet_id"], order["id"], offer["id"],
             offer["item_name"], offer["variant_name"], offer["dietary_type"], Jsonb(offer["allergens"]),
             offer["price_paise"], modifier_price, line["quantity"], line["quantity"], line["notes"],
             offer["estimate_min_minutes"], offer["estimate_max_minutes"], offer["tax_id"]],
        )
        for option in selected:
            execute(
                """INSERT INTO line_modifier(tenant_id, outlet_id, line_id, outlet_modifier_id,
                                             group_name_snapshot, option_name_snapshot, delta_paise_snapshot)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                [table["tenant_id"], table["outlet_id"], saved_line["id"], option["outlet_modifier_id"],
                 option["group_name"], option["option_name"], option["price_delta_paise"]],
            )
    return order["id"], display_ref


def place_order(access, payload, idempotency_key):
    """A guest's order. What the first order of a table does depends on outlet.visit_gate:

    NONE                 it starts an OPEN visit and goes to the kitchen (order.placed)
    ACCEPT_FIRST_ORDER   it starts a PENDING visit and is held until staff accept the table (order.held)
    STAFF_OPENS          it is refused until staff have opened the table (TABLE_NOT_OPEN)

    An order is held exactly when its visit is PENDING; there is no flag on the order.
    """
    _check_key(idempotency_key)
    request_hash = _canonical_hash(payload)
    with transaction.atomic():
        table = one(TABLE_FOR_UPDATE, [access["table_id"]])
        current = one(
            "SELECT id, request_hash, browser_access_id FROM orders WHERE outlet_id = %s AND idempotency_key = %s",
            [access["outlet_id"], idempotency_key],
        )
        if current:
            if current["browser_access_id"] != access["id"] or bytes(current["request_hash"]) != request_hash:
                raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to a different order.", 409)
            return current["id"], False
        guest = locked_access(table, access["id"])
        if not serving(table) or not table["ordering_enabled"]:
            raise DomainError("ORDERING_PAUSED", "Ordering is unavailable for this outlet.", 409)
        visit = active_visit(table["id"])
        if visit and visit["status"] == "CHECKOUT":
            raise DomainError("VISIT_IN_CHECKOUT", "Billing has started for this table.", 409)
        if guest["visit_id"] and (not visit or guest["visit_id"] != visit["id"]):
            raise DomainError("VISIT_CLOSED", "This table visit has ended. Scan the QR code again.", 409)
        held = visit["status"] == "PENDING" if visit else table["visit_gate"] != "NONE"
        if held and table["visit_gate"] == "STAFF_OPENS":
            raise DomainError("TABLE_NOT_OPEN", "Ask the team to open your table before ordering.", 409)
        if held and visit:
            waiting = one("SELECT count(*) AS n FROM orders WHERE visit_id = %s", [visit["id"]])["n"]
            if waiting >= settings.SERVICE_TIMINGS["MAX_HELD_ORDERS"]:
                raise DomainError("TOO_MANY_PENDING",
                                  "The team has not confirmed your table yet. Please ask a team member.", 409)
        validated, quote = _validate_lines(table["outlet_id"], payload["lines"],
                                           expected_quote=payload.get("quote_revision"))
        subtotal = quote["subtotal_paise"]

        events = []
        if not visit:
            visit = start_visit(table, "PENDING" if held else "OPEN")
            if held:
                events.append(("visit.pending", {"visit_id": str(visit["id"]), "table_id": str(table["id"])}))
        bind_access(guest, visit["id"])
        order_id, display_ref = _insert_order(table, visit, validated, subtotal, idempotency_key, request_hash,
                                              browser_access_id=access["id"])
        if held:
            events.append(("order.held", {"order_id": str(order_id), "table_id": str(table["id"])}))
        else:
            events.append(("order.placed", {"order_id": str(order_id), "display_ref": display_ref,
                                            "table_id": str(table["id"])}))
        emit(table["tenant_id"], table["outlet_id"], events, visit["id"])
        return order_id, True


def place_staff_order(table_id, actor_id, payload, idempotency_key):
    """An order entered by staff for the guests at a table. Neither the ordering pause nor the visit
    gate applies: the pause stops guest phones, and staff are standing at the table."""
    _check_key(idempotency_key)
    # The table is part of what a replay must repeat: the same key and lines sent for another
    # table of the outlet are a different order, not a retry of the first.
    request_hash = _canonical_hash({**payload, "table_id": str(table_id)})
    with transaction.atomic():
        table = one(TABLE_FOR_UPDATE, [table_id])
        if not table or not serving(table):
            raise DomainError("TABLE_NOT_FOUND", "Table not found.", 404)
        current = one(
            "SELECT id, request_hash, created_by_staff_id FROM orders WHERE outlet_id = %s AND idempotency_key = %s",
            [table["outlet_id"], idempotency_key],
        )
        if current:
            if current["created_by_staff_id"] != actor_id or bytes(current["request_hash"]) != request_hash:
                raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to a different order.", 409)
            return current["id"], False
        visit = active_visit(table["id"])
        if visit and visit["status"] == "PENDING":
            raise DomainError("VISIT_PENDING", "Accept or reject the guests waiting at this table first.", 409,
                              {"visit_id": str(visit["id"])})
        if visit and visit["status"] == "CHECKOUT":
            raise DomainError("VISIT_IN_CHECKOUT", "Billing has started for this table.", 409)
        validated, quote = _validate_lines(table["outlet_id"], payload["lines"],
                                           expected_quote=payload.get("quote_revision"))
        subtotal = quote["subtotal_paise"]

        events = []
        if not visit:
            visit = start_visit(table, "OPEN", actor_id)
            audit(table["tenant_id"], table["outlet_id"], actor_id, "visit.opened_by_staff", "dining_visit", visit["id"])
            events.append(("visit.opened", {"visit_id": str(visit["id"]), "table_id": str(table["id"])}))
        order_id, display_ref = _insert_order(table, visit, validated, subtotal, idempotency_key, request_hash,
                                              staff_id=actor_id)
        audit(table["tenant_id"], table["outlet_id"], actor_id, "order.placed_by_staff", "order", order_id)
        events.append(("order.placed", {"order_id": str(order_id), "display_ref": display_ref,
                                        "table_id": str(table["id"])}))
        emit(table["tenant_id"], table["outlet_id"], events, visit["id"])
        return order_id, True


def order_snapshot(order_id, estimates=None, for_access=None):
    """estimates: eta.line_estimates(outlet_id), passed in by callers that return several orders.
    for_access: a guest's access ID; the snapshot then says whether that phone placed the order."""
    order = one(
        """SELECT o.id, o.outlet_id, o.visit_id, o.browser_access_id, o.source, o.display_ref,
                  o.subtotal_paise, o.placed_at, o.seen_at, (dv.status = 'PENDING') AS held
           FROM orders o JOIN dining_visit dv ON dv.id = o.visit_id WHERE o.id = %s""",
        [order_id],
    )
    if not order:
        raise DomainError("ORDER_NOT_FOUND", "Order not found.", 404)
    lines = all_rows(
        """SELECT id, item_name_snapshot AS item_name, variant_name_snapshot AS variant_name,
                  dietary_type_snapshot AS dietary_type, allergens_snapshot AS allergens,
                  base_unit_paise, modifier_unit_paise, quantity, queued_qty, preparing_qty,
                  ready_qty, served_qty, cancelled_qty, notes,
                  estimate_min_minutes_snapshot AS estimate_min_minutes,
                  estimate_max_minutes_snapshot AS estimate_max_minutes, revision, ready_at
           FROM order_line WHERE order_id = %s ORDER BY created_at, id""",
        [order_id],
    )
    modifiers = all_rows(
        """SELECT lm.line_id, lm.group_name_snapshot AS group_name,
                  lm.option_name_snapshot AS option_name, lm.delta_paise_snapshot AS delta_paise
           FROM line_modifier lm JOIN order_line ol ON ol.id = lm.line_id
           WHERE ol.order_id = %s ORDER BY lm.id""",
        [order_id],
    )
    if estimates is None:
        estimates = eta.line_estimates(order["outlet_id"])
    by_line = {line["id"]: line for line in lines}
    for line in lines:
        line["modifiers"] = []
        # A line of a closed visit is no longer in the queue: its recorded ready time stands.
        line["expected_ready_at"] = estimates.get(line["id"], line.pop("ready_at"))
    for modifier in modifiers:
        by_line[modifier.pop("line_id")]["modifiers"].append(modifier)
    placed_by = order.pop("browser_access_id")
    if for_access is not None:
        order["placed_from_this_phone"] = placed_by == for_access
    order["lines"] = lines
    order["expected_ready_at"] = eta.order_estimate(line["expected_ready_at"] for line in lines)
    return order


def guest_visit(access):
    """The guest's current visit: the active visit of their table for the generation they scanned.

    It does not use browser_access.visit_id, so a guest who has not ordered sees the table's visit.
    Another table's visit can never match, nor an earlier visit of this table (a different number).
    """
    return one(
        """SELECT id, status, started_at FROM dining_visit
           WHERE table_id = %s AND visit_number = %s AND status = ANY(%s)""",
        [access["table_id"], access["expected_visit_number"], ACTIVE_VISIT],
    )


def guest_orders(access, visit):
    """Every order of the guest's visit, oldest first, each marked if this phone placed it."""
    if not visit:
        return []
    rows = all_rows("SELECT id FROM orders WHERE visit_id = %s ORDER BY placed_at, id", [visit["id"]])
    estimates = eta.line_estimates(access["outlet_id"])
    return [order_snapshot(row["id"], estimates, for_access=access["id"]) for row in rows]


def guest_order(access, order_id):
    """One order of the guest's visit, whichever phone or staff member placed it."""
    visit = guest_visit(access)
    if not visit or not one("SELECT 1 AS found FROM orders WHERE id = %s AND visit_id = %s", [order_id, visit["id"]]):
        raise DomainError("ORDER_NOT_FOUND", "Order not found.", 404)
    return order_snapshot(order_id, for_access=access["id"])


def table_snapshot(access):
    """Everything a guest's screen shows about their table. Holds no staff or access identifier:
    the only thing said about staff is the first name stored on an acknowledged request."""
    table = one(
        """SELECT dt.label, o.visit_gate FROM dining_table dt JOIN outlet o ON o.id = dt.outlet_id
           WHERE dt.id = %s AND dt.active""",
        [access["table_id"]],
    )
    if not table:
        raise DomainError("ACCESS_EXPIRED", "Scan the table QR code again.", 401)
    visit = guest_visit(access)
    orders = guest_orders(access, visit)
    requests = all_rows(
        """SELECT id, kind, status, reasons, note, requested_at,
                  CASE WHEN status = 'ACKNOWLEDGED' THEN acknowledged_name END AS acknowledged_name
           FROM service_request WHERE visit_id = %s AND status <> 'RESOLVED' ORDER BY requested_at, id""",
        [visit["id"]],
    ) if visit else []
    subtotal = sum((line["base_unit_paise"] + line["modifier_unit_paise"]) * (line["quantity"] - line["cancelled_qty"])
                   for order in orders for line in order["lines"])
    return {"table_label": table["label"], "visit_gate": table["visit_gate"], "visit": visit,
            "orders": orders, "requests": requests, "table_subtotal_paise": subtotal}
