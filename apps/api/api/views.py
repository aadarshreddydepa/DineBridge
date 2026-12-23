import logging
from functools import partial
from urllib.parse import urlencode

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.http import HttpResponseRedirect
from django.middleware.csrf import get_token
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework.response import Response

from api import admin_views, catalog, dispatch, eta, outbox, services, staff, streams
from api import health as readiness_checks
from api.billing import config as billing_config
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.games import config as games_config
from api.security import limits
from api.security.context import TenantContext
from api.security.policy import (ACCESS_COOKIE, ACCESS_MAX_AGE, MANAGERS, AccessPolicy,
                                 guest_route, guest_still_allowed, public_route, staff_route,
                                 staff_still_allowed)
from api.security.sessions import SessionStore, cookie_options
from api.serializers import (BillingInput, OrderInput, ProgressInput,
                             ServiceRequestInput, StaffLoginInput)

# Compared against when the email is unknown, so both outcomes cost one hash check.
_DUMMY_HASH = make_password("dinebridge-dummy-password")
logger = logging.getLogger(__name__)


@public_route(["GET"], limit=None)
def health(request):
    # A superuser, BYPASSRLS role or table owner is exempt from row-level security.
    role = one("""SELECT rolsuper OR rolbypassrls OR EXISTS (
                      SELECT 1 FROM pg_tables WHERE schemaname = 'public' AND tableowner = current_user
                  ) AS unrestricted
                  FROM pg_roles WHERE rolname = current_user""")
    if role["unrestricted"] and not settings.DEBUG and not settings.ALLOW_OWNER_DB_ROLE:
        logger.critical("The API is connected as a database role that bypasses row-level security. "
                        "Set APP_DB_USER and APP_DB_PASSWORD (or point DATABASE_URL at the restricted role).")
        return Response({"status": "unsafe_database_role"}, status=503)
    if role["unrestricted"] and not settings.DEBUG:
        logger.warning("API is connected as a database role that bypasses row-level security; "
                       "ALLOW_OWNER_DB_ROLE is set")
    return Response({"status": "ok"})


@public_route(["GET"])  # open to anyone, so it takes the per-address limit of the public routes
def ready(request):
    body, status = readiness_checks.readiness()
    return Response(body, status=status)


@ensure_csrf_cookie
@public_route(["GET"])
def csrf_cookie(request):
    return Response({"csrf_token": get_token(request)})


@guest_route(["GET"])
def customer_access(request, principal):
    access = principal.access
    # Seed the stream restart key using the same scan generation as guest_visit.
    # An already open visit should not trigger a second subscription on page load.
    table = one(
        """SELECT t.label, v.id AS visit_id FROM dining_table t
           LEFT JOIN dining_visit v ON v.table_id = t.id AND v.visit_number = %s
                                    AND v.status = ANY(%s)
           WHERE t.id = %s AND t.active""",
        [access["expected_visit_number"], services.ACTIVE_VISIT, access["table_id"]],
    )
    if not table:
        raise DomainError("ACCESS_EXPIRED", "Scan the table QR code again.", 401)
    return Response({"access_id": access["id"], "outlet_id": access["outlet_id"], "table_label": table["label"],
                     "visit_id": table["visit_id"]})


@public_route(["GET"], tenant_from="outlet")
def outlet_config(request, outlet_id):
    return Response({**catalog.outlet_config(outlet_id), "games": games_config.public(outlet_id)})


@public_route(["GET"], tenant_from="outlet")
def outlet_menu(request, outlet_id):
    return Response(catalog.outlet_menu(outlet_id))


@never_cache
@public_route(["GET"], limit=limits.QR_SCAN)
def qr_bootstrap(request, token):
    raw, access = services.bootstrap_access(token)
    url = f"{settings.FRONTEND_URL}/menu?{urlencode({'outlet': str(access['outlet_id']), 'access': str(access['access_id'])})}"
    response = HttpResponseRedirect(url)
    response.set_cookie(ACCESS_COOKIE, raw, **cookie_options(ACCESS_MAX_AGE))
    response["Referrer-Policy"] = "no-referrer"
    response["Cache-Control"] = "no-store"
    return response


@guest_route(["POST"], limit=limits.BASKET_QUOTE)
def basket_quote(request, principal):
    serializer = OrderInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    _, quote = services._validate_lines(principal.access["outlet_id"], serializer.validated_data["lines"], lock=False)
    return Response(quote)


@guest_route(["GET", "POST"], limit=limits.ORDER, allow_revoked_for=("POST",))
def orders(request, principal):
    access = principal.access
    if request.method == "GET":
        # The whole table's orders: a table is one bill.
        return Response({"orders": services.guest_orders(access, services.guest_visit(access))})
    serializer = OrderInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    order_id, created = services.place_order(access, serializer.validated_data,
                                              request.headers.get("Idempotency-Key", ""))
    return Response(services.order_snapshot(order_id, for_access=access["id"]), status=201 if created else 200)


