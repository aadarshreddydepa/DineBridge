import pytest
from django.db import DatabaseError, transaction
from django.test import Client

from api import services, staff
from api.db import all_rows, execute, one
from api.errors import DomainError
from tests.factory import scan_and_order, set_ctx

# Tables protected by RLS that have no tenant_id column of their own.
NON_TENANT_RLS = {"tenant", "staff_user", "staff_session", "staff_credential_token", "outbox_entry"}
LEDGERS = ("audit_event", "domain_event", "line_progress_event")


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
    # staff_credential_token has no policy on purpose: only definer functions reach it.
    assert [name for name in sorted(expected - {"staff_credential_token"}) if tables[name]["policies"] == 0] == []


def test_rows_of_another_tenant_are_invisible(alpha, beta):
    scan_and_order(Client(), beta)
    for table in _tenant_tables():
        set_ctx(alpha.tenant_id)
        assert one(f"SELECT count(*) AS n FROM {table} WHERE tenant_id = %s", [beta.tenant_id])["n"] == 0, table
        set_ctx()
        assert one(f"SELECT count(*) AS n FROM {table}")["n"] == 0, table
    set_ctx(beta.tenant_id)
    assert one("SELECT count(*) AS n FROM orders")["n"] == 1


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
