"""Checkout routes and the authenticated Razorpay notification endpoint."""
import re

from django.core.exceptions import RequestDataTooBig
from rest_framework import serializers
from rest_framework.response import Response

from api.errors import DomainError
from api.db import one
from api.gateway import accounts, attempts, refunds
from api.gateway.provider import GatewayError, InvalidSignature
from api.security import limits
from api.security.context import TenantContext
from api.security.policy import MANAGERS, guest_route, public_route, staff_route

TILL = {"OWNER", "MANAGER", "CASHIER"}
START = limits.Limit("pay_attempt", 6, 600)
ACTION = limits.Limit("pay_action", 20, 60)
HOOK = limits.Limit("gateway_hook", 240, 60)
HOOK_SLUG = re.compile(r"[A-Za-z0-9_-]{32}")
HOOK_MAX_BYTES = 128 * 1024


class AttemptInput(serializers.Serializer):
    amount_paise = serializers.IntegerField(min_value=100, max_value=10000000000)
    tip_paise = serializers.IntegerField(min_value=0, max_value=2000000, required=False, default=0)


class ConfirmInput(serializers.Serializer):
    provider_order_id = serializers.RegexField(r"\Aorder_[A-Za-z0-9_]{1,74}\Z")
    provider_payment_id = serializers.RegexField(r"\Apay_[A-Za-z0-9_]{1,76}\Z")
    signature = serializers.RegexField(r"\A[0-9a-fA-F]{64}\Z", write_only=True)


class TipReturnInput(serializers.Serializer):
    reason = serializers.CharField(max_length=300)


def _response(result, status=200):
    response = Response(result, status=status)
    response["Cache-Control"] = "private, no-store"
    return response


def _action(action, *args, **kwargs):
    try:
        return action(*args, **kwargs)
    except GatewayError:
        raise DomainError("GATEWAY_UNAVAILABLE", "Payment verification is temporarily unavailable. Check the same payment again.", 503) from None


@guest_route(["GET"], allow_revoked_for=("GET",))
def checkout(request, principal):
    return _response(attempts.snapshot(principal.access))


@guest_route(["POST"], limit=START)
def start(request, principal):
    body = AttemptInput(data=request.data)
    body.is_valid(raise_exception=True)
    values = body.validated_data
    attempt, created = attempts.reserve(principal.access, values["amount_paise"], values["tip_paise"],
                                        request.headers.get("Idempotency-Key", ""))
    return _response(attempts.view(_action(attempts.create_order, attempt), principal.access), 201 if created else 200)


@guest_route(["GET"], allow_revoked_for=("GET",))
def detail(request, principal, attempt_id):
    return _response(attempts.view(attempts.guest_attempt(principal.access, attempt_id), principal.access))


@guest_route(["POST"], limit=ACTION, allow_revoked_for=("POST",))
def confirm(request, principal, attempt_id):
    attempt = attempts.guest_attempt(principal.access, attempt_id, write=True)
    body = ConfirmInput(data=request.data)
    body.is_valid(raise_exception=True)
    data = body.validated_data
    row = _action(attempts.confirm, attempt, data["provider_order_id"], data["provider_payment_id"], data["signature"])
    return _response(attempts.view(row, principal.access))


def _guest_action(operation):
    @guest_route(["POST"], limit=ACTION, allow_revoked_for=("POST",))
    def view(request, principal, attempt_id):
        row = _action(operation, attempts.guest_attempt(principal.access, attempt_id, write=True))
        return _response(attempts.view(row, principal.access))
    return view


recheck = _guest_action(attempts.recheck)
cancel = _guest_action(attempts.cancel)


@staff_route(["GET"], entity="outlet", roles=TILL)
def history(request, principal, target, outlet_id):
    class Filters(serializers.Serializer):
        page = serializers.IntegerField(min_value=1, max_value=1000000, default=1)
        search = serializers.CharField(max_length=100, allow_blank=True, required=False)
        day = serializers.DateField(required=False)
        refund = serializers.ChoiceField(choices=["OPEN", "NEEDS_ATTENTION", "COMPLETED"], required=False)

    filters = Filters(data=request.query_params)
    filters.is_valid(raise_exception=True)
    rows = attempts.staff_history(outlet_id, **filters.validated_data)
    return _response({"attempts": rows[:50], "more": len(rows) > 50})


