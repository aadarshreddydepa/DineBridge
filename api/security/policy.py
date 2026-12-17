"""Authentication, authorization and the three route decorators every view must use."""
import hashlib
from functools import wraps

from django.middleware.csrf import CsrfViewMiddleware
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.renderers import BaseRenderer, JSONRenderer

from api.db import all_rows, one
from api.errors import DomainError
from api.security import limits
from api.security.context import TenantContext
from api.security.principals import GuestPrincipal, Target
from api.security.sessions import SessionStore

ALL_STAFF = frozenset({"OWNER", "MANAGER", "CASHIER", "KITCHEN", "WAITER"})
MANAGERS = frozenset({"OWNER", "MANAGER"})
ACCESS_COOKIE = "db_access"
ACCESS_MAX_AGE = 12 * 60 * 60

LABELS = {
    "tenant": "Restaurant group", "outlet": "Outlet", "brand": "Brand", "category": "Category", "item": "Menu item",
    "variant": "Variant", "group": "Modifier group", "table": "Table", "visit": "Visit",
    "order": "Order", "line": "Order line", "request": "Service request", "membership": "Team member",
    "delivery": "Delivery task", "bill": "Bill", "payment": "Payment", "adjustment": "Adjustment",
    "tax_category": "Tax category",
}


class AccessPolicy:
    @staticmethod
    def roles(staff_id, tenant_id, outlet_id, scope="outlet"):
        """Roles the staff member holds. Tenant scope counts only tenant-wide memberships."""
        if scope == "tenant" or outlet_id is None:
            rows = all_rows(
                """SELECT role FROM staff_membership
                   WHERE user_id = %s AND tenant_id = %s AND active AND outlet_id IS NULL""",
                [staff_id, tenant_id],
            )
        else:
            rows = all_rows(
                """SELECT role FROM staff_membership
                   WHERE user_id = %s AND tenant_id = %s AND active
                     AND (outlet_id IS NULL OR outlet_id = %s)""",
                [staff_id, tenant_id, outlet_id],
            )
        return frozenset(row["role"] for row in rows)

    @classmethod
    def authorize(cls, principal, kind, entity_id, roles, scope="outlet"):
        found = one("SELECT tenant_id, outlet_id, brand_id FROM resolve_entity(%s, %s)", [kind, entity_id])
        if not found:
            raise DomainError(f"{kind.upper()}_NOT_FOUND", f"{LABELS[kind]} not found.", 404)
        held = cls.roles(principal.id, found["tenant_id"], found["outlet_id"], scope)
        if not held & frozenset(roles):
            raise DomainError("FORBIDDEN", "No permitted role for this outlet.", 403)
        TenantContext.set(tenant_id=found["tenant_id"], staff_id=principal.id)
        return Target(found["tenant_id"], found["outlet_id"], found["brand_id"], held)

    @staticmethod
    def require_role(target, roles):
        if not target.roles & frozenset(roles):
            raise DomainError("FORBIDDEN", "No permitted role for this outlet.", 403)


def authenticate_staff(request):
    principal = SessionStore.resolve(request.COOKIES.get(SessionStore.COOKIE))
    if principal is None:
        raise DomainError("AUTH_REQUIRED", "Staff login required.", 401)
    TenantContext.set(staff_id=principal.id)
    return principal


def staff_still_allowed(raw_session, principal, tenant_id, outlet_id, roles=ALL_STAFF):
    """Whether what authenticate_staff and AccessPolicy.authorize accepted still holds: the session
    (not revoked, not expired, user active) and an active membership with a permitted role. For a
    response that outlives its request. The caller has set app.staff_id to principal.id, which
    makes the member's own memberships readable; no context is changed here."""
    current = SessionStore.resolve(raw_session)
    return (current is not None and current.session_id == principal.session_id and current.id == principal.id
            and bool(AccessPolicy.roles(principal.id, tenant_id, outlet_id) & frozenset(roles)))


def guest_still_allowed(access_id):
    """Whether a browser access authenticate_guest accepted is still neither revoked nor expired.
    The caller has set the tenant context."""
    return one("SELECT 1 AS valid FROM browser_access WHERE id = %s AND revoked_at IS NULL AND expires_at > now()",
               [access_id]) is not None


def authenticate_guest(request, *, allow_revoked=False):
    raw = request.COOKIES.get(ACCESS_COOKIE)
    if not raw:
        raise DomainError("ACCESS_REQUIRED", "Scan the table QR code first.", 401)
    expired = DomainError("ACCESS_EXPIRED", "Scan the table QR code again.", 401)
    try:
        token_hash = hashlib.sha256(raw.encode("ascii")).digest()
    except UnicodeEncodeError as exc:
        raise expired from exc
    found = one("SELECT tenant_id FROM resolve_browser_access(%s)", [token_hash])
    if not found:
        raise expired
    TenantContext.set(tenant_id=found["tenant_id"])
    access = one(
        """SELECT id, tenant_id, outlet_id, table_id, visit_id, expected_visit_number,
                  expires_at, revoked_at
           FROM browser_access WHERE token_hash = %s""",
        [token_hash],
    )
    if not access or access["expires_at"] <= timezone.now() or (access["revoked_at"] and not allow_revoked):
        raise expired
    expected = request.GET.get("expected_access")
    if expected is not None and expected != str(access["id"]):
        raise DomainError("ACCESS_CHANGED", "Another table was scanned. Scan your table again to continue.", 409)
    return GuestPrincipal(access)


