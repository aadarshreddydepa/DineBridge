"""Staff routes of the service flow: tables and visits, duty and sections, calls and deliveries,
the kitchen's bulk move and undo, and orders entered by staff."""
from rest_framework.response import Response

from api import visits
from api.security.policy import staff_route
from api.serializers import VoidInput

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
