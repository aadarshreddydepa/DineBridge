import uuid

import psycopg
import pytest
from django.conf import settings
from django.db import DatabaseError, transaction
from django.test import Client, RequestFactory

from api import services, staff
from api.billing import links, service as billing_service
from api.billing.payments import PaymentService
from api.db import all_rows, execute, one
from api.errors import DomainError
from database.migrate import connection_options
from tests import billing
from tests.factory import make_staff, make_table, post, scan_and_order, set_ctx

# Tables protected by RLS that have no tenant_id column of their own.
NON_TENANT_RLS = {"tenant", "staff_user", "staff_session", "staff_credential_token", "outbox_entry", "gst_state",
                  "whatsapp_receipt_suppression"}
LEDGERS = ("audit_event", "domain_event", "line_progress_event")
# Every table with a tenant_id column. test_rows_of_another_tenant_are_invisible gives tenant B
# a row in each one first, so "tenant A sees nothing" is never true merely because nothing exists.
TENANT_TABLES = (
    "audit_event", "bill", "bill_adjustment", "bill_email_receipt", "bill_line", "bill_share_link", "bill_tax_group",
    "bill_whatsapp_receipt", "brand",
    "browser_access", "closure_record", "credit_note", "delivery_task", "dining_table", "dining_visit",
    "domain_event", "domain_mapping", "floor_duty", "game_match", "invoice_series", "item_variant", "line_modifier",
    "gateway_account", "gateway_event", "gateway_refund", "outlet_payment_settings", "payment_attempt", "refund_request",
    "line_progress_event", "media_asset", "menu_category", "menu_item", "menu_item_image", "modifier_group",
    "modifier_option", "order_line", "orders", "outlet", "outlet_billing_settings", "outlet_brand_override",
    "outlet_event_mutex", "outlet_games_settings", "outlet_legal_profile", "outlet_modifier", "outlet_offering", "payment",
    "report_activity_day", "report_item_activity_day", "report_order_hour_day", "report_progress_activity_day",
    "service_request", "staff_membership", "tax_category", "tip", "tip_share", "upi_claim", "visit_adjustment",
)


def _tenant_tables():
    return [row["table_name"] for row in all_rows(
        """SELECT c.table_name FROM information_schema.columns c
           JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name
           WHERE c.table_schema = 'public' AND c.column_name = 'tenant_id' AND t.table_type = 'BASE TABLE'
           ORDER BY c.table_name""")]


def _can(table, privilege):
    return one("SELECT has_table_privilege(current_user, %s, %s) AS ok", [table, privilege])["ok"]


