"""Legal profile, tax categories and billing settings over the API: who may do what, what is
checked, and that an outlet without a legal profile behaves exactly as before."""
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from PIL import Image

from api import staff
from api.db import all_rows, execute, one
from tests import billing
from tests.factory import make_restaurant, event_types, member, patch, post, put, set_ctx, sibling_outlet, staff_client

@pytest.fixture
def alpha():
    return make_restaurant(configured=False)


PROFILE = {"registration_type": "REGULAR", "legal_name": "Smoke Foods Private Limited",
           "trade_name": "Smoke Kitchen", "gstin": billing.GSTIN, "fssai_number": billing.FSSAI,
           "address_line1": "12 MG Road", "city": "Bengaluru", "state_code": "29", "pincode": "560001",
           "certificates": [{"label": "Halal", "number": "HC-2291"}]}


def profile_url(r):
    return f"/api/v1/staff/outlets/{r.outlet_id}/legal-profile"


def settings_url(r):
    return f"/api/v1/staff/outlets/{r.outlet_id}/billing-settings"


def version(r):
    set_ctx(r.tenant_id, r.owner_id)
    return one("SELECT version FROM outlet_billing_settings WHERE outlet_id = %s", [r.outlet_id])["version"]


def save(client, r, **fields):
    return patch(client, settings_url(r), {"expected_version": version(r), **fields})


# --- legal profile -----------------------------------------------------------------------------

def test_the_owner_writes_the_legal_profile_and_only_the_till_reads_it(alpha):
    owner = staff_client(alpha.owner_email)
    empty = owner.get(profile_url(alpha)).json()
    assert empty["profile"] is None and empty["suggested_legal_name"] == "alpha foods"
    assert len(empty["states"]) == 36 and {"code": "29", "name": "Karnataka", "uses_utgst": False} in empty["states"]
    for role, name in (("MANAGER", "meera"), ("CASHIER", "kiran")):
        _, client = member(alpha, role, name)
        assert client.get(profile_url(alpha)).status_code == 200, role
        refused = put(client, profile_url(alpha), PROFILE)
        assert (refused.status_code, refused.json()["code"]) == (403, "FORBIDDEN"), role
    for role, name in (("WAITER", "ravi"), ("KITCHEN", "kavya")):
        _, client = member(alpha, role, name)
        assert client.get(profile_url(alpha)).status_code == 403, role
    _, elsewhere = member(sibling_outlet(alpha, configured=False), "MANAGER", "asha")   # a manager of another outlet
    assert elsewhere.get(profile_url(alpha)).status_code == 403

    saved = put(owner, profile_url(alpha), PROFILE)
    assert saved.status_code == 200, saved.content
    profile = saved.json()["profile"]
    assert profile["version"] == 1 and profile["state_name"] == "Karnataka"
    assert profile["pan"] == "ABCDE1234F"   # characters 3 to 12 of the GSTIN
    assert profile["certificates"] == [{"label": "Halal", "number": "HC-2291"}]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    audit = one("SELECT actor_id, before_state, after_state FROM audit_event WHERE action = 'legal_profile.updated'")
    assert audit["actor_id"] == alpha.owner_id and audit["before_state"] is None
    assert audit["after_state"]["gstin"] == billing.GSTIN and audit["after_state"]["version"] == 1
    assert event_types(alpha)[-1] == "outlet.legal_profile_updated"


