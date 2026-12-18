"""Server-side staff sessions. The cookie holds a random token; only its hash is stored."""
import hashlib
import secrets

from django.conf import settings

from api.db import all_rows, execute, one
from api.security.limits import client_ip
from api.security.principals import StaffPrincipal


def cookie_options(max_age):
    return {
        "max_age": max_age,
        "httponly": True,
        "secure": not settings.DEBUG,
        "samesite": settings.CSRF_COOKIE_SAMESITE,
        "path": "/",
    }


class SessionStore:
    COOKIE = "db_staff"
    MAX_AGE = 12 * 60 * 60

    @staticmethod
    def _hash(raw):
        return hashlib.sha256(raw.encode("utf-8", "ignore")).digest()

    @classmethod
    def create(cls, user_id, request):
        """Caller must have set app.staff_id to user_id."""
        raw = secrets.token_urlsafe(32)
        execute(
            """INSERT INTO staff_session(user_id, token_hash, user_agent, ip, expires_at)
               VALUES (%s, %s, %s, %s, now() + make_interval(secs => %s))""",
            [user_id, cls._hash(raw), request.META.get("HTTP_USER_AGENT", "")[:300],
             client_ip(request), cls.MAX_AGE],
        )
        return raw

    @classmethod
    def resolve(cls, raw):
        if not raw:
            return None
        row = one("SELECT session_id, user_id, email, full_name FROM resolve_staff_session(%s)", [cls._hash(raw)])
        if not row:
            return None
        return StaffPrincipal(id=row["user_id"], email=row["email"], full_name=row["full_name"],
                              session_id=row["session_id"])

    @staticmethod
    def revoke(session_id):
        execute("UPDATE staff_session SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL", [session_id])

    @staticmethod
    def revoke_all(user_id):
        execute("SELECT revoke_staff_sessions(%s)", [user_id])

    @staticmethod
    def active_for(user_id):
        return all_rows(
            """SELECT id, user_agent, ip, created_at, last_seen_at, expires_at FROM staff_session
               WHERE user_id = %s AND revoked_at IS NULL AND expires_at > now() ORDER BY last_seen_at DESC""",
            [user_id],
        )