def test_api_connects_as_the_restricted_role():
    role = one("SELECT current_user::text AS name, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
    assert role == {"name": "dinebridge_app", "rolsuper": False, "rolbypassrls": False}
    assert one("SELECT count(*) AS n FROM pg_tables WHERE schemaname = 'public' AND tableowner = current_user")["n"] == 0
    assert one("SELECT has_table_privilege(current_user, 'schema_migration', 'SELECT') AS ok")["ok"] is False


def test_ledgers_are_insert_only_and_credential_tokens_are_unreachable():
    for table in LEDGERS:
        assert _can(table, "INSERT") is True, table
        assert _can(table, "UPDATE") is False, table
        assert _can(table, "DELETE") is False, table
    assert _can("staff_credential_token", "SELECT") is False
    # Billing attestations: written once, read back, never rewritten.
    assert _can("closure_record", "INSERT") is True
    assert _can("closure_record", "SELECT") is True
    assert _can("closure_record", "UPDATE") is False
    assert _can("closure_record", "DELETE") is False


def test_floor_tables_are_written_but_never_deleted_from():
    """Migration 008 gives the API role full DML on every new table; these revoke DELETE."""
    for table in ("floor_duty", "delivery_task"):
        assert (_can(table, "SELECT"), _can(table, "INSERT"), _can(table, "UPDATE")) == (True, True, True), table
        assert _can(table, "DELETE") is False, table


def test_reference_data_is_read_only_for_the_api_role():
    """gst_state has no tenant: everyone reads it, only a migration changes it."""
    assert (_can("gst_state", "SELECT"), _can("gst_state", "INSERT"), _can("gst_state", "UPDATE"),
            _can("gst_state", "DELETE")) == (True, False, False, False)
    set_ctx()
    assert one("SELECT count(*) AS n FROM gst_state")["n"] == 36
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("UPDATE gst_state SET uses_utgst = true WHERE code = '29'")


def test_every_table_is_protected():
    """A new table fails here until its migration enables RLS and adds a policy."""
    tables = {row["relname"]: row for row in all_rows(
        """SELECT c.relname, c.relrowsecurity,
                  (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relkind = 'r'""")}
    expected = set(_tenant_tables()) | NON_TENANT_RLS
    assert set(tables) - expected == {"schema_migration"}
    assert [name for name in sorted(expected) if not tables[name]["relrowsecurity"]] == []
    # These two tables have no policy on purpose: only definer functions reach them.
    definer_only = {"staff_credential_token", "whatsapp_receipt_suppression"}
    assert [name for name in sorted(expected - definer_only) if tables[name]["policies"] == 0] == []


def _seed_every_tenant_table(r):
    """One row or more in every table of TENANT_TABLES, through the API and services where they own the write."""
    set_ctx(r.tenant_id, r.owner_id)
    scope = [r.tenant_id, r.brand_id]
    group = one("""INSERT INTO modifier_group(tenant_id, brand_id, variant_id, name)
                   VALUES (%s, %s, %s, 'Extras') RETURNING id""", [*scope, r.variant_id])["id"]
    option = one("""INSERT INTO modifier_option(tenant_id, brand_id, group_id, name)
                    VALUES (%s, %s, %s, 'Raita') RETURNING id""", [*scope, group])["id"]
    execute("INSERT INTO outlet_modifier(tenant_id, brand_id, outlet_id, option_id) VALUES (%s, %s, %s, %s)",
            [*scope, r.outlet_id, option])
    asset = one("""INSERT INTO media_asset(tenant_id, storage_key, mime_type, size_bytes)
                   VALUES (%s, 'seed.png', 'image/png', 1) RETURNING id""", [r.tenant_id])["id"]
    execute("INSERT INTO menu_item_image(tenant_id, brand_id, item_id, asset_id) VALUES (%s, %s, %s, %s)",
            [*scope, r.item_id, asset])
    execute("INSERT INTO outlet_brand_override(outlet_id, tenant_id, display_name) VALUES (%s, %s, 'Seeded')",
            [r.outlet_id, r.tenant_id])
    execute("INSERT INTO domain_mapping(tenant_id, hostname, brand_id) VALUES (%s, %s, %s)",
            [r.tenant_id, r.owner_email.split("@")[1], r.brand_id])
    execute("""INSERT INTO floor_duty(tenant_id, outlet_id, user_id, on_duty_until)
               VALUES (%s, %s, %s, now() + interval '1 hour')""", [r.tenant_id, r.outlet_id, r.owner_id])

    guest = Client()
    assert guest.get(f"/q/{r.qr_raw}").status_code == 302
    line = {"offering_id": str(r.offering_id), "quantity": 2, "expected_version": 1,
            "expected_price_paise": 29900, "option_ids": [str(option)], "notes": ""}
    placed = post(guest, "/api/v1/orders", {"lines": [line]}, HTTP_IDEMPOTENCY_KEY="seed-order")
    assert placed.status_code == 201, placed.content
    order = placed.json()
    request = post(guest, "/api/v1/service-requests", {"kind": "WAITER"})
    assert request.status_code == 201, request.content

    set_ctx(r.tenant_id, r.owner_id)
    line_id = order["lines"][0]["id"]
    for revision, state in enumerate(("PREPARING", "READY", "SERVED"), start=1):
        staff.progress_line(line_id, r.owner_id, state, 2, revision, None)
    staff.resolve_request(request.json()["id"], r.owner_id)
    # outlet_games_settings has its row from the outlet trigger; a finished match is recorded here.
    execute("""INSERT INTO game_match(tenant_id, outlet_id, game, mode, table_id, visit_id, players,
                                      started_at, ended_at, end_reason, outcome)
               VALUES (%s, %s, 'PAIRS', 'TABLE', %s, %s, 2, now(), now(), 'FINISHED', 'NONE')""",
            [r.tenant_id, r.outlet_id, r.table_id, order["visit_id"]])
    staff.start_checkout(order["visit_id"], r.owner_id)
    staff.complete_billing(order["visit_id"], r.owner_id, {
        "external_bill_ref": "B-1", "external_total_paise": 59800, "payment_method_label": "Cash"})
    # Use the billing services for these committed rows so the ledger remains verifiable.
    billing.enable_billing(r)
    _, qr_raw = make_table(r, "S2")
    bill_visit = billing.served_visit(r, qr_raw=qr_raw, key="seed-bill-order")["visit_id"]
    billing_service.add_adjustment(bill_visit, r.owner_id, {"OWNER"}, {
        "kind": "BILL_DISCOUNT", "method": "FIXED", "value_paise": 1800, "reason": "Regular guest",
    })
    bill_id = billing.issue(r, bill_visit)
    total = one("SELECT total_paise FROM bill WHERE id = %s", [bill_id])["total_paise"]
    tender = {"method": "CASH", "amount_paise": total}
    PaymentService.record(bill_id, [tender], {"amount_paise": 5000}, r.owner_id, "seed-bill-payment")
    PaymentService.credit_note(bill_id, r.owner_id, "Guest was charged twice", [tender], "seed-bill-credit")
    links.create(bill_id, r.owner_id, RequestFactory().get("/", HTTP_HOST="localhost"))
    receipt = one("""SELECT reserve_bill_email(a.id, %s, sha256('isolation test'::bytea), 'v1') AS id
                     FROM browser_access a JOIN bill b ON a.visit_id = b.visit_id
                     WHERE b.id = %s""", [bill_id, bill_id])
    assert receipt and receipt["id"]
    execute("""INSERT INTO upi_claim(tenant_id, outlet_id, bill_id, browser_access_id, amount_paise)
               SELECT b.tenant_id, b.outlet_id, b.id, a.id, b.total_paise
               FROM browser_access a JOIN bill b ON a.visit_id = b.visit_id WHERE b.id = %s""", [bill_id])
    whatsapp = one("""SELECT reserve_bill_whatsapp(a.id, b.id, sha256('whatsapp isolation test'::bytea), 'v1') AS id
                      FROM browser_access a JOIN bill b ON a.visit_id = b.visit_id WHERE b.id = %s""", [bill_id])
    assert whatsapp and whatsapp["id"]


def _seed_rollup_tables(restaurant):
    # The API role can read snapshots. Use the same role as the backfill command to seed them.
    with psycopg.connect(**connection_options(settings.DATABASES["default"]["NAME"])) as owner:
        day, = owner.execute("SELECT outlet_business_date(%s, now()) - 1", [restaurant.outlet_id]).fetchone()
        scope = (restaurant.tenant_id, restaurant.outlet_id, day)
        owner.execute("""INSERT INTO report_activity_day(tenant_id, outlet_id, business_date, timezone, day_start, computed_at)
                         VALUES (%s, %s, %s, 'Asia/Kolkata', '04:00', now())""", scope)
        owner.execute("""INSERT INTO report_item_activity_day(tenant_id, outlet_id, business_date,
                                                               offering_id, served_units, cancelled_units)
                         VALUES (%s, %s, %s, %s, 2, 0)""", (*scope, restaurant.offering_id))
        owner.execute("""INSERT INTO report_order_hour_day(tenant_id, outlet_id, business_date, hour, orders, ordered_units)
                         VALUES (%s, %s, %s, 12, 1, 2)""", scope)
        owner.execute("""INSERT INTO report_progress_activity_day(tenant_id, outlet_id, business_date, actor_id, kind,
                                                                   bucket, samples, averaged_samples, sum_seconds)
                         VALUES (%s, %s, %s, %s, 'SERVED', -1, 2, 0, 0)""", (*scope, restaurant.owner_id))
        _seed_gateway_tables(owner, restaurant)


def _seed_gateway_tables(owner, restaurant):
    merchant_id = uuid.uuid4()
    scope = (restaurant.tenant_id, restaurant.outlet_id)
    owner.execute("""INSERT INTO gateway_account(id, tenant_id, outlet_id, label, mode, public_key_id,
                     api_secret_cipher, webhook_secret_cipher, hook_slug, created_by_id)
                     VALUES (%s,%s,%s,'Fixture','TEST','rzp_test_fixture',%s,%s,%s,%s)""",
                  [merchant_id, *scope, uuid.uuid4().bytes * 3, uuid.uuid4().bytes * 3, uuid.uuid4().hex, restaurant.owner_id])
    bill_id, access_id = owner.execute("""SELECT b.id, a.id FROM bill b JOIN browser_access a ON a.visit_id = b.visit_id
                                           WHERE b.outlet_id = %s LIMIT 1""", [restaurant.outlet_id]).fetchone()
    attempt_id, = owner.execute("""INSERT INTO payment_attempt(tenant_id, outlet_id, bill_id, gateway_account_id,
                          browser_access_id, amount_paise, idempotency_key)
                          VALUES (%s,%s,%s,%s,%s,100,'isolation-payment') RETURNING id""",
                                [*scope, bill_id, merchant_id, access_id]).fetchone()
    owner.execute("""INSERT INTO gateway_event(tenant_id, outlet_id, gateway_account_id, body_sha256, kind)
                     VALUES (%s,%s,%s,sha256(%s),'IGNORED')""", [*scope, merchant_id, uuid.uuid4().bytes])
    request_id, = owner.execute("""INSERT INTO refund_request(tenant_id, outlet_id, kind, reason, idempotency_key)
                                VALUES (%s,%s,'UNAPPLIED','Isolation fixture','isolation-refund') RETURNING id""", scope).fetchone()
    owner.execute("""INSERT INTO gateway_refund(tenant_id, outlet_id, refund_request_id, attempt_id, gateway_account_id,
                     automatic, provider_payment_id, amount_paise) VALUES (%s,%s,%s,%s,%s,true,'pay_fixture',100)""",
                  [*scope, request_id, attempt_id, merchant_id])


@pytest.mark.django_db(transaction=True)
def test_rows_of_another_tenant_are_invisible(alpha, beta):
    _seed_every_tenant_table(beta)
    _seed_rollup_tables(beta)
    assert set(_tenant_tables()) - set(TENANT_TABLES) == set(), "seed the new table in _seed_every_tenant_table"
    set_ctx(beta.tenant_id, beta.owner_id)
    for table in TENANT_TABLES:
        assert one(f"SELECT count(*) AS n FROM {table}")["n"] > 0, f"{table}: nothing to hide"
    for table in TENANT_TABLES:
        for staff_id in (None, alpha.owner_id):  # a guest or public request, then a signed-in owner
            set_ctx(alpha.tenant_id, staff_id)
            assert one(f"SELECT count(*) AS n FROM {table} WHERE tenant_id = %s", [beta.tenant_id])["n"] == 0, table
        set_ctx()
        assert one(f"SELECT count(*) AS n FROM {table}")["n"] == 0, table
    set_ctx(beta.tenant_id)
    assert one("SELECT count(*) AS n FROM orders")["n"] == 2   # the seed places two orders, on two tables


def test_cross_tenant_writes_are_rejected(alpha, beta):
    set_ctx(alpha.tenant_id)
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("INSERT INTO menu_category(tenant_id, brand_id, name) VALUES (%s, %s, 'x')",
                [beta.tenant_id, beta.brand_id])
    assert execute("UPDATE menu_item SET name = 'hacked' WHERE id = %s", [beta.item_id]) == 0
    assert execute("UPDATE tenant SET legal_name = 'hacked' WHERE id = %s", [beta.tenant_id]) == 0


def test_staff_accounts_are_isolated(alpha, beta):
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT id FROM staff_user WHERE id = %s", [beta.owner_id]) is None
    assert one("SELECT id FROM staff_membership WHERE user_id = %s", [beta.owner_id]) is None
    assert execute("UPDATE staff_user SET password = 'x' WHERE id = %s", [beta.owner_id]) == 0
    assert one("SELECT id FROM staff_user WHERE id = %s", [alpha.owner_id]) is not None


def test_staff_accounts_need_a_signed_in_staff_member(alpha):
    """A guest's QR session or a public menu request sets only the tenant."""
    waiter_id, _ = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM staff_user")["n"] == 0
    assert one("SELECT count(*) AS n FROM staff_membership")["n"] == 0
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("INSERT INTO staff_user(email, password) VALUES ('intruder@alpha.invalid', '!')")
    with pytest.raises(DatabaseError), transaction.atomic():
        execute("INSERT INTO staff_membership(user_id, tenant_id, role) VALUES (%s, %s, 'OWNER')",
                [waiter_id, alpha.tenant_id])
    assert execute("UPDATE staff_membership SET role = 'OWNER', outlet_id = NULL WHERE user_id = %s", [waiter_id]) == 0
    set_ctx(alpha.tenant_id, alpha.owner_id)
    members = {alpha.owner_id, waiter_id}
    assert {row["id"] for row in all_rows("SELECT id FROM staff_user")} == members
    assert {row["user_id"] for row in all_rows("SELECT user_id FROM staff_membership")} == members


def test_a_member_of_two_tenants_sees_only_their_own_row_in_the_other(alpha, beta):
    bridge_id, _ = make_staff(alpha, "WAITER", "bridge@alpha.invalid")
    make_staff(beta, "WAITER", "waiter@beta.invalid")
    set_ctx(beta.tenant_id, beta.owner_id)
    execute("INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role) VALUES (%s, %s, %s, 'WAITER')",
            [bridge_id, beta.tenant_id, beta.outlet_id])
    set_ctx(alpha.tenant_id, bridge_id)
    assert [row["user_id"] for row in all_rows("SELECT user_id FROM staff_membership WHERE tenant_id = %s",
                                               [beta.tenant_id])] == [bridge_id]
    assert {row["id"] for row in all_rows("SELECT id FROM staff_user")} == {alpha.owner_id, bridge_id}


def test_service_functions_cannot_cross_tenants_even_without_a_role_check(alpha, beta):
    """Calls the service layer directly, as a view with a forgotten check would."""
    order = scan_and_order(Client(), beta)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    with pytest.raises(DomainError) as caught:
        services.order_snapshot(order["id"])
    assert caught.value.code == "ORDER_NOT_FOUND"
    assert staff.kitchen_queue(beta.outlet_id) == []
    assert staff.tables_snapshot(beta.outlet_id)["tables"] == []
    with pytest.raises(DomainError):
        staff.start_checkout(order["visit_id"], alpha.owner_id)


def _staff_view(tenant_id, staff_id):
    """What a context can see and change of a tenant's staff: (accounts, that tenant's memberships, updatable rows)."""
    set_ctx(tenant_id, staff_id)
    users = {row["id"] for row in all_rows("SELECT id FROM staff_user")}
    memberships = one("SELECT count(*) AS n FROM staff_membership WHERE tenant_id = %s", [tenant_id])["n"]
    with transaction.atomic():
        updated = execute("UPDATE staff_membership SET active = false WHERE tenant_id = %s", [tenant_id])
        transaction.set_rollback(True)
    return users, memberships, updated


def test_staff_rows_need_an_active_membership_in_the_tenant(alpha, beta):
    """A staff id alone is not enough: it must belong to an active member of the tenant in the context."""
    waiter_id, waiter_membership = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    # A real account that is not a member of alpha sees only itself; an unknown id sees nothing.
    assert _staff_view(alpha.tenant_id, beta.owner_id) == ({beta.owner_id}, 0, 0)
    assert _staff_view(alpha.tenant_id, uuid.uuid4()) == (set(), 0, 0)
    set_ctx(alpha.tenant_id, beta.owner_id)
    assert one("SELECT count(*) AS n FROM staff_user WHERE password IS NOT NULL AND id <> %s", [beta.owner_id])["n"] == 0
    # Members still see and manage their own tenant.
    assert _staff_view(alpha.tenant_id, alpha.owner_id) == ({alpha.owner_id, waiter_id}, 2, 2)
    assert _staff_view(alpha.tenant_id, waiter_id) == ({alpha.owner_id, waiter_id}, 2, 2)
    # A deactivated member is no longer a member: own account and own membership row only.
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert execute("UPDATE staff_membership SET active = false WHERE id = %s", [waiter_membership]) == 1
    assert _staff_view(alpha.tenant_id, waiter_id) == ({waiter_id}, 1, 0)
    set_ctx(alpha.tenant_id, waiter_id)
    assert [row["user_id"] for row in all_rows("SELECT user_id FROM staff_membership")] == [waiter_id]
    assert _staff_view(alpha.tenant_id, alpha.owner_id) == ({alpha.owner_id, waiter_id}, 2, 2)


def test_membership_check_function_is_restricted_to_the_app_role():
    for signature in ("app_staff_in_tenant()", "void_credential_tokens(uuid)"):
        row = one("""SELECT has_function_privilege('dinebridge_app', p.oid, 'EXECUTE') AS app,
                            has_function_privilege('public', p.oid, 'EXECUTE') AS everyone,
                            p.prosecdef, p.proconfig
                     FROM pg_proc p WHERE p.oid = %s::regprocedure""", [signature])
        assert row == {"app": True, "everyone": False, "prosecdef": True,
                       "proconfig": ["search_path=public, pg_temp"]}, signature