def _csrf_rejection(request):
    """DRF views are csrf_exempt; enforce Django's check ourselves (it ignores safe methods)."""
    django_request = getattr(request, "_request", request)
    return CsrfViewMiddleware(lambda req: None).process_view(django_request, lambda req: None, (), {})


class _EventStreamMedia(BaseRenderer):
    """Names the media type of an event stream for content negotiation. It never renders: the
    stream is a StreamingHttpResponse, and errors are rendered as JSON (see _StreamNegotiation)."""
    media_type = "text/event-stream"
    format = "event-stream"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        raise NotImplementedError("an event stream is not rendered from response data")


class _PdfMedia(BaseRenderer):
    """Names the media type of a PDF route for content negotiation. Like _EventStreamMedia it never
    renders: the view returns an HttpResponse, and errors are rendered as JSON."""
    media_type = "application/pdf"
    format = "pdf"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        raise NotImplementedError("a PDF is not rendered from response data")


class _StreamNegotiation(DefaultContentNegotiation):
    """For a stream route. A browser's EventSource sends `Accept: text/event-stream`, which the
    default JSON-only negotiation answers with 406. Here that header (or one accepting JSON) is
    acceptable, and anything DRF does render for the route, which is only ever an error body
    (401, 403, 404, 429), is JSON."""

    def select_renderer(self, request, renderers, format_suffix=None):
        super().select_renderer(request, renderers, format_suffix)  # 406 when neither is accepted
        return renderers[0], renderers[0].media_type


def _declare(kind, methods, handler, stream=False, pdf=False):
    view = api_view(methods)(handler)
    view.route_kind = kind
    media = ([_EventStreamMedia] if stream else []) + ([_PdfMedia] if pdf else [])
    if media:
        # On this view's own class: no other route's negotiation changes.
        view.cls.renderer_classes = [JSONRenderer, *media]
        view.cls.content_negotiation_class = _StreamNegotiation
    return view


def staff_route(methods, *, entity=None, roles=ALL_STAFF, scope="outlet", limit=None, stream=False, pdf=False):
    """View signature: view(request, principal, target, **url_kwargs). target is None without entity.

    entity names a kind known to resolve_entity; its ID is read from the URL kwarg f"{entity}_id".
    limit applies to non-GET requests, keyed on the staff user.
    stream=True for a view that returns an event stream (see _StreamNegotiation).
    pdf=True for a view that returns a PDF (see _PdfMedia).
    """

    def decorate(view):
        @wraps(view)
        def handler(request, *args, **kwargs):
            rejection = _csrf_rejection(request)
            if rejection is not None:
                return rejection
            principal = authenticate_staff(request)
            limits.STAFF_DEFAULT.hit(principal.session_id)
            if limit is not None and request.method != "GET":
                limit.hit(principal.id)
            target = None
            if entity is not None:
                target = AccessPolicy.authorize(principal, entity, kwargs[f"{entity}_id"], roles, scope)
            return view(request, principal, target, *args, **kwargs)

        return _declare("staff", methods, handler, stream, pdf)

    return decorate


def guest_route(methods, *, limit=None, allow_revoked_for=(), stream=False, pdf=False):
    """View signature: view(request, principal, **url_kwargs). limit applies to non-GET requests.
    stream=True for a view that returns an event stream (see _StreamNegotiation).
    pdf=True for a view that returns a PDF (see _PdfMedia)."""

    def decorate(view):
        @wraps(view)
        def handler(request, *args, **kwargs):
            rejection = _csrf_rejection(request)
            if rejection is not None:
                return rejection
            principal = authenticate_guest(request, allow_revoked=request.method in allow_revoked_for)
            limits.GUEST_DEFAULT.hit(principal.id)
            if limit is not None and request.method != "GET":
                limit.hit(principal.id)
            return view(request, principal, *args, **kwargs)

        return _declare("guest", methods, handler, stream, pdf)

    return decorate


def public_route(methods, *, tenant_from=None, limit=limits.PUBLIC_DEFAULT, pdf=False, signed_hook=False):
    """View signature unchanged. tenant_from="outlet" sets the tenant context from the outlet_id kwarg.
    pdf=True for a view that returns a PDF (see _PdfMedia). A signed hook verifies its own provider signature."""

    def decorate(view):
        @wraps(view)
        def handler(request, *args, **kwargs):
            if not signed_hook:
                rejection = _csrf_rejection(request)
                if rejection is not None:
                    return rejection
            if limit is not None:
                limit.hit(limits.client_ip(request))
            if tenant_from == "outlet":
                found = one("SELECT tenant_id FROM resolve_entity('outlet', %s)", [kwargs["outlet_id"]])
                if not found:
                    raise DomainError("OUTLET_NOT_FOUND", "Outlet not found.", 404)
                TenantContext.set(tenant_id=found["tenant_id"])
            return view(request, *args, **kwargs)

        result = _declare("public", methods, handler, pdf=pdf)
        result.signed_hook = signed_hook
        return result

    return decorate
