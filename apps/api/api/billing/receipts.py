"""Send one paid bill to an address supplied with consent by a guest of that visit."""
import hashlib
import hmac
import logging
from datetime import timedelta
from smtplib import SMTPException, SMTPRecipientsRefused

from django.conf import settings
from django.core.mail import EmailMessage
from django.utils import timezone
from rest_framework import serializers

from api.billing import document
from api.db import execute, one
from api.errors import DomainError

logger = logging.getLogger(__name__)
CONSENT_VERSION = "v1"


class ReceiptInput(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    consent = serializers.BooleanField()
    consent_version = serializers.ChoiceField(choices=[CONSENT_VERSION])

    def validate_consent(self, checked):
        if not checked:
            raise serializers.ValidationError("Agree to email this bill before sending.")
        return checked


def available(bill):
    return bool(
        settings.GUEST_EMAIL_RECEIPTS and bill and bill["status"] == "PAID"
        and bill["paid_at"] and bill["paid_at"] > timezone.now() - timedelta(hours=24)
    )


def _finish(receipt_id, access_id, status, digest=None):
    execute("SELECT finish_bill_email(%s, %s, %s, %s)", [receipt_id, access_id, status, digest])


def send(bill, access, address, consent_version):
    """Reserve before sending. After SMTP starts, failures of uncertain delivery are never retried."""
    if not available(bill):
        raise DomainError("RECEIPT_UNAVAILABLE", "Email is unavailable for this bill. You can download the PDF.", 409)
    # Use a case-independent address for throttling, but preserve the entered local part for delivery.
    recipient_hash = hmac.digest(settings.RECEIPT_HASH_KEY.encode(), address.casefold().encode(), "sha256")
    reservation = one("SELECT reserve_bill_email(%s, %s, %s, %s) AS id",
                      [access["id"], bill["id"], recipient_hash, consent_version])["id"]
    if reservation is None:
        return

    try:
        pdf = document.render(bill["id"], "A4")
    except Exception as exc:
        _finish(reservation, access["id"], "FAILED")
        logger.warning("Receipt PDF unavailable (%s)", type(exc).__name__)
        raise DomainError("RECEIPT_UNAVAILABLE", "Email is unavailable for this bill. You can download the PDF.", 503) from None

    trade_name = " ".join(bill["seller_trade_name"].split())[:120]
    number = bill["invoice_number"]
    message = EmailMessage(
        subject=f"Your bill from {trade_name} — {number}",
        body=f"Your paid bill {number} from {trade_name} is attached.\n\n"
             "This email was requested on the table's DineBridge bill screen.",
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[address],
    )
    message.attach(f"{number.replace('/', '-')}.pdf", pdf, "application/pdf")
    digest = hashlib.sha256(pdf).digest()
    try:
        status = "SENT" if message.send() == 1 else "FAILED"
    except SMTPRecipientsRefused:
        status = "FAILED"
    except (OSError, SMTPException, ValueError) as exc:
        logger.warning("Receipt email outcome unknown (%s)", type(exc).__name__)
        status = "UNCERTAIN"
    _finish(reservation, access["id"], status, digest)
