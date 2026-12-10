"""Deliver staff credential links without retaining the raw token in a queue or audit log."""
import logging
from smtplib import SMTPException

from django.conf import settings
from django.core.mail import send_mail

from api.db import one
from api.security import limits
from api.services import audit

logger = logging.getLogger(__name__)


def limit_delivery(actor_id, email):
    if settings.STAFF_LINK_DELIVERY == "email":
        limits.STAFF_LINK_SENDER.hit(actor_id)
        limits.STAFF_LINK_RECIPIENT.hit(email.casefold())


def deliver(principal, target, membership_id, email, purpose, url, link_field):
    if settings.STAFF_LINK_DELIVERY == "manual":
        return {link_field: url}
    if url is None:
        return {}

    outlet = one("SELECT name FROM outlet WHERE id = %s", [target.outlet_id])
    tenant = one("SELECT legal_name AS name FROM tenant WHERE id = %s", [target.tenant_id]) if outlet is None else None
    restaurant = (outlet or tenant or {}).get("name", "your restaurant")
    requester = (principal.full_name or "Your manager").split(maxsplit=1)[0]
    action, lifetime = ("Set", "72 hours") if purpose == "SETUP" else ("Reset", "1 hour")
    status = "FAILED"
    try:
        if send_mail(
            f"{action} your DineBridge password",
            f"{requester} at {restaurant} requested this link for your DineBridge account.\n\n"
            f"{url}\n\nThe link works once and expires in {lifetime}. "
            "If you did not expect this, ignore this email.",
            settings.DEFAULT_FROM_EMAIL,
            [email],
        ) == 1:
            status = "SENT"
    except (OSError, SMTPException) as exc:
        logger.warning("Staff link email failed (%s)", type(exc).__name__)

    audit(target.tenant_id, target.outlet_id, principal.id, "team.link_delivery", "staff_membership", membership_id,
          after={"purpose": purpose, "status": status})
    local, _, domain = email.rpartition("@")
    return {"delivery": status, "email_hint": f"{local[:1]}•••@{domain}"}
