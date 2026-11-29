from api.db import one
from api.security.context import TenantContext


def _current():
    return one("SELECT app_tenant() AS tenant, app_staff() AS staff")


def test_set_and_clear(alpha):
    TenantContext.set(tenant_id=alpha.tenant_id, staff_id=alpha.owner_id)
    assert _current() == {"tenant": alpha.tenant_id, "staff": alpha.owner_id}
    TenantContext.clear()
    assert _current() == {"tenant": None, "staff": None}


def test_every_request_starts_and_ends_without_context(client, alpha):
    TenantContext.set(tenant_id=alpha.tenant_id)
    assert client.get("/healthz").status_code == 200
    assert _current() == {"tenant": None, "staff": None}
