"""Links that open one bill's PDF without signing in: for the guest who asks for a copy.

The token is 32 random bytes, shown once to the member of staff who creates the link; only its
SHA-256 is stored. A link expires after the outlet's share_link_days and can be revoked. The token
is a secret in a URL, so api/logs.py hides whatever follows /shared-bills/ in every log line.
"""
import hashlib
import secrets

from django.conf import settings
from django.db import transaction

from api.db import execute, one
from api.errors import DomainError
from api.security.context import TenantContext
from api.services import audit


def _hash(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def create(bill_id, actor_id, request):
    """A new link for a bill. Returns {"url", "expires_at"}; the URL is never shown again."""
    token = secrets.token_urlsafe(32)
    with transaction.atomic():
        bill = one("SELECT id, tenant_id, outlet_id, status FROM bill WHERE id = %s", [bill_id])
        if not bill:
            raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
        link = one(
            """INSERT INTO bill_share_link(tenant_id, outlet_id, bill_id, token_hash, created_by_id, expires_at)
               SELECT %s, %s, %s, %s, %s, now() + make_interval(days => s.share_link_days)
               FROM outlet_billing_settings s WHERE s.outlet_id = %s RETURNING id, expires_at""",
            [bill["tenant_id"], bill["outlet_id"], bill_id, _hash(token), actor_id, bill["outlet_id"]])
        audit(bill["tenant_id"], bill["outlet_id"], actor_id, "bill.share_link_created", "bill", bill_id,
              after={"link_id": str(link["id"]), "expires_at": link["expires_at"].isoformat()})
    base = (settings.QR_PUBLIC_BASE_URL or request.build_absolute_uri("/")).rstrip("/")
    return {"url": f"{base}/api/v1/shared-bills/{token}", "expires_at": link["expires_at"]}


def revoke_all(bill_id, actor_id):
    """Revoke every link of a bill that still works. Returns how many."""
    with transaction.atomic():
        bill = one("SELECT tenant_id, outlet_id FROM bill WHERE id = %s", [bill_id])
        if not bill:
            raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
        revoked = execute("""UPDATE bill_share_link SET revoked_at = now()
                             WHERE bill_id = %s AND revoked_at IS NULL AND expires_at > now()""", [bill_id])
        if revoked:
            audit(bill["tenant_id"], bill["outlet_id"], actor_id, "bill.share_link_revoked", "bill", bill_id,
                  after={"links": revoked})
    return revoked


def resolve(token):
    """The bill a token opens, with the tenant context set for reading it; None for a token that is
    unknown, expired, revoked or not even well formed. The caller answers every None the same way."""
    try:
        token_hash = _hash(token)
    except UnicodeEncodeError:
        return None
    found = one("SELECT tenant_id, bill_id FROM resolve_bill_share(%s)", [token_hash])
    if not found:
        return None
    TenantContext.set(tenant_id=found["tenant_id"])
    return found["bill_id"]
