import pytest
from django.test import RequestFactory

from api.errors import DomainError
from api.security.context import TenantContext
from api.security.policy import ALL_STAFF, MANAGERS, AccessPolicy
from api.security.principals import StaffPrincipal
from api.security.sessions import SessionStore
from tests.factory import make_staff


def _principal(user_id):
    TenantContext.set(staff_id=user_id)
    return StaffPrincipal(id=user_id, email="x@example.invalid", full_name="X", session_id=user_id)


def test_session_round_trip_and_revocation(alpha):
    TenantContext.set(staff_id=alpha.owner_id)
    raw = SessionStore.create(alpha.owner_id, RequestFactory().get("/"))
    principal = SessionStore.resolve(raw)
    assert principal.id == alpha.owner_id and principal.email == alpha.owner_email
    SessionStore.revoke(principal.session_id)
    assert SessionStore.resolve(raw) is None
    assert SessionStore.resolve("not-a-session") is None
    assert SessionStore.resolve(None) is None


def test_owner_is_authorized_for_own_outlet(alpha):
    target = AccessPolicy.authorize(_principal(alpha.owner_id), "outlet", alpha.outlet_id, MANAGERS)
    assert target.tenant_id == alpha.tenant_id and "OWNER" in target.roles


def test_other_tenant_is_forbidden(alpha, beta):
    with pytest.raises(DomainError) as caught:
        AccessPolicy.authorize(_principal(alpha.owner_id), "outlet", beta.outlet_id, ALL_STAFF)
    assert caught.value.status == 403


def test_unknown_entity_is_not_found(alpha):
    with pytest.raises(DomainError) as caught:
        AccessPolicy.authorize(_principal(alpha.owner_id), "line", alpha.outlet_id, ALL_STAFF)
    assert caught.value.status == 404 and caught.value.code == "LINE_NOT_FOUND"


def test_outlet_role_does_not_satisfy_tenant_scope(alpha):
    waiter_id, _ = make_staff(alpha, "MANAGER", "outlet-manager@alpha.invalid")
    principal = _principal(waiter_id)
    assert AccessPolicy.authorize(principal, "outlet", alpha.outlet_id, MANAGERS).roles == {"MANAGER"}
    with pytest.raises(DomainError) as caught:
        AccessPolicy.authorize(principal, "brand", alpha.brand_id, MANAGERS, scope="tenant")
    assert caught.value.status == 403


def test_require_role(alpha):
    target = AccessPolicy.authorize(_principal(alpha.owner_id), "outlet", alpha.outlet_id, ALL_STAFF)
    AccessPolicy.require_role(target, MANAGERS)
    with pytest.raises(DomainError):
        AccessPolicy.require_role(target, {"KITCHEN"})
