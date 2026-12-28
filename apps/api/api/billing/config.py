"""What an outlet says about itself for billing: its legal profile, its tax and billing settings,
and the tenant's tax categories. Only owners write here; every write is audited with the full
row before and after, and nothing written here ever touches an issued bill."""
import json

from django.db import IntegrityError, transaction
from django.utils import timezone
from psycopg.types.json import Jsonb

from api.billing import gstin, numbering
from api.db import all_rows, one
from api.errors import DomainError
from api.services import append_event, audit

PROFILE_FIELDS = ("registration_type", "legal_name", "trade_name", "gstin", "pan", "fssai_number",
                  "address_line1", "address_line2", "city", "state_code", "pincode", "phone", "email",
                  "certificates", "bill_header", "bill_footer", "bill_words", "bill_logo_asset_id", "serves_alcohol")
SETTINGS_FIELDS = ("billing_mode", "prices_include_tax", "default_tax_category_id", "round_to_rupee",
                   "service_charge_enabled", "service_charge_bp", "tip_enabled", "cashier_discount_limit_bp",
                   "invoice_prefix", "credit_note_prefix", "einvoice_applicable", "default_bill_template",
                   "share_link_days", "day_start", "upi_id")


def _plain(row):
    """A database row as JSON for the audit trail (IDs and times become text)."""
    return json.loads(json.dumps(row, default=str)) if row is not None else None


def _lock_outlet_config(outlet_id):
    """Every configuration write of an outlet takes this lock first. Issuing a bill holds the same
    row FOR SHARE, so a mode switch and an issue never interleave."""
    # Order submission holds the outlet FOR SHARE. Guests have read-only
    # access to billing settings, so serialize changes on the outlet itself.
    one("SELECT id FROM outlet WHERE id = %s FOR UPDATE", [outlet_id])
    return one("SELECT * FROM outlet_billing_settings WHERE outlet_id = %s FOR UPDATE", [outlet_id])


def _require_settled_orders(outlet_id):
    if one("""SELECT 1 FROM dining_visit v JOIN orders o ON o.visit_id = v.id
              WHERE v.outlet_id = %s AND v.status IN ('PENDING','OPEN','CHECKOUT') LIMIT 1""", [outlet_id]):
        raise DomainError("ACTIVE_ORDERS", "Finish active tables before changing tax or rounding rules.", 409)


# --- legal profile -----------------------------------------------------------------------------

def legal_profile(outlet_id):
    return one(
        f"""SELECT p.outlet_id, {', '.join('p.' + field for field in PROFILE_FIELDS)}, p.version, p.updated_at,
                   s.name AS state_name, s.uses_utgst
            FROM outlet_legal_profile p JOIN gst_state s ON s.code = p.state_code WHERE p.outlet_id = %s""",
        [outlet_id])


def profile_response(tenant_id, outlet_id):
    return {"outlet_id": outlet_id, "profile": legal_profile(outlet_id),
            "states": all_rows("SELECT code, name, uses_utgst FROM gst_state ORDER BY name"),
            "suggested_legal_name": one("SELECT legal_name FROM tenant WHERE id = %s", [tenant_id])["legal_name"]}


def checked_profile(tenant_id, data):
    """The profile's fields as they would be stored, or the reason they cannot be.
    data: LegalProfileInput.validated_data."""
    data = dict(data)
    if data["registration_type"] == "UNREGISTERED":
        if data.get("gstin"):
            raise DomainError("INVALID_GSTIN", "An unregistered seller has no GSTIN. Remove it or change the registration type.", 422)
        data["gstin"] = None
    else:
        problems = gstin.seller_problems(data.get("gstin") or "", data["state_code"], data.get("pan"))
        if problems:
            raise DomainError("INVALID_GSTIN", problems[0], 422, {"problems": problems})
        data["pan"] = data["gstin"][2:12]
    if not one("SELECT code FROM gst_state WHERE code = %s", [data["state_code"]]):
        raise DomainError("INVALID_STATE", "Choose the state from the list.", 422)
    if data.get("bill_logo_asset_id") and not one(
            "SELECT id FROM media_asset WHERE id = %s AND tenant_id = %s AND status = 'READY'",
            [data["bill_logo_asset_id"], tenant_id]):
        raise DomainError("INVALID_ASSET", "The bill logo must be a ready image of this restaurant.", 422)
    certificates = [{key: str(value) for key, value in entry.items() if value not in (None, "")}
                    for entry in data.get("certificates") or []]
    words = {key: word for key, word in (data.get("bill_words") or {}).items() if word}
    return {**{field: data.get(field) for field in PROFILE_FIELDS}, "certificates": certificates, "bill_words": words}


