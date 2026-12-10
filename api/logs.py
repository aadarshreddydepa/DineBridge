"""Structured logging: JSON lines carrying the request id, the tenant and the staff member.

No line may contain row data: PostgreSQL's DETAIL line quotes it ("Failing row contains (...)",
"Key (email)=(...)"), so exception text is cut there. No line may contain a table token (/q/<token> is the permanent secret of a table) or a bill's share token (/api/v1/shared-bills/<token> opens a bill without signing in). The access line
records the URL pattern instead of the path, and both formatters redact whatever follows /q/
(Django's own django.request warnings include the real path). Query strings, cookies, headers
and bodies are never logged: Django attaches the request object to those warnings, and its text
form holds the query string, so the formatters never write it.

This module imports nothing from Django, so settings.py can import it.
"""
import contextvars
import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone

access_logger = logging.getLogger("dinebridge.access")

# One dict per request. It is mutated in place, so values bound in the worker thread that runs
# the view are visible to the middleware that created it.
_context = contextvars.ContextVar("dinebridge_log_context", default=None)
_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{8,64}")  # used with fullmatch: `$` allows a trailing newline
# Applied to text before it is JSON-encoded. A path is logged percent-decoded, so a token can hold
# any character; _safe() below covers the ones this pattern stops at.
_QR_PATH = re.compile(r"(/q/|/shared-bills/|/hooks/pay/)[^\s?#]+")
_WHATSAPP_VERIFY_QUERY = re.compile(r"(hub(?:\.|%2[eE])verify_token=)[^\s&#\"']+")
# Paths whose last segment is a secret: the table token, and the token of a shared bill.
_SECRET_PREFIXES = ("/q/", "/api/v1/shared-bills/", "/api/v1/hooks/pay/")
# "request" is the request object on django.request records: its text form is the full path with
# the query string.
_RESERVED = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime", "request"}
# From a DETAIL line to the end of that exception's text (HINT and CONTEXT lines follow it and can
# quote values too); the next traceback of an exception chain is kept.
_PG_DETAIL = re.compile(r"^DETAIL:.*?(?=\n+(?:Traceback \(most recent call last\)|The above exception was"
                        r"|During handling of the above exception)|\Z)", re.MULTILINE | re.DOTALL)
# Referer: a page URL can carry /staff/setup?token=...
_SECRET_HEADERS = {"cookie", "authorization", "x-csrftoken", "idempotency-key", "referer", "x-razorpay-signature",
                   "x-hub-signature-256"}
_QUIET_ROUTES = {"healthz", "readyz"}


def redact(value):
    """Hide the table token and any database error detail in a string, or in every string inside
    a list or dict."""
    if isinstance(value, str):
        redacted = _WHATSAPP_VERIFY_QUERY.sub(r"\1[redacted]", value)
        return _PG_DETAIL.sub("DETAIL: [redacted]", _QR_PATH.sub(r"\1[redacted]", redacted))
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    return value


def _safe(record, text):
    """redact(), and first the exact path of the request a django.request record is about."""
    path = getattr(getattr(record, "request", None), "path", None)
    prefix = next((entry for entry in _SECRET_PREFIXES if isinstance(path, str) and path.startswith(entry)), None)
    if prefix:
        # Django writes the path with unicode_escape applied.
        for form in (path, path.encode("unicode_escape").decode("ascii")):
            text = text.replace(form, f"{prefix}[redacted]")
    return redact(text)


def bind(**values):
    """Attach values (tenant_id, staff_id) to every later log line of this request."""
    current = _context.get()
    if current is not None:
        current.update({key: str(value) for key, value in values.items() if value})


class TextFormatter(logging.Formatter):
    def format(self, record):
        return _safe(record, super().format(record))


class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": _safe(record, record.getMessage()),
            **(_context.get() or {}),
            **{key: value for key, value in record.__dict__.items() if key not in _RESERVED},
        }
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(redact(entry), default=lambda value: redact(str(value)), separators=(",", ":"))


def request_log_middleware(get_response):
    """Outermost middleware: request id in, X-Request-ID and one access line out."""

    def middleware(request):
        supplied = request.META.get("HTTP_X_REQUEST_ID", "")
        context = {"request_id": supplied if _REQUEST_ID.fullmatch(supplied) else uuid.uuid4().hex}
        token = _context.set(context)
        started = time.monotonic()
        status = 500
        try:
            response = get_response(request)
            status = response.status_code
            response["X-Request-ID"] = context["request_id"]
            return response
        finally:
            match = getattr(request, "resolver_match", None)
            route = match.route if match else "unmatched"
            if not (route in _QUIET_ROUTES and status < 400):
                access_logger.info("request", extra={
                    **context, "method": request.method, "route": route, "status": status,
                    "duration_ms": round((time.monotonic() - started) * 1000, 1)})
            _context.reset(token)

    return middleware


def scrub_event(event, hint):
    """sentry_sdk before_send: drop cookies, bodies, query strings and secret headers; hide the
    table token and database error details wherever they appear in the event."""
    request = event.get("request")
    if isinstance(request, dict):
        for key in ("cookies", "data", "query_string", "env"):
            request.pop(key, None)
        if isinstance(request.get("headers"), dict):
            request["headers"] = {name: value for name, value in request["headers"].items()
                                  if name.lower() not in _SECRET_HEADERS}
        if isinstance(request.get("url"), str):
            request["url"] = request["url"].split("?")[0]
    return redact(event)
