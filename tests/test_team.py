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


def _memberships_and_audits(restaurant, user_id):
    set_ctx(restaurant.tenant_id, restaurant.owner_id)
    return (one("SELECT count(*) AS n FROM staff_membership WHERE tenant_id = %s AND user_id = %s",
                [restaurant.tenant_id, user_id])["n"],
            one("SELECT count(*) AS n FROM audit_event WHERE tenant_id = %s AND action = 'team.member_added'",
                [restaurant.tenant_id])["n"])


def test_an_account_from_another_restaurant_cannot_be_added(alpha, beta):
    owner = Client()
    login(owner, alpha.owner_email)
    for role in ("WAITER", "MANAGER", "OWNER"):
        refused = post(owner, _team_url(alpha), {"email": beta.owner_email.upper(), "full_name": "Ignored", "role": role})
        assert refused.status_code == 409 and refused.json()["code"] == "ACCOUNT_EXISTS_ELSEWHERE", refused.content
        assert set(refused.json()) == {"code", "message"}
    assert _memberships_and_audits(alpha, beta.owner_id) == (0, 0)


def test_registering_an_email_first_does_not_get_a_role_at_another_restaurant(alpha, beta):
    """Setup links go to whoever adds the person, so beta's owner controls this account, not the email's owner."""
    attacker, victim = Client(), Client()
    login(attacker, beta.owner_email)
    planted = post(attacker, _team_url(beta), {"email": "newhire@x.invalid", "full_name": "New Hire", "role": "WAITER"})
    assert planted.status_code == 201 and "/staff/setup?token=" in planted.json()["setup_url"], planted.content
    login(victim, alpha.owner_email)
    refused = post(victim, _team_url(alpha), {"email": "newhire@x.invalid", "full_name": "New Hire", "role": "OWNER"})
    assert refused.status_code == 409 and refused.json()["code"] == "ACCOUNT_EXISTS_ELSEWHERE", refused.content
    user_id = one("SELECT user_id FROM find_staff_user('newhire@x.invalid')")["user_id"]
    assert _memberships_and_audits(alpha, user_id) == (0, 0)


def test_an_account_of_this_restaurant_can_join_a_sibling_outlet(alpha):
    user_id, _ = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    second_outlet = make_outlet_row(alpha.tenant_id, alpha.brand_id, "two")
    owner = Client()
    login(owner, alpha.owner_email)
    added = post(owner, f"/api/v1/staff/outlets/{second_outlet}/team",
                 {"email": "waiter@alpha.invalid", "full_name": "Ignored", "role": "CASHIER"})
    assert added.status_code == 201 and added.json()["setup_url"] is None, added.content
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert all_rows("SELECT outlet_id, role FROM staff_membership WHERE user_id = %s ORDER BY role", [user_id]) == [
        {"outlet_id": second_outlet, "role": "CASHIER"}, {"outlet_id": alpha.outlet_id, "role": "WAITER"}]


def test_deactivating_an_inactive_member_again_does_not_sign_them_out(alpha):
    """Accounts are global: a deactivated member can still sign in (with no roles) and must not be
    signed out again and again by repeating the request."""
    _, membership_id = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    waiter, owner = Client(), Client()
    login(waiter, "waiter@alpha.invalid")
    login(owner, alpha.owner_email)
    assert patch(owner, f"/api/v1/staff/memberships/{membership_id}", {"active": False}).status_code == 200
    assert waiter.get("/api/v1/staff/me").status_code == 401
    login(waiter, "waiter@alpha.invalid")
    assert waiter.get("/api/v1/staff/me").json()["memberships"] == []
    assert patch(owner, f"/api/v1/staff/memberships/{membership_id}", {"active": False}).status_code == 200
    assert patch(owner, f"/api/v1/staff/memberships/{membership_id}", {"role": "CASHIER"}).status_code == 200
    assert waiter.get("/api/v1/staff/me").status_code == 200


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


def _stale_owner_removes_the_first_owner(alpha, second_owner):
    """second_owner's request was authorized as OWNER just before their owner membership was deactivated."""
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert execute("UPDATE staff_membership SET active = false WHERE user_id = %s AND role = 'OWNER'",
                   [second_owner]) == 1
    first = one("SELECT id FROM staff_membership WHERE user_id = %s", [alpha.owner_id])["id"]
    TenantContext.set(tenant_id=alpha.tenant_id, staff_id=second_owner)
    stale = TeamService(StaffPrincipal(second_owner, "owner2@alpha.invalid", "", second_owner),
                        Target(alpha.tenant_id, None, None, frozenset({"OWNER"})))
    with pytest.raises(DomainError) as caught:
        stale.update(first, active=False)
    set_ctx(alpha.tenant_id, alpha.owner_id)
    assert one("SELECT active FROM staff_membership WHERE id = %s", [first])["active"] is True
    return caught.value.code