def save_legal_profile(tenant_id, outlet_id, actor_id, data):
    """Create or replace the outlet's legal profile. data: LegalProfileInput.validated_data."""
    expected = data.get("expected_version")
    values = checked_profile(tenant_id, data)
    values.update({field: Jsonb(values[field]) for field in ("certificates", "bill_words")})
    with transaction.atomic():
        _lock_outlet_config(outlet_id)
        current = one("SELECT * FROM outlet_legal_profile WHERE outlet_id = %s FOR UPDATE", [outlet_id])
        version = current["version"] if current else None
        if version != expected:
            raise DomainError("REVISION_CONFLICT", "The legal profile was changed by someone else. Reload and try again.",
                              409, {"version": version})
        if current and any(current[k] != values[k] for k in ("state_code", "registration_type")):
            _require_settled_orders(outlet_id)
        if current:
            assignments = ", ".join(f"{field} = %s" for field in values)
            saved = one(f"""UPDATE outlet_legal_profile SET {assignments}, version = version + 1, updated_at = now(),
                                   updated_by_id = %s WHERE outlet_id = %s RETURNING *""",
                        [*values.values(), actor_id, outlet_id])
        else:
            columns = ", ".join(values)
            saved = one(f"""INSERT INTO outlet_legal_profile(outlet_id, tenant_id, updated_by_id, {columns})
                            VALUES (%s, %s, %s, {', '.join(['%s'] * len(values))}) RETURNING *""",
                        [outlet_id, tenant_id, actor_id, *values.values()])
        audit(tenant_id, outlet_id, actor_id, "legal_profile.updated", "outlet", outlet_id,
              before=_plain(current), after=_plain(saved))
        append_event(tenant_id, outlet_id, "outlet.legal_profile_updated", {"outlet_id": str(outlet_id)})
    return profile_response(tenant_id, outlet_id)


# --- tax categories ----------------------------------------------------------------------------

CATEGORY_COLUMNS = "id, code, name, rate_bp, hsn_sac, active"


def tax_categories(tenant_id):
    return all_rows(f"SELECT {CATEGORY_COLUMNS} FROM tax_category WHERE tenant_id = %s ORDER BY rate_bp, code",
                    [tenant_id])


def create_tax_category(tenant_id, outlet_id, actor_id, data):
    try:
        with transaction.atomic():
            created = one(f"""INSERT INTO tax_category(tenant_id, code, name, rate_bp, hsn_sac)
                              VALUES (%s, %s, %s, %s, %s) RETURNING {CATEGORY_COLUMNS}""",
                          [tenant_id, data["code"], data["name"], data["rate_bp"], data["hsn_sac"]])
            audit(tenant_id, outlet_id, actor_id, "tax_category.created", "tax_category", created["id"],
                  after=_plain(created))
    except IntegrityError as exc:
        raise DomainError("CATEGORY_EXISTS", "A tax category with this code already exists.", 409) from exc
    return created


