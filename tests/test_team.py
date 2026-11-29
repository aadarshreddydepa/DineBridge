import uuid

import pytest
from django.test import Client

from api.db import all_rows, execute, one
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
    set_ctx(alpha.tenant_id, alpha.owner_id)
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
    set_ctx(alpha.tenant_id, alpha.owner_id)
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
    set_ctx(alpha.tenant_id, alpha.owner_id)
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
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("UPDATE staff_membership SET active = false WHERE user_id = %s", [second_owner])
    first = one("SELECT id FROM staff_membership WHERE user_id = %s", [alpha.owner_id])["id"]
    TenantContext.set(tenant_id=alpha.tenant_id, staff_id=second_owner)
    stale = TeamService(StaffPrincipal(second_owner, "owner2@alpha.invalid", "", second_owner),
                        Target(alpha.tenant_id, None, None, frozenset({"OWNER"})))
    with pytest.raises(DomainError) as caught:
        stale.update(first, active=False)
    assert caught.value.code == "LAST_OWNER"


def test_inactive_membership_elsewhere_still_blocks_a_reset_link(alpha, beta):
    """A deactivated membership can be reactivated, so the account still belongs to the other restaurant too."""
    owner = Client()
    login(owner, alpha.owner_email)
    added = post(owner, _team_url(alpha), {"email": beta.owner_email, "full_name": "Ignored", "role": "WAITER"})
    assert added.status_code == 201, added.content
    set_ctx(beta.tenant_id, beta.owner_id)
    execute("UPDATE staff_membership SET active = false WHERE user_id = %s AND tenant_id = %s",
            [beta.owner_id, beta.tenant_id])
    refused = post(owner, f"/api/v1/staff/memberships/{added.json()['membership_id']}/reset-link", {})
    assert refused.status_code == 409 and refused.json()["code"] == "RESET_NOT_ALLOWED", refused.content


def test_manager_cannot_reset_someone_with_an_inactive_manager_membership(alpha):
    make_staff(alpha, "MANAGER", "manager@alpha.invalid")
    user_id, waiter_membership = make_staff(alpha, "WAITER", "both@alpha.invalid")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    second_outlet = make_outlet_row(alpha.tenant_id, alpha.brand_id, "two")
    execute("""INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role, active)
               VALUES (%s, %s, %s, 'MANAGER', false)""", [user_id, alpha.tenant_id, second_outlet])
    manager = Client()
    login(manager, "manager@alpha.invalid")
    assert post(manager, f"/api/v1/staff/memberships/{waiter_membership}/reset-link", {}).status_code == 403


def test_staff_scope_function_stays_restricted_to_the_app_role():
    row = one("""SELECT has_function_privilege('dinebridge_app', 'staff_user_scope(uuid)', 'EXECUTE') AS app,
                        has_function_privilege('public', 'staff_user_scope(uuid)', 'EXECUTE') AS everyone,
                        p.prosecdef, p.provolatile::text AS volatility, p.proconfig
                 FROM pg_proc p WHERE p.oid = 'staff_user_scope(uuid)'::regprocedure""")
    assert row == {"app": True, "everyone": False, "prosecdef": True, "volatility": "s",
                   "proconfig": ["search_path=public, pg_temp"]}


def test_manager_cannot_touch_a_sibling_outlets_member(alpha):
    make_staff(alpha, "MANAGER", "manager@alpha.invalid")
    user_id, _ = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    second_outlet = make_outlet_row(alpha.tenant_id, alpha.brand_id, "two")
    sibling = one("""INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role)
                     VALUES (%s, %s, %s, 'WAITER') RETURNING id""", [user_id, alpha.tenant_id, second_outlet])["id"]
    manager = Client()
    login(manager, "manager@alpha.invalid")
    assert patch(manager, f"/api/v1/staff/memberships/{sibling}", {"active": False}).status_code == 403
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT active FROM staff_membership WHERE id = %s", [sibling])["active"] is True


def test_manager_cannot_promote_a_waiter_to_manager(alpha):
    make_staff(alpha, "MANAGER", "manager@alpha.invalid")
    _, membership_id = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    manager = Client()
    login(manager, "manager@alpha.invalid")
    assert patch(manager, f"/api/v1/staff/memberships/{membership_id}", {"role": "MANAGER"}).status_code == 403
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT role FROM staff_membership WHERE id = %s", [membership_id])["role"] == "WAITER"


def test_owner_cannot_change_their_own_role(alpha):
    set_ctx(alpha.tenant_id, alpha.owner_id)
    own = one("""INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role)
                 VALUES (%s, %s, %s, 'WAITER') RETURNING id""",
              [alpha.owner_id, alpha.tenant_id, alpha.outlet_id])["id"]
    owner = Client()
    login(owner, alpha.owner_email)
    response = patch(owner, f"/api/v1/staff/memberships/{own}", {"role": "CASHIER"})
    assert response.status_code == 409 and response.json()["code"] == "CANNOT_EDIT_SELF", response.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT role FROM staff_membership WHERE id = %s", [own])["role"] == "WAITER"


def _audit_rows(restaurant, action):
    set_ctx(restaurant.tenant_id)
    return all_rows("""SELECT outlet_id, actor_id, entity_type, entity_id, after_state
                       FROM audit_event WHERE tenant_id = %s AND action = %s""", [restaurant.tenant_id, action])


def test_team_changes_are_audited(alpha):
    _, membership_id = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    owner = Client()
    login(owner, alpha.owner_email)

    assert patch(owner, f"/api/v1/staff/memberships/{membership_id}", {"active": False}).status_code == 200
    assert _audit_rows(alpha, "team.member_updated") == [
        {"outlet_id": alpha.outlet_id, "actor_id": alpha.owner_id, "entity_type": "staff_membership",
         "entity_id": membership_id, "after_state": {"role": "WAITER", "active": False}}]

    assert post(owner, f"/api/v1/staff/memberships/{membership_id}/reset-link", {}).status_code == 200
    assert _audit_rows(alpha, "team.reset_link_issued") == [
        {"outlet_id": alpha.outlet_id, "actor_id": alpha.owner_id, "entity_type": "staff_membership",
         "entity_id": membership_id, "after_state": None}]

    added = post(owner, _team_url(alpha), {"email": "owner2@alpha.invalid", "full_name": "Second", "role": "OWNER"})
    assert added.status_code == 201, added.content
    assert _audit_rows(alpha, "team.member_added") == [
        {"outlet_id": None, "actor_id": alpha.owner_id, "entity_type": "staff_membership",
         "entity_id": uuid.UUID(added.json()["membership_id"]), "after_state": {"role": "OWNER"}}]
