"""Staff routes of the service flow: tables and visits, duty and sections, calls and deliveries,
the kitchen's bulk move and undo, and orders entered by staff."""
from rest_framework.response import Response

from api import dispatch, services, staff, visits
from api.billing import upi
from api.errors import DomainError
from api.security import limits
from api.security.policy import MANAGERS, AccessPolicy, staff_route
from api.serializers import (AssignInput, DutyInput, MoveInput, OrderInput, OrderProgressInput,
                             ServedInput, UndoInput, VoidInput)

FLOOR = frozenset({"OWNER", "MANAGER", "WAITER"})  # the people who stand at tables


@staff_route(["POST"], entity="table", roles=FLOOR)
def table_open(request, principal, target, table_id):
    visit, created = visits.open_table(table_id, principal.id)
    return Response({"visit_id": visit["id"], "status": visit["status"]}, status=201 if created else 200)


@staff_route(["POST"], entity="visit", roles=FLOOR)
def visit_accept(request, principal, target, visit_id):
    return Response(visits.accept_visit(visit_id, principal.id))


@staff_route(["POST"], entity="visit", roles=FLOOR)
def visit_void(request, principal, target, visit_id):
    serializer = VoidInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(visits.void_visit(visit_id, principal.id, serializer.validated_data["reason"]))


@staff_route(["POST"], entity="visit", roles=MANAGERS)
def visit_move(request, principal, target, visit_id):
    serializer = MoveInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(visits.move_visit(visit_id, principal.id, serializer.validated_data["to_table_id"]))


@staff_route(["GET", "PUT"], entity="outlet")
def duty(request, principal, target, outlet_id):
    """GET: who is on duty (all staff). PUT {on_duty, user_id?}: yourself on or off (owner, manager,
    waiter), or another person off (owner, manager)."""
    if request.method == "PUT":
        serializer = DutyInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user_id = data.get("user_id") or principal.id
        if user_id != principal.id:
            AccessPolicy.require_role(target, MANAGERS)
            if data["on_duty"]:
                raise DomainError("FORBIDDEN", "People go on duty themselves.", 403)
        else:
            AccessPolicy.require_role(target, dispatch.DUTY_ROLES)
        if data["on_duty"]:
            dispatch.go_on_duty(target.tenant_id, outlet_id, principal.id, principal.session_id)
        else:
            dispatch.go_off_duty(target.tenant_id, outlet_id, user_id, principal.id)
    return Response({"outlet_id": outlet_id, "duty": dispatch.duty_snapshot(outlet_id)})


@staff_route(["PUT"], entity="table", roles=FLOOR)
def table_waiter(request, principal, target, table_id):
    serializer = AssignInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(dispatch.set_table_waiter(table_id, principal.id, target.roles,
                                              serializer.validated_data["user_id"]))


@staff_route(["GET"], entity="outlet")
def tasks(request, principal, target, outlet_id):
    # What a guest says they paid is for the people who handle money.
    claims = upi.open_claims(outlet_id) if target.roles & dispatch.DESK_ROLES else []
    return Response({**dispatch.tasks_snapshot(outlet_id), "upi_claims": claims})


def _assign(kind):
    def view(request, principal, target, **ids):
        serializer = AssignInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(dispatch.assign(kind, ids[f"{kind}_id"], principal.id, serializer.validated_data["user_id"]))
    return staff_route(["POST"], entity=kind, roles=MANAGERS)(view)


def _claim(kind):
    def view(request, principal, target, **ids):
        return Response(dispatch.claim(kind, ids[f"{kind}_id"], principal, target.roles))
    return staff_route(["POST"], entity=kind, roles=FLOOR)(view)


def _release(kind):
    def view(request, principal, target, **ids):
        return Response(dispatch.release(kind, ids[f"{kind}_id"], principal.id))
    return staff_route(["POST"], entity=kind, roles=FLOOR)(view)


request_assign, request_claim, request_release = _assign("request"), _claim("request"), _release("request")
delivery_assign, delivery_claim, delivery_release = _assign("delivery"), _claim("delivery"), _release("delivery")


@staff_route(["POST"], entity="delivery", roles=FLOOR)
def delivery_served(request, principal, target, delivery_id):
    serializer = ServedInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(dispatch.serve_delivery(delivery_id, principal.id, target.roles,
                                            serializer.validated_data["lines"]))


@staff_route(["POST"], entity="order", roles=staff.KITCHEN_MOVES)
def order_progress(request, principal, target, order_id):
    serializer = OrderProgressInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(staff.progress_order(order_id, principal.id, serializer.validated_data["to_state"]))


@staff_route(["POST"], entity="line", roles={"OWNER", "MANAGER", "KITCHEN", "WAITER"})
def line_undo(request, principal, target, line_id):
    serializer = UndoInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    return Response(staff.undo_line(line_id, principal.id, target.roles, data["expected_revision"], data["reason"]))


@staff_route(["POST"], entity="table", roles=FLOOR, limit=limits.STAFF_ORDER)
def table_orders(request, principal, target, table_id):
    serializer = OrderInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    order_id, created = services.place_staff_order(table_id, principal.id, serializer.validated_data,
                                                   request.headers.get("Idempotency-Key", ""))
    return Response(services.order_snapshot(order_id), status=201 if created else 200)