def update_tax_category(tenant_id, category_id, actor_id, data):
    """Rename or retire a category. Its rate, code and HSN/SAC never change: create a new one."""
    with transaction.atomic():
        current = one(f"SELECT {CATEGORY_COLUMNS} FROM tax_category WHERE id = %s FOR UPDATE", [category_id])
        if data.get("active") is False and one(
                "SELECT outlet_id FROM outlet_billing_settings WHERE default_tax_category_id = %s LIMIT 1", [category_id]):
            raise DomainError("CATEGORY_IN_USE", "An outlet uses this category as its default. Change that outlet's "
                              "default first.", 409)
        saved = one(f"""UPDATE tax_category SET name = %s, active = %s, updated_at = now() WHERE id = %s
                        RETURNING {CATEGORY_COLUMNS}""",
                    [data.get("name", current["name"]), data.get("active", current["active"]), category_id])
        audit(tenant_id, None, actor_id, "tax_category.updated", "tax_category", category_id,
              before=_plain(current), after=_plain(saved))
    return saved


# --- billing settings --------------------------------------------------------------------------

def settings_row(outlet_id):
    return one(f"SELECT {', '.join(SETTINGS_FIELDS)}, version FROM outlet_billing_settings WHERE outlet_id = %s",
               [outlet_id])


def settings_response(tenant_id, outlet_id):
    settings = settings_row(outlet_id)
    profile = one("""SELECT p.gstin, o.timezone FROM outlet_legal_profile p JOIN outlet o ON o.id = p.outlet_id
                     WHERE p.outlet_id = %s""", [outlet_id])
    missing = ([] if profile else ["LEGAL_PROFILE"]) + (
        [] if settings["default_tax_category_id"] else ["DEFAULT_TAX_CATEGORY"])
    next_invoice = next_credit_note = None
    if profile:
        fy = numbering.fy_start_year(timezone.now(), profile["timezone"])
        issuer_key = profile["gstin"] or str(outlet_id)
        next_invoice = numbering.peek(outlet_id, "BILL", fy, issuer_key, settings["invoice_prefix"])
        next_credit_note = numbering.peek(outlet_id, "CREDIT_NOTE", fy, issuer_key, settings["credit_note_prefix"])
    return {"outlet_id": outlet_id, "settings": settings, "tax_categories": tax_categories(tenant_id),
            "missing": missing, "next_invoice_number": next_invoice, "next_credit_note_number": next_credit_note}


