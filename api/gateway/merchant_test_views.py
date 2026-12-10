from rest_framework import serializers

from api.gateway import attempts, merchant_tests
from api.gateway.account_views import CONFIG_LIMIT, _data, _enabled, _response
from api.gateway.views import ACTION, ConfirmInput, _action
from api.security.policy import staff_route

OWNER = {"OWNER"}


class StartInput(serializers.Serializer):
    confirm_live_charge = serializers.BooleanField(default=False)


@staff_route(["GET", "POST"], entity="outlet", roles=OWNER, limit=CONFIG_LIMIT)
def merchant_test(request, principal, target, outlet_id):
    _enabled()
    if request.method == "GET":
        return _response({"payment": merchant_tests.latest(outlet_id)})
    body = _data(StartInput, request)
    row, created = merchant_tests.reserve(target, outlet_id, principal.id, request.headers.get("Idempotency-Key", ""),
                                          body["confirm_live_charge"])
    row = _action(attempts.create_order, row)
    return _response({"payment": merchant_tests.view(row)}, 201 if created else 200)


@staff_route(["POST"], entity="outlet", roles=OWNER, limit=ACTION)
def confirm(request, principal, target, outlet_id, attempt_id):
    _enabled()
    row = merchant_tests.get(outlet_id, attempt_id)
    data = _data(ConfirmInput, request)
    row = _action(attempts.confirm, row, data["provider_order_id"], data["provider_payment_id"], data["signature"])
    return _response({"payment": merchant_tests.view(row)})


@staff_route(["POST"], entity="outlet", roles=OWNER, limit=ACTION)
def recheck(request, principal, target, outlet_id, attempt_id):
    _enabled()
    row = _action(attempts.recheck, merchant_tests.get(outlet_id, attempt_id))
    return _response({"payment": merchant_tests.view(row)})
