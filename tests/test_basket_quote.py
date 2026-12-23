from django.test import Client

from api import staff
from api.db import execute, one
from tests import billing
from tests.factory import make_restaurant, order_body, patch, post, scan, set_ctx, staff_client

QUOTE = "/api/v1/basket/quote"


def test_setup_required_before_activation_or_order(client):
    r = make_restaurant(configured=False)
    owner = staff_client(r.owner_email)
    url = f"/api/v1/staff/outlets/{r.outlet_id}/ordering"
    assert patch(owner, url, {"ordering_enabled": True}).json()["code"] == "BILLING_SETUP_REQUIRED"
    assert not client.get(f"/api/v1/outlets/{r.outlet_id}/menu").json()["ordering_enabled"]
    csrf = scan(client, r)
    for path in (QUOTE, "/api/v1/orders"):
        response = post(client, path, order_body(r), csrf, HTTP_IDEMPOTENCY_KEY="setup-guard")
        assert response.status_code == 409 and response.json()["code"] == "BILLING_SETUP_REQUIRED"
    billing.enable_billing(r)
    assert patch(owner, url, {"ordering_enabled": True}).status_code == 200


def test_quote_and_bill_agree_and_changes_require_review(client, alpha):
    billing.enable_billing(alpha, round_to_rupee=False)
    csrf = scan(client, alpha)
    body = order_body(alpha)
    first = post(client, QUOTE, body, csrf).json()
    assert (first["subtotal_paise"], first["cgst_paise"], first["sgst_paise"], first["total_paise"]) == (
        59800, 1495, 1495, 62790)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT COUNT(*) AS n FROM dining_visit")["n"] == 0
    execute("UPDATE menu_item SET tax_category_id = %s WHERE id = %s", [billing.category(alpha, "GST18"), alpha.item_id])
    body["quote_revision"] = first["revision"]
    response = post(client, "/api/v1/orders", body, csrf, HTTP_IDEMPOTENCY_KEY="quote-old")
    assert response.status_code == 409 and response.json()["code"] == "QUOTE_CHANGED"
    body.pop("quote_revision")
    quote = post(client, QUOTE, body, csrf).json()
    assert quote["total_paise"] == 70564
    body["quote_revision"] = quote["revision"]
    order = post(client, "/api/v1/orders", body, csrf, HTTP_IDEMPOTENCY_KEY="quote-new").json()
    owner = staff_client(alpha.owner_email)
    blocked = patch(owner, f"/api/v1/staff/outlets/{alpha.outlet_id}/billing-settings",
                    {"round_to_rupee": True, "expected_version": 1})
    assert blocked.json()["code"] == "ACTIVE_ORDERS"
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE menu_item SET tax_category_id = NULL WHERE id = %s", [alpha.item_id])
    preview = owner.get(f"/api/v1/staff/visits/{order['visit_id']}/bill").json()["preview"]
    assert preview["total_paise"] == quote["total_paise"]
    set_ctx(alpha.tenant_id, alpha.owner_id)
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(order["lines"][0]["id"], alpha.owner_id, state, 2, revision, "")
    staff.start_checkout(order["visit_id"], alpha.owner_id)
    issued = post(owner, f"/api/v1/staff/visits/{order['visit_id']}/bill",
                  {"expected_total_paise": quote["total_paise"]})
    assert issued.status_code == 201, issued.content
    assert issued.json()["bill"]["total_paise"] == quote["total_paise"]


def test_unregistered_seller_has_no_gst(alpha):
    billing.enable_billing(alpha, "UNREGISTERED")
    phone = Client()
    quote = post(phone, QUOTE, order_body(alpha), scan(phone, alpha)).json()
    assert quote["total_paise"] == quote["subtotal_paise"] == 59800
    assert quote["rates_bp"] == [0]