def save_settings(tenant_id, outlet_id, actor_id, data):
    """Change billing settings. data: BillingSettingsInput.validated_data (any fields, expected_version)."""
    data = dict(data)
    expected = data.pop("expected_version")
    acknowledged = data.pop("acknowledge_service_charge_notice", False)
    fields = [field for field in SETTINGS_FIELDS if field in data]
    if not fields:
        raise DomainError("EMPTY_UPDATE", "Provide at least one field to update.", 422)
    with transaction.atomic():
        current = _lock_outlet_config(outlet_id)
        if current["version"] != expected:
            raise DomainError("REVISION_CONFLICT", "The settings were changed by someone else. Reload and try again.",
                              409, {"version": current["version"]})
        merged = {**current, **{field: data[field] for field in fields}}
        if any(current[k] != merged[k] for k in ("prices_include_tax", "round_to_rupee")):
            _require_settled_orders(outlet_id)
        if merged["prices_include_tax"] and not current["prices_include_tax"]:
            raise DomainError("EXCLUSIVE_PRICES_REQUIRED", "Enter menu prices before tax.", 422)
        category_id = merged["default_tax_category_id"]
        if "default_tax_category_id" in data and category_id is not None and not one(
                "SELECT id FROM tax_category WHERE id = %s AND tenant_id = %s AND active", [category_id, tenant_id]):
            raise DomainError("INVALID_TAX_CATEGORY", "Choose an active tax category of this restaurant.", 422)
        if merged["service_charge_enabled"]:
            if not current["service_charge_enabled"] and not acknowledged:
                raise DomainError("SERVICE_CHARGE_NOTICE", "Confirm that you have read the notice about service "
                                  "charges before switching this on.", 422)
            if merged["service_charge_bp"] < 1:
                raise DomainError("INVALID_SERVICE_CHARGE", "Set the service charge percentage.", 422)
        if merged["invoice_prefix"] == merged["credit_note_prefix"]:
            raise DomainError("PREFIX_IN_USE", "Bills and credit notes need different prefixes.", 409)
        profile = one("SELECT gstin FROM outlet_legal_profile WHERE outlet_id = %s", [outlet_id])
        if merged["billing_mode"] == "DINEBRIDGE":
            if not profile:
                raise DomainError("LEGAL_PROFILE_MISSING", "Complete the legal profile before billing from DineBridge.", 409)
            if category_id is None:
                raise DomainError("INVALID_TAX_CATEGORY", "Choose the default tax category before billing from DineBridge.", 422)
        if merged["billing_mode"] != current["billing_mode"]:
            if merged["billing_mode"] == "DINEBRIDGE":
                # No table may be caught between the two flows.
                if one("SELECT id FROM dining_visit WHERE outlet_id = %s AND status = 'CHECKOUT' LIMIT 1", [outlet_id]):
                    raise DomainError("VISITS_IN_CHECKOUT", "Finish or return the tables that are in checkout first.", 409)
            elif one("SELECT id FROM bill WHERE outlet_id = %s AND status = 'ISSUED' LIMIT 1", [outlet_id]):
                raise DomainError("BILLS_OUTSTANDING", "Settle or void every issued bill before billing outside DineBridge.", 409)
        prefixes = [merged["invoice_prefix"], merged["credit_note_prefix"]]
        numbering_matters = merged["billing_mode"] == "DINEBRIDGE" or "invoice_prefix" in data or "credit_note_prefix" in data
        if numbering_matters and profile and profile["gstin"] and one(
                """SELECT s.outlet_id FROM outlet_billing_settings s
                   JOIN outlet_legal_profile p ON p.outlet_id = s.outlet_id
                   WHERE s.outlet_id <> %s AND p.gstin = %s
                     AND (s.invoice_prefix = ANY(%s) OR s.credit_note_prefix = ANY(%s)) LIMIT 1""",
                [outlet_id, profile["gstin"], prefixes, prefixes]):
            raise DomainError("PREFIX_IN_USE", "Another outlet with the same GSTIN uses this prefix. Each outlet "
                              "needs its own.", 409)
        assignments = ", ".join(f"{field} = %s" for field in fields)
        saved = one(f"""UPDATE outlet_billing_settings SET {assignments}, version = version + 1, updated_at = now(),
                               updated_by_id = %s WHERE outlet_id = %s RETURNING *""",
                    [*(data[field] for field in fields), actor_id, outlet_id])
        audit(tenant_id, outlet_id, actor_id, "billing_settings.updated", "outlet", outlet_id,
              before=_plain(current), after=_plain(saved))
        append_event(tenant_id, outlet_id, "outlet.billing_settings_updated", {"outlet_id": str(outlet_id)})
    return settings_response(tenant_id, outlet_id)


# --- what the public menu says about the seller ------------------------------------------------

def public_billing(outlet_id):
    """For GET /outlets/{id}/config: everything here is printed on every bill anyway."""
    row = one(
        """SELECT s.billing_mode, s.prices_include_tax, p.registration_type, p.legal_name, p.trade_name, p.gstin,
                  p.fssai_number, p.address_line1, p.address_line2, p.city, p.pincode, p.certificates,
                  st.name AS state_name
           FROM outlet_billing_settings s
           LEFT JOIN outlet_legal_profile p ON p.outlet_id = s.outlet_id
           LEFT JOIN gst_state st ON st.code = p.state_code
           WHERE s.outlet_id = %s""", [outlet_id])
    legal = None
    if row["legal_name"]:
        address = ", ".join(part for part in (row["address_line1"], row["address_line2"], row["city"],
                                              f"{row['state_name']} {row['pincode']}") if part)
        legal = {"legal_name": row["legal_name"], "trade_name": row["trade_name"], "gstin": row["gstin"],
                 "fssai_number": row["fssai_number"], "address": address, "certificates": row["certificates"]}
    return {"mode": row["billing_mode"],
            # A seller that is not REGULAR charges no GST, whatever the setting says.
            "prices_include_tax": bool(row["prices_include_tax"] and row["registration_type"] == "REGULAR"),
            "legal": legal}