def test_a_bill_keeps_the_words_and_the_logo_it_was_issued_with(alpha, tmp_path):
    billing.enable_billing(alpha)
    owner = staff_client(alpha.owner_email)
    _, waiter = member(alpha, "WAITER", "ravi")
    logo = f"/api/v1/staff/outlets/{alpha.outlet_id}/logo"

    def png(name="logo"):
        picture = io.BytesIO()
        Image.new("RGBA", (900, 300), (120, 60, 90, 0)).save(picture, format="PNG")
        return {name: SimpleUploadedFile("logo.png", picture.getvalue(), content_type="image/png")}

    with override_settings(MEDIA_ROOT=tmp_path):
        token = {"HTTP_X_CSRFTOKEN": owner.cookies["csrftoken"].value}
        assert waiter.post(logo, png(), HTTP_X_CSRFTOKEN=waiter.cookies["csrftoken"].value).status_code == 403
        assert owner.post(logo, png("picture"), **token).json()["code"] == "INVALID_IMAGES"
        first = owner.post(logo, png(), **token)
        assert first.status_code == 200, first.content
        logo_url = first.json()["logo_url"]
        with Image.open(tmp_path / logo_url.removeprefix("/uploads/")) as stored:
            assert stored.size == (600, 200) and stored.mode == "RGBA"   # smaller, and still see-through
        assert owner.get(f"/api/v1/outlets/{alpha.outlet_id}/config").json()["logo_url"] == logo_url

        current = owner.get(profile_url(alpha)).json()["profile"]
        words = {**PROFILE, "expected_version": current["version"], "bill_words": {"total": "Grand total", "paid": " "}}
        assert put(owner, profile_url(alpha), words).json()["profile"]["bill_words"] == {"total": "Grand total"}
        too_long = {**words, "expected_version": current["version"] + 1, "bill_words": {"total": "T" * 25}}
        assert put(owner, profile_url(alpha), too_long).status_code == 400
        visit_id = billing.served_visit(alpha)["visit_id"]
        billing.issue(alpha, visit_id)
        seller = lambda: owner.get(f"/api/v1/staff/visits/{visit_id}/bill").json()["bill"]["seller"]
        assert (seller()["bill_words"], seller()["logo_url"]) == ({"total": "Grand total"}, logo_url)

        # Later changes are for later bills.
        assert owner.delete(logo, **token).json() == {"logo_url": None}
        plain = {**PROFILE, "expected_version": current["version"] + 1}
        assert put(owner, profile_url(alpha), plain).json()["profile"]["bill_words"] == {}
        assert (seller()["bill_words"], seller()["logo_url"]) == ({"total": "Grand total"}, logo_url)


def test_a_save_needs_the_version_the_form_was_loaded_with(alpha):
    owner = staff_client(alpha.owner_email)
    assert put(owner, profile_url(alpha), PROFILE).status_code == 200
    stale = put(owner, profile_url(alpha), {**PROFILE, "trade_name": "Smoke House"})
    assert (stale.status_code, stale.json()["code"]) == (409, "REVISION_CONFLICT")
    fresh = put(owner, profile_url(alpha), {**PROFILE, "trade_name": "Smoke House", "expected_version": 1})
    assert fresh.status_code == 200 and fresh.json()["profile"]["version"] == 2
    set_ctx(alpha.tenant_id, alpha.owner_id)
    audit = one("""SELECT before_state, after_state FROM audit_event WHERE action = 'legal_profile.updated'
                   ORDER BY occurred_at DESC, (after_state ->> 'version')::int DESC LIMIT 1""")
    assert (audit["before_state"]["trade_name"], audit["after_state"]["trade_name"]) == ("Smoke Kitchen", "Smoke House")


def test_the_gstin_is_checked_against_its_check_character_the_state_and_the_pan(alpha):
    owner = staff_client(alpha.owner_email)
    for change, words in (({"gstin": "29ABCDE1234F1ZX"}, "check character"),
                          ({"state_code": "27"}, "state code"),
                          ({"pan": "ABCDE1234G"}, "PAN"),
                          ({"gstin": ""}, "15 characters"),
                          ({"registration_type": "UNREGISTERED"}, "unregistered")):
        response = put(owner, profile_url(alpha), {**PROFILE, **change})
        assert (response.status_code, response.json()["code"]) == (422, "INVALID_GSTIN"), change
        assert words in response.json()["message"], change
    assert put(owner, profile_url(alpha), {**PROFILE, "fssai_number": "123"}).status_code == 400
    assert put(owner, profile_url(alpha), {**PROFILE, "certificates": [{"label": "x", "number": "1"}] * 7}).status_code == 400
    lower = put(owner, profile_url(alpha), {**PROFILE, "gstin": billing.GSTIN.lower()})   # typed in lower case
    assert lower.status_code == 200 and lower.json()["profile"]["gstin"] == billing.GSTIN
    unregistered = put(owner, profile_url(alpha), {**PROFILE, "registration_type": "UNREGISTERED", "gstin": None,
                                                   "pan": "ABCDE1234F", "expected_version": 1})
    assert unregistered.status_code == 200, unregistered.content
    assert (unregistered.json()["profile"]["gstin"], unregistered.json()["profile"]["pan"]) == (None, "ABCDE1234F")


