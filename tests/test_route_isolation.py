"""Every staff route, called by tenant A's owner with tenant B's IDs, must refuse and change nothing."""
import re
import uuid

from django.test import Client
from django.urls import get_resolver

from api import staff
from api.db import one
from tests import billing
from tests.factory import login, make_table, post, scan_and_order, set_ctx


def _beta_ids(beta):
    guest = Client()
    order = scan_and_order(guest, beta)
    request_id = post(guest, "/api/v1/service-requests", {"kind": "WAITER"}).json()["id"]
    set_ctx(beta.tenant_id, beta.owner_id)
    group = one("""INSERT INTO modifier_group(tenant_id, brand_id, variant_id, name)
                   VALUES (%s, %s, %s, 'Extras') RETURNING id""",
                [beta.tenant_id, beta.brand_id, beta.variant_id])
    membership = one("SELECT id FROM staff_membership WHERE user_id = %s", [beta.owner_id])
    adjustment = billing.insert("visit_adjustment", {
        "tenant_id": beta.tenant_id, "outlet_id": beta.outlet_id, "visit_id": order["visit_id"],
        "kind": "SERVICE_CHARGE", "method": "PERCENT", "value_bp": 1000, "created_by_id": beta.owner_id})
    # Food at the pass, so that tenant B has a delivery task to aim at.
    staff.progress_line(order["lines"][0]["id"], beta.owner_id, "PREPARING", 2, 1, "")
    staff.progress_line(order["lines"][0]["id"], beta.owner_id, "READY", 2, 2, "")
    delivery = one("SELECT id FROM delivery_task")
    # A second table whose visit has an issued bill.
    billing.enable_billing(beta)
    _, qr_raw = make_table(beta, "T2")
    _, bill_id = billing.billed_visit(beta, qr_raw=qr_raw, key="isolation-bill")
    billing.pay(beta, bill_id, 10000)   # a part payment: the bill stays open
    payment = one("SELECT id FROM payment")
    return {
        "outlet_id": beta.outlet_id, "tenant_id": beta.tenant_id, "report": "sales", "match_id": "isolation-game", "brand_id": beta.brand_id, "category_id": beta.category_id,
        "attempt_id": uuid.uuid4(), "tip_id": uuid.uuid4(),
        "item_id": beta.item_id, "variant_id": beta.variant_id, "group_id": group["id"],
        "table_id": beta.table_id, "visit_id": order["visit_id"], "order_id": order["id"],
        "line_id": order["lines"][0]["id"], "request_id": request_id,
        "membership_id": membership["id"], "delivery_id": delivery["id"], "offering_id": beta.offering_id, "image_id": uuid.uuid4(),
        "tax_category_id": billing.category(beta), "adjustment_id": adjustment["id"],
        "bill_id": bill_id, "payment_id": payment["id"],
    }


def _fingerprint(beta):
    set_ctx(beta.tenant_id, beta.owner_id)
    return one("""SELECT (SELECT count(*) FROM audit_event) AS audits,
                         (SELECT count(*) FROM domain_event) AS events,
                         (SELECT count(*) FROM staff_membership) AS members,
                         (SELECT max(updated_at) FROM menu_item) AS item_changed""")


def test_staff_routes_refuse_another_tenants_ids(alpha, beta):
    ids = _beta_ids(beta)
    before = _fingerprint(beta)
    attacker = Client()
    login(attacker, alpha.owner_email)
    checked = 0
    for pattern in get_resolver().url_patterns:
        if getattr(pattern.callback, "route_kind", None) != "staff":
            continue
        route = str(pattern.pattern)
        if "<" not in route:
            continue  # no entity in the URL: the route acts only on the caller's own account
        # A KeyError here means a new URL parameter: add tenant B's ID for it to _beta_ids.
        path = "/" + re.sub(r"<\w+:(\w+)>", lambda match: str(ids[match.group(1)]), route)
        for method in ("get", "post", "put", "patch", "delete"):
            if not hasattr(pattern.callback.cls, method):
                continue
            if method == "get":
                response = attacker.get(path)
            else:
                response = getattr(attacker, method)(path, data="{}", content_type="application/json")
            # Every ID exists, so a 404 could only come from a view that ran without authorization.
            label = f"{method.upper()} {path} -> {response.status_code} {response.content[:200]!r}"
            assert response.status_code == 403, label
            assert response.json()["code"] == "FORBIDDEN", label
            checked += 1
    assert checked == 101
    assert _fingerprint(beta) == before
