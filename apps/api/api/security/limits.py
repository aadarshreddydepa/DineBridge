"""Fixed-window rate limits stored in the Django cache (Redis in production)."""
import hashlib
import ipaddress
import logging
import time
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache

from api.errors import DomainError

logger = logging.getLogger(__name__)


def client_ip(request):
    """The address added by our outermost trusted proxy, or the socket peer when there is none."""
    meta = getattr(request, "META", {})
    forwarded = [part.strip() for part in meta.get("HTTP_X_FORWARDED_FOR", "").split(",") if part.strip()]
    trusted = settings.TRUSTED_PROXY_COUNT
    if trusted and len(forwarded) >= trusted:
        return _bucket(forwarded[-trusted])
    return _bucket(meta.get("REMOTE_ADDR", ""))


def _bucket(address):
    """IPv6 customers hold a whole /64, so they are counted per /64. Anything unparseable is kept as is."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 4:
        return address
    if ip.ipv4_mapped:  # ::ffff:a.b.c.d would otherwise put every IPv4 client into one /64
        return str(ip.ipv4_mapped)
    return str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address)


@dataclass(frozen=True)
class Limit:
    scope: str
    limit: int
    window: int  # seconds
    fail_closed: bool = False

    def hit(self, ident):
        now = time.time()
        digest = hashlib.sha256(str(ident).encode()).hexdigest()[:32]
        key = f"rl:{self.scope}:{digest}:{int(now // self.window)}"
        try:
            cache.add(key, 0, timeout=self.window)
            try:
                count = cache.incr(key)
            except ValueError:  # the key expired between add and incr
                cache.set(key, 1, timeout=self.window)
                count = 1
        except Exception:
            logger.exception("Rate limiter unavailable for scope %s", self.scope)
            if self.fail_closed:
                raise DomainError("LIMITER_UNAVAILABLE", "Sign-in is temporarily unavailable. Try again shortly.", 503)
            return
        if count > self.limit:
            retry_after = self.window - int(now % self.window)
            raise DomainError("RATE_LIMITED", f"Too many requests. Try again in {retry_after} seconds.",
                              429, {"retry_after": retry_after})


LOGIN_IP = Limit("login_ip", 20, 60, fail_closed=True)
LOGIN_EMAIL = Limit("login_email", 10, 900, fail_closed=True)  # keyed on email + client address
LOGIN_EMAIL_GLOBAL = Limit("login_email_global", 100, 900, fail_closed=True)  # email alone: distributed guessing
PASSWORD_SETUP = Limit("password_setup", 10, 60, fail_closed=True)
PASSWORD_CHANGE = Limit("password_change", 10, 900, fail_closed=True)  # keyed on the staff user
STAFF_LINK_SENDER = Limit("staff_link_sender", 30, 3600, fail_closed=True)
STAFF_LINK_RECIPIENT = Limit("staff_link_recipient", 5, 3600, fail_closed=True)
QR_SCAN = Limit("qr_scan", 120, 60)
BASKET_QUOTE = Limit("basket_quote", 60, 60)
ORDER = Limit("order", 10, 60)
SERVICE_REQUEST = Limit("service_request", 6, 60)
# Keyed on the table: one device can mint an access per scan, so the per-phone limit alone does not
# bound the calls it can send. Twelve a minute is more than a full table taps in earnest.
SERVICE_REQUEST_TABLE = Limit("service_request_table", 12, 60)
STAFF_ORDER = Limit("staff_order", 30, 60)  # orders a staff member enters for guests; keyed on the staff user
UPLOAD = Limit("upload", 30, 3600)
AI_DRAFT = Limit("ai_draft", 20, 3600)
BILLING_CONFIG = Limit("billing_config", 30, 3600)  # legal profile, tax and billing settings; keyed on the staff user
BILL_WRITE = Limit("bill_write", 120, 60)           # issue, void, payments, tips, credit notes, share links
BILL_PDF_STAFF = Limit("bill_pdf_staff", 120, 60)   # counted inside the view: a PDF route is a GET
BILL_PDF_GUEST = Limit("bill_pdf_guest", 10, 60)    # keyed on the guest access
BILL_SHARE = Limit("bill_share", 30, 60)            # the public shared-bill route; keyed on the client address
# Keyed on the table, like SERVICE_REQUEST_TABLE: each "I have paid" rings at the till.
UPI_CLAIM = Limit("upi_claim", 5, 600)
RECEIPT_GUEST = Limit("receipt_guest", 3, 600, fail_closed=True)
RECEIPT_IP = Limit("receipt_ip", 20, 3600, fail_closed=True)
GAMES_CONFIG = Limit("games_config", 30, 3600)  # changes to an outlet's games settings; keyed on the staff user
# Table games, all keyed on the guest access. Game requests also count against GUEST_DEFAULT.
GAME_MOVE = Limit("game_move", 90, 60)          # moves, ticks, join, leave, start
GAME_CREATE = Limit("game_create", 6, 600)      # new matches
GAME_CHALLENGE = Limit("game_challenge", 3, 600) # per visit
GAME_REACT = Limit("game_react", 20, 60)
GAME_REACT_GAP = Limit("game_react_gap", 1, 2)  # and at most one reaction in two seconds
GAME_NICK = Limit("game_nick", 5, 600)
GUEST_DEFAULT = Limit("guest", 120, 60)
STAFF_DEFAULT = Limit("staff", 600, 60)
PUBLIC_DEFAULT = Limit("public", 1200, 60)


@dataclass(frozen=True)
class StreamCap:
    """At most `limit` event streams open at once per key. Each open stream holds one slot key in
    the cache. A slot that is never given back (the process was killed, or the client left before
    the stream started) expires by itself `ttl` seconds after it was taken: nothing refreshes it."""
    scope: str
    limit: int
    ttl: int = 360  # the longest stream (300 s) plus a margin

    def acquire(self, ident):
        """Take a slot. Returns the function that gives it back. Fails open like the other limits."""
        digest = hashlib.sha256(str(ident).encode()).hexdigest()[:32]
        try:
            slot = next((key for key in (f"sc:{self.scope}:{digest}:{n}" for n in range(self.limit))
                         if cache.add(key, 1, timeout=self.ttl)), None)
        except Exception:
            logger.exception("Stream cap unavailable for scope %s", self.scope)
            return lambda: None
        if slot is None:
            raise DomainError("TOO_MANY_STREAMS",
                              "Too many live connections are open from this device. Close another tab.",
                              429, {"retry_after": 30})
        released = False

        def release():
            # Once only: after the first call the slot may already belong to another stream.
            nonlocal released
            if released:
                return
            released = True
            try:
                cache.delete(slot)
            except Exception:  # the cache is unreachable: the slot expires by itself
                pass
        return release


STAFF_STREAMS = StreamCap("staff_streams", 4)  # keyed on the staff session
GUEST_STREAMS = StreamCap("guest_streams", 3)  # keyed on the guest access
# Keyed on the client address: one device can mint an access per scan, and every open stream
# reads the database, so the per-access cap alone does not bound what one device can open.
# 150, not a handful: every guest on the restaurant's Wi-Fi shares one public address, and a full
# dining room must not be pushed back to polling. One abusive device is still held to 150 streams,
# which at one database read per stream every 15 seconds or so is about ten short connections a second.
GUEST_ADDRESS_STREAMS = StreamCap("guest_address_streams", 150)

# Game streams have their own slots, so a room full of players can never use up the stream slots
# that order tracking needs (and a full ordering cap never stops a game).
GAME_STREAMS = StreamCap("game_streams", 2)                    # keyed on the guest access
GAME_ADDRESS_STREAMS = StreamCap("game_address_streams", 150)  # keyed on the client address
GAME_OUTLET_STREAMS = StreamCap("game_outlet_streams", 120)    # keyed on the outlet
