"""One-time setup/reset links and password changes."""
import hashlib
import secrets

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction

from api import dispatch
from api.db import execute, one
from api.errors import DomainError
from api.security.context import TenantContext
from api.security.sessions import SessionStore


class CredentialService:
    TTL_SECONDS = {"SETUP": 72 * 60 * 60, "RESET": 60 * 60}

    @staticmethod
    def _hash(raw):
        return hashlib.sha256(raw.encode("utf-8", "ignore")).digest()

    @classmethod
    def issue(cls, user_id, purpose, created_by_id=None):
        """Returns the link to hand to the person. Earlier unused links stop working."""
        raw = secrets.token_urlsafe(32)
        execute("SELECT create_credential_token(%s, %s, %s, %s, %s)",
                [user_id, purpose, cls._hash(raw), cls.TTL_SECONDS[purpose], created_by_id])
        return f"{settings.FRONTEND_URL}/staff/setup?token={raw}"

    @staticmethod
    def validate(password):
        try:
            validate_password(password)
        except ValidationError as exc:
            raise DomainError("WEAK_PASSWORD", " ".join(exc.messages), 422) from exc

    @classmethod
    def setup_password(cls, raw, password):
        cls.validate(password)  # before consuming, so a weak password does not burn the link
        with transaction.atomic():
            row = one("SELECT user_id FROM consume_credential_token(%s)", [cls._hash(raw)])
            if not row:
                raise DomainError("LINK_INVALID",
                                  "This link has expired or was already used. Ask your manager for a new one.", 410)
            cls._store(row["user_id"], password)

    @classmethod
    def change_password(cls, principal, current, new):
        row = one("SELECT password FROM staff_user WHERE id = %s", [principal.id])
        if not check_password(current, row["password"]):
            raise DomainError("INVALID_CREDENTIALS", "Current password is incorrect.", 403)
        cls.validate(new)
        with transaction.atomic():
            cls._store(principal.id, new)

    @staticmethod
    def _store(user_id, password):
        TenantContext.set(staff_id=user_id)  # staff_user rows are writable only by their owner
        execute("UPDATE staff_user SET password = %s, updated_at = now() WHERE id = %s",
                [make_password(password), user_id])
        SessionStore.revoke_all(user_id)
        execute("SELECT void_credential_tokens(%s)", [user_id])  # links issued before this password
        # Every session has just ended, so the person is no longer on the floor. In the caller's
        # transaction: the tables and unanswered tasks are released exactly when the sessions are.
        dispatch.off_duty_everywhere(user_id)