@guest_route(["GET"])
def order_detail(request, principal, order_id):
    return Response(services.guest_order(principal.access, order_id))


@guest_route(["GET"])
def guest_table(request, principal):
    """The one snapshot the guest app refetches on events: table, visit, orders, calls."""
    return Response(services.table_snapshot(principal.access))


@guest_route(["POST"], limit=limits.SERVICE_REQUEST)
def service_requests(request, principal):
    access = principal.access
    serializer = ServiceRequestInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    limits.SERVICE_REQUEST_TABLE.hit(access["table_id"])
    saved, created = dispatch.request_service(access, data["kind"], data["reasons"], data["note"])
    return Response(saved, status=201 if created else 200)


@public_route(["POST"], limit=limits.LOGIN_IP)
def staff_login(request):
    serializer = StaffLoginInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    email = serializer.validated_data["email"].strip().lower()
    # Per-address first: once an address is blocked it stops counting towards the account-wide
    # ceiling, so a single attacker cannot lock the account out for everyone else.
    limits.LOGIN_EMAIL.hit(f"{email}|{limits.client_ip(request)}")
    limits.LOGIN_EMAIL_GLOBAL.hit(email)
    user = one("SELECT id, email, full_name, password FROM resolve_staff_login(%s)", [email])
    matches = check_password(serializer.validated_data["password"], user["password"] if user else _DUMMY_HASH)
    if not user or not matches:
        raise DomainError("INVALID_CREDENTIALS", "Invalid email or password.", 401)
    TenantContext.set(staff_id=user["id"])
    raw = SessionStore.create(user["id"], request)
    execute("UPDATE staff_user SET last_login = now() WHERE id = %s", [user["id"]])
    response = Response({"id": user["id"], "email": user["email"], "full_name": user["full_name"]})
    response.set_cookie(SessionStore.COOKIE, raw, **cookie_options(SessionStore.MAX_AGE))
    return response


@public_route(["POST"])
def staff_logout(request):
    principal = SessionStore.resolve(request.COOKIES.get(SessionStore.COOKIE))
    if principal:
        TenantContext.set(staff_id=principal.id)
        SessionStore.revoke(principal.session_id)
        # Duty ends with the person's last session: signing out of the laptop while the phone is
        # still signed in leaves them on the floor.
        if not SessionStore.active_for(principal.id):
            dispatch.off_duty_after_sign_out(principal.id)
    response = Response({"status": "logged_out"})
    response.delete_cookie(SessionStore.COOKIE, path="/")
    return response


@staff_route(["GET"])
def staff_me(request, principal, target):
    memberships = all_rows(
        "SELECT tenant_id, outlet_id, role FROM staff_membership WHERE user_id = %s AND active ORDER BY role",
        [principal.id],
    )
    return Response({"id": principal.id, "email": principal.email, "full_name": principal.full_name,
                     "memberships": memberships, "games_enabled": settings.GAMES_ENABLED,
                     "reports_enabled": settings.REPORTS_ENABLED,
                     "payments_enabled": settings.ONLINE_PAYMENTS_ENABLED})


@staff_route(["GET"])
def staff_outlets(request, principal, target):
    tenants = all_rows("SELECT DISTINCT tenant_id FROM staff_membership WHERE user_id = %s AND active",
                       [principal.id])
    outlets = []
    for tenant in tenants:
        # Outlets are tenant rows: read each tenant under its own context.
        TenantContext.set(tenant_id=tenant["tenant_id"], staff_id=principal.id)
        outlets += all_rows(
            """SELECT o.id, o.tenant_id, o.brand_id, o.name, o.slug,
                      o.ordering_enabled, b.display_name AS brand_name,
                      EXISTS (SELECT 1 FROM staff_membership bm
                              WHERE bm.user_id = %s AND bm.active AND bm.tenant_id = o.tenant_id
                                AND bm.outlet_id IS NULL AND bm.role IN ('OWNER', 'MANAGER')) AS can_edit_brand,
                      ARRAY(SELECT DISTINCT sm.role FROM staff_membership sm
                            WHERE sm.user_id = %s AND sm.active AND sm.tenant_id = o.tenant_id
                              AND (sm.outlet_id IS NULL OR sm.outlet_id = o.id)
                            ORDER BY sm.role) AS roles
               FROM outlet o JOIN brand b ON b.id = o.brand_id
               JOIN tenant t ON t.id = o.tenant_id
               WHERE o.active AND b.active AND t.active
                 AND EXISTS (SELECT 1 FROM staff_membership sm
                             WHERE sm.user_id = %s AND sm.active AND sm.tenant_id = o.tenant_id
                               AND (sm.outlet_id IS NULL OR sm.outlet_id = o.id))""",
            [principal.id, principal.id, principal.id],
        )
    outlets.sort(key=lambda row: (row["brand_name"], row["name"]))
    return Response({"outlets": outlets})


