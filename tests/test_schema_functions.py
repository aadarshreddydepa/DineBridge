import hashlib

from api.db import execute, one
from tests.factory import set_ctx


def test_resolve_entity_maps_each_kind(alpha):
    set_ctx(alpha.tenant_id)
    for kind, entity_id, outlet_id in [
        ("outlet", alpha.outlet_id, alpha.outlet_id),
        ("brand", alpha.brand_id, None),
        ("category", alpha.category_id, None),
        ("item", alpha.item_id, None),
        ("variant", alpha.variant_id, None),
        ("table", alpha.table_id, alpha.outlet_id),
    ]:
        row = one("SELECT tenant_id, outlet_id FROM resolve_entity(%s, %s)", [kind, entity_id])
        assert row == {"tenant_id": alpha.tenant_id, "outlet_id": outlet_id}, kind


def test_resolve_entity_unknown_id_returns_nothing(alpha):
    assert one("SELECT tenant_id FROM resolve_entity('outlet', gen_random_uuid())") is None


def test_session_and_credential_functions(alpha):
    token = hashlib.sha256(b"raw-session").digest()
    set_ctx(staff_id=alpha.owner_id)
    execute("""INSERT INTO staff_session(user_id, token_hash, expires_at)
               VALUES (%s, %s, now() + interval '1 hour')""", [alpha.owner_id, token])
    assert one("SELECT user_id FROM resolve_staff_session(%s)", [token])["user_id"] == alpha.owner_id
    execute("SELECT revoke_staff_sessions(%s)", [alpha.owner_id])
    assert one("SELECT user_id FROM resolve_staff_session(%s)", [token]) is None

    link = hashlib.sha256(b"raw-link").digest()
    execute("SELECT create_credential_token(%s, 'RESET', %s, 3600, NULL)", [alpha.owner_id, link])
    assert one("SELECT user_id FROM consume_credential_token(%s)", [link])["user_id"] == alpha.owner_id
    assert one("SELECT user_id FROM consume_credential_token(%s)", [link]) is None


def test_audit_event_accepts_tenant_level_rows(alpha):
    set_ctx(alpha.tenant_id)
    execute("""INSERT INTO audit_event(tenant_id, outlet_id, action, entity_type, entity_id)
               VALUES (%s, NULL, 'team.test', 'tenant', %s)""", [alpha.tenant_id, alpha.tenant_id])
