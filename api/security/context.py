"""PostgreSQL session variables that row-level security policies read."""
from contextlib import suppress

from django.db import DatabaseError, connection


class TenantContext:
    @staticmethod
    def set(tenant_id=None, staff_id=None):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('app.tenant_id', %s, false), set_config('app.staff_id', %s, false)",
                [str(tenant_id or ""), str(staff_id or "")],
            )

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