@staff_route(["GET", "POST"], entity="outlet")
def staff_tables(request, principal, target, outlet_id):
    if request.method == "POST":
        AccessPolicy.require_role(target, MANAGERS)
        return admin_views.create_table(request, principal, outlet_id)
    return Response(staff.tables_snapshot(outlet_id))


@staff_route(["GET"], entity="outlet", roles=MANAGERS)
def staff_catalogue(request, principal, target, outlet_id):
    rows = all_rows(
        """SELECT c.id AS category_id, c.name AS category_name, c.display_order AS category_order,
                  mi.id AS item_id, mi.name AS item_name, mi.description, mi.dietary_type, mi.tax_category_id,
                  iv.id AS variant_id, iv.name AS variant_name,
                  oo.id AS offering_id, oo.price_paise, oo.version,
                  oo.available, oo.active AS offering_active,
                  oo.estimate_min_minutes, oo.estimate_max_minutes,
                  photo.storage_key AS primary_image_key
           FROM outlet o
           JOIN menu_category c ON c.brand_id = o.brand_id AND c.active
           LEFT JOIN menu_item mi ON mi.category_id = c.id AND mi.active
           LEFT JOIN item_variant iv ON iv.item_id = mi.id AND iv.active
           LEFT JOIN outlet_offering oo ON oo.variant_id = iv.id AND oo.outlet_id = o.id
           LEFT JOIN LATERAL (
             SELECT ma.storage_key FROM menu_item_image mii
             JOIN media_asset ma ON ma.id = mii.asset_id AND ma.status = 'READY'
             WHERE mii.item_id = mi.id AND mii.active
             ORDER BY mii.display_order, mii.id LIMIT 1
           ) photo ON true
           WHERE o.id = %s
           ORDER BY c.display_order, c.name, mi.name, iv.display_order, iv.name""",
        [outlet_id],
    )
    for row in rows:
        key = row.pop("primary_image_key")
        row["primary_image_url"] = catalog._asset_url(key) if key else None
    return Response({"outlet_id": outlet_id, "items": rows,
                     "tax_categories": billing_config.tax_categories(target.tenant_id),
                     "default_tax_category_id": billing_config.settings_row(outlet_id)["default_tax_category_id"]})


@staff_route(["GET"], entity="outlet")
def staff_queue(request, principal, target, outlet_id):
    return Response({"outlet_id": outlet_id, "lines": staff.kitchen_queue(outlet_id)})


@staff_route(["GET"], entity="outlet")
def staff_requests(request, principal, target, outlet_id):
    rows = all_rows(
        """SELECT sr.id, sr.visit_id, sr.kind, sr.status, sr.reasons, sr.note, sr.requested_at,
                  sr.assigned_to_id, dt.label AS table_label
           FROM service_request sr JOIN dining_visit dv ON dv.id = sr.visit_id
           JOIN dining_table dt ON dt.id = dv.table_id
           WHERE sr.outlet_id = %s AND sr.status <> 'RESOLVED' ORDER BY sr.requested_at""",
        [outlet_id],
    )
    return Response({"outlet_id": outlet_id, "requests": rows})


@staff_route(["GET"], entity="visit")
def staff_visit_orders(request, principal, target, visit_id):
    orders_for_visit = all_rows("SELECT id FROM orders WHERE visit_id = %s ORDER BY placed_at, id", [visit_id])
    estimates = eta.line_estimates(target.outlet_id)
    return Response({"visit_id": visit_id,
                     "orders": [services.order_snapshot(row["id"], estimates) for row in orders_for_visit],
                     "reconciliation": staff.reconciliation(visit_id)})


@staff_route(["POST"], entity="order")
def staff_order_seen(request, principal, target, order_id):
    staff.mark_seen(order_id, principal.id)
    return Response({"id": order_id, "seen": True})


@staff_route(["PATCH"], entity="line", roles={"OWNER", "MANAGER", "KITCHEN", "WAITER"})
def staff_line_progress(request, principal, target, line_id):
    serializer = ProgressInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    AccessPolicy.require_role(target, MANAGERS if data["to_state"] == "CANCELLED" else
                              {"OWNER", "MANAGER", "WAITER"} if data["to_state"] == "SERVED" else
                              {"OWNER", "MANAGER", "KITCHEN"})
    return Response(staff.progress_line(line_id, principal.id, data["to_state"],
                                        data["quantity"], data["expected_revision"], data["reason"],
                                        data.get("from_state")))


@staff_route(["POST"], entity="visit", roles={"OWNER", "MANAGER", "CASHIER"})
def staff_checkout(request, principal, target, visit_id):
    return Response(staff.start_checkout(visit_id, principal.id))


