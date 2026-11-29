import logging

from django.db import DatabaseError
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)
# Raised by the billing consistency checks of migration 024. It means a bug, never a user error.
BILLING_INCONSISTENT = "DB001"


class DomainError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.details = details


def exception_handler(exc, context):
    if isinstance(exc, DomainError):
        body = {"code": exc.code, "message": exc.message}
        if exc.details is not None:
            body["details"] = exc.details
        response = Response(body, status=exc.status)
        if exc.status == 429 and exc.details and "retry_after" in exc.details:
            response["Retry-After"] = str(exc.details["retry_after"])
        return response
    cause = getattr(exc, "__cause__", None)
    if isinstance(exc, DatabaseError) and getattr(cause, "sqlstate", None) == BILLING_INCONSISTENT:
        # The transaction is rolled back and the request answers 500. The message names the check
        # and the bill; the figures are in the error's DETAIL, which is never logged.
        logger.critical("Billing consistency: %s", cause.diag.message_primary)
    return drf_exception_handler(exc, context)
