from django.conf import settings
from rest_framework import serializers
from rest_framework.response import Response

from api.errors import DomainError
from api.gateway import accounts
from api.gateway.provider import GatewayError
from api.security import limits
from api.security.policy import staff_route

TILL = {"OWNER", "MANAGER", "CASHIER"}
CONFIG_LIMIT = limits.Limit("gateway_config", 10, 3600)


class VersionInput(serializers.Serializer):
    expected_version = serializers.IntegerField(min_value=1)


class ConnectInput(VersionInput):
    label = serializers.CharField(max_length=60)
    public_key_id = serializers.RegexField(r"\Arzp_(?:test|live)_[A-Za-z0-9]{1,52}\Z", max_length=64)
    api_secret = serializers.CharField(min_length=8, max_length=160, trim_whitespace=False, write_only=True)


class SettingsInput(VersionInput):
    online_payments = serializers.ChoiceField(["ON", "OFF"], required=False)
    allow_part_payment = serializers.BooleanField(required=False)
    tip_presets_bp = serializers.ListField(child=serializers.IntegerField(min_value=100, max_value=3000),
                                           min_length=1, max_length=4, required=False)
    tip_max_paise = serializers.IntegerField(min_value=0, max_value=2000000, required=False)

    def validate_tip_presets_bp(self, values):
        return sorted(set(values))


def _data(serializer, request):
    parsed = serializer(data=request.data)
    parsed.is_valid(raise_exception=True)
    return parsed.validated_data


def _enabled():
    if not settings.ONLINE_PAYMENTS_ENABLED:
        raise DomainError("NOT_FOUND", "Online payments are not available.", 404)


def _response(body, status=200):
    response = Response(body, status=status)
    response["Cache-Control"] = "private, no-store"
    return response


@staff_route(["GET", "PATCH"], entity="outlet", roles=TILL, limit=CONFIG_LIMIT)
def payment_settings(request, principal, target, outlet_id):
    if request.method == "GET":
        return _response(accounts.details(outlet_id))
    _enabled()
    if "OWNER" not in target.roles:
        raise DomainError("FORBIDDEN", "Only an owner can change payment settings.", 403)
    return _response(accounts.update(target, outlet_id, principal.id, _data(SettingsInput, request)))


@staff_route(["POST"], entity="outlet", roles={"OWNER"}, limit=CONFIG_LIMIT)
def connect(request, principal, target, outlet_id):
    _enabled()
    try:
        return _response(accounts.connect(target, outlet_id, principal.id, _data(ConnectInput, request)), 201)
    except GatewayError:
        raise DomainError("GATEWAY_UNAVAILABLE", "Payment credentials could not be configured.", 503) from None


@staff_route(["POST"], entity="outlet", roles={"OWNER"}, limit=CONFIG_LIMIT)
def rotate_webhook(request, principal, target, outlet_id):
    _enabled()
    try:
        return _response(accounts.rotate(target, outlet_id, principal.id, _data(VersionInput, request)["expected_version"]))
    except GatewayError:
        raise DomainError("GATEWAY_UNAVAILABLE", "The webhook secret could not be rotated.", 503) from None
