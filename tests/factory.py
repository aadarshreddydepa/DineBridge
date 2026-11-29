"""Seed helpers. Every helper sets the tenant context it needs (required once RLS is on)."""
import hashlib
import json
import uuid
from dataclasses import dataclass

from django.contrib.auth.hashers import make_password

from api.db import execute, one

PASSWORD = "correct-horse-battery"


def set_ctx(tenant_id=None, staff_id=None):
    execute("SELECT set_config('app.tenant_id', %s, false), set_config('app.staff_id', %s, false)",
            [str(tenant_id or ""), str(staff_id or "")])


@dataclass
class Restaurant:
    tenant_id: uuid.UUID
    brand_id: uuid.UUID
    outlet_id: uuid.UUID
    category_id: uuid.UUID
    item_id: uuid.UUID
    variant_id: uuid.UUID
    offering_id: uuid.UUID
    table_id: uuid.UUID
    qr_raw: str
    owner_id: uuid.UUID
    owner_email: str


def make_restaurant(slug="alpha", display_name="Smoke Kitchen"):
    tenant_id, owner_id = uuid.uuid4(), uuid.uuid4()
    set_ctx(tenant_id, owner_id)
    execute("INSERT INTO tenant(id, slug, legal_name) VALUES (%s, %s, %s)", [tenant_id, slug, f"{slug} foods"])
    brand = one("INSERT INTO brand(tenant_id, slug, display_name) VALUES (%s, %s, %s) RETURNING id",
                [tenant_id, slug, display_name])
    outlet_id = make_outlet_row(tenant_id, brand["id"], "one")
    category = one("INSERT INTO menu_category(tenant_id, brand_id, name) VALUES (%s, %s, 'Mains') RETURNING id",
                   [tenant_id, brand["id"]])
    item = one("""INSERT INTO menu_item(tenant_id, brand_id, category_id, name)
                  VALUES (%s, %s, %s, 'Biryani') RETURNING id""", [tenant_id, brand["id"], category["id"]])
    variant = one("""INSERT INTO item_variant(tenant_id, brand_id, item_id, name)
                     VALUES (%s, %s, %s, 'Regular') RETURNING id""", [tenant_id, brand["id"], item["id"]])
    offering = one("""INSERT INTO outlet_offering(tenant_id, brand_id, outlet_id, variant_id,
                                                  price_paise, estimate_max_minutes)
                      VALUES (%s, %s, %s, %s, 29900, 30) RETURNING id""",
                   [tenant_id, brand["id"], outlet_id, variant["id"]])
    qr_raw = f"{slug}-qr-token-with-enough-entropy-for-test"
    table = one("""INSERT INTO dining_table(tenant_id, outlet_id, label, qr_token_hash)
                   VALUES (%s, %s, 'T1', %s) RETURNING id""",
                [tenant_id, outlet_id, hashlib.sha256(qr_raw.encode()).digest()])
    owner_email = f"owner@{slug}.invalid"
    execute("INSERT INTO staff_user(id, email, password, full_name) VALUES (%s, %s, %s, %s)",
            [owner_id, owner_email, make_password(PASSWORD), f"{slug} owner"])
    execute("INSERT INTO staff_membership(user_id, tenant_id, role) VALUES (%s, %s, 'OWNER')", [owner_id, tenant_id])
    return Restaurant(tenant_id, brand["id"], outlet_id, category["id"], item["id"], variant["id"],
                      offering["id"], table["id"], qr_raw, owner_id, owner_email)


def make_outlet_row(tenant_id, brand_id, slug):
    return one("""INSERT INTO outlet(tenant_id, brand_id, slug, name, ordering_enabled)
                  VALUES (%s, %s, %s, %s, true) RETURNING id""", [tenant_id, brand_id, slug, slug.title()])["id"]


def make_staff(restaurant, role, email, password=PASSWORD):
    """Outlet-scoped member, except OWNER which is tenant-wide. Returns (user_id, membership_id)."""
    user_id = uuid.uuid4()
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    execute("INSERT INTO staff_user(id, email, password, full_name) VALUES (%s, %s, %s, %s)",
            [user_id, email, make_password(password), email.split("@")[0]])
    membership = one("""INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role)
                        VALUES (%s, %s, %s, %s) RETURNING id""",
                     [user_id, restaurant.tenant_id,
                      None if role == "OWNER" else restaurant.outlet_id, role])
    return user_id, membership["id"]


def post(client, path, body, csrf="", **headers):
    return client.post(path, data=json.dumps(body), content_type="application/json",
                       HTTP_X_CSRFTOKEN=csrf, **headers)


def patch(client, path, body, csrf=""):
    return client.patch(path, data=json.dumps(body), content_type="application/json",
                        HTTP_X_CSRFTOKEN=csrf)


def login(client, email, password=PASSWORD):
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    response = post(client, "/api/v1/staff/login", {"email": email, "password": password}, csrf)
    assert response.status_code == 200, response.content
    return csrf


def scan_and_order(client, restaurant, key="order-key-one"):
    assert client.get(f"/q/{restaurant.qr_raw}").status_code == 302
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    body = {"lines": [{"offering_id": str(restaurant.offering_id), "quantity": 2, "expected_version": 1,
                       "expected_price_paise": 29900, "option_ids": [], "notes": "Mild"}]}
    response = post(client, "/api/v1/orders", body, csrf, HTTP_IDEMPOTENCY_KEY=key)
    assert response.status_code == 201, response.content
    return response.json()