# --- billing settings --------------------------------------------------------------------------

def test_every_role_reads_the_settings_and_only_the_owner_changes_them(alpha):
    for role, name in (("MANAGER", "meera"), ("CASHIER", "kiran"), ("WAITER", "ravi"), ("KITCHEN", "kavya")):
        _, client = member(alpha, role, name)
        body = client.get(settings_url(alpha)).json()
        assert body["settings"]["billing_mode"] == "EXTERNAL", role
        assert [entry["code"] for entry in body["tax_categories"]] == ["GST5", "GST18"]
        assert body["missing"] == ["LEGAL_PROFILE", "DEFAULT_TAX_CATEGORY"] and body["next_invoice_number"] is None
        assert save(client, alpha, tip_enabled=False).status_code == 403, role
    owner = staff_client(alpha.owner_email)
    saved = save(owner, alpha, tip_enabled=False, cashier_discount_limit_bp=500, day_start="04:00")
    assert saved.status_code == 200, saved.content
    settings = saved.json()["settings"]
    assert (settings["tip_enabled"], settings["cashier_discount_limit_bp"], settings["day_start"], settings["version"]) == (
        False, 500, "04:00:00", 2)
    stale = patch(owner, settings_url(alpha), {"expected_version": 1, "tip_enabled": True})
    assert (stale.status_code, stale.json()["code"]) == (409, "REVISION_CONFLICT")
    assert patch(owner, settings_url(alpha), {"expected_version": 2}).json()["code"] == "EMPTY_UPDATE"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    audit = one("SELECT before_state, after_state FROM audit_event WHERE action = 'billing_settings.updated'")
    assert (audit["before_state"]["tip_enabled"], audit["after_state"]["tip_enabled"]) == (True, False)
    assert event_types(alpha)[-1] == "outlet.billing_settings_updated"


def test_billing_from_dinebridge_stays_off_until_the_profile_and_the_default_category_exist(alpha):
    owner = staff_client(alpha.owner_email)
    refused = save(owner, alpha, billing_mode="DINEBRIDGE")
    assert (refused.status_code, refused.json()["code"]) == (409, "LEGAL_PROFILE_MISSING")
    assert put(owner, profile_url(alpha), PROFILE).status_code == 200
    assert owner.get(settings_url(alpha)).json()["missing"] == ["DEFAULT_TAX_CATEGORY"]
    refused = save(owner, alpha, billing_mode="DINEBRIDGE")
    assert (refused.status_code, refused.json()["code"]) == (422, "INVALID_TAX_CATEGORY")
    switched = save(owner, alpha, billing_mode="DINEBRIDGE", default_tax_category_id=str(billing.category(alpha)))
    assert switched.status_code == 200, switched.content
    body = switched.json()
    assert body["settings"]["billing_mode"] == "DINEBRIDGE" and body["missing"] == []
    assert body["next_invoice_number"].startswith("INV/") and body["next_invoice_number"].endswith("/000001")
    assert body["next_credit_note_number"].startswith("CRN/")


