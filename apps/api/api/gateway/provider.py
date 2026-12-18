"""Provider-independent values used to verify payment and refund state."""
from dataclasses import dataclass
from typing import Mapping, Protocol


class GatewayError(Exception):
    def __init__(self, code, *, retryable=False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class InvalidSignature(GatewayError):
    def __init__(self):
        super().__init__("INVALID_SIGNATURE")


@dataclass(frozen=True)
class AccountCheck:
    ok: bool
    mode: str
    error: str | None = None


@dataclass(frozen=True)
class OrderHandle:
    provider_order_id: str
    key_id: str
    amount_paise: int
    currency: str


@dataclass(frozen=True)
class PaymentState:
    provider_order_id: str
    provider_payment_id: str
    status: str
    amount_paise: int
    currency: str
    method: str


@dataclass(frozen=True)
class RefundState:
    provider_payment_id: str
    provider_refund_id: str
    status: str
    amount_paise: int
    receipt: str | None


@dataclass(frozen=True)
class GatewayEvent:
    kind: str
    body_sha256: bytes
    event_id: str | None
    payment: PaymentState | None = None
    refund: RefundState | None = None


class PaymentGateway(Protocol):
    name: str
    mode: str

    def verify_credentials(self) -> AccountCheck: ...
    def create_order(self, *, receipt: str, amount_paise: int, notes: dict[str, str]) -> OrderHandle: ...
    def lookup_order(self, *, receipt: str, amount_paise: int) -> OrderHandle | None: ...
    def verify_callback(self, *, provider_order_id: str, provider_payment_id: str, signature: str) -> bool: ...
    def parse_webhook(self, *, headers: Mapping[str, str], body: bytes) -> GatewayEvent: ...
    def fetch_order_payments(self, provider_order_id: str) -> list[PaymentState]: ...
    def refund(self, *, provider_payment_id: str, amount_paise: int, receipt: str) -> RefundState: ...
    def fetch_refund(self, *, provider_payment_id: str, receipt: str) -> RefundState | None: ...
