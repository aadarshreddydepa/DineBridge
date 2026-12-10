"""Local Playwright ASGI application with simulated Razorpay and WhatsApp transport."""
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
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

    def fetch_order_payments(self, provider_order_id):
        # Browser confirmations may precede the signed capture supplied by the test.
        return []


accounts.RazorpayGateway = BrowserGateway


if os.getenv("E2E_GUEST_WHATSAPP_RECEIPTS") == "1":
    from api.billing import whatsapp

    send_log = Path(os.environ["E2E_WHATSAPP_SEND_LOG"])
    with send_log.open("a", encoding="utf-8") as handle:
        handle.write('{"fixture":"dinebridge-whatsapp-local"}\n')

    def simulate_whatsapp(request):
        if request.url.host != "graph.facebook.com" or request.method != "POST":
            return httpx.Response(400)
        if request.url.path.endswith("/media") and b"%PDF-" in request.content:
            return httpx.Response(200, json={"id": "12345"})
        if not request.url.path.endswith("/messages"):
            return httpx.Response(400)
        body = json.loads(request.content)
        template = body["template"]
        components = {piece["type"]: piece["parameters"] for piece in template["components"]}
        doc = components["header"][0]["document"]
        if body["messaging_product"] != "whatsapp" or doc.get("id") != "12345" or len(components["body"]) != 4:
            return httpx.Response(400)
        message_id = f"wamid.{uuid4().hex}"
        with send_log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"message_id": message_id, "template": template["name"],
                                     "invoice": components["body"][1]["text"]}) + "\n")
        return httpx.Response(200, json={"messages": [{"id": message_id}]})

    whatsapp._http_client = lambda: httpx.Client(transport=httpx.MockTransport(simulate_whatsapp))