@staff_route(["POST"], entity="outlet", roles=MANAGERS, limit=ACTION)
def recover(request, principal, target, outlet_id, request_id):
    refunds.recover(outlet_id, request_id, principal.id)
    return _response({"status": "COMPLETED"})


def _staff_action(operation, **kwargs):
    @staff_route(["POST"], entity="outlet", roles=TILL, limit=ACTION)
    def view(request, principal, target, outlet_id, attempt_id):
        row = attempts.get(attempt_id)
        if row["outlet_id"] != outlet_id or row["purpose"] != "BILL":
            raise DomainError("ATTEMPT_NOT_FOUND", "Payment attempt not found.", 404)
        row = _action(operation, row, **kwargs)
        return _response({"id": row["id"], "status": row["status"], "failure_code": row["failure_code"]})
    return view


staff_recheck = _staff_action(attempts.recheck)
staff_cancel = _staff_action(attempts.cancel, staff=True)


@staff_route(["POST"], entity="bill", roles=MANAGERS, limit=ACTION)
def return_tip(request, principal, target, bill_id, tip_id):
    body = TipReturnInput(data=request.data)
    body.is_valid(raise_exception=True)
    pending = refunds.begin_tip_return(bill_id, tip_id, principal.id, body.validated_data["reason"],
                                       request.headers.get("Idempotency-Key", ""))
    return _response({"refund_request_id": pending["id"], "status": pending["status"]},
                     200 if pending["status"] == "COMPLETED" else 202)


@staff_route(["GET"], entity="outlet")
def my_tips(request, principal, target, outlet_id):
    raw = request.query_params.get("date")
    if raw:
        field = serializers.DateField()
        day = field.run_validation(raw)
    else:
        day = one("SELECT outlet_business_date(%s, now()) AS day", [outlet_id])["day"]
    totals = one("""SELECT count(*) FILTER (WHERE s.amount_paise > 0) AS count,
                       coalesce(sum(s.amount_paise), 0)::bigint AS amount_paise
                    FROM tip_share s JOIN tip t ON t.id = s.tip_id
                    WHERE s.outlet_id = %s AND s.staff_user_id = %s AND t.business_date = %s""",
                 [outlet_id, principal.id, day])
    return _response({"date": day, **totals})


@public_route(["POST"], limit=HOOK, signed_hook=True)
def webhook(request, hook_slug):
    if not HOOK_SLUG.fullmatch(hook_slug):
        raise DomainError("NOT_FOUND", "Notification endpoint not found.", 404)
    if not request.headers.get("X-Razorpay-Signature"):
        raise DomainError("INVALID_SIGNATURE", "Invalid notification signature.", 400)
    account = accounts.resolve_hook(hook_slug)
    if not account:
        raise DomainError("NOT_FOUND", "Notification endpoint not found.", 404)
    try:
        if int(request.META.get("CONTENT_LENGTH") or 0) > HOOK_MAX_BYTES:
            raise RequestDataTooBig
        body = request.body
        if len(body) > HOOK_MAX_BYTES:
            raise RequestDataTooBig
    except (ValueError, RequestDataTooBig):
        raise DomainError("BODY_TOO_LARGE", "Notification body is too large.", 413) from None

    TenantContext.set(tenant_id=account["tenant_id"])
    try:
        with accounts.gateway(account["gateway_account_id"]) as gateway:
            event = gateway.parse_webhook(headers=request.headers, body=body)
    except InvalidSignature:
        raise DomainError("INVALID_SIGNATURE", "Invalid notification signature.", 400) from None
    except GatewayError as exc:
        status = 503 if exc.code == "GATEWAY_KEYS_UNAVAILABLE" else 400
        raise DomainError("INVALID_WEBHOOK", "Notification could not be verified.", status) from None
    _action(attempts.receive_event, account, event)
    accounts.note_webhook(account["gateway_account_id"])
    return Response(status=204)
