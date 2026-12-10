"""Local Playwright ASGI application with Razorpay transport replaced for test-mode accounts."""
import os
from uuid import uuid4

from dinebridge.asgi import application
from django.conf import settings

from api.gateway import accounts
from api.gateway.provider import AccountCheck, GatewayError, OrderHandle
from api.gateway.razorpay import RazorpayGateway

if not settings.DEBUG or not settings.ALLOW_TEST_GATEWAY or os.getenv("E2E_ONLINE_PAYMENTS") != "1":
    raise RuntimeError("Use this application only for local online-payments tests.")
if settings.DATABASES["default"]["HOST"] not in ("127.0.0.1", "localhost", "::1"):
    raise RuntimeError("Online-payments browser tests require a local disposable database.")


class BrowserGateway(RazorpayGateway):
    def __init__(self, key_id, *args, **kwargs):
        if not key_id.startswith("rzp_test_"):
            raise GatewayError("TEST_MODE_REQUIRED")
        super().__init__(key_id, *args, **kwargs)

    def _request(self, *_args, **_kwargs):
        raise GatewayError("UNEXPECTED_NETWORK")

    def verify_credentials(self):
        return AccountCheck(True, "TEST")

    def create_order(self, *, receipt, amount_paise, notes):
        return OrderHandle(f"order_{uuid4().hex}", self.key_id, amount_paise, "INR")


accounts.RazorpayGateway = BrowserGateway