def test_the_mode_cannot_change_under_a_table_that_is_being_billed(alpha):
    owner = staff_client(alpha.owner_email)
    billing.profile_row(alpha)
    execute("UPDATE outlet_billing_settings SET default_tax_category_id = %s WHERE outlet_id = %s",
            [billing.category(alpha), alpha.outlet_id])
    order = billing.served_visit(alpha)   # in CHECKOUT under the external flow
    category = str(billing.category(alpha))
    refused = save(owner, alpha, billing_mode="DINEBRIDGE", default_tax_category_id=category)
    assert (refused.status_code, refused.json()["code"]) == (409, "VISITS_IN_CHECKOUT")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.cancel_checkout(order["visit_id"], alpha.owner_id)
    assert save(owner, alpha, billing_mode="DINEBRIDGE", default_tax_category_id=category).status_code == 200
    # And back: not while a bill is issued.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    bill_id = billing.raw_bill(alpha, order["visit_id"])
    refused = save(owner, alpha, billing_mode="EXTERNAL")
    assert (refused.status_code, refused.json()["code"]) == (409, "BILLS_OUTSTANDING")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("""UPDATE bill SET status = 'VOID', voided_at = now(), voided_by_id = %s, void_reason = 'Test'
               WHERE id = %s""", [alpha.owner_id, bill_id])
    assert save(owner, alpha, billing_mode="EXTERNAL").status_code == 200


def test_a_service_charge_is_switched_on_only_with_the_notice_acknowledged(alpha):
    owner = staff_client(alpha.owner_email)
    refused = save(owner, alpha, service_charge_enabled=True, service_charge_bp=1000)
    assert (refused.status_code, refused.json()["code"]) == (422, "SERVICE_CHARGE_NOTICE")
    refused = save(owner, alpha, service_charge_enabled=True, acknowledge_service_charge_notice=True)
    assert (refused.status_code, refused.json()["code"]) == (422, "INVALID_SERVICE_CHARGE")
    assert save(owner, alpha, service_charge_enabled=True, service_charge_bp=2500,
                acknowledge_service_charge_notice=True).status_code == 400   # at most 20%
    saved = save(owner, alpha, service_charge_enabled=True, service_charge_bp=1000, acknowledge_service_charge_notice=True)
    assert saved.status_code == 200 and saved.json()["settings"]["service_charge_bp"] == 1000
    assert save(owner, alpha, service_charge_bp=500).status_code == 200   # already on: no second acknowledgement


def test_two_outlets_with_one_gstin_need_different_prefixes(alpha):
    owner = staff_client(alpha.owner_email)
    second = sibling_outlet(alpha, configured=False)
    billing.enable_billing(alpha)
    billing.profile_row(second)   # the same legal entity in the same state: the same GSTIN
    refused = save(owner, second, billing_mode="DINEBRIDGE", default_tax_category_id=str(billing.category(alpha)))
    assert (refused.status_code, refused.json()["code"]) == (409, "PREFIX_IN_USE")
    refused = save(owner, second, invoice_prefix="CRN")   # the first outlet's credit-note prefix, and its own
    assert (refused.status_code, refused.json()["code"]) == (409, "PREFIX_IN_USE")
    assert save(owner, second, tip_enabled=False).status_code == 200   # unrelated settings are not held up
    switched = save(owner, second, billing_mode="DINEBRIDGE", default_tax_category_id=str(billing.category(alpha)),
                    invoice_prefix="IN2", credit_note_prefix="CN2")
    assert switched.status_code == 200, switched.content
    assert switched.json()["next_invoice_number"].startswith("IN2/")
    assert save(owner, alpha, invoice_prefix="inv").status_code == 400


# --- tax categories ----------------------------------------------------------------------------

def test_a_tenant_wide_owner_adds_and_renames_tax_categories(alpha):
    owner = staff_client(alpha.owner_email)
    _, manager = member(alpha, "MANAGER", "meera")
    url = f"/api/v1/staff/outlets/{alpha.outlet_id}/tax-categories"
    new = {"code": "GST12", "name": "Packaged snacks 12%", "rate_bp": 1200, "hsn_sac": "2106"}
    assert post(manager, url, new).status_code == 403
    assert post(owner, url, {**new, "rate_bp": 1250 + 1}).status_code == 400   # an odd number of basis points
    created = post(owner, url, new)
    assert created.status_code == 201 and created.json()["active"] is True, created.content
    assert post(owner, url, new).json()["code"] == "CATEGORY_EXISTS"
    category_url = f"/api/v1/staff/tax-categories/{created.json()['id']}"
    assert patch(manager, category_url, {"name": "Snacks"}).status_code == 403
    renamed = patch(owner, category_url, {"name": "Snacks 12%", "rate_bp": 500})   # the rate is not editable
    assert renamed.status_code == 200 and (renamed.json()["name"], renamed.json()["rate_bp"]) == ("Snacks 12%", 1200)
    assert patch(owner, category_url, {"active": False}).json()["active"] is False
    assert patch(owner, category_url, {}).status_code == 400
    billing.enable_billing(alpha)
    in_use = patch(owner, f"/api/v1/staff/tax-categories/{billing.category(alpha)}", {"active": False})
    assert (in_use.status_code, in_use.json()["code"]) == (409, "CATEGORY_IN_USE")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert [row["action"] for row in all_rows(
        "SELECT action FROM audit_event WHERE entity_type = 'tax_category' ORDER BY occurred_at, action")] == [
        "tax_category.created", "tax_category.updated", "tax_category.updated"]


