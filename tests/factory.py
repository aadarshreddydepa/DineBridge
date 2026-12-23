"""Seed helpers. Every helper sets the tenant context it needs (required once RLS is on)."""
import hashlib
import json
import uuid
from dataclasses import dataclass, replace

from django.contrib.auth.hashers import make_password

from api.db import all_rows, execute, one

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


def make_restaurant(slug="alpha", display_name="Smoke Kitchen", *, configured=True):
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
    restaurant = Restaurant(tenant_id, brand["id"], outlet_id, category["id"], item["id"], variant["id"],
                            offering["id"], table["id"], qr_raw, owner_id, owner_email)
    if configured:
        configure_external(restaurant)
    return restaurant


def configure_external(r):
    from tests import billing
    billing.profile_row(r)
    execute("UPDATE outlet_billing_settings SET default_tax_category_id = %s WHERE outlet_id = %s",
            [billing.category(r), r.outlet_id])


def make_outlet_row(tenant_id, brand_id, slug, visit_gate="NONE"):
    """NONE unless a test asks otherwise, so the phase 1 and 2 suites keep their meaning: the
    database default for new outlets is ACCEPT_FIRST_ORDER."""
    return one("""INSERT INTO outlet(tenant_id, brand_id, slug, name, ordering_enabled, visit_gate)
                  VALUES (%s, %s, %s, %s, true, %s) RETURNING id""",
               [tenant_id, brand_id, slug, slug.title(), visit_gate])["id"]


def sibling_outlet(restaurant, slug="two", *, configured=True):
    """A second outlet of the same tenant and brand, with its own offering and table. Returns the
    restaurant as seen from there: its outlet, offering, table and QR are the sibling's."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    outlet_id = make_outlet_row(restaurant.tenant_id, restaurant.brand_id, slug)
    offering = one("""INSERT INTO outlet_offering(tenant_id, brand_id, outlet_id, variant_id,
                                                  price_paise, estimate_max_minutes)
                      VALUES (%s, %s, %s, %s, 29900, 30) RETURNING id""",
                   [restaurant.tenant_id, restaurant.brand_id, outlet_id, restaurant.variant_id])
    there = replace(restaurant, outlet_id=outlet_id, offering_id=offering["id"])
    if configured:
        configure_external(there)
    table_id, qr_raw = make_table(there, "S1")
    return replace(there, table_id=table_id, qr_raw=qr_raw)


def set_gate(restaurant, gate):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    execute("UPDATE outlet SET visit_gate = %s WHERE id = %s", [gate, restaurant.outlet_id])


def make_table(restaurant, label):
    """Another table of the restaurant's outlet. Returns (table_id, qr_raw)."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    qr_raw = f"{label}-{uuid.uuid4().hex}-qr-token-for-test"
    table = one("""INSERT INTO dining_table(tenant_id, outlet_id, label, qr_token_hash)
                   VALUES (%s, %s, %s, %s) RETURNING id""",
                [restaurant.tenant_id, restaurant.outlet_id, label, hashlib.sha256(qr_raw.encode()).digest()])
    return table["id"], qr_raw


def make_staff(restaurant, role, email, password=PASSWORD, full_name=None):
    """Outlet-scoped member, except OWNER which is tenant-wide. Returns (user_id, membership_id)."""
    user_id = uuid.uuid4()
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    execute("INSERT INTO staff_user(id, email, password, full_name) VALUES (%s, %s, %s, %s)",
            [user_id, email, make_password(password), full_name or email.split("@")[0]])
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


def put(client, path, body, csrf=""):
    return client.put(path, data=json.dumps(body), content_type="application/json",
                      HTTP_X_CSRFTOKEN=csrf)


def login(client, email, password=PASSWORD):
    csrf = client.get("/api/v1/csrf").json()["csrf_token"]
    response = post(client, "/api/v1/staff/login", {"email": email, "password": password}, csrf)
    assert response.status_code == 200, response.content
    return csrf


def scan(client, restaurant, qr_raw=None):
    """Scan a table QR (the restaurant's first table unless qr_raw is given). Returns the CSRF token."""
    assert client.get(f"/q/{qr_raw or restaurant.qr_raw}").status_code == 302
    return client.get("/api/v1/csrf").json()["csrf_token"]


def order_body(restaurant, quantity=2, notes="Mild"):
    return {"lines": [{"offering_id": str(restaurant.offering_id), "quantity": quantity, "expected_version": 1,
                       "expected_price_paise": 29900, "option_ids": [], "notes": notes}]}


def scan_and_order(client, restaurant, key="order-key-one", qr_raw=None):
    csrf = scan(client, restaurant, qr_raw)
    response = post(client, "/api/v1/orders", order_body(restaurant), csrf, HTTP_IDEMPOTENCY_KEY=key)
    assert response.status_code == 201, response.content
    return response.json()


def staff_client(email):
    """A signed-in staff browser. It does not enforce CSRF, so requests need no token."""
    from django.test import Client
    client = Client()
    login(client, email)
    return client


def member(restaurant, role, name):
    """A member called name ("ravi" becomes "Ravi Tester") with a signed-in browser.
    Returns (user_id, client)."""
    email = f"{name}@{restaurant.owner_email.split('@')[1]}"
    user_id, _ = make_staff(restaurant, role, email, full_name=f"{name.title()} Tester")
    return user_id, staff_client(email)


def go_on_duty(client, restaurant):
    response = put(client, f"/api/v1/staff/outlets/{restaurant.outlet_id}/duty", {"on_duty": True})
    assert response.status_code == 200, response.content


def event_types(restaurant):
    """Every event type of the restaurant's outlet, oldest first."""
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return [row["event_type"] for row in all_rows(
        "SELECT event_type FROM domain_event WHERE outlet_id = %s ORDER BY id", [restaurant.outlet_id])]


def enable_games(restaurant, enabled=True, **fields):
    """Switch games on (or set any settings column) for the restaurant's outlet, as its owner."""
    from psycopg.types.json import Jsonb

    from api.games import config
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    fields = {"enabled": enabled, **fields}
    if "quiet_hours" in fields:
        fields["quiet_hours"] = Jsonb(fields["quiet_hours"])
    assignments = ", ".join(f"{column} = %s" for column in fields)
    assert execute(f"UPDATE outlet_games_settings SET {assignments} WHERE outlet_id = %s",
                   [*fields.values(), restaurant.outlet_id]) == 1
    config.forget(restaurant.outlet_id)


def access_of(client, restaurant):
    """The browser_access row behind a guest client's cookie, as guest_route hands it to a view."""
    set_ctx(restaurant.tenant_id)
    token_hash = hashlib.sha256(client.cookies["db_access"].value.encode()).digest()
    return one("""SELECT id, tenant_id, outlet_id, table_id, visit_id, expected_visit_number, expires_at, revoked_at
                  FROM browser_access WHERE token_hash = %s""", [token_hash])
