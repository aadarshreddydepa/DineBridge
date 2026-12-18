"""Guest and till receipts plus Meta's independently authenticated webhook."""
import hashlib
import hmac
import json
import re

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.http import HttpResponse
from rest_framework.response import Response

from api.billing import service, whatsapp
from api.db import one
from api.errors import DomainError
from api.security import limits
from api.security.policy import guest_route, public_route, staff_route

MAX_WEBHOOK_BYTES = 256 * 1024
STAFF_SEND = limits.Limit("whatsapp_receipt_staff", 10, 3600, fail_closed=True)
HOOK = limits.Limit("whatsapp_hook", 600, 60)
SIGNATURE = re.compile(r"sha256=[0-9a-f]{64}\Z")
TILL = frozenset({"OWNER", "MANAGER", "CASHIER"})


def _send(request, bill_id, access_id):
    serializer = whatsapp.ReceiptInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    bill = one("""SELECT id, status, paid_at, seller_trade_name, invoice_number, business_date, total_paise
                  FROM bill WHERE id = %s""", [bill_id]) if bill_id else None
    data = serializer.validated_data
    whatsapp.send(bill, access_id, data["phone"], data["consent_version"])
    response = Response({"status": "ACCEPTED"}, status=202)
    response["Cache-Control"] = "no-store"
    return response


@guest_route(["POST"], allow_revoked_for=("POST",), limit=limits.RECEIPT_GUEST)
def guest_receipt(request, principal):
    limits.RECEIPT_IP.hit(limits.client_ip(request))
    access = principal.access
    current = service.guest_bill_in_force(access)
    return _send(request, current["id"] if current else None, access["id"])


@staff_route(["POST"], entity="bill", roles=TILL, limit=STAFF_SEND)
def staff_receipt(request, principal, target, bill_id):
    return _send(request, bill_id, None)


def _verification(request):
    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token", "")
    challenge = request.query_params.get("hub.challenge", "")
    if (mode == "subscribe" and len(challenge) <= 256 and challenge
            and hmac.compare_digest(token.encode(), settings.WHATSAPP_VERIFY_TOKEN.encode())):
        return HttpResponse(challenge, content_type="text/plain")
    raise DomainError("INVALID_VERIFICATION", "Invalid webhook verification.", 403)


@public_route(["GET", "POST"], limit=HOOK, signed_hook=True)
def webhook(request):
    if not (settings.WHATSAPP_APP_SECRET and settings.WHATSAPP_VERIFY_TOKEN and settings.WHATSAPP_PHONE_NUMBER_ID
            and len(settings.RECEIPT_HASH_KEY.encode()) >= 32):
        raise DomainError("NOT_FOUND", "Not found.", 404)
    if request.method == "GET":
        return _verification(request)
    signature = request.headers.get("X-Hub-Signature-256", "")
    if not SIGNATURE.fullmatch(signature):
        raise DomainError("INVALID_SIGNATURE", "Invalid webhook signature.", 403)
    try:
        if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_WEBHOOK_BYTES:
            raise RequestDataTooBig
        body = request.body
    except (RequestDataTooBig, ValueError):
        raise DomainError("PAYLOAD_TOO_LARGE", "Webhook body is too large.", 413) from None
    if len(body) > MAX_WEBHOOK_BYTES:
        raise DomainError("PAYLOAD_TOO_LARGE", "Webhook body is too large.", 413)
    expected = "sha256=" + hmac.new(settings.WHATSAPP_APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise DomainError("INVALID_SIGNATURE", "Invalid webhook signature.", 403)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise DomainError("INVALID_WEBHOOK", "Malformed webhook notification.", 400) from None
    whatsapp.apply_notification(payload)
    return HttpResponse(status=200)
