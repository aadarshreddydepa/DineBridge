"""Who may work at a restaurant, and in which role."""
import uuid

from django.contrib.auth.hashers import make_password
from django.db import IntegrityError, transaction

from api import dispatch
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.security import link_delivery
from api.security.credentials import CredentialService
from api.security.sessions import SessionStore
from api.services import audit

OUTLET_ROLES = ("MANAGER", "CASHIER", "KITCHEN", "WAITER")
FLOOR_ROLES = frozenset({"CASHIER", "KITCHEN", "WAITER"})


class TeamService:
    """Acts for one signed-in manager or owner (principal) at one tenant/outlet (target)."""

    def __init__(self, principal, target):
        self.principal = principal
        self.target = target
        self.is_owner = "OWNER" in target.roles

    def _may_manage(self, role):
        if not self.is_owner and role not in FLOOR_ROLES:
            raise DomainError("FORBIDDEN", "Only an owner can manage owners and managers.", 403)

    def _audit(self, action, membership_id, outlet_id, after=None):
        audit(self.target.tenant_id, outlet_id, self.principal.id, action, "staff_membership", membership_id,
              after=after)

    def members(self):
        return all_rows(
            """SELECT m.id, m.user_id, m.role, m.active, m.outlet_id, u.email, u.full_name, u.last_login,
                      (u.password LIKE '!%%') AS pending_setup
               FROM staff_membership m JOIN staff_user u ON u.id = m.user_id
               WHERE m.tenant_id = %s AND (m.outlet_id = %s OR m.outlet_id IS NULL)
               ORDER BY m.active DESC, u.full_name, u.email""",
            [self.target.tenant_id, self.target.outlet_id],
        )

    def add(self, email, full_name, role):
        self._may_manage(role)
        outlet_id = None if role == "OWNER" else self.target.outlet_id
        try:
            with transaction.atomic():
                found = one("SELECT user_id FROM find_staff_user(%s)", [email])
                user_id = found["user_id"] if found else uuid.uuid4()
                if found:
                    # Setup links go to whoever adds a person, so an account proves nothing about who
                    # holds its email: a restaurant may extend only accounts that are wholly its own.
                    scope = all_rows("SELECT tenant_id FROM staff_user_scope(%s)", [user_id])
                    if not scope or any(entry["tenant_id"] != self.target.tenant_id for entry in scope):
                        raise DomainError("ACCOUNT_EXISTS_ELSEWHERE",
                                          "This email already has a DineBridge account at another restaurant. "
                                          "Use a different email, or contact DineBridge support.", 409)
                else:
                    link_delivery.limit_delivery(self.principal.id, email)
                    # An unusable password ("!…") until the person opens their setup link.
                    execute("INSERT INTO staff_user(id, email, password, full_name) VALUES (%s, %s, %s, %s)",
                            [user_id, email, make_password(None), full_name])
                member = one(
                    """INSERT INTO staff_membership(user_id, tenant_id, outlet_id, role)
                       VALUES (%s, %s, %s, %s) RETURNING id""",
                    [user_id, self.target.tenant_id, outlet_id, role],
                )
                self._audit("team.member_added", member["id"], outlet_id, after={"role": role})
                # An existing account keeps its password.
                setup_url = None if found else CredentialService.issue(user_id, "SETUP", self.principal.id)
        except IntegrityError as exc:
            raise DomainError("ALREADY_MEMBER",
                              "This person already has that role here or was just added by someone else; "
                              "refresh the list and reactivate them if needed.", 409) from exc
        delivery = link_delivery.deliver(self.principal, self.target, member["id"], email, "SETUP", setup_url, "setup_url")
        return {"membership_id": member["id"], **delivery}

    def _load(self, membership_id):
        # Lock the tenant's owners first, always in the same order, so two owners acting on
        # each other cannot deadlock and the last-owner check sees committed state.
        owners = all_rows(
            """SELECT id FROM staff_membership
               WHERE tenant_id = %s AND role = 'OWNER' AND outlet_id IS NULL AND active
               ORDER BY id FOR UPDATE""",
            [self.target.tenant_id],
        )
        row = one(
            """SELECT m.id, m.user_id, m.outlet_id, m.role, m.active, u.email, u.password
               FROM staff_membership m JOIN staff_user u ON u.id = m.user_id
               WHERE m.id = %s AND m.tenant_id = %s FOR UPDATE OF m""",
            [membership_id, self.target.tenant_id],
        )
        if not row:
            raise DomainError("MEMBERSHIP_NOT_FOUND", "Team member not found.", 404)
        if row["user_id"] == self.principal.id:
            raise DomainError("CANNOT_EDIT_SELF", "Ask another owner or manager to change your own access.", 409)
        self._may_manage(row["role"])
        return row, owners

    def update(self, membership_id, role=None, active=None):
        try:
            with transaction.atomic():
                row, owners = self._load(membership_id)
                new_role = role or row["role"]
                new_active = row["active"] if active is None else active
                if new_role != row["role"]:
                    if row["outlet_id"] is None or new_role not in OUTLET_ROLES:
                        raise DomainError("INVALID_ROLE_CHANGE",
                                          "Tenant-wide roles cannot be changed. Deactivate and add again.", 422)
                    self._may_manage(new_role)
                removing_owner = row["role"] == "OWNER" and row["active"] and not new_active
                if removing_owner and len(owners) <= 1:
                    raise DomainError("LAST_OWNER", "A restaurant must keep at least one active owner.", 409)
                updated = one(
                    """UPDATE staff_membership SET role = %s, active = %s, updated_at = now()
                       WHERE id = %s RETURNING id, role, active""",
                    [new_role, new_active, membership_id],
                )
                self._audit("team.member_updated", membership_id, row["outlet_id"],
                            after={"role": new_role, "active": new_active})
                if row["active"] and not new_active:
                    SessionStore.revoke_all(row["user_id"])
                # A person who may no longer be on the floor must stop receiving its tasks.
                dispatch.end_duty_without_role(self.target.tenant_id, row["user_id"], self.principal.id)
        except IntegrityError as exc:
            raise DomainError("ALREADY_MEMBER", "This person already has that role here.", 409) from exc
        return updated

    def reset_link(self, membership_id):
        with transaction.atomic():
            row, _ = self._load(membership_id)
            scope = all_rows("SELECT tenant_id, role FROM staff_user_scope(%s)", [row["user_id"]])
            if any(entry["tenant_id"] != self.target.tenant_id for entry in scope):
                raise DomainError("RESET_NOT_ALLOWED",
                                  "This person also works with another restaurant. "
                                  "Contact DineBridge support to reset their password.", 409)
            if not self.is_owner and any(entry["role"] not in FLOOR_ROLES for entry in scope):
                raise DomainError("FORBIDDEN", "Only an owner can reset a manager's or owner's password.", 403)
            purpose = "SETUP" if row["password"].startswith("!") else "RESET"
            link_delivery.limit_delivery(self.principal.id, row["email"])
            url = CredentialService.issue(row["user_id"], purpose, self.principal.id)
            self._audit("team.reset_link_issued", membership_id, row["outlet_id"])
        return link_delivery.deliver(self.principal, self.target, membership_id, row["email"], purpose, url, "reset_url")
