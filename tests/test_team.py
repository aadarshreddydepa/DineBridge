import pytest
from django.test import Client

from api.db import execute, one
from api.errors import DomainError
from api.security.context import TenantContext
from api.security.principals import StaffPrincipal, Target
from api.team import TeamService
from tests.factory import login, make_outlet_row, make_staff, patch, post, set_ctx


def _team_url(restaurant):
    return f"/api/v1/staff/outlets/{restaurant.outlet_id}/team"


def test_owner_adds_a_waiter_and_gets_a_setup_link(alpha):
    owner = Client()
    login(owner, alpha.owner_email)
    added = post(owner, _team_url(alpha), {"email": "new@alpha.invalid", "full_name": "New Waiter", "role": "WAITER"})
    assert added.status_code == 201 and "/staff/setup?token=" in added.json()["setup_url"], added.content
    members = owner.get(_team_url(alpha)).json()["members"]
    waiter = next(member for member in members if member["email"] == "new@alpha.invalid")
    assert waiter["role"] == "WAITER" and waiter["pending_setup"] is True and waiter["active"] is True
    set_ctx(alpha.tenant_id)
    assert one("SELECT count(*) AS n FROM audit_event WHERE action = 'team.member_added'")["n"] == 1


def test_manager_can_manage_floor_staff_but_not_managers(alpha):
    make_staff(alpha, "MANAGER", "manager@alpha.invalid")
    _, other_manager = make_staff(alpha, "MANAGER", "manager2@alpha.invalid")
    manager = Client()
    login(manager, "manager@alpha.invalid")
    assert post(manager, _team_url(alpha), {"email": "k@alpha.invalid", "full_name": "K", "role": "KITCHEN"}).status_code == 201
    assert post(manager, _team_url(alpha), {"email": "m@alpha.invalid", "full_name": "M", "role": "MANAGER"}).status_code == 403
    assert patch(manager, f"/api/v1/staff/memberships/{other_manager}", {"active": False}).status_code == 403


def test_nobody_edits_their_own_access(alpha):
    owner = Client()
    login(owner, alpha.owner_email)
    set_ctx(alpha.tenant_id)
    own = one("SELECT id FROM staff_membership WHERE user_id = %s", [alpha.owner_id])["id"]
    response = patch(owner, f"/api/v1/staff/memberships/{own}", {"active": False})
    assert response.status_code == 409 and response.json()["code"] == "CANNOT_EDIT_SELF"


def test_deactivating_a_member_ends_their_session(alpha):
    _, membership_id = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    waiter, owner = Client(), Client()
    login(waiter, "waiter@alpha.invalid")
    login(owner, alpha.owner_email)
    assert waiter.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/queue").status_code == 200
    assert patch(owner, f"/api/v1/staff/memberships/{membership_id}", {"active": False}).status_code == 200
    assert waiter.get(f"/api/v1/staff/outlets/{alpha.outlet_id}/queue").status_code == 401


def test_role_change_and_duplicate_role(alpha):
    _, membership_id = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    owner = Client()
    login(owner, alpha.owner_email)
    changed = patch(owner, f"/api/v1/staff/memberships/{membership_id}", {"role": "CASHIER"})
    assert changed.status_code == 200 and changed.json()["role"] == "CASHIER"
    assert patch(owner, f"/api/v1/staff/memberships/{membership_id}", {"role": "OWNER"}).status_code == 400
    duplicate = post(owner, _team_url(alpha), {"email": "waiter@alpha.invalid", "full_name": "W", "role": "CASHIER"})
    assert duplicate.status_code == 409 and duplicate.json()["code"] == "ALREADY_MEMBER"


def test_existing_account_from_another_restaurant_gets_no_link(alpha, beta):
    owner = Client()
    login(owner, alpha.owner_email)
    added = post(owner, _team_url(alpha), {"email": beta.owner_email, "full_name": "Ignored", "role": "WAITER"})
    assert added.status_code == 201 and added.json()["setup_url"] is None
    membership_id = added.json()["membership_id"]
    refused = post(owner, f"/api/v1/staff/memberships/{membership_id}/reset-link", {})
    assert refused.status_code == 409 and refused.json()["code"] == "RESET_NOT_ALLOWED"


def test_manager_cannot_reset_someone_who_is_a_manager_elsewhere(alpha):
    make_staff(alpha, "MANAGER", "manager@alpha.invalid")
    user_id, waiter_membership = make_staff(alpha, "WAITER", "both@alpha.invalid")
    set_ctx(alpha.tenant_id)
    second_outlet = make_outlet_row(alpha.tenant_id, alpha.brand_id, "two")
    execute("INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role) VALUES (%s, %s, %s, 'MANAGER')",
            [user_id, alpha.tenant_id, second_outlet])
    manager = Client()
    login(manager, "manager@alpha.invalid")
    assert post(manager, f"/api/v1/staff/memberships/{waiter_membership}/reset-link", {}).status_code == 403


def test_manager_resets_a_waiter(alpha):
    make_staff(alpha, "MANAGER", "manager@alpha.invalid")
    _, membership_id = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    manager = Client()
    login(manager, "manager@alpha.invalid")
    issued = post(manager, f"/api/v1/staff/memberships/{membership_id}/reset-link", {})
    assert issued.status_code == 200 and "/staff/setup?token=" in issued.json()["reset_url"]


def test_a_tenant_always_keeps_one_owner(alpha):
    """Two owners removing each other at the same moment: the second must be refused."""
    second_owner, _ = make_staff(alpha, "OWNER", "owner2@alpha.invalid")
    set_ctx(alpha.tenant_id)
    execute("UPDATE staff_membership SET active = false WHERE user_id = %s", [second_owner])
    first = one("SELECT id FROM staff_membership WHERE user_id = %s", [alpha.owner_id])["id"]
    TenantContext.set(tenant_id=alpha.tenant_id, staff_id=second_owner)
    stale = TeamService(StaffPrincipal(second_owner, "owner2@alpha.invalid", "", second_owner),
                        Target(alpha.tenant_id, None, None, frozenset({"OWNER"})))
    with pytest.raises(DomainError) as caught:
        stale.update(first, active=False)
    assert caught.value.code == "LAST_OWNER"
