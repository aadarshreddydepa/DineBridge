"""Account and team routes: password setup/change, session management, team membership."""
from rest_framework.response import Response

from api import dispatch
from api.security import limits
from api.security.credentials import CredentialService
from api.security.policy import MANAGERS, public_route, staff_route
from api.security.sessions import SessionStore
from api.serializers import MembershipUpdateInput, PasswordChangeInput, PasswordSetupInput, TeamAddInput
from api.team import TeamService


def _signed_out(body):
    response = Response(body)
    response.delete_cookie(SessionStore.COOKIE, path="/")
    return response


@public_route(["POST"], limit=limits.PASSWORD_SETUP)
def password_setup(request):
    serializer = PasswordSetupInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    CredentialService.setup_password(serializer.validated_data["token"], serializer.validated_data["password"])
    return Response({"status": "password_set"})


@staff_route(["POST"], limit=limits.PASSWORD_CHANGE)
def password_change(request, principal, target):
    serializer = PasswordChangeInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    CredentialService.change_password(principal, serializer.validated_data["current"],
                                      serializer.validated_data["new"])
    return _signed_out({"status": "password_changed"})


@staff_route(["GET", "DELETE"])
def sessions(request, principal, target):
    if request.method == "DELETE":
        SessionStore.revoke_all(principal.id)
        dispatch.off_duty_after_sign_out(principal.id)  # no session is left: nobody is on the floor
        return _signed_out({"status": "signed_out_everywhere"})
    rows = SessionStore.active_for(principal.id)
    for row in rows:
        row["current"] = row["id"] == principal.session_id
    return Response({"sessions": rows})


@staff_route(["GET", "POST"], entity="outlet", roles=MANAGERS)
def team(request, principal, target, outlet_id):
    service = TeamService(principal, target)
    if request.method == "GET":
        return Response({"members": service.members()})
    serializer = TeamAddInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(service.add(**serializer.validated_data), status=201)


@staff_route(["PATCH"], entity="membership", roles=MANAGERS)
def membership_update(request, principal, target, membership_id):
    serializer = MembershipUpdateInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(TeamService(principal, target).update(membership_id, **serializer.validated_data))


@staff_route(["POST"], entity="membership", roles=MANAGERS)
def membership_reset_link(request, principal, target, membership_id):
    return Response({"reset_url": TeamService(principal, target).reset_link(membership_id)})
