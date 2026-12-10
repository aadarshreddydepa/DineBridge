"""Razorpay's merchant-scoped transport and signed event parsing."""
import hashlib
import hmac
import json
import re
import time

import httpx

from api.gateway.provider import (
    AccountCheck, GatewayError, GatewayEvent, InvalidSignature, OrderHandle, PaymentState, RefundState,
)

API_ROOT = "https://api.razorpay.com/v1/"
SIGNATURE = re.compile(r"[a-fA-F0-9]{64}\Z")
RECEIPT = re.compile(r"[A-Za-z0-9_-]{10,40}\Z")
PROVIDER_ID = re.compile(r"[A-Za-z0-9_]{1,80}\Z")

PAYMENT_EVENTS = {
    "payment.authorized": "PAYMENT_AUTHORISED", "payment.captured": "PAYMENT_CAPTURED",
    "order.paid": "PAYMENT_CAPTURED", "payment.failed": "PAYMENT_FAILED",
}
REFUND_EVENTS = {"refund.created": "REFUND_CREATED", "refund.processed": "REFUND_PROCESSED",
                 "refund.failed": "REFUND_FAILED"}
PAYMENT_STATES = {"created": "CREATED", "authorized": "AUTHORISED", "captured": "CAPTURED",
                  "failed": "FAILED", "refunded": "REFUNDED"}


def _text(entity, key, max_length):
    value = entity.get(key)
    if not isinstance(value, str) or not 0 < len(value) <= max_length:
        raise GatewayError("INVALID_PROVIDER_RESPONSE")
    return value


def _id(value, prefix):
    if not isinstance(value, str) or not value.startswith(prefix + "_") or not PROVIDER_ID.fullmatch(value):
        raise GatewayError("INVALID_PROVIDER_ID")
    return value


def _amount(entity):
    amount = entity.get("amount")
    if type(amount) is not int or amount <= 0:
        raise GatewayError("INVALID_PROVIDER_RESPONSE")
    return amount


def _payment(entity):
    status = PAYMENT_STATES.get(_text(entity, "status", 20))
    if status is None:
        raise GatewayError("INVALID_PROVIDER_RESPONSE")
    return PaymentState(_id(entity.get("order_id"), "order"), _id(entity.get("id"), "pay"), status,
                        _amount(entity), _text(entity, "currency", 3), _text(entity, "method", 40))


def _refund(entity):
    status = _text(entity, "status", 20)
    if status not in {"pending", "processed", "failed"}:
        raise GatewayError("INVALID_PROVIDER_RESPONSE")
    receipt = _text(entity, "receipt", 40) if entity.get("receipt") else None
    return RefundState(_id(entity.get("payment_id"), "pay"), _id(entity.get("id"), "rfnd"),
                       status.upper(), _amount(entity), receipt)


def _signed(secret, body, signature):
    if not isinstance(signature, str) or not SIGNATURE.fullmatch(signature):
        return False
    return hmac.compare_digest(hmac.digest(secret.encode(), body, "sha256"), bytes.fromhex(signature))


def _items(body):
    items = body.get("items")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise GatewayError("INVALID_PROVIDER_RESPONSE")
    return items