@staff_route(["POST"], entity="visit", roles={"OWNER", "MANAGER", "CASHIER"})
def staff_cancel_checkout(request, principal, target, visit_id):
    return Response(staff.cancel_checkout(visit_id, principal.id))


@staff_route(["POST"], entity="visit", roles={"OWNER", "MANAGER", "CASHIER"})
def staff_complete_billing(request, principal, target, visit_id):
    serializer = BillingInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    closure, created = staff.complete_billing(visit_id, principal.id, serializer.validated_data)
    return Response(closure, status=201 if created else 200)


@staff_route(["POST"], entity="request", roles={"OWNER", "MANAGER", "WAITER", "CASHIER"})
def staff_resolve_request(request, principal, target, request_id):
    return Response(dispatch.resolve_request(request_id, principal.id, target.roles))


@staff_route(["GET"], entity="outlet")
def staff_events(request, principal, target, outlet_id):
    after = _event_cursor(request)
    if _cursor_expired(outlet_id, after):
        return Response({"resync_required": True}, status=409)
    rows = all_rows(
        """SELECT id, event_type, payload, created_at FROM domain_event
           WHERE outlet_id = %s AND id > %s AND created_at > now() - interval '7 days'
           ORDER BY id LIMIT 200""",
        [outlet_id, after],
    )
    return Response({"outlet_id": outlet_id, "events": rows,
                     "cursor": rows[-1]["id"] if rows else after})


def _event_cursor(request):
    try:
        value = int(request.headers.get("Last-Event-ID") or request.query_params.get("after", "0"))
    except ValueError as exc:
        raise DomainError("INVALID_CURSOR", "Event cursor must be an integer.", 400) from exc
    if value < 0 or value > 2**63 - 1:
        raise DomainError("INVALID_CURSOR", "Event cursor is out of range.", 400)
    return value


def _cursor_expired(outlet_id, after):
    if after == 0:
        return False
    old = one(
        """SELECT max(id) AS id FROM domain_event WHERE outlet_id = %s
           AND created_at <= now() - interval '7 days'""",
        [outlet_id],
    )
    return old["id"] is not None and after <= old["id"]


def _open_stream(scope, after, render, caps):
    """Shared by both stream routes. The decorator has already authorized and set the context;
    scope.still_allowed repeats that check on each of the stream's database reads.
    caps: (StreamCap, key) pairs; a slot is taken from each and all are given back on close."""
    # No cursor, or one too far back (streams.REPLAY_WINDOW): the client loads a snapshot when the
    # stream opens and needs only what happens next.
    cursor = streams.replay_start(scope.outlet_id, after)
    releases = []

    def release():
        for give_back in releases:
            give_back()

    try:
        for cap, ident in caps:
            releases.append(cap.acquire(ident))
    except DomainError:
        release()  # a later cap is full: the slots already taken must not wait for their expiry
        raise
    fetch = sync_to_async(partial(streams.fetch_events, scope), thread_sensitive=True)
    return streams.sse_response(streams.event_stream(
        outbox.channel(scope.outlet_id), cursor, fetch, render, on_close=release))


@staff_route(["GET"], entity="outlet", stream=True)
def staff_event_stream(request, principal, target, outlet_id):
    # No 409 resync_required here (staff_events keeps it): an expired cursor is outside the replay
    # window or has nothing left to replay, and the client resyncs on every stream open anyway.
    still_allowed = partial(staff_still_allowed, request.COOKIES.get(SessionStore.COOKIE), principal,
                            target.tenant_id, outlet_id)
    scope = streams.Scope(tenant_id=target.tenant_id, outlet_id=outlet_id, staff_id=principal.id,
                          still_allowed=still_allowed)
    return _open_stream(scope, _event_cursor(request), streams.staff_frame,
                        [(limits.STAFF_STREAMS, principal.session_id)])


@guest_route(["GET"], stream=True)
def guest_event_stream(request, principal):
    """Only this guest's visit and menu changes, as event type and id; see streams.guest_frame."""
    access = principal.access
    # The table's visit, not the one this access is bound to: a guest who has not ordered or called
    # is bound to none and must still hear about the table's orders. Read once, when the stream
    # opens; the app reopens its stream when a visit appears.
    visit = services.guest_visit(access)
    visit_id = visit["id"] if visit else None
    scope = streams.Scope(tenant_id=access["tenant_id"], outlet_id=access["outlet_id"],
                          guest=True, visit_id=visit_id,
                          still_allowed=partial(guest_still_allowed, access["id"]))
    return _open_stream(scope, _event_cursor(request), partial(streams.guest_frame, visit_id=visit_id),
                        [(limits.GUEST_STREAMS, principal.id),
                         (limits.GUEST_ADDRESS_STREAMS, limits.client_ip(request))])
