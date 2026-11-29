"""Account routes: password setup/change and session management. Team routes are added in Task 13."""
from rest_framework.response import Response

from api.security import limits
from api.security.credentials import CredentialService
from api.security.policy import public_route, staff_route
from api.security.sessions import SessionStore
from api.serializers import PasswordChangeInput, PasswordSetupInput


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


@staff_route(["POST"])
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
        return _signed_out({"status": "signed_out_everywhere"})
    rows = SessionStore.active_for(principal.id)
    for row in rows:
        row["current"] = row["id"] == principal.session_id
    return Response({"sessions": rows})
