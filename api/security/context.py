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
    """Connections are reused between requests, so a context must never outlive its request."""

    def middleware(request):
        TenantContext.clear()
        try:
            return get_response(request)
        finally:
            with suppress(DatabaseError):
                TenantContext.clear()

    return middleware