def test_a_dish_takes_the_outlet_default_unless_it_names_a_category(alpha, beta):
    owner = staff_client(alpha.owner_email)
    item_url = f"/api/v1/staff/items/{alpha.item_id}"
    catalogue_url = f"/api/v1/staff/outlets/{alpha.outlet_id}/catalogue"
    catalogue = owner.get(catalogue_url).json()
    assert catalogue["items"][0]["tax_category_id"] is None and catalogue["default_tax_category_id"] is None
    assert [entry["code"] for entry in catalogue["tax_categories"]] == ["GST5", "GST18"]
    gst18 = str(billing.category(alpha, "GST18"))
    assert patch(owner, item_url, {"tax_category_id": gst18}).json()["tax_category_id"] == gst18
    assert owner.get(catalogue_url).json()["items"][0]["tax_category_id"] == gst18
    foreign = patch(owner, item_url, {"tax_category_id": str(billing.category(beta))})
    assert (foreign.status_code, foreign.json()["code"]) == (422, "INVALID_TAX_CATEGORY")
    assert patch(owner, item_url, {"tax_category_id": None}).json()["tax_category_id"] is None
    set_ctx(alpha.tenant_id, alpha.owner_id)
    changes = all_rows("""SELECT before_state, after_state FROM audit_event
                          WHERE action = 'item.tax_category_changed' ORDER BY occurred_at, before_state::text DESC""")
    assert [(row["before_state"]["tax_category_id"], row["after_state"]["tax_category_id"]) for row in changes] == [
        (None, gst18), (gst18, None)]


# --- what guests are told ----------------------------------------------------------------------

def test_the_public_config_says_who_the_seller_is_once_a_profile_exists(alpha):
    url = f"/api/v1/outlets/{alpha.outlet_id}/config"
    assert Client().get(url).json()["billing"] == {"mode": "EXTERNAL", "prices_include_tax": False, "legal": None}
    billing.enable_billing(alpha, prices_include_tax=True)
    assert Client().get(url).json()["billing"] == {
        "mode": "DINEBRIDGE", "prices_include_tax": True,
        "legal": {"legal_name": "Smoke Foods Private Limited", "trade_name": "Smoke Kitchen", "gstin": billing.GSTIN,
                  "fssai_number": billing.FSSAI, "address": "12 MG Road, Bengaluru, Karnataka 560001",
                  "certificates": []}}


def test_a_composition_seller_never_tells_guests_that_prices_include_gst(alpha):
    billing.enable_billing(alpha, "COMPOSITION", prices_include_tax=True)
    assert Client().get(f"/api/v1/outlets/{alpha.outlet_id}/config").json()["billing"]["prices_include_tax"] is False


def test_configuration_writes_are_limited_per_person(alpha, frozen_limit_clock):
    owner = staff_client(alpha.owner_email)
    for _ in range(30):
        assert patch(owner, settings_url(alpha), {"expected_version": 99, "tip_enabled": False}).status_code == 409
    limited = patch(owner, settings_url(alpha), {"expected_version": 99, "tip_enabled": False})
    assert (limited.status_code, limited.json()["code"]) == (429, "RATE_LIMITED")
    assert owner.get(settings_url(alpha)).status_code == 200   # reading is not limited by it
