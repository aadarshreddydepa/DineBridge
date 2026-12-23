"""Create a fresh restaurant for one run of the browser tests in frontend/e2e.

It runs as the database owner and prints working credentials, so it refuses unless all three hold:
DJANGO_DEBUG=1, E2E_SEED=1 in the environment, and a database on this machine or in this Compose
project (E2E_SEED_REMOTE=1 lifts the last one, for a test database that lives elsewhere).

Every run gets a tenant, staff accounts and tables of its own, so the suite never depends on what
an earlier run or a person left behind, and never meets yesterday's rate limits.
"""
import hashlib
import json
import os
import secrets
import uuid

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.security.passwords import generate_seed_password
from api.management.commands.seed_local_demo import seed_demo_billing
from api.db import execute, one
from api.table_qr import table_qr_token

DISHES = [  # (category, name, dietary type, price in paise, minutes)
    ("Mains", "Paneer Tikka", "VEGETARIAN", 32000, 20),
    ("Mains", "Veg Biryani", "VEGETARIAN", 28000, 25),
    ("Drinks", "Lime Soda", "VEGAN", 9000, 5),
]
# role key -> (membership role, full name, active)
STAFF = {
    "owner": ("OWNER", "Olive Owner", True),
    "manager": ("MANAGER", "Meera Manager", True),
    "waiter": ("WAITER", "Ravi Kumar", True),
    "waiter2": ("WAITER", "Asha Rao", True),
    "kitchen": ("KITCHEN", "Kiran Cook", True),
    "cashier": ("CASHIER", "Chitra Cash", True),
    "former": ("WAITER", "Farid Former", False),  # can still sign in, has no restaurant access
}
TABLES = ("T1", "T2", "T3", "T4", "T5", "T6")
LOCAL_HOSTS = {"", "127.0.0.1", "localhost", "::1", "db"}  # "db" is the Compose service; "" is libpq's local socket


def is_local_host(host):
    """Whether a database HOST is this machine, a Unix socket directory, or the Compose `db` service."""
    host = host or ""
    return host in LOCAL_HOSTS or host.startswith("/")


class Command(BaseCommand):
    help = "Seed a throwaway restaurant for the Playwright suite and print its details as JSON (DEBUG, E2E_SEED=1, local database)"

    def add_arguments(self, parser):
        parser.add_argument("--without-billing", action="store_true")

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("End-to-end seeding is disabled when DJANGO_DEBUG=0.")
        if os.environ.get("E2E_SEED") != "1":
            raise CommandError("End-to-end seeding must be asked for: set E2E_SEED=1.")
        host = settings.DATABASES["default"].get("HOST")
        if not is_local_host(host) and os.environ.get("E2E_SEED_REMOTE") != "1":
            raise CommandError(f"End-to-end seeding refuses the database host {host!r}: it is not local. "
                               "Set E2E_SEED_REMOTE=1 if that database is a throwaway one.")
        suffix = uuid.uuid4().hex[:8]
        password = generate_seed_password()
        hashed = make_password(password)
        with transaction.atomic():
            tenant = one("INSERT INTO tenant(slug, legal_name) VALUES (%s, %s) RETURNING id",
                         [f"e2e-{suffix}", f"E2E {suffix}"])["id"]
            brand = one("""INSERT INTO brand(tenant_id, slug, display_name) VALUES (%s, %s, 'E2E Kitchen')
                           RETURNING id""", [tenant, f"e2e-{suffix}"])["id"]
            # visit_gate NONE: the suite switches the gate itself where a test needs one.
            outlet = one("""INSERT INTO outlet(tenant_id, brand_id, slug, name, ordering_enabled, visit_gate)
                            VALUES (%s, %s, 'main', 'Main Room', true, 'NONE') RETURNING id""", [tenant, brand])["id"]
            staff = {}
            for key, (role, full_name, active) in STAFF.items():
                email = f"{key}-{suffix}@e2e.invalid"
                user = one("INSERT INTO staff_user(email, password, full_name) VALUES (%s, %s, %s) RETURNING id",
                           [email, hashed, full_name])["id"]
                execute("""INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role, active)
                           VALUES (%s, %s, %s, %s, %s)""",
                        [user, tenant, None if role == "OWNER" else outlet, role, active])
                staff[key] = {"email": email, "full_name": full_name, "id": str(user)}
            if not options["without_billing"]:
                seed_demo_billing(tenant, outlet)
            categories = {}
            for order, name in enumerate(dict.fromkeys(dish[0] for dish in DISHES)):
                categories[name] = one("""INSERT INTO menu_category(tenant_id, brand_id, name, display_order)
                                          VALUES (%s, %s, %s, %s) RETURNING id""", [tenant, brand, name, order])["id"]
            for category, name, diet, price, minutes in DISHES:
                item = one("""INSERT INTO menu_item(tenant_id, brand_id, category_id, name, description, dietary_type)
                              VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                           [tenant, brand, categories[category], name, f"{name}, made for the browser tests.", diet])["id"]
                variant = one("""INSERT INTO item_variant(tenant_id, brand_id, item_id, name)
                                 VALUES (%s, %s, %s, 'Regular') RETURNING id""", [tenant, brand, item])["id"]
                execute("""INSERT INTO outlet_offering(tenant_id, brand_id, outlet_id, variant_id, price_paise,
                                                       estimate_max_minutes)
                           VALUES (%s, %s, %s, %s, %s, %s)""", [tenant, brand, outlet, variant, price, minutes])
            tables = []
            for label in TABLES:
                table_id, nonce = uuid.uuid4(), secrets.token_bytes(32)
                raw = table_qr_token(table_id, nonce)
                execute("""INSERT INTO dining_table(id, tenant_id, outlet_id, label, qr_token_hash, qr_nonce)
                           VALUES (%s, %s, %s, %s, %s, %s)""",
                        [table_id, tenant, outlet, label, hashlib.sha256(raw.encode()).digest(), nonce])
                tables.append({"label": label, "id": str(table_id), "qr_path": f"/q/{raw}"})
        return json.dumps({"tenant_slug": f"e2e-{suffix}", "outlet_id": str(outlet), "password": password,
                           "staff": staff, "tables": tables, "dishes": [dish[1] for dish in DISHES]}, indent=2)