def test_a_tenant_always_keeps_one_owner(alpha):
    """Two owners removing each other at the same moment: the second must be refused. The second
    owner still works here in another role, so they can still see the team; the owner count stops them."""
    second_owner, _ = make_staff(alpha, "OWNER", "owner2@alpha.invalid")
    set_ctx(alpha.tenant_id, alpha.owner_id)
    execute("INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role) VALUES (%s, %s, %s, 'WAITER')",
            [second_owner, alpha.tenant_id, alpha.outlet_id])
    assert _stale_owner_removes_the_first_owner(alpha, second_owner) == "LAST_OWNER"


def test_a_removed_owner_with_no_other_role_cannot_even_see_the_team(alpha):
    """The same race when the owner membership was their only one: the database hides the team from them."""
    second_owner, _ = make_staff(alpha, "OWNER", "owner2@alpha.invalid")
    assert _stale_owner_removes_the_first_owner(alpha, second_owner) == "MEMBERSHIP_NOT_FOUND"


def test_membership_elsewhere_active_or_not_blocks_a_reset_link(alpha, beta):
    """A deactivated membership can be reactivated, so the account still belongs to the other restaurant too.
    The API no longer creates such accounts; one that exists already (seeded here) must stay protected."""
    user_id, membership_id = make_staff(alpha, "WAITER", "both@alpha.invalid")
    set_ctx(beta.tenant_id, beta.owner_id)
    elsewhere = one("""INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role)
                       VALUES (%s, %s, %s, 'WAITER') RETURNING id""", [user_id, beta.tenant_id, beta.outlet_id])["id"]
    owner = Client()
    login(owner, alpha.owner_email)
    refused = post(owner, f"/api/v1/staff/memberships/{membership_id}/reset-link", {})
    assert refused.status_code == 409 and refused.json()["code"] == "RESET_NOT_ALLOWED", refused.content
    set_ctx(beta.tenant_id, beta.owner_id)
    assert execute("UPDATE staff_membership SET active = false WHERE id = %s", [elsewhere]) == 1
    refused = post(owner, f"/api/v1/staff/memberships/{membership_id}/reset-link", {})
    assert refused.status_code == 409 and refused.json()["code"] == "RESET_NOT_ALLOWED", refused.content
    # Nor can this restaurant give that account a further role.
    more = post(owner, _team_url(alpha), {"email": "both@alpha.invalid", "full_name": "Ignored", "role": "MANAGER"})
    assert more.status_code == 409 and more.json()["code"] == "ACCOUNT_EXISTS_ELSEWHERE", more.content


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


def test_email_delivery_never_returns_setup_or_reset_token(alpha, settings):
    from django.core import mail

    settings.STAFF_LINK_DELIVERY = "email"
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    owner = Client()
    login(owner, alpha.owner_email)
    email = "new@alpha.invalid"
    added = post(owner, _team_url(alpha), {"email": email, "full_name": "New Waiter", "role": "WAITER"})
    assert added.status_code == 201, added.content
    assert added.json() == {"membership_id": added.json()["membership_id"], "delivery": "SENT",
                            "email_hint": "n•••@alpha.invalid"}
    assert mail.outbox[0].to == [email]
    token = mail.outbox[0].body.split("token=")[1].split()[0]
    setup = post(Client(), "/api/v1/staff/password/setup", {"token": token, "password": "A New Password 5%"})
    assert setup.status_code == 200, setup.content

    endpoint = f"/api/v1/staff/memberships/{added.json()['membership_id']}/reset-link"
    reset = post(owner, endpoint, {})
    assert reset.json() == {"delivery": "SENT", "email_hint": "n•••@alpha.invalid"}
    assert mail.outbox[1].subject == "Reset your DineBridge password"
    assert "1 hour" in mail.outbox[1].body


def test_failed_staff_email_can_be_retried_with_recipient_limit(alpha, settings, monkeypatch, frozen_limit_clock):
    from smtplib import SMTPException

    settings.STAFF_LINK_DELIVERY = "email"

    def fail(*args, **kwargs):
        raise SMTPException("Do not expose provider errors")

    monkeypatch.setattr("api.security.link_delivery.send_mail", fail)
    owner = Client()
    login(owner, alpha.owner_email)
    _, membership = make_staff(alpha, "WAITER", "waiter@alpha.invalid")
    endpoint = f"/api/v1/staff/memberships/{membership}/reset-link"
    for _ in range(5):
        result = post(owner, endpoint, {})
        assert result.status_code == 200
        assert result.json() == {"delivery": "FAILED", "email_hint": "w•••@alpha.invalid"}
    assert post(owner, endpoint, {}).status_code == 429
