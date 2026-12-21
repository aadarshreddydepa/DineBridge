"""PostgreSQL session variables that row-level security policies read."""
import uuid
from contextlib import suppress

from django.db import DatabaseError, connection

from api import logs


def _uuid_text(value):
    """Canonical UUID text or ''. Raises ValueError so garbage never reaches the ::uuid cast."""
    return str(uuid.UUID(str(value))) if value else ""


class TenantContext:
    @staticmethod
    def set(tenant_id=None, staff_id=None):
        values = [_uuid_text(tenant_id), _uuid_text(staff_id)]
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('app.tenant_id', %s, false), set_config('app.staff_id', %s, false)",
                values,
            )
        logs.bind(tenant_id=values[0], staff_id=values[1])

    @staticmethod
    def clear():
        TenantContext.set()


def tenant_context_middleware(get_response):
    """A context must never outlive its request, so it is cleared before and after each one.

    With `DB_CONN_MAX_AGE = 0` (dinebridge/settings.py) a connection is closed when its request
    ends and none is carried into the next. The clearing does not rely on that: the variables are
    set for the session, not the transaction, so wherever one connection serves more than one
    request (a persistent connection, a pooler in session mode, the test client) the next request
    would otherwise start with the previous one's tenant and staff.
    """

    def middleware(request):
        TenantContext.clear()
        try:
            return get_response(request)
        finally:
            with suppress(DatabaseError):
                TenantContext.clear()

    return middleware