class RazorpayGateway:
    name = "razorpay"

    def __init__(self, key_id, secret, webhook_secret, previous_webhook=None, *, transport=None):
        self.key_id, self._secret, self._webhook_secret = key_id, secret, webhook_secret
        self._previous_webhook = previous_webhook
        self.mode = "TEST" if key_id.startswith("rzp_test_") else "LIVE" if key_id.startswith("rzp_live_") else "UNKNOWN"
        self._client = httpx.Client(base_url=API_ROOT, auth=(key_id, secret), follow_redirects=False,
                                    timeout=httpx.Timeout(8, connect=3), transport=transport)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._client.close()

    def _request(self, method, path, **kwargs):
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.RequestError:
            raise GatewayError("NETWORK", retryable=True) from None
        status = response.status_code
        if status in (401, 403):
            raise GatewayError("AUTH_FAILED")
        if status == 429 or status >= 500:
            raise GatewayError("PROVIDER_UNAVAILABLE", retryable=True)
        if status == 409:
            raise GatewayError("PROVIDER_CONFLICT", retryable=True)
        if not response.is_success:
            raise GatewayError("PROVIDER_REJECTED")
        try:
            body = response.json()
        except ValueError:
            raise GatewayError("INVALID_PROVIDER_RESPONSE") from None
        if not isinstance(body, dict):
            raise GatewayError("INVALID_PROVIDER_RESPONSE")
        return body

    def verify_credentials(self):
        if self.mode == "UNKNOWN":
            return AccountCheck(False, self.mode, "AUTH_FAILED")
        try:
            _items(self._request("GET", "orders", params={"count": 1}))
        except GatewayError as exc:
            code = "AUTH_FAILED" if exc.code == "PROVIDER_REJECTED" else exc.code
            return AccountCheck(False, self.mode, code)
        return AccountCheck(True, self.mode)

    def create_order(self, *, receipt, amount_paise, notes):
        if not isinstance(receipt, str) or not RECEIPT.fullmatch(receipt) or type(amount_paise) is not int or amount_paise < 100:
            raise ValueError("Use a valid receipt and at least 100 paise")
        try:
            entity = self._request("POST", "orders", json={
                "receipt": receipt, "amount": amount_paise, "currency": "INR", "partial_payment": False,
                "notes": {key: notes[key] for key in ("dinebridge_attempt", "invoice_number") if key in notes},
            })
        except GatewayError as exc:
            if exc.code not in {"NETWORK", "PROVIDER_UNAVAILABLE", "PROVIDER_REJECTED", "PROVIDER_CONFLICT"}:
                raise
            recovered = self.lookup_order(receipt=receipt, amount_paise=amount_paise)
            if recovered is None:
                raise exc from None
            return recovered
        return self._order_handle(entity, receipt, amount_paise)

    def lookup_order(self, *, receipt, amount_paise):
        if not RECEIPT.fullmatch(receipt):
            raise ValueError("Use a valid receipt")
        matches = [row for row in _items(self._request("GET", "orders", params={"receipt": receipt, "count": 2}))
                   if row.get("receipt") == receipt]
        if len(matches) > 1:
            raise GatewayError("AMBIGUOUS_PROVIDER_ORDER")
        return self._order_handle(matches[0], receipt, amount_paise) if matches else None

    def _order_handle(self, entity, receipt, amount_paise):
        if entity.get("receipt") != receipt or _amount(entity) != amount_paise or entity.get("currency") != "INR":
            raise GatewayError("ORDER_MISMATCH")
        return OrderHandle(_id(entity.get("id"), "order"), self.key_id, amount_paise, "INR")

    def verify_callback(self, *, provider_order_id, provider_payment_id, signature):
        try:
            order = _id(provider_order_id, "order")
            payment = _id(provider_payment_id, "pay")
        except GatewayError:
            return False
        return _signed(self._secret, f"{order}|{payment}".encode(), signature)

    def parse_webhook(self, *, headers, body):
        normalized = {name.lower(): value for name, value in headers.items()}
        signature = normalized.get("x-razorpay-signature")
        valid = _signed(self._webhook_secret, body, signature)
        if not valid and self._previous_webhook:
            previous, valid_until = self._previous_webhook
            valid = time.time() < valid_until and _signed(previous, body, signature)
        if not valid:
            raise InvalidSignature()
        try:
            data = json.loads(body)
            event = data["event"]
            if not isinstance(event, str):
                raise TypeError
            event_id = normalized.get("x-razorpay-event-id", "")[:128] or None
            digest = hashlib.sha256(body).digest()
            if event in PAYMENT_EVENTS:
                state = _payment(data["payload"]["payment"]["entity"])
                return GatewayEvent(PAYMENT_EVENTS[event], digest, event_id, payment=state)
            if event in REFUND_EVENTS:
                state = _refund(data["payload"]["refund"]["entity"])
                return GatewayEvent(REFUND_EVENTS[event], digest, event_id, refund=state)
        except (AttributeError, KeyError, TypeError, ValueError):
            raise GatewayError("INVALID_WEBHOOK") from None
        return GatewayEvent("IGNORED", digest, event_id)

    def fetch_order_payments(self, provider_order_id):
        order_id = _id(provider_order_id, "order")
        rows = _items(self._request("GET", f"orders/{order_id}/payments"))
        payments = [_payment(row) for row in rows]
        if any(payment.provider_order_id != order_id for payment in payments):
            raise GatewayError("ORDER_MISMATCH")
        if any(payment.status in {"CAPTURED", "REFUNDED"} for payment in payments):
            return payments
        if not any(payment.status == "AUTHORISED" for payment in payments):
            return payments
        order = self._request("GET", f"orders/{order_id}")
        if order.get("id") != order_id or order.get("currency") != "INR":
            raise GatewayError("ORDER_MISMATCH")
        amount = _amount(order)
        for index, payment in enumerate(payments):
            if payment.status == "AUTHORISED" and payment.amount_paise == amount and payment.currency == "INR":
                payments[index] = self._capture(payment)
                break
        return payments

    def _capture(self, payment):
        path = f"payments/{payment.provider_payment_id}"
        try:
            entity = self._request("POST", f"{path}/capture", json={"amount": payment.amount_paise, "currency": "INR"})
        except GatewayError as exc:
            if exc.code not in {"PROVIDER_REJECTED", "NETWORK", "PROVIDER_CONFLICT"}:
                raise
            entity = self._request("GET", path)  # May have been captured before the response failed.
        actual = _payment(entity)
        if (actual.provider_order_id, actual.provider_payment_id) != (payment.provider_order_id, payment.provider_payment_id):
            raise GatewayError("ORDER_MISMATCH")
        return actual

    def refund(self, *, provider_payment_id, amount_paise, receipt):
        payment_id = _id(provider_payment_id, "pay")
        if not isinstance(receipt, str) or not RECEIPT.fullmatch(receipt) or type(amount_paise) is not int or amount_paise <= 0:
            raise ValueError("Use a valid refund receipt and positive amount")
        state = _refund(self._request("POST", f"payments/{payment_id}/refund",
                                     headers={"X-Refund-Idempotency": receipt},
                                     json={"amount": amount_paise, "speed": "normal", "receipt": receipt}))
        if (state.provider_payment_id, state.receipt, state.amount_paise) != (payment_id, receipt, amount_paise):
            raise GatewayError("REFUND_MISMATCH")
        return state

    def fetch_refund(self, *, provider_payment_id, receipt):
        payment_id = _id(provider_payment_id, "pay")
        page_size = 100
        for skip in range(0, 5000, page_size):
            page = _items(self._request("GET", f"payments/{payment_id}/refunds", params={"count": page_size, "skip": skip}))
            for entity in page:
                if entity.get("receipt") == receipt:
                    result = _refund(entity)
                    if result.provider_payment_id != payment_id:
                        raise GatewayError("REFUND_MISMATCH")
                    return result
            if len(page) < page_size:
                return None
        raise GatewayError("REFUND_SEARCH_LIMIT")
