"""Consent-based bill delivery and status notifications through Meta's Cloud API."""
import hashlib
import hmac
import logging
import re
from datetime import timedelta
from uuid import UUID

import httpx
from django.conf import settings
from django.utils import timezone
from rest_framework import serializers

from api.billing import document
from api.db import execute, one
from api.errors import DomainError

logger = logging.getLogger(__name__)
CONSENT_VERSION = "v1"
STATUS = {"sent": "SENT", "delivered": "DELIVERED", "read": "DELIVERED", "failed": "FAILED"}
INDIAN_MOBILE = re.compile(r"(?:\+?91)?([6-9][0-9]{9})\Z")
MEDIA_ID = re.compile(r"[0-9]{1,64}\Z")


def normalise_phone(raw):
    if isinstance(raw, str) and len(raw) <= 32:
        compact = raw.replace(" ", "").replace("-", "")
        if match := INDIAN_MOBILE.fullmatch(compact):
            return "91" + match.group(1)
    raise ValueError("Enter a valid Indian mobile number.")


class ReceiptInput(serializers.Serializer):
    phone = serializers.CharField(max_length=32)
    consent = serializers.BooleanField()
    consent_version = serializers.ChoiceField(choices=[CONSENT_VERSION])

    def validate_phone(self, raw):
        try:
            return normalise_phone(raw)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from None

    def validate_consent(self, checked):
        if checked and self.initial_data.get("consent") is True:
            return checked
        raise serializers.ValidationError("Agree to receive this bill on WhatsApp before sending.")


def available(bill):
    return bool(settings.GUEST_WHATSAPP_RECEIPTS and bill and bill["status"] == "PAID"
                and bill["paid_at"] and bill["paid_at"] > timezone.now() - timedelta(hours=24))


def _fingerprint(phone):
    return hmac.digest(settings.RECEIPT_HASH_KEY.encode(), f"whatsapp:{phone}".encode(), "sha256")


def _message_hash(value):
    if isinstance(value, str) and 1 <= len(value) <= 512 and value.isascii():
        return hashlib.sha256(value.encode()).digest()
    return None


def _http_client():
    # These requests are intentionally never retried by the transport.
    return httpx.Client(timeout=httpx.Timeout(10, connect=3), follow_redirects=False, trust_env=False)


def _finish(reservation, access_id, status, provider=None):
    execute("SELECT finish_bill_whatsapp(%s, %s, %s, %s)", [reservation, access_id, status, provider])


def _upload(client, url, headers, pdf, filename):
    response = client.post(f"{url}/media", headers=headers, data={"messaging_product": "whatsapp", "type": "application/pdf"},
                           files={"file": (filename, pdf, "application/pdf")})
    response.raise_for_status()
    media_id = response.json().get("id")
    if not isinstance(media_id, str) or not MEDIA_ID.fullmatch(media_id):
        raise ValueError("Invalid media identifier")
    return media_id


def _template(reservation, phone, media_id, filename, bill):
    trade_name = " ".join(bill["seller_trade_name"].split())[:60]
    rupees, paise = divmod(bill["total_paise"], 100)
    parameters = (trade_name, bill["invoice_number"], f"INR {rupees}.{paise:02d}", bill["business_date"].isoformat())
    return {
        "messaging_product": "whatsapp",
        "to": phone,
        "type": "template",
        "biz_opaque_callback_data": str(reservation),
        "template": {
            "name": settings.WHATSAPP_TEMPLATE_NAME,
            "language": {"code": settings.WHATSAPP_TEMPLATE_LANGUAGE},
            "components": [
                {"type": "header", "parameters": [{"type": "document", "document": {"id": media_id, "filename": filename}}]},
                {"type": "body", "parameters": [{"type": "text", "text": value} for value in parameters]},
            ],
        },
    }


def send(bill, access_id, phone, consent_version):
    """Reserve once. Never resend after a transport failure with an uncertain outcome."""
    if not available(bill):
        raise DomainError("RECEIPT_UNAVAILABLE", "WhatsApp is unavailable for this bill. You can download the PDF.", 409)
    reservation = one("SELECT reserve_bill_whatsapp(%s, %s, %s, %s) AS id",
                      [access_id, bill["id"], _fingerprint(phone), consent_version])["id"]
    if reservation is None:
        return

    url = f"https://graph.facebook.com/{settings.WHATSAPP_GRAPH_VERSION}/{settings.WHATSAPP_PHONE_NUMBER_ID}"
    headers = {"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}"}
    filename = f"{bill['invoice_number'].replace('/', '-')}.pdf"
    started = False
    try:
        pdf = document.render(bill["id"], "A4")
        with _http_client() as client:
            media_id = _upload(client, url, headers, pdf, filename)
            prepared = one("SELECT prepare_bill_whatsapp(%s, %s, %s) AS ok",
                           [reservation, access_id, hashlib.sha256(pdf).digest()])["ok"]
            if not prepared:
                return  # E.g. a STOP arrived while rendering or uploading the document.
            started = True
            response = client.post(f"{url}/messages", headers=headers, json=_template(reservation, phone, media_id, filename, bill))
            response.raise_for_status()
            provider = _message_hash(response.json()["messages"][0]["id"])
            if provider is None:
                raise ValueError("Invalid message identifier")
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        status = "FAILED" if not started or (400 <= code < 500 and code not in (408, 409, 429)) else "UNCERTAIN"
        _finish(reservation, access_id, status)
        logger.warning("WhatsApp receipt provider returned HTTP %s", code)
    except Exception as exc:
        _finish(reservation, access_id, "UNCERTAIN" if started else "FAILED")
        logger.warning("WhatsApp receipt could not be completed (%s)", type(exc).__name__)
    else:
        _finish(reservation, access_id, "SENT", provider)


def _objects(value):
    return (item for item in value if isinstance(item, dict)) if isinstance(value, list) else ()


def _receipt_id(raw):
    if isinstance(raw, str) and len(raw) == 36:
        try:
            return UUID(raw)
        except ValueError:
            pass
    return None


def _notice(value):
    metadata = value.get("metadata")
    if not isinstance(metadata, dict) or metadata.get("phone_number_id") != settings.WHATSAPP_PHONE_NUMBER_ID:
        return
    for status in _objects(value.get("statuses")):
        received = status.get("status")
        outcome = STATUS.get(received) if isinstance(received, str) else None
        provider = _message_hash(status.get("id"))
        if outcome and provider:
            execute("SELECT notify_bill_whatsapp(%s, %s, %s)",
                    [_receipt_id(status.get("biz_opaque_callback_data")), provider, outcome])
    for message in _objects(value.get("messages")):
        if message.get("type") == "text" and isinstance(message.get("text"), dict):
            body = message["text"].get("body")
            if isinstance(body, str) and body.strip().casefold() == "stop":
                try:
                    phone = normalise_phone(message.get("from"))
                except ValueError:
                    continue
                execute("SELECT suppress_bill_whatsapp(%s)", [_fingerprint(phone)])


def apply_notification(payload):
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        return
    for entry in _objects(payload.get("entry")):
        for change in _objects(entry.get("changes")):
            value = change.get("value")
            if change.get("field") == "messages" and isinstance(value, dict):
                _notice(value)
