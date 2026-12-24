# Phase 5 design: online payments, tips and e-receipts

Date: 2026-12-03. Status: awaiting review. Provider and legal sources checked 2026-11-29 (section 13).

## Context

Phase 4 (`2026-11-30-phase4-billing-design.md`, awaiting review, not built) makes DineBridge the system of record for the bill and lets a cashier record cash, card-machine and UPI payments. The guest can read the bill on their phone but cannot pay it there, cannot tip there, and gets a copy only by downloading it or by a link a cashier creates. Team setup and reset links are still handed over by whoever created them (phase 1's known limitation).

This phase adds three things on top of phase 4's rows:

1. A guest pays the issued bill from their phone by card or UPI, into the **restaurant's own** gateway account, and can add a tip for the people who served them.
2. After paying, a guest can ask for the bill by email or on WhatsApp.
3. Setup and reset links are delivered to the account's own email address.

Decided before this document: each restaurant uses its own gateway merchant account, so customer money never passes through the platform; Razorpay is the first adapter behind `PaymentGateway`; email and WhatsApp sit behind `ReceiptChannel`; no real provider credentials exist yet, so every flow must run end to end on fake adapters and recorded payloads.

What this design takes from earlier phases, and what it asks of them:

| From | Used here | Change this phase asks of it |
|---|---|---|
| Phase 4 `PaymentService.record(bill_id, tenders, tip, actor, idempotency_key)` | The only code that inserts `payment` and `tip` rows and settles a bill. A verified gateway capture calls it | `actor` may be `None` (a gateway is not a staff member). `payment.received_by_id` **and `tip.recorded_by_id`** become nullable; phase 4 names only the first |
| Phase 4 `payment.method` | Online tenders | `CHECK` widened with `CARD_ONLINE`, `UPI_ONLINE` and **`OTHER_ONLINE`** (phase 4 names the first two; section 3 says why a third is needed) |
| Phase 4 seam `payment_attempt` (`CREATED`/`SUCCEEDED`/`FAILED`/`EXPIRED`) | The attempt table | Statuses are `CREATED`, `PENDING`, `CAPTURED`, `UNAPPLIED`, `FAILED`, `EXPIRED` (section 3). Phase 4's sketch is superseded; nothing was built from it |
| Phase 4 seam `PaymentGateway` (three methods) | The adapter interface | Seven methods, bound to one merchant account (section 2) |
| Phase 4 void (`ISSUED → VOID`, net payments 0) | Unchanged rule | One more precondition: no attempt of the bill is `CREATED` or `PENDING` (409 `PAYMENT_IN_PROGRESS`; cancel it first) |
| Phase 4 full credit note with refund tenders | Gateway refunds are refund tenders | `POST /staff/bills/{id}/credit-note` accepts `via: "GATEWAY"` on a tender (section 5). Partial credit notes stay out, against phase 4's open question 7 (section 5 and "Dependencies") |
| Phase 4 `BillDocument.render`, `bill_share_link` | The PDF that is sent; the link in the email | None |
| Phase 4 guest bill routes (`allow_revoked_for=("GET",)`, accept a `CLOSED` visit) | The pay and receipt routes find the bill the same way | Two guest routes also accept `POST` from a revoked access (section 9) |
| Phase 2 storage (`save`, `url`, `delete`, `exists`; phase 4 adds `read`) | Stores the bytes that were sent | A second, **private** storage root (section 7): today's storage is public by design |
| Phase 2 guest stream allow-list | Guest screens refresh on payment events | Three types added (section 9) |
| Phase 1 team routes (`setup_url`, `reset_url` in the response) | Links go by email | Response shape changes (section 8) |
| `frontend/Caddyfile.aws` Content-Security-Policy | Razorpay Checkout loads a script and frames | `script-src`, `frame-src`, `connect-src` gain Razorpay hosts (section 4) |

Migrations are numbered 025–029, assuming phase 3 ends at 020 and phase 4 takes 021–024.

## Goals

1. An owner connects the outlet's own Razorpay account in a few minutes and can prove it works before any guest sees a pay button.
2. A guest pays an issued bill from their phone; the bill becomes `PAID` and the table closes in the same transaction, whether or not the phone ever comes back from the payment app.
3. Money is credited exactly once per captured payment, under duplicate, late, missing and out-of-order notifications.
4. Money that cannot be applied to a bill is never kept: it is refunded automatically and a person is told.
5. A tip chosen before paying is recorded apart from the bill, untaxed, and attributed by phase 4's rule.
6. A guest who asks gets the bill by email or WhatsApp once, and nobody can use the feature to message strangers.
7. No secret of a restaurant (gateway keys, webhook secret) is readable through any API, log line or error report.
8. Everything above runs in tests and in the Playwright suite without a provider account.

## Out of scope

- A platform-owned merchant account, Razorpay Route or any split settlement. The platform is never in the flow of funds (section 13).
- Razorpay Partner (OAuth) onboarding. Owners paste API keys. OAuth replaces key entry later without changing any table but `gateway_account`.
- Saved cards, tokenisation, subscriptions, EMI, pay-later, wallets, international cards and currencies other than INR.
- Paying from a shared bill link. Only a phone that scanned the table's QR can pay.
- Per-guest itemised split ("I pay for my dishes"). Guests split by amount on the one bill (section 4).
- Partial credit notes (refund of one dish after payment). Section 5 says what they would change.
- Tip payout to staff, and settlement reconciliation against the gateway's payout reports. The restaurant reads its Razorpay dashboard; phase 6 reports what DineBridge recorded.
- A second gateway adapter. The interface is written for one; a second is its own task.
- Each restaurant bringing its own WhatsApp Business Account or sending domain. The tables allow it; the screens do not exist (section 7).
- Marketing messages of any kind, a guest contact list, loyalty. A contact is used once, for one bill.
- SMS. Receipts go by email or WhatsApp only.
- Self-service "forgot password". Links are still issued by a manager; they now arrive by email (open question 9).
- International phone numbers for WhatsApp. Indian mobile numbers only; others use email.

## 1. Merchant accounts and secrets

### Whose account

The gateway account belongs to the legal entity that issues the bill, which phase 4 puts on the outlet. So the account is entered per outlet, and outlets of the same legal entity may share one.

**`gateway_account`**

| Column | Type and constraints |
|---|---|
| `id` | `uuid PRIMARY KEY` |
| `tenant_id`, `outlet_id` | The outlet that entered it ("home"); FK `outlet(tenant_id, id)`; `UNIQUE (tenant_id, id)`; `UNIQUE (tenant_id, outlet_id, id)` |
| `provider` | `text NOT NULL CHECK (provider IN ('razorpay','fake'))` |
| `label` | `text NOT NULL`, non-blank, ≤ 60 (shown to staff, for example "HDFC current a/c") |
| `mode` | `text NOT NULL CHECK (mode IN ('TEST','LIVE'))`, derived by the adapter from the key, never typed |
| `public_key_id` | `text NOT NULL`, ≤ 64. Razorpay's Key ID. Not a secret: it is sent to the browser by design |
| `api_secret_id` | `uuid NOT NULL`, FK `tenant_secret(tenant_id, id)`: the key secret |
| `webhook_secret_id` | `uuid NOT NULL`, FK `tenant_secret(tenant_id, id)`: generated by DineBridge |
| `previous_webhook_secret_id`, `previous_webhook_secret_until` | The old webhook secret stays valid for 48 hours after a rotation, because Razorpay signs retried events with the secret in force when they were created (section 13) |
| `hook_slug` | `text NOT NULL UNIQUE CHECK (hook_slug ~ '^[A-Za-z0-9_-]{32}$')`: 24 random bytes, URL-safe. An address, not a secret |
| `status` | `text NOT NULL CHECK (status IN ('UNVERIFIED','VERIFIED','FAILED','DISABLED'))` |
| `verified_at`, `last_error_code` | Result of the last verification call. The code is ours (`AUTH_FAILED`, `NETWORK`, `ACCOUNT_INACTIVE`), never the provider's text |
| `first_webhook_at`, `last_webhook_at` | When a correctly signed webhook last arrived |
| `created_at`, `created_by_id`, `updated_at`, `updated_by_id`, `version` | As on phase 4's profile |

**`outlet_payment_settings`** (one row per outlet, created by a trigger on `outlet` insert and by the migration, like `outlet_billing_settings`)

| Column | Type, default, constraints |
|---|---|
| `outlet_id` | `uuid PRIMARY KEY`; with `tenant_id`, FK `outlet(tenant_id, id)` |
| `gateway_account_id` | `uuid`; FK `(tenant_id, gateway_account_id) → gateway_account(tenant_id, id)` |
| `online_payments` | `text NOT NULL DEFAULT 'OFF' CHECK (online_payments IN ('OFF','ON'))`; `CHECK (online_payments = 'OFF' OR gateway_account_id IS NOT NULL)` |
| `allow_part_payment` | `boolean NOT NULL DEFAULT true` (section 4) |
| `tip_presets_bp` | `integer[] NOT NULL DEFAULT '{500,750,1000}'`; 1–4 values, each 100–3000 |
| `tip_max_paise` | `bigint NOT NULL DEFAULT 500000 CHECK (tip_max_paise BETWEEN 0 AND 2000000)` |
| `receipts_email`, `receipts_whatsapp` | `boolean NOT NULL DEFAULT true` |
| `receipt_daily_cap` | `integer NOT NULL DEFAULT 300 CHECK (receipt_daily_cap BETWEEN 0 AND 5000)` |
| `version`, `updated_at`, `updated_by_id` | |

A trigger refuses `online_payments = 'ON'` unless the referenced account is `VERIFIED`, its `mode` is `LIVE` (or the deployment sets `ALLOW_TEST_GATEWAY=1`, which only development, CI and a demo stack do), and the outlet is in phase 4's `DINEBRIDGE` billing mode. Sharing: an outlet may point at another outlet's account only when both legal profiles carry the same GSTIN (or the same legal name when both are unregistered); the API checks it and the owner must hold `OWNER` at both outlets.

Why test mode cannot take real bills: a test-mode capture is not money. If a test key could settle a bill, a table would close as paid with nothing collected.

### What the owner sees

Settings → **Online payments** (owner edits; manager and cashier read status only):

1. **Connect.** Provider (Razorpay), a label, Key ID, Key Secret. On save the API encrypts the secret, calls `verify_credentials()` outside any transaction, and shows the result: "Connected — live mode" / "Connected — test mode" / "Razorpay did not accept these keys". Nothing is stored when the keys are refused.
2. **Webhook.** The screen shows the URL `https://{api host}/api/v1/hooks/pay/{hook_slug}`, a **Reveal secret once** button (the secret is generated by DineBridge and shown one time, with copy buttons), and the list of events to tick in Razorpay's dashboard: `payment.authorized`, `payment.captured`, `payment.failed`, `order.paid`, `refund.created`, `refund.processed`, `refund.failed`. Below it: "Last signed notification received: never / 3 minutes ago". Losing the secret is solved by "Generate a new secret", which keeps the old one valid for 48 hours.
3. **Test payment.** A button that creates a ₹1.00 gateway order tied to **no bill** (`payment_attempt.purpose = 'TEST'`), opens Checkout on the owner's screen, and shows three ticks as they happen: paid, browser confirmation verified, webhook received. In live mode the ₹1 is refunded automatically and the refund's tick is the fourth. This is the proof the owner needs before switching on.
4. **Switch on.** "Let guests pay online" (`online_payments = 'ON'`), enabled when the account is verified and live. A missing webhook does not block the switch, because the reconciliation job (section 3) credits payments without it; the screen shows an amber "No notification received yet — payments will be confirmed more slowly" until the first one arrives, and a red banner if captures were confirmed by polling for 24 hours with no webhook.
5. **Tips.** Presets and the maximum. `tip_enabled` stays where phase 4 put it.
6. A settlement note, always visible: "Payments and tips are collected by your Razorpay account and settle to your bank account on Razorpay's schedule, after Razorpay's fees. DineBridge never holds this money. Tips arrive in the same settlement; paying them to your team is up to you."

Replacing keys creates new `tenant_secret` rows and re-verifies. Disconnecting sets `status = 'DISABLED'` and `online_payments = 'OFF'` on every outlet using the account; it is refused while any attempt of the account is `CREATED` or `PENDING`.

### The envelope

**`tenant_secret`**

| Column | Type and constraints |
|---|---|
| `id` | `uuid PRIMARY KEY` |
| `tenant_id` | `uuid NOT NULL REFERENCES tenant(id)`; `UNIQUE (tenant_id, id)` |
| `purpose` | `text NOT NULL CHECK (purpose IN ('GATEWAY_API','GATEWAY_WEBHOOK','WHATSAPP','EMAIL'))` |
| `key_version` | `smallint NOT NULL` |
| `nonce` | `bytea NOT NULL CHECK (octet_length(nonce) = 12)` |
| `ciphertext` | `bytea NOT NULL CHECK (octet_length(ciphertext) BETWEEN 17 AND 4096)` (plaintext plus the 16-byte tag) |
| `created_at`, `created_by_id` | |
| `retired_at` | Set when a newer secret replaces this one |

- **Algorithm.** AES-256-GCM (`cryptography`'s `AESGCM`, a new dependency pinned to an exact version). A fresh random 96-bit nonce per encryption. Associated data is the ASCII string `v1|{tenant_id}|{id}|{purpose}|{key_version}`, so a ciphertext copied to another row, tenant or purpose fails to decrypt.
- **Keys.** The environment variable `SECRETS_KEYS` holds `version:base64(32 bytes)` pairs separated by commas; `SECRETS_ACTIVE_VERSION` names the one used to encrypt. The data key of a tenant is `HKDF-SHA256(master_key[version], info = "dinebridge/tenant-secret/v1|" + tenant_id)`. A tenant's secrets are therefore never encrypted under another tenant's key, and nonce collisions are bounded per tenant.
- **Who holds the key.** `api` (it must verify webhooks and create gateway orders) and the new `jobs` service (section 10). Not `worker`: the outbox worker signs nothing and keeps its dummy secret. `ops` holds it for rotation. `backup` does not: a database dump contains ciphertext only, which is the point of the envelope.
- **Rotation.** Add a new version to `SECRETS_KEYS`, set it active, deploy, then run `docker compose run --rm ops python manage.py rotate_secrets`: for every row whose `key_version` is not the active one it decrypts and re-encrypts in one statement per row (`UPDATE … WHERE id = … AND key_version = old`), so it can be interrupted and re-run. `manage.py check_secrets` (run by `ops` at every deploy) decrypts every live row and fails if any cannot be opened, before an old key is removed from the environment. A lost master key cannot be recovered: owners re-enter their keys. `docs/deployment.md` gains the procedure and the instruction to keep the key outside the database backups.
- **Privileges.** `dinebridge_app` may `SELECT` and `INSERT`, and `UPDATE (retired_at)`. No `DELETE`, no update of `ciphertext`. Row-level security with the standard policy. Rotation runs as the owner role. Retired rows are deleted by the nightly job 48 hours after `retired_at`.
- **Write versus read in the application.** One module, `api/secrets.py`, with `seal(tenant_id, purpose, plaintext, actor) -> secret_id` and `open_secret(tenant_id, secret_id) -> SecretValue`. `SecretValue` is a small class whose `__repr__` and `__str__` return `"[secret]"`, which is not JSON-serialisable, and whose bytes are reached only through `.reveal()`. Writing is allowed from two views (credentials, webhook-secret rotation), both `OWNER` only. Reading happens only inside `api/payments/gateway_factory.py` and `api/receipts/senders.py`. A test greps the code base for `.reveal(` and fails on any call site outside an allow-list of four files.
- **Never returned.** No serializer has a field for a secret or its ID. The one exception is the webhook secret, returned exactly once in the response that generates it (`Cache-Control: no-store`), because the owner must paste it into Razorpay.
- **Logs and Sentry.** `api/logs.py` already drops request bodies, cookies and headers from logs and from Sentry events. Added: `_SECRET_HEADERS` gains `x-razorpay-signature`, `x-hub-signature-256` and `x-razorpay-event-id`; `redact()` gains patterns for `rzp_(test|live)_[A-Za-z0-9]+` (kept to the first 12 characters), `/hooks/pay/[^\s?#]+`, `/receipts/forget/[^\s?#]+`, any Indian mobile number (`(?<!\d)(?:\+?91)?[6-9]\d{9}(?!\d)`) and any email address. Provider exceptions are logged by class name and our own error code, never by `str(exc)`: HTTP client errors can quote the request, which carries the Basic-auth header. `tests/test_logs.py` gains a case per pattern.

## 2. The gateway interface

`api/payments/gateway.py`. An instance is bound to one merchant account; the factory builds it from a `gateway_account` row and its opened secrets. No method touches the database.

```python
class PaymentGateway(Protocol):
    name: str                                   # 'razorpay' | 'fake'
    mode: str                                   # 'TEST' | 'LIVE'

    def verify_credentials(self) -> AccountCheck: ...
        # One cheap authenticated read. Returns ok, mode and our own error code.

    def create_order(self, *, receipt: str, amount_paise: int, notes: dict[str, str]) -> OrderHandle: ...
        # amount_paise is the bill amount plus the tip. Currency is always INR.
        # receipt is the attempt ID; it also makes a retried call find the same order.
        # Returns provider_order_id and the dict the browser needs to open the checkout.

    def verify_callback(self, *, provider_order_id: str, provider_payment_id: str, signature: str) -> bool: ...
        # Pure computation with the API secret. Proves the pair is genuine, not that it is captured.

    def parse_webhook(self, *, headers: Mapping[str, str], body: bytes) -> GatewayEvent: ...
        # Verifies the signature over the raw bytes with the webhook secret(s) first;
        # raises InvalidSignature. Returns kind, provider IDs, status, amount, currency, method.

    def fetch_order_payments(self, provider_order_id: str) -> list[PaymentState]: ...
        # Every payment made against the order, with status, amount, currency, method.
        # Captures a payment it finds authorised (see below).

    def refund(self, *, provider_payment_id: str, amount_paise: int, receipt: str) -> RefundState: ...
    def fetch_refund(self, *, provider_payment_id: str, receipt: str) -> RefundState | None: ...
```

`GatewayEvent.kind` is one of `PAYMENT_AUTHORISED`, `PAYMENT_CAPTURED`, `PAYMENT_FAILED`, `REFUND_CREATED`, `REFUND_PROCESSED`, `REFUND_FAILED`, `IGNORED`. `PaymentState.status` is `CREATED`, `AUTHORISED`, `CAPTURED`, `FAILED`. Every provider failure becomes `GatewayError(code, retryable)` with our own codes.

### Razorpay adapter

| Interface | Razorpay (verified facts are marked in section 13) |
|---|---|
| `verify_credentials` | `GET /v1/orders?count=1` with Basic auth `key_id:key_secret`. 200 is ok; 401 is `AUTH_FAILED`. `mode` from the key prefix `rzp_test_` / `rzp_live_` (*to confirm that the prefix is contractual*) |
| `create_order` | `POST /v1/orders` with `amount` in paise, `currency: "INR"`, `receipt` (≤ 40 characters: the attempt UUID without hyphens, 32), `partial_payment: false`, `notes: {dinebridge_attempt, invoice_number}`. No guest data is sent |
| Browser | `https://checkout.razorpay.com/v1/checkout.js` with `key`, `order_id`, `amount`, `currency`, `name` (trade name), `description` (invoice number), `handler`, `modal.ondismiss`, `retry: {enabled: true}`. No `prefill`: we hold no guest contact. `callback_url` is not used; the docs say it bypasses `handler` |
| `verify_callback` | `hmac_sha256(key_secret, provider_order_id + "|" + razorpay_payment_id)` as lowercase hex, compared in constant time with `razorpay_signature`. `provider_order_id` is the one **stored on the attempt**, never the one the browser sent |
| `parse_webhook` | `hmac_sha256(webhook_secret, raw body)` hex against `X-Razorpay-Signature`, tried with the current secret and, inside its 48 hours, the previous one. The body is parsed only after the signature passes. `payment.authorized` → `PAYMENT_AUTHORISED`; `payment.captured` and `order.paid` → `PAYMENT_CAPTURED`; `payment.failed` → `PAYMENT_FAILED`; `refund.*` likewise; anything else → `IGNORED` |
| `fetch_order_payments` | `GET /v1/orders/{id}/payments`. For a payment in `authorized`, `POST /v1/payments/{id}/capture` with the amount and `currency`, then read it again. This makes the adapter independent of the dashboard's auto-capture setting; a "already captured" error is treated as a prompt to re-read |
| `refund` | `POST /v1/payments/{id}/refund` with `amount`, `speed: "normal"`, `receipt` = the `gateway_refund` ID. Razorpay treats `receipt` as an idempotency key and rejects a second refund with the same one |
| `fetch_refund` | `GET /v1/payments/{id}/refunds`, matched on `receipt` |

Calls use `httpx` (new dependency) with `connect=3 s`, `read=8 s`, no automatic retries on `POST`. The official SDK is not used: it adds nothing to seven calls and hides timeouts.

### Fake adapter

`provider = 'fake'`, selectable only when `ALLOW_TEST_GATEWAY=1`. It is deterministic and in-process: orders and payments live in a dict (tests) or in the Django cache (the local stack, so the browser, API and `jobs` see the same state). The frontend has a matching **fake checkout** sheet with buttons "Pay", "Fail", "Close", "Pay but never come back" and "Pay after 12 minutes". `manage.py fake_gateway_webhook --attempt … --event payment.captured [--duplicate] [--delay]` posts a correctly signed webhook to the local API. The Playwright suite drives all of section 3's cases through it.

## 3. Payment attempts

### Tables

**`payment_attempt`** — mutable; **not a ledger**. Money is on a bill only when a `payment` row exists.

| Column | Type and constraints |
|---|---|
| `id`, `tenant_id`, `outlet_id` | `UNIQUE (tenant_id, outlet_id, id)` |
| `purpose` | `text NOT NULL DEFAULT 'BILL' CHECK (purpose IN ('BILL','TEST'))` |
| `bill_id` | FK `bill(tenant_id, outlet_id, id)`; `CHECK ((purpose = 'BILL') = (bill_id IS NOT NULL))` |
| `gateway_account_id` | FK `gateway_account(tenant_id, id)` |
| `amount_paise` | `bigint NOT NULL CHECK (amount_paise >= 100)`: applied to the bill |
| `tip_paise` | `bigint NOT NULL DEFAULT 0 CHECK (tip_paise >= 0)` |
| `currency` | `char(3) NOT NULL DEFAULT 'INR' CHECK (currency = 'INR')` |
| `status` | `CHECK IN ('CREATED','PENDING','CAPTURED','UNAPPLIED','FAILED','EXPIRED')` |
| `provider_order_id` | `text`; `UNIQUE (gateway_account_id, provider_order_id)` |
| `provider_payment_id` | `text`; `UNIQUE (gateway_account_id, provider_payment_id)`: the payment that was captured |
| `captured_paise`, `captured_method` | What the gateway says was captured, and how (`card`, `upi`, …) |
| `failure_code` | Ours: `DECLINED`, `CANCELLED_BY_GUEST`, `CANCELLED_BY_STAFF`, `GATEWAY_UNAVAILABLE`, `AMOUNT_MISMATCH`, `CURRENCY_MISMATCH`, `BILL_NOT_PAYABLE` |
| `browser_access_id`, `started_by_id` | Who started it: a guest access, or the owner for a `TEST` attempt. Exactly one |
| `idempotency_key` | `UNIQUE (outlet_id, idempotency_key)` |
| `created_at`, `expires_at`, `captured_at`, `closed_at` | `expires_at = created_at + 12 minutes` |
| `next_check_at`, `checks` | For the reconciliation job |

Partial index `payment_attempt_live_idx ON payment_attempt(bill_id) WHERE status IN ('CREATED','PENDING')`; `payment_attempt_due_idx ON payment_attempt(next_check_at) WHERE next_check_at IS NOT NULL`.

**`payment`** (phase 4) gains `attempt_id uuid` (FK) and `gateway_refund_id uuid` (FK), with:

```sql
CREATE UNIQUE INDEX payment_attempt_credit_uq ON payment(attempt_id) WHERE amount_paise > 0;
ALTER TABLE payment ADD CHECK ((method IN ('CARD_ONLINE','UPI_ONLINE','OTHER_ONLINE')) = (attempt_id IS NOT NULL));
```

`captured_method` maps to `payment.method`: `card` → `CARD_ONLINE`, `upi` → `UPI_ONLINE`, anything else → `OTHER_ONLINE` with the gateway's method name in `reference`. The checkout is opened with only cards and UPI offered, but which methods an account has enabled is the restaurant's choice in its Razorpay dashboard, and a captured payment must be credited whatever it was. `payment.reference` holds the provider payment ID.

**`gateway_event`** — insert-only record of every correctly signed webhook.

`id`, `tenant_id`, `outlet_id`, `gateway_account_id`, `body_sha256 bytea`, `provider_event_id text`, `kind`, `provider_order_id`, `provider_payment_id`, `provider_refund_id`, `amount_paise`, `received_at`, `outcome` (`APPLIED`, `DUPLICATE_STATE`, `IGNORED`, `UNKNOWN_ORDER`). `UNIQUE (gateway_account_id, body_sha256)`.

The raw body is **not stored**: Razorpay's payment entity carries the payer's email, phone, VPA and card network, which DineBridge has no purpose for. Only the columns above are kept. Deduplication is on the hash of the body, not on `x-razorpay-event-id`: that header is outside the signature, so an attacker replaying a captured body could change it.

### States

```
              create order ok          payment seen                 capture verified, applied
 (request) ──▶ CREATED ───────────────▶ PENDING ──────────────────────────────▶ CAPTURED
                 │  order call failed      │  guest closes, nothing authorised
                 ├────────────────────────▶ FAILED ──┐
                 │  12 minutes pass        │         │  capture verified later
                 └────────────────────────▶ EXPIRED ─┼──▶ CAPTURED   (bill still ISSUED and room for the amount)
                                                     └──▶ UNAPPLIED  (it cannot be applied; refund starts)
```

| From | To | Trigger | Rule |
|---|---|---|---|
| — | `CREATED` | Guest starts paying | Section 4. Under the bill row lock |
| `CREATED` | `PENDING` | First evidence of a payment on the order: `PAYMENT_AUTHORISED` or `PAYMENT_FAILED` webhook, the browser's confirm call, or the job's fetch | |
| `CREATED`, `PENDING` | `FAILED` | The gateway order could not be created; the guest or staff cancelled and a fetch shows nothing authorised or captured | A `PAYMENT_FAILED` webhook alone does **not** fail the attempt: Checkout lets the guest try another card or app on the same order. It stays `PENDING` and records `failure_code = 'DECLINED'` for the screen |
| `CREATED`, `PENDING` | `EXPIRED` | `expires_at` passed (set by the job, or by whoever next locks the row) | Frees the amount it reserved |
| any but `CAPTURED`, `UNAPPLIED` | `CAPTURED` | Verified capture, amount and currency correct, bill `ISSUED`, `amount_paise <= due` | `PaymentService.record` in the same transaction |
| any but `CAPTURED`, `UNAPPLIED` | `UNAPPLIED` | Verified capture that cannot be applied: bill `PAID` or `VOID`, `amount_paise > due`, amount or currency mismatch | A `gateway_refund` for the full captured amount is created in the same transaction (section 5) |

`CAPTURED` and `UNAPPLIED` are final. **Evidence of capture always wins over the attempt's status**: `FAILED` and `EXPIRED` are "not expected to succeed", not "cannot succeed". A late success is therefore never lost; it is applied if the bill still has room and refunded if not.

"Verified capture" comes from exactly three places, and all three run the same function `apply_capture(attempt_id, PaymentState)`:

| Source | Trust |
|---|---|
| Webhook `PAYMENT_CAPTURED` | The body is signed with the merchant's webhook secret. No call to the gateway is made in the webhook request |
| Browser confirm | `verify_callback` proves the pair is genuine; then `fetch_order_payments` (outside any transaction) must show it `CAPTURED`. A genuine pair that is only `AUTHORISED` leaves the attempt `PENDING` |
| Reconciliation job | `fetch_order_payments` over TLS with the merchant's keys |

### Crediting exactly once

`apply_capture`, in one transaction:

1. Read the attempt without a lock to find its bill, visit and table.
2. Lock in the established order: `dining_table` → `dining_visit` → `bill` → `payment_attempt` (`FOR UPDATE`). Read the attempt again.
3. If it is already `CAPTURED` or `UNAPPLIED`: record the event as `DUPLICATE_STATE` and stop. This is the answer to duplicate webhooks, to a webhook racing the browser, and to both racing the job.
4. Check `currency = 'INR'` and `captured amount = amount_paise + tip_paise`. A mismatch is `UNAPPLIED` and a `critical` log line: with `partial_payment: false` it can only mean a bug or tampering.
5. If the bill is `ISSUED` and `amount_paise <= total − paid`: call `PaymentService.record(bill_id, tenders=[{method, amount_paise, reference: provider_payment_id, attempt_id}], tip={amount_paise: tip_paise} or None, actor=None, idempotency_key="gw:" + attempt_id)`. Phase 4's function inserts the payment, the tip with `payment_id` and its shares, and, when the net reaches the total, sets the bill `PAID`, closes the visit, advances `next_visit_number` and revokes the table's accesses — atomically, by phase 4's rules, with nothing new here.
6. Otherwise `UNAPPLIED` plus the refund row.
7. Set `status`, `provider_payment_id`, `captured_paise`, `captured_method`, `captured_at`; audit (`payment.captured_online` or `payment.unapplied`, `actor_id` NULL, `reason` = `gateway:razorpay`); `append_event` last.

Three independent guards make a double credit impossible even if step 3 were wrong: `payment_attempt_credit_uq` (one positive payment per attempt), phase 4's `UNIQUE (outlet_id, idempotency_key, tender_no)` with the key derived from the attempt, and `UNIQUE (gateway_account_id, provider_payment_id)`. Phase 4's deferred check C9 (`paid <= total`) is the fourth.

If a second payment is captured on the same order (Razorpay normally prevents it once an order is `paid`), it does not match `provider_payment_id` of a `CAPTURED` attempt: it is recorded as `orphan_capture` on a `gateway_refund` row for its full amount and refunded.

### Cases

| Case | What happens |
|---|---|
| Webhook arrives before the browser returns | The webhook credits. The browser's confirm finds `CAPTURED` and returns the paid bill |
| The browser never returns (app switch killed the tab, battery, closed) | The webhook credits; with no webhook, the job does within a minute. Everyone at the table sees `bill.paid` on their stream; the payer sees the paid bill when they reopen the page |
| Duplicate webhook | Same body: `UNIQUE (gateway_account_id, body_sha256)` → 200, nothing done. Same meaning, different body (`order.paid` after `payment.captured`): step 3 |
| Out of order: `captured` before `authorized` | `authorized` arrives for a `CAPTURED` attempt: recorded, ignored |
| Out of order: `failed` after `captured` (an earlier try on the same order) | Ignored: nothing leaves `CAPTURED` |
| Success after expiry | `EXPIRED → CAPTURED` if the bill still has room; else `UNAPPLIED` and refund |
| Bill paid in cash while the guest was in their UPI app | Phase 4's `record` for the cash succeeds (cash in hand is real and is never blocked by a reservation). The capture then finds no room: `UNAPPLIED`, refund, and the cashier's screen shows "₹2,577.00 paid online for T5 could not be applied and is being refunded" |
| Amount mismatch, wrong currency | `UNAPPLIED`, refund, `critical` log |
| Webhook for an order we never created (the restaurant uses the same Razorpay account for its website) | `UNKNOWN_ORDER`, 200, nothing else. Expected, not an error |
| Bill voided with an attempt in flight | Void is refused with `PAYMENT_IN_PROGRESS`. A manager cancels the attempt (`FAILED`, `CANCELLED_BY_STAFF`) and voids; a capture that still arrives is `UNAPPLIED` and refunded |
| Gateway down when the guest taps Pay | `create_order` fails: attempt `FAILED` (`GATEWAY_UNAVAILABLE`), the guest sees "Online payment is not available right now. Please pay at the counter." Three such failures in five minutes for an account raise a staff banner |
| API restarts between capture and the webhook | Razorpay retries for 24 hours; the job polls regardless |

### Part payments and split with cash

Phase 4's payment rows already allow any number of tenders. An online attempt is one more tender:

- A guest may pay the whole due amount or, when `allow_part_payment` is on, any amount from ₹1.00 up to what is available.
- **Reservation.** Under the bill row lock, a new attempt must satisfy `amount_paise <= total − paid − Σ amount_paise of the bill's attempts in CREATED or PENDING with expires_at > now()` (409 `AMOUNT_NOT_AVAILABLE` with the available amount). Two guests who tap Pay at the same moment are serialised by the lock: both succeed if their amounts fit, otherwise the second is told what is left. Online payments therefore cannot overpay a bill between themselves.
- Cash and card-machine tenders recorded by the cashier ignore reservations and are limited only by phase 4's `OVERPAYMENT` rule. The take-payment sheet shows "A guest is paying ₹1,288.50 online now" above the due amount so the cashier does not take the same money twice; if they do, the online money is refunded as above.
- The bill becomes `PAID`, and the table closes, in the transaction of whichever tender brings the net to the total, online or not.

### Reconciliation job

`jobs` (section 10) runs `reconcile_attempts` every 15 seconds:

```sql
SELECT tenant_id, attempt_id FROM due_payment_attempts(50);   -- definer function, IDs only
```

For each, under that tenant's context: `fetch_order_payments`, then `apply_capture` for a captured payment, or the `PENDING` / `EXPIRED` / `FAILED` transition, then set `next_check_at`.

| Attempt | Checked at |
|---|---|
| `CREATED`, `PENDING` | 30 s, 60 s, 2 min, 5 min after creation, then at `expires_at` |
| `EXPIRED`, `FAILED` (late-success sweep) | 5 min, 30 min, 6 h, 24 h and 48 h after closing, then never |
| Guest or staff taps "Check again" | Immediately (`next_check_at = now()`) |

Calls are spaced to at most 5 per second per gateway account. A fetch that fails leaves the attempt as it is and retries on the same schedule. *To confirm: how long after creation Razorpay can still authorise a payment on an order (the reason for the 48-hour sweep).*

## 4. The guest pay flow

### Where it starts

Phase 4's "View bill" on an `ISSUED` bill gains a **Pay ₹2,577.00** button when the public config says online payments are on. Tapping it opens the pay sheet, which loads `GET /bill/pay`:

```json
{
  "bill": {"id": "UUID", "invoice_number": "INV/2627/000041", "total_paise": 257700,
           "paid_paise": 0, "due_paise": 257700},
  "available_paise": 257700,
  "in_progress": [],
  "part_payment": true,
  "tip": {"enabled": true, "presets_paise": [12900, 19300, 25800], "max_paise": 257700,
          "service_charge_applied": false, "goes_to": ["Ravi"]},
  "provider": "razorpay", "mode": "LIVE"
}
```

The sheet, top to bottom: the amount ("Pay the full ₹2,577.00" selected; "Pay part of it" reveals ÷2, ÷3, ÷4 chips and an amount field; each chip is the due amount divided and rounded up to the rupee, capped at what is available); the tip block (section 6); the line "You pay ₹2,677.00" and a **Continue to payment** button; "Paid securely through Razorpay to {trade name}"; and "Or pay at the counter".

### Starting an attempt

`POST /bill/pay/attempts` with `Idempotency-Key` and `{amount_paise, tip_paise, expected_due_paise}`:

1. Transaction: find the guest's visit and its `ISSUED` bill as phase 4 does; lock the bill row; refuse if `expected_due_paise` no longer matches (409 `BILL_CHANGED` with the new figures), if the amount is not available, or if the tip breaks section 6's limits; insert the attempt `CREATED`; `append_event('payment.attempt_started')`. Commit.
2. Outside the transaction: `create_order(receipt = attempt ID, amount = amount_paise + tip_paise)`. The gateway is never called while a row lock is held.
3. Transaction: store `provider_order_id` (or set `FAILED`). Return `{attempt_id, expires_at, checkout: {key, order_id, amount, currency, name, description}}`.

A retry with the same idempotency key returns the same attempt and, if step 2 was lost, repeats it (the `receipt` finds the same order: *to confirm that Razorpay returns or lets us find an order by receipt; otherwise the retry creates a second order and the first simply expires unpaid*).

### Checkout on a phone

Razorpay **Standard Checkout** (`checkout.js`), opened from the Continue tap (the docs require `open()` to follow a user action). Card numbers are typed into Razorpay's frame; DineBridge's page and server never see them (section 13, PCI).

| Device | UPI | Card |
|---|---|---|
| Android, Chrome or another full browser | UPI Intent: the checkout lists installed UPI apps and switches to the chosen one; the guest approves there and returns | Razorpay's form, 3-D Secure in its frame |
| iPhone, Safari | Razorpay documents Intent for "mobile/mobile web" without naming iOS. iOS cannot list installed apps; the checkout shows a fixed set of app buttons. *To confirm on real devices which apps open from Safari* | Same |
| Desktop or tablet | Dynamic QR shown by the checkout, scanned with a phone | Same |
| In-app browsers (a QR scanner inside a payment or social app) | App switching is often blocked. *To confirm.* The guest app detects common in-app user agents and shows "Open in your browser to pay" with the page link, plus "pay at the counter" | Works |

UPI Collect (typing a UPI ID and approving a request) is not offered: NPCI withdrew it for merchant payments on 28 February 2026 and Razorpay's checkout no longer shows it.

The checkout script is loaded only when the guest taps Continue, never on the menu. The Content-Security-Policy in `frontend/Caddyfile.aws` gains `script-src 'self' https://checkout.razorpay.com`, `frame-src https://api.razorpay.com https://checkout.razorpay.com` and the `connect-src` hosts Razorpay's checkout calls (*the exact host list is to confirm against Razorpay's CSP guidance and by running the test-mode checkout with the policy in report-only mode first*). No other third-party script exists in the guest app, and none may be added to the page that hosts the checkout.

### Coming back

| Event in the browser | What the app does |
|---|---|
| `handler(response)` fires | `POST /bill/pay/attempts/{id}/confirm` with the three values. `CAPTURED` → the success screen. `PENDING` → "Confirming your payment…" |
| `modal.ondismiss` | `POST …/cancel`. The server fetches the order once: if nothing is authorised the attempt is `FAILED` (`CANCELLED_BY_GUEST`) and the pay sheet returns with "Payment not completed"; if something is, the attempt stays `PENDING` and the app shows "Confirming…" |
| The page was reloaded, or the browser returned from a UPI app to a fresh tab | The attempt ID is kept in `sessionStorage` and also found by `GET /bill/pay` (`in_progress`). The app shows "Confirming…" and asks the server |
| Back button with the checkout open | Treated as dismiss |
| "Confirming…" | Listens to the guest stream and polls `GET /bill/pay/attempts/{id}` every 3 seconds for 60 seconds. Then: "We have not received confirmation yet. If money left your account it will be applied to this bill automatically, or returned to you. You can show this screen to the team." with **Check again** (which sets `next_check_at = now()`) and the attempt's short reference |
| The table closed while the guest was away | The confirm, status and receipt routes accept a revoked access (section 9), so the payer still reaches the success screen |

Success screen: "Paid ₹2,577.00 to {trade name}" (and "Tip ₹100.00 — thank you"), the invoice number, **Download bill**, and the receipt prompt (section 7). When the payment was a part payment: "₹1,288.50 paid. ₹1,288.50 still due on this bill."

### Failure messages

One sentence each, with what to do next; never a provider's error text.

| Situation | Guest sees |
|---|---|
| Declined | "Your bank declined the payment. Try another card or UPI app, or pay at the counter." |
| Checkout closed | "Payment not completed. Nothing was charged." |
| Gateway unavailable | "Online payment is not available right now. Please pay at the counter." |
| Bill changed (voided and reissued, or part paid by someone else) | "The bill has changed. Here is the latest." and the sheet reloads |
| Amount taken by another guest's attempt | "Someone at your table is paying ₹1,288.50 now. ₹1,288.50 is left to pay." |
| Paid but not applied | "This bill was already settled, so your payment of ₹2,577.00 is being returned to you. Banks usually take 5–7 working days." |
| Rate limited | "Too many attempts. Please wait a minute or pay at the counter." |

### What staff see, live

All from the staff stream; no polling is added.

- **Visit panel (cashier, manager, owner).** Under the due amount: "Online: ₹2,577.00 + ₹100.00 tip in progress (2 min)" with **Cancel attempt**. On capture the panel flips to `PAID` with the tender "UPI online · pay_Nx…" and the tip line; a toast reads "T5 paid online ₹2,577.00 · tip ₹100.00" on every till screen of the outlet; the table disappears from the open tables as with any settle.
- **Waiter view.** The table card shows "Paid online" for 60 seconds before it clears. A waiter with a share in a tip sees "Tip ₹100.00" on the card and in **My tips** (`GET /staff/outlets/{id}/my-tips?date=`: their own shares for the business day and the previous seven; nobody else's).
- **Bills list (phase 4).** A filter "Needs attention": attempts `UNAPPLIED`, refunds not yet processed after 10 days or failed, attempts `PENDING` for more than 15 minutes. Each row has **Check again**.
- **Owner settings.** The account's last webhook time and the three most recent failures by our own code.

## 5. Refunds

### What can be refunded

| Refund | Who | Ledger effect |
|---|---|---|
| A bill, after payment | `OWNER`, `MANAGER` | Phase 4's full credit note; each refund tender is a negative `payment` row. A tender that returns an online payment through the gateway is `via: "GATEWAY"` |
| An online tip, alone | `OWNER`, `MANAGER`, same business day | A negative `tip` row (`reverses_tip_id`) with negative shares; the gateway returns that part of the payment. The bill is untouched |
| A capture that could not be applied | Automatic | None: no `payment` row ever existed |
| The ₹1 live test payment | Automatic | None |

A gateway refund may be for less than the payment it belongs to: the tip alone, or the bill amount without the tip (the default under a credit note: the tip was a gift to staff and stays, unless the manager ticks "Also return the tip of ₹100.00"). The sum of refunds of a payment may never exceed what was captured (checked under the attempt row lock, and again by Razorpay).

**Partial credit notes stay out of scope.** Refunding one dish after payment needs a credit note for part of a bill: its own lines, a share of the bill discount, tax reversed per rate group and a round-off rule. That changes `credit_note.bill_id UNIQUE`, the insert trigger that requires the note to equal the bill, and checks C9 and C10 — it alters phase 4's ledger instead of adding to it, which phase 4's goal 7 forbids. Phase 4's open question 7 expected partial notes "with gateway refunds in phase 5"; this design does not deliver them and says so under "Dependencies". After payment, the remedies are a full credit note followed by a new bill, or a complimentary item on the next visit.

### Tables

**`refund_request`** — the durable intent, so a crash between the gateway call and the ledger cannot lose or repeat a refund.

`id`, `tenant_id`, `outlet_id`, `bill_id` (NULL for `UNAPPLIED` and `TEST`), `kind CHECK IN ('CREDIT_NOTE','TIP','UNAPPLIED','TEST')`, `reason`, `requested_by_id` (NULL when automatic), `idempotency_key` (`UNIQUE (outlet_id, idempotency_key)`), `plan jsonb` (the validated request: every tender with method, amount and `via`; never a secret or a contact), `status CHECK IN ('OPEN','NEEDS_ATTENTION','COMPLETED','CANCELLED')`, `credit_note_id`, `created_at`, `completed_at`. `CREATE UNIQUE INDEX … ON refund_request(bill_id) WHERE kind = 'CREDIT_NOTE' AND status IN ('OPEN','NEEDS_ATTENTION')`.

**`gateway_refund`** — one per call to the gateway.

`id` (also the `receipt` sent to the gateway), `tenant_id`, `outlet_id`, `refund_request_id`, `attempt_id`, `gateway_account_id`, `provider_payment_id`, `amount_paise CHECK (> 0)`, `status CHECK IN ('REQUESTED','ACCEPTED','PROCESSED','REJECTED','FAILED')`, `provider_refund_id` (`UNIQUE (gateway_account_id, provider_refund_id)`), `failure_code`, `settled_method`, `settled_note`, `settled_by_id`, `created_at`, `accepted_at`, `processed_at`, `next_check_at`.

| Status | Meaning |
|---|---|
| `REQUESTED` | Row written; the gateway has not answered |
| `ACCEPTED` | The gateway created the refund (Razorpay `pending`) |
| `PROCESSED` | The gateway says the money has gone back (Razorpay `processed`) |
| `REJECTED` | The gateway refused at once (insufficient balance in the merchant account, payment older than six months, not captured). Nothing was refunded |
| `FAILED` | The gateway accepted and later failed it (`refund.failed`) |

### Flow of a credit note with a gateway tender

`POST /staff/bills/{bill_id}/credit-note` (phase 4's route) with tenders such as `[{refund_of_payment_id, via: "GATEWAY", amount_paise: 150000}, {method: "CASH", amount_paise: 107700}]`:

1. **Transaction 1.** Validate as phase 4 does (bill `PAID`, no credit note, tenders sum to the total) plus: each gateway tender names an online payment of this bill and does not exceed what is still refundable on it. Insert `refund_request` (`OPEN`, with the plan) and one `gateway_refund` (`REQUESTED`) per gateway tender. Audit `refund.requested`. Commit.
2. **Outside any transaction.** `refund()` for each `REQUESTED` row with `receipt = gateway_refund.id`.
3. **Transaction 2.** Mark each `ACCEPTED` or `REJECTED`. If every gateway tender was accepted: issue the credit note exactly as phase 4 specifies, inserting the negative `payment` rows (the gateway ones carry `attempt_id`, `gateway_refund_id` and the original online method), set the request `COMPLETED`, append `credit_note.issued`. Respond 201 with the credit note.
4. **If a tender was rejected**: the request becomes `NEEDS_ATTENTION` and the response is 409 `REFUND_REJECTED` with the reason in plain words ("Your Razorpay balance is too low to refund ₹1,500.00"). The manager either retries later or replaces that tender (`POST /staff/refund-requests/{id}/replace-tender` with `{gateway_refund_id, method: "CASH"}`), after which step 3 completes. If no tender had been accepted the manager may cancel the request instead.

Crash recovery: `jobs` picks up `gateway_refund` rows `REQUESTED` for more than two minutes, calls `fetch_refund` by `receipt`, and either marks the row `ACCEPTED` and runs transaction 2 from the stored plan, or repeats the `refund()` call (safe: the `receipt` is the idempotency key). The credit note is thus issued once, and only after the gateway holds the refund.

Status webhooks: `REFUND_PROCESSED` sets `PROCESSED` and appends `refund.updated`. `REFUND_FAILED` after acceptance sets `FAILED` and raises "Needs attention": the credit note and its negative payment row already exist and are not rewritten (the ledger is append-only and phase 4's reversal rule does not cover a refund row). A manager pays the guest another way and records it with `POST /staff/refunds/{id}/settle` `{settled_method, settled_note}`; phase 6's payment-method report reads `coalesce(settled_method, method)` for such rows. The job also polls `ACCEPTED` refunds daily for 10 days, in case the webhook is lost. Razorpay states 5–7 working days for a normal refund; the guest-facing text says so.

### Automatic refunds

An `UNAPPLIED` attempt gets its `refund_request` (`kind = 'UNAPPLIED'`) and `gateway_refund` in the transaction that marks it. `jobs` makes the gateway call within 15 seconds and retries a `REJECTED` one hourly for 48 hours (the usual cause is a low balance), then leaves it in "Needs attention" for the manager, who can retry or settle it another way. Nothing in the billing ledger changes at any point.

### Integrity checks added to phase 4's report

`billing_integrity_report()` gains:

| # | Check |
|---|---|
| P1 | Every `CAPTURED` attempt of purpose `BILL` has exactly one positive `payment` row with `amount_paise = attempt.amount_paise`, and a `tip` row of `tip_paise` when that is not zero |
| P2 | Every online `payment` row has an attempt; every positive one belongs to a `CAPTURED` attempt |
| P3 | Every `UNAPPLIED` attempt has `gateway_refund` rows summing to `captured_paise`, and no `payment` row |
| P4 | For every attempt, the sum of its `gateway_refund` amounts not `REJECTED` is at most `captured_paise` |
| P5 | Every negative online `payment` row has a `gateway_refund` in `ACCEPTED`, `PROCESSED` or `FAILED` of the same amount |
| P6 | No attempt is `CREATED` or `PENDING` more than one hour after `expires_at` (the job is alive) |

## 6. Tips

Phase 4 defines what a tip is (not part of the bill total, not taxed, not revenue, stored in `tip` and `tip_share`, attributed by units served). This phase adds only how a guest gives one.

- **Chosen before paying.** The pay sheet's tip block offers **No tip** (selected by default), the outlet's presets, and **Other amount**. A preset is `tip_presets_bp` applied to the amount being paid, rounded to the nearest ₹10 and shown in rupees ("₹130", "₹190", "₹260" for a ₹2,577 bill), not as a percentage: a percentage reads as a charge.
- **Limits.** `0 <= tip_paise <= min(tip_max_paise, max(bill total, ₹500))`; whole rupees. Hidden entirely when phase 4's `tip_enabled` is off.
- **With a service charge.** When the bill carries phase 4's voluntary service charge, the block is collapsed to one line: "A voluntary service charge of ₹198.50 is already on this bill. Add a tip as well?"
- **Who it is for.** "Your tip goes to Ravi" or "…is shared by Ravi and Anil": first names of the staff who served, from the same `SERVED` events phase 4 attributes by, at most three names and "the team" beyond that. The guest does not choose a person; naming one remains the cashier's `MANUAL` option.
- **One charge.** The gateway order is for `amount_paise + tip_paise`. On capture, phase 4's function writes one `payment` row for the bill amount and one `tip` row with `payment_id`, `method` equal to the payment's, and its shares. The tip is not on the tax invoice.
- **Part payments.** Each payer may add their own tip; each is its own `tip` row attributed when recorded.
- **Shown to staff.** `tip.recorded` reaches the staff stream; section 4 says where it appears.
- **Settlement.** The tip is collected by the restaurant's gateway account with the bill and arrives in the same settlement, less the gateway's fee on the whole charge. DineBridge records the gross tip and who it is attributed to; paying it out is the restaurant's act. The settings screen says this (section 1).

## 7. E-receipts

### The prompt

Shown on the success screen after an online payment, and on the paid bill view of any guest at the table (so a table that paid in cash is asked too, while their page is still open): **"Want a copy of your bill?"** with two fields, both empty, both optional.

```
Email            [                         ]
WhatsApp number  +91 [                     ]

[ ] Send my bill for this visit to the contact I entered. {Trade name} and its
    service provider DineBridge will use it only to send this bill, and delete
    it after 30 days. Receipts on WhatsApp are sent from DineBridge's number.

[ Send my bill ]        No thanks — Download PDF
```

- The checkbox is unticked. The button is disabled until at least one field is valid and the box is ticked. Nothing is sent, stored or validated on the server before the button is pressed.
- The text is versioned in code (`CONSENT_TEXTS["v1"]`, English; Hindi is added as `v1-hi` when the guest app gains languages). The version shown is recorded with the request.
- After sending: "Sent to r•••@gmail.com" / "Sent to WhatsApp ••••••4321", with the delivery status when it arrives. The masked forms are all the guest app ever shows again.
- A cashier can do the same for a guest standing at the till: Bills → the paid bill → **Send copy**, entering what the guest dictates and ticking "The guest asked for this". The request records the staff member and `consent_source = 'STAFF_ON_REQUEST'`.

### Contact and consent storage

**`receipt_send`** — one row per message to send. The contact lives only here.

| Column | Type and constraints |
|---|---|
| `id`, `tenant_id`, `outlet_id`, `bill_id` | FK `bill(tenant_id, outlet_id, id)` |
| `channel` | `CHECK IN ('EMAIL','WHATSAPP')` |
| `recipient_enc`, `recipient_nonce`, `recipient_key_version` | The address or number, sealed with section 1's envelope (purpose string `RECEIPT_CONTACT`, associated data including this row's ID). NULL after erasure |
| `recipient_hash` | `bytea`: `HMAC-SHA256(CONTACT_HASH_KEY, channel + ":" + normalised recipient)`. For throttles, duplicate detection and the suppression list without decrypting. NULL after erasure |
| `recipient_hint` | The masked form shown to people. NULL after erasure |
| `consent_version`, `consent_at`, `consent_source` | `consent_source CHECK IN ('GUEST','STAFF_ON_REQUEST')` |
| `browser_access_id`, `requested_by_id` | Exactly one |
| `resend_of_id` | For a staff resend |
| `status` | `CHECK IN ('QUEUED','SENDING','SENT','DELIVERED','FAILED','BOUNCED','COMPLAINED','SUPPRESSED','UNCERTAIN')` |
| `attempts`, `next_attempt_at`, `claimed_at` | Queue columns |
| `provider`, `provider_message_id` | `UNIQUE (provider, provider_message_id)` |
| `failure_code` | Ours: `INVALID_RECIPIENT`, `NOT_ON_WHATSAPP`, `PROVIDER_REJECTED`, `PROVIDER_UNAVAILABLE`, `TEMPLATE_UNAVAILABLE` |
| `document_key`, `document_sha256`, `document_bytes` | The stored copy of what was sent |
| `forget_token_hash` | SHA-256 of the token in the email's "delete my details" link |
| `created_at`, `sent_at`, `delivered_at`, `erased_at`, `purge_after` | `purge_after = created_at + 30 days` |

Data-protection position (section 13 has the sources and the caveats):

- **Minimal.** One email address or one phone number, no name, no link to a guest profile (none exists), no reuse. It is not copied to `audit_event`, `domain_event`, logs or error reports; events carry the send ID and channel only.
- **Purpose-bound.** Used to send this bill and, within 30 days, to resend it when staff are asked to. Never for marketing; there is no query that lists contacts.
- **Retention.** 30 days, then `jobs` sets `recipient_enc`, `recipient_hash`, `recipient_hint` and `forget_token_hash` to NULL and stamps `erased_at`. The row remains as the delivery record (channel, times, status, document hash). *To confirm with counsel before 14 May 2027: the DPDP Rules, 2025 are reported to require every data fiduciary to keep personal data and processing logs for at least one year for specified purposes. If that covers this contact, `RECEIPT_CONTACT_RETENTION_DAYS` changes from 30 to 365 and the consent text changes with it; it is one constant and one string.*
- **Deletion on request.** (a) Every receipt email ends with "Delete my contact details", a tokenised link to `/receipts/forget/{token}` that erases the contact on that row at once, with an optional "and do not send me bills again" that adds the address to the suppression list. (b) Replying STOP on WhatsApp does the same for the number. (c) Staff can erase a contact from the bill's receipt panel. (d) The privacy notice linked from the prompt names a grievance address.
- **Roles.** The restaurant decides to offer the receipt and is treated as the data fiduciary; DineBridge processes on its behalf. The prompt names both. *To confirm with counsel, in particular for WhatsApp, where DineBridge is the sender of record.*

**`contact_suppression`** — `recipient_hash bytea`, `channel`, `reason CHECK IN ('HARD_BOUNCE','COMPLAINT','STOP','REQUEST')`, `created_at`; primary key `(channel, recipient_hash)`. It has **no `tenant_id`**: the platform's sending number and domain are shared, so a complaint against one restaurant's receipt must stop sends from all of them. Row-level security is enabled with no policy and all table privileges are revoked from the app role; it is reached only through two definer functions, `contact_is_suppressed(channel, hash) → boolean` and `suppress_contact(channel, hash, reason)`. It holds keyed hashes, never an address.

### The channel interface

```python
class ReceiptChannel(Protocol):
    name: str                              # 'email' | 'whatsapp'
    provider: str                          # 'ses' | 'smtp' | 'whatsapp_cloud' | 'memory'
    def normalise(self, raw: str) -> str: ...            # raises InvalidRecipient
    def send(self, message: ReceiptMessage) -> SendResult: ...
        # ReceiptMessage: recipient, trade_name, invoice_number, total_text, issued_date,
        #                 pdf_bytes, pdf_filename, bill_url, forget_url, reply_to
        # SendResult: provider_message_id; or raises SendError(code, retryable, uncertain)
    def parse_status(self, headers, body) -> list[DeliveryEvent]: ...   # verifies the callback first
```

`MemoryChannel` (tests and the local stack) records messages in a list or the cache; the Playwright suite reads them through a debug-only route. `SmtpEmailChannel` serves local development against a mail catcher.

### Email

**Provider: Amazon SES**, through `boto3` (already a dependency), from the AWS deployment the project already has. Compared with a transactional-email SaaS it adds no vendor and no new SDK, and its price is a small fraction of a rupee per message (*rate to confirm on the AWS pricing page*). The price paid is more setup: a verified sending domain with DKIM and SPF, a DMARC record, a request to leave the SES sandbox (*lead time to confirm*), and SNS for delivery events.

- **Sender.** One platform domain, `bills@mail.{platform domain}`, display name "{Trade name} via DineBridge", `Reply-To` the outlet's legal-profile email when it has one. Restaurants do not verify domains.
- **Message.** Subject "Your bill from {Trade name} — {invoice number}". A short text and HTML body (amount, date, invoice number, a button to the tokenised bill page from phase 4's `bill_share_link`, the delete link). The A4 PDF is attached. No tracking pixel, no click tracking.
- **Events.** A configuration set publishes Delivery, Bounce and Complaint to an SNS topic subscribed to `POST /api/v1/hooks/email/ses`. The handler verifies the SNS signature against the signing certificate (the certificate URL must be an `amazonaws.com` SNS host over HTTPS) and confirms the subscription once. A permanent bounce sets `BOUNCED` and suppresses the address; a complaint sets `COMPLAINED` and suppresses it. SES's account-level suppression list is also enabled.
- **Health.** If bounces exceed 5% or complaints 0.1% of a day's sends (*the thresholds at which SES reviews an account are to confirm*), `jobs` logs at error level and the platform operator is alerted through Sentry.

### WhatsApp

**Provider: WhatsApp Business Platform, Cloud API**, called directly (no reseller).

**Who owns the WhatsApp Business Account: the platform, with one number for every restaurant.**

| | Platform's number (chosen) | Each restaurant's own |
|---|---|---|
| Setup per restaurant | None | Meta business verification, a dedicated phone number, display-name review, a template submitted and approved per account |
| Who can realistically do it | Any restaurant | Chains with an IT person |
| Sender the guest sees | "DineBridge", with the restaurant named in the message | The restaurant |
| Template approval | Once | Per restaurant; each can be rejected or re-categorised separately |
| Who pays Meta | The platform, per delivered message; recovered through the subscription or metered from `receipt_send` | The restaurant, directly |
| Risk | One shared quality rating: guests who block or report one restaurant's receipts affect everyone. Mitigated by the caps below, opt-in only, and no content a requester controls | Isolated |

The restaurant-owned route stays open: `tenant_secret` accepts purpose `WHATSAPP`, the sender is resolved per outlet in one function (`senders.whatsapp_for(outlet)`, which today always returns the platform's), and `receipt_send.provider` is recorded. Building the screens for it waits for the first restaurant that asks. *To confirm with Meta or a solution partner: that a billing platform may send receipts for its restaurant customers from its own number under the WhatsApp Business terms.*

Cost: Meta has charged per delivered template message since 1 July 2025, at a rate set by the recipient's country code and the template's category. A receipt is a **utility** template (it follows a transaction the user made and carries no promotion). Reported India utility rate: about ₹0.115 a message plus GST (*third-party figures; to confirm on Meta's rate card*). At 200 receipts a day an outlet costs roughly ₹700 a month. Since 1 October 2026 utility templates are charged even inside an open customer-service window, so there is no free path; the design assumes every receipt is paid for.

**PDF as a document, not a link.** The template `bill_receipt_v1` (category utility, language `en`) has a document header carrying the bill PDF, and a body: "Your bill from {{1}}: {{2}} for {{3}}, dated {{4}}. Thank you for dining with us." The four variables are the trade name (newlines stripped, cut to 60 characters), the invoice number, the total and the date. Reasons: a PDF in the chat is what Indian diners expect from a restaurant; it still opens after phase 4's share link expires; and the bytes the guest holds are exactly the bytes stored. Sending is two calls: upload the PDF to the phone number's media endpoint, then send the template with the returned media ID. Nothing the requester typed appears in the message.

- **Opt-in.** Meta requires opt-in before a business messages a person, and that the person is told they are opting in to messages from that business. The ticked consent text is that opt-in; it names WhatsApp and DineBridge's number. It is recorded per send.
- **Numbers.** Indian mobiles only: ten digits starting 6–9, stored as `91XXXXXXXXXX`.
- **Status callbacks.** `GET /api/v1/hooks/whatsapp` answers Meta's verification challenge; `POST` verifies `X-Hub-Signature-256` (HMAC-SHA256 of the raw body with the app secret) and maps `sent`, `delivered`, `read` to `SENT`/`DELIVERED` (read is not stored) and `failed` to `FAILED` with our code. Callbacks can arrive out of order: a status never moves backwards (`DELIVERED` is not overwritten by `SENT`).
- **Inbound.** The number is send-only; its profile says "Automated bills. Replies are not read." An inbound message whose text is STOP (any case) suppresses the number and erases it from unsent and recent rows. Other inbound messages are dropped unread and unstored.
- **Template health.** A `template_category_update` or a rejected or paused template sets a platform flag; WhatsApp sends then fail fast with `TEMPLATE_UNAVAILABLE`, the prompt hides the WhatsApp field, and the operator is alerted. If Meta re-categorises the template as marketing, sending stops until it is fixed: a marketing rate and a marketing opt-in are not what guests agreed to.

Platform credentials (WhatsApp token, phone number ID, app secret, SES region and configuration set) are environment variables of `api` and `jobs`, not database rows: they belong to the deployment, not to a tenant.

### The send queue

A dedicated queue, **not** the event outbox. The outbox publishes signals in strict per-outlet order and stops an outlet's later events behind a failed one; a slow email provider must never delay the kitchen's screen. Receipts need no ordering and need per-message retry.

1. **Request** (guest or staff), in one transaction after the checks below: render nothing yet; seal the contact; insert `receipt_send` (`QUEUED`); `append_event('receipt.requested')`; `NOTIFY dinebridge_jobs`.
2. **Claim** (`jobs`): `SELECT … WHERE status = 'QUEUED' AND next_attempt_at <= now() ORDER BY created_at LIMIT 20 FOR UPDATE SKIP LOCKED`, set `SENDING` and `claimed_at`, commit. `SKIP LOCKED` is right here because order does not matter.
3. **Prepare**, outside a transaction: `BillDocument.render(bill, template='A4')`; SHA-256; store the bytes in private storage under `receipts/{tenant_id}/{bill_id}/{sha256}.pdf` unless that key exists (two channels of one bill share one object); check the suppression list.
4. **Send**, then record `SENT` with `provider_message_id`, `sent_at`, the document key and hash.
5. **On failure:** a retryable error (connection refused, 429, 5xx with an explicit error body) returns the row to `QUEUED` with `next_attempt_at` after 30 s, 2 min, 10 min, 1 h, 6 h; the sixth failure is `FAILED`. A permanent error (invalid address, number not on WhatsApp) is `FAILED` at once.
6. **Never twice.** If the outcome is unknown — the request was written to the socket and no response came, or the process died while a row was `SENDING` — the row becomes `UNCERTAIN` and is **not retried**. A later delivery callback can still resolve it to `DELIVERED`. Staff see "May not have arrived" and can resend once, deliberately. Sending at most once on doubt is the choice a guest's inbox prefers. Rows stuck in `SENDING` for five minutes are swept to `UNCERTAIN`.

**The exact bytes.** Phase 4 regenerates PDFs on demand and stores none. What a guest was sent is different: it is evidence of a delivery, and a regenerated bill may later carry a "CANCELLED" watermark or a credit note that the sent copy did not. So the bytes are stored once per distinct content, in **private** storage, with their hash on every send row. Today's storage classes are public by design (`LocalStorage` is served by Caddy at `/uploads/`; `S3Storage` reads through a public base URL), so `api/storage.py` gains `get_private_storage()`: on disk, a root `PRIVATE_MEDIA_ROOT` on a volume Caddy does not mount; on S3, a second bucket `S3_PRIVATE_BUCKET` with no public policy and objects written without the public cache header. It has `save`, `read`, `exists`, `delete` and deliberately no `url`. Staff download a sent copy through `GET /staff/receipts/{id}/document`. Stored copies are deleted 180 days after the last send that references them.

### Limits and abuse prevention

The feature sends a message to a contact its owner has not proved they control. The message cannot carry the requester's words, which removes most of the value to an abuser; the rest is volume, held down hard:

| Rule | Value | Enforced by |
|---|---|---|
| Only for a bill that is `PAID` | — | The request transaction |
| Guest requests only within 24 hours of `paid_at`, from an access of that table and visit | — | The route |
| Sends per bill per channel, including resends | 3 | Count under the bill row lock |
| Distinct recipients per bill per channel | 2 | Same |
| Same recipient, same bill, same channel | Returns the existing row; sends nothing | `recipient_hash` lookup |
| Receipts to one recipient across the whole platform | 3 per 24 hours (WhatsApp), 5 (email) | Definer function `recent_sends_to(channel, hash)` returning a count |
| Requests per guest access | 3 per 10 minutes | `RECEIPT_REQUEST` limit |
| Requests per client address | 20 per hour | `RECEIPT_REQUEST_IP` limit |
| Sends per outlet per day | `receipt_daily_cap` (300) | Count; the prompt then offers download only, and the owner is told |
| Staff resend | `TILL` roles; counts against the per-bill 3; 10 per staff user per hour | `RECEIPT_STAFF` limit |
| Suppressed recipient | Row created as `SUPPRESSED`, nothing sent, the requester sees "Sent" | Queue step 3 |

A suppressed or throttled recipient gets the same response as a successful request, so the route cannot be used to learn whether an address has complained or been messaged before. No ownership check (OTP) is added: it would double the messages and the cost for a harmless document.

## 8. Team links by email

Phase 1 returns `setup_url` and `reset_url` to the manager who asked, who then passes the link on by hand. With an email channel the link goes to the account's own address, which is its sign-in name.

- `POST /staff/outlets/{outlet_id}/team` and `POST /staff/memberships/{membership_id}/reset-link` create the token exactly as today (`create_credential_token`, which also voids earlier links), commit, and then send one email **synchronously** through the email channel with a 5-second timeout: subject "Set your DineBridge password" / "Reset your DineBridge password", the link, its lifetime (72 hours / 1 hour), who requested it (first name and restaurant) and "If you did not expect this, ignore it".
- The response no longer contains the link. It returns `{delivery: "SENT" | "FAILED", email_hint: "r•••@example.com"}`. On `FAILED` the manager presses **Send again**, which issues a new link (the old one is voided by the existing function).
- Synchronous, not queued: a queue row would have to hold the raw token, which today exists only in the response and as a hash in `staff_credential_token`. Sending in the request keeps it that way.
- `STAFF_LINK_DELIVERY=email|manual` (default `manual` when no email provider is configured, so local development and the demo stack behave as today and still return the URL). Production sets `email`; with it, no API response ever carries a credential link, which closes phase 1's limitation.
- **`staff_link_delivery`**: `id`, `tenant_id`, `user_id`, `purpose`, `provider_message_id`, `status CHECK IN ('SENT','DELIVERED','BOUNCED','FAILED')`, `created_at`, `created_by_id`. The team list shows "Link emailed 12:04 — delivered" or "— bounced: check the address". The SES callback updates it by message ID. It holds no token and no address.
- New limit `STAFF_LINK_EMAIL`: 5 per target account per hour and 30 per requesting user per hour, so the route cannot be used to flood a mailbox.
- Not changed: who may issue links, the token lifetimes, `/staff/password/setup`, and the rule that an account belongs to one restaurant. (That rule existed because the link went to whoever added the person; it can be revisited now, separately.)

## 9. Routes, roles and events

All paths have the `/api/v1` prefix. `MGR` is `OWNER`, `MANAGER`; `TILL` adds `CASHIER`; `ALL` is every staff role.

| Method | Path | Decorator | Entity | Roles | Limit |
|---|---|---|---|---|---|
| GET | `/staff/outlets/{outlet_id}/payment-settings` | staff | outlet | `TILL` | staff default |
| PATCH | `/staff/outlets/{outlet_id}/payment-settings` | staff | outlet | `OWNER` | `BILLING_CONFIG` (phase 4) |
| POST | `/staff/outlets/{outlet_id}/gateway-accounts` | staff | outlet | `OWNER` | `GATEWAY_CONFIG` 10/hour per user |
| PUT | `/staff/gateway-accounts/{gateway_account_id}/credentials` | staff | gateway_account | `OWNER` | `GATEWAY_CONFIG` |
| POST | `/staff/gateway-accounts/{gateway_account_id}/verify` | staff | gateway_account | `OWNER` | `GATEWAY_CONFIG` |
| POST | `/staff/gateway-accounts/{gateway_account_id}/webhook-secret` | staff | gateway_account | `OWNER` | `GATEWAY_CONFIG` |
| POST | `/staff/gateway-accounts/{gateway_account_id}/test-payment` | staff | gateway_account | `OWNER` | `GATEWAY_CONFIG` |
| POST | `/staff/gateway-accounts/{gateway_account_id}/disable` | staff | gateway_account | `OWNER` | `GATEWAY_CONFIG` |
| GET | `/staff/outlets/{outlet_id}/online-payments?date=&attention=` | staff | outlet | `TILL` | staff default |
| POST | `/staff/attempts/{attempt_id}/cancel` | staff | attempt | `TILL` | `BILL_WRITE` (phase 4) |
| POST | `/staff/attempts/{attempt_id}/recheck` | staff | attempt | `TILL` | `PAY_RECHECK` 30/minute per user |
| POST | `/staff/bills/{bill_id}/credit-note` (phase 4; accepts `via`) | staff | bill | `MGR` | `BILL_WRITE` |
| POST | `/staff/refund-requests/{refund_request_id}/replace-tender`, `/retry`, `/cancel` | staff | refund_request | `MGR` | `BILL_WRITE` |
| POST | `/staff/refunds/{refund_id}/settle` | staff | refund | `MGR` | `BILL_WRITE` |
| POST | `/staff/tips/{tip_id}/refund` | staff | tip | `MGR` | `BILL_WRITE` |
| GET | `/staff/outlets/{outlet_id}/my-tips?date=` | staff | outlet | `ALL` (own shares only) | staff default |
| POST | `/staff/bills/{bill_id}/receipts` | staff | bill | `TILL` | `RECEIPT_STAFF` |
| POST | `/staff/receipts/{receipt_id}/resend` | staff | receipt | `TILL` | `RECEIPT_STAFF` |
| DELETE | `/staff/receipts/{receipt_id}/contact` | staff | receipt | `TILL` | staff default |
| GET | `/staff/receipts/{receipt_id}/document` | staff | receipt | `TILL` | `BILL_PDF_STAFF` (phase 4) |
| GET | `/bill/pay` | guest, `allow_revoked_for=("GET",)` | — | guest of the table | guest default |
| POST | `/bill/pay/attempts` | guest | — | guest of the table | `PAY_ATTEMPT` 6 per 10 minutes per access; 20/hour per bill, counted in the view |
| GET | `/bill/pay/attempts/{attempt_id}` | guest, `allow_revoked_for=("GET",)` | — | the access that started it, or any access of that visit | guest default |
| POST | `/bill/pay/attempts/{attempt_id}/confirm`, `/cancel`, `/recheck` | guest, `allow_revoked_for=("POST",)` | — | the access that started it | `PAY_CONFIRM` 20/minute per access |
| GET | `/bill/receipts` | guest, `allow_revoked_for=("GET",)` | — | guest of the table | guest default |
| POST | `/bill/receipts` | guest, `allow_revoked_for=("POST",)` | — | guest of the table | `RECEIPT_REQUEST`, `RECEIPT_REQUEST_IP` |
| POST | `/hooks/pay/{hook_slug}` | public, `limit=None` | — | — | Section 11 |
| GET, POST | `/hooks/whatsapp` | public, `limit=None` | — | — | `HOOK_PLATFORM` 600/minute in total |
| POST | `/hooks/email/ses` | public, `limit=None` | — | — | `HOOK_PLATFORM` |
| GET, POST | `/receipts/forget/{token}` | public | — | — | `RECEIPT_FORGET` 30/minute per client address |
| POST | `/staff/outlets/{outlet_id}/team`, `/staff/memberships/{id}/reset-link` (changed) | staff | as today | as today | adds `STAFF_LINK_EMAIL` |
| GET | `/outlets/{outlet_id}/config` (existing) | public | — | — | adds `payments` (below) |

Notes:

- The two guest `POST` routes that accept a revoked access exist because the table closes the instant the bill is paid, which can be before the paying phone returns. They still require an unexpired access cookie of that table and visit generation, and act only on that visit's bill.
- The three hook routes are called by providers, which send no CSRF token, and `public_route` runs Django's CSRF check on every `POST`. `public_route` therefore gains `csrf_exempt=True`, set on exactly these three routes (each authenticates the caller by signature instead); a test asserts that no other route sets it. The forget page is served by the frontend and posts with the normal token.
- `GET /staff/visits/{id}/bill` (phase 4) adds `attempts`, `refund_requests` and `receipts` (masked hints only).
- The public config adds `payments: {online: bool, provider, mode, part_payment, receipts: {email, whatsapp}}`. Nothing about the account.

New error codes: `ONLINE_PAYMENTS_OFF`, `AMOUNT_NOT_AVAILABLE`, `TIP_NOT_ALLOWED`, `PAYMENT_IN_PROGRESS`, `ATTEMPT_CLOSED`, `GATEWAY_UNAVAILABLE` (503), `GATEWAY_NOT_VERIFIED`, `TEST_MODE_ACCOUNT`, `REFUND_REJECTED`, `REFUND_EXCEEDS_PAYMENT`, `RECEIPT_LIMIT`, `INVALID_RECIPIENT` (422); 409 unless stated.

### `resolve_entity`

`CREATE OR REPLACE`, restating every kind present after phase 4, plus: `gateway_account`, `attempt` (→ `payment_attempt`), `refund_request`, `refund` (→ `gateway_refund`), `receipt` (→ `receipt_send`), `tip` — each returning `tenant_id, outlet_id`. `LABELS` gains the six names.

New definer functions, each `SECURITY DEFINER`, owned by `dinebridge`, `SET search_path = public, pg_temp`, `REVOKE ALL … FROM PUBLIC`:

| Function | Returns | Executable by |
|---|---|---|
| `resolve_payment_hook(p_slug text)` | `tenant_id, outlet_id, gateway_account_id` of an account that is not `DISABLED` | `dinebridge_app` |
| `resolve_receipt_forget(p_hash bytea)` | `tenant_id, receipt_send_id` | `dinebridge_app` |
| `resolve_provider_message(p_provider text, p_message_id text)` | `tenant_id, kind ('RECEIPT' or 'STAFF_LINK'), id` | `dinebridge_app` |
| `contact_is_suppressed`, `suppress_contact`, `recent_sends_to` | Section 7 | `dinebridge_app` |
| `due_payment_attempts(n)`, `due_gateway_refunds(n)`, `due_receipt_sends(n)`, `due_contact_erasures(n)` | `tenant_id, id` pairs only | `dinebridge_jobs` only |

### Who can do what

| Action | Owner | Manager | Cashier | Waiter | Kitchen | Guest |
|---|---|---|---|---|---|---|
| Connect, replace, disable a gateway account; rotate the webhook secret; test payment | ✓ | — | — | — | — | — |
| Switch online payments on or off; tip presets; receipt channels | ✓ | read | read | — | — | — |
| Pay a bill online, add a tip | — | — | — | — | — | own table |
| See attempts and their status | ✓ | ✓ | ✓ | paid/unpaid only | — | own table's |
| Cancel an attempt, "Check again" | ✓ | ✓ | ✓ | — | — | own attempt |
| Credit note with a gateway refund; refund a tip; settle a failed refund | ✓ | ✓ | — | — | — | — |
| See own tips | ✓ | ✓ | ✓ | ✓ | ✓ | — |
| Ask for a receipt | — | — | — | — | — | own table, paid bill |
| Send or resend a receipt for a guest; erase a contact; open the sent copy | ✓ | ✓ | ✓ | — | — | — |

### Events

Appended last in each transaction. Payloads hold IDs, amounts and status codes; never a contact, a provider message or a name.

| Event type | Payload | Guest allow-list |
|---|---|---|
| `outlet.payment_settings_updated` | `{outlet_id}` | Reaches guests as `menu.changed` through the existing `outlet.` prefix, which makes the guest app refetch the public config |
| `payment.attempt_started` | `{bill_id, visit_id, attempt_id, amount_paise, tip_paise}` | Yes |
| `payment.attempt_updated` | `{bill_id, visit_id, attempt_id, status, failure_code}` | Yes |
| `payment.recorded` (phase 4) | unchanged | **Added**: a part payment changes what everyone at the table still owes |
| `payment.unapplied` | `{bill_id, attempt_id, captured_paise}` | No |
| `bill.paid`, `visit.closed`, `tip.recorded` (phase 4) | unchanged | As phase 4 |
| `refund.requested`, `refund.updated` | `{bill_id, refund_request_id, refund_id, status}` | No |
| `receipt.requested`, `receipt.updated` | `{bill_id, receipt_id, channel, status}` | No (the guest's access is revoked by then; the prompt polls `GET /bill/receipts` for a minute) |

All are written with `visit_id` except the outlet event and events of a `TEST` attempt (which appends none). Guest frames remain `{id, type}`.

### Audit

`gateway_account.created`, `.credentials_replaced`, `.verified`, `.webhook_secret_rotated`, `.disabled` (never a secret; before and after hold `public_key_id`, `mode`, `status`); `payment_settings.updated` (full before and after); `payment.attempt_cancelled`; `payment.captured_online`; `payment.unapplied`; `refund.requested`, `refund.tender_replaced`, `refund.settled`; `tip.refunded`; `receipt.sent_by_staff`, `receipt.resent`, `receipt.contact_erased` (the send ID and channel; never the contact); `team.link_emailed`. Gateway-driven rows have `actor_id` NULL and `reason = 'gateway:{provider}'`; guest-driven attempt creation writes a `domain_event` only, as `place_order` does.

## 10. The `jobs` service and its database role

The outbox worker stays exactly as it is: one loop, one advisory lock, strict order, no secrets. Calling payment and messaging providers from it would let a slow HTTP call delay every screen in every restaurant.

A new Compose service **`jobs`** (same image, `python manage.py run_jobs`, health file like the worker's) runs four loops: `reconcile_attempts` and `process_refunds` (every 15 s), `send_receipts` (on `NOTIFY dinebridge_jobs` and every 30 s), and `housekeeping` (hourly: contact erasure, stuck-row sweeps, retired secrets, old stored copies). One advisory lock per loop keeps a second instance on standby.

**Role `dinebridge_jobs`**, created `NOLOGIN` in the migration and enabled by `db/set_app_password.py`, as `dinebridge_worker` was:

```sql
GRANT dinebridge_app TO dinebridge_jobs;                      -- inherits the API role's privileges
GRANT EXECUTE ON FUNCTION due_payment_attempts(integer), due_gateway_refunds(integer),
                          due_receipt_sends(integer), due_contact_erasures(integer) TO dinebridge_jobs;
```

- The existing policies are not restricted to a role, so they apply to `dinebridge_jobs` as they do to the API: with no tenant set it sees nothing.
- The only thing it can do that the API cannot is call the four `due_*` functions, each of which returns `(tenant_id, id)` pairs and nothing else. For each pair the job sets that tenant's context, exactly as a request does, and then runs the same application code the API runs (`apply_capture`, the credit-note completion, the send). Row-level security therefore still separates tenants inside the job.
- The alternative, policies granted to the worker role on a dozen tables (as migration 013 did for two), would give a cross-tenant read of bills and payments to a long-running process. The definer functions give it a to-do list instead.
- Compose: `jobs` gets `JOBS_DB_USER`, `JOBS_DB_PASSWORD`, `SECRETS_KEYS`, `SECRETS_ACTIVE_VERSION`, `CONTACT_HASH_KEY`, the provider settings and the media settings. It gets no owner password and no `DJANGO_SECRET_KEY` beyond a dummy. `api` gains `SECRETS_KEYS`, `SECRETS_ACTIVE_VERSION`, `CONTACT_HASH_KEY` and the provider settings. `worker` gains nothing.
- `/readyz` gains `jobs` lag from a definer function `jobs_status()` (counts of due rows and the age of the oldest), with warn and fail thresholds like the outbox's.

## 11. Webhook endpoint security

`POST /api/v1/hooks/pay/{hook_slug}`:

1. **Before anything else**: reject a body over 256 KB (413) and a slug that does not match `^[A-Za-z0-9_-]{32}$`.
2. **Rate limits, both in the view.** `HOOK_BAD_SIGNATURE`: 30 per minute per client address, counted only for requests that fail step 4, checked first; this stops guessing without ever throttling Razorpay. `HOOK_ACCOUNT`: 600 per minute per slug. The default public limit (1,200 per minute per client address) is switched off for this route: every restaurant's webhooks arrive from the same few Razorpay addresses, and a per-address limit would throttle the provider itself.
3. **Tenant resolution.** `resolve_payment_hook(slug)` gives the tenant and account; the tenant context is set. The slug is random and carries no tenant, outlet or account identifier. For an unknown slug the code still computes one HMAC with a fixed dummy key, so the timing of "unknown slug" and "bad signature" matches.
4. **Signature.** `parse_webhook` over the raw bytes with the account's webhook secret (and the previous one inside its window), constant-time comparison.
5. **Responses reveal nothing.** Unknown slug, disabled account, missing or wrong signature: the same `400 {"error": "invalid"}`. A valid signature: `200 {}` whatever happened next — applied, duplicate, ignored, unknown order. A processing failure: `500 {"error": "retry"}` so that Razorpay retries; the event row is rolled back with the transaction so the retry is not mistaken for a duplicate.
6. **Replay.** The signature covers the body only; there is no signed timestamp (*to confirm*). Replays are made harmless instead of detected: the same body is a duplicate by hash, and any body runs through a state machine in which a capture can be applied once and nothing can undo it. A replayed `payment.failed` cannot fail a captured attempt; a replayed `payment.captured` finds the attempt `CAPTURED`.
7. **Time.** The handler makes no outbound call and runs one local transaction, so it answers well inside Razorpay's five seconds. Work that needs the gateway (capturing an authorised payment) is left to the job by setting `next_check_at = now()`.
8. **Optional network filter.** `PAY_HOOK_ALLOWED_CIDRS`, when set, makes Caddy refuse other sources for `/api/v1/hooks/pay/*`. It is defence in depth, off by default, and never the control relied on: published address lists change.

The WhatsApp and SES hooks follow the same pattern with their own verification (section 7) and one shared limit; they resolve the tenant per message through `resolve_provider_message`.

## 12. Frontend

- `frontend/src/guest/PaySheet.tsx`, `PayStatus.tsx`, `ReceiptPrompt.tsx`, and `FakeCheckout.tsx` (built only when `VITE_FAKE_GATEWAY=1`). `checkout.js` is injected on demand by a small loader with a 10-second timeout that falls back to the "not available" message.
- `frontend/src/staff/OnlinePayments.tsx` (settings, owner), additions to `VisitBill.tsx` (attempt line, refunds, receipts panel), `MyTips.tsx`, and the "Needs attention" filter on the bills list.
- Amounts use phase 4's `rupees(paise)`. The pay button, tip chips and checkbox meet the 44 px target at 360 × 640.
- The pay sheet keeps working when the stream is down: status comes from polling, as section 4 describes.

## Migration and rollout

| Migration | Content |
|---|---|
| `025_secrets_and_jobs_role` | `tenant_secret`; role `dinebridge_jobs` and its membership; `jobs_status()` |
| `026_gateway_accounts` | `gateway_account`, `outlet_payment_settings` with a row per existing outlet (`OFF`) and the outlet trigger; `resolve_payment_hook` |
| `027_payment_attempts` | `payment_attempt`, `gateway_event`, `refund_request`, `gateway_refund`; `payment.attempt_id`, `payment.gateway_refund_id`, the widened method `CHECK`, `received_by_id` and `tip.recorded_by_id` nullable; indexes; `due_payment_attempts`, `due_gateway_refunds`; checks P1–P6 added to `billing_integrity_report` |
| `028_receipts` | `receipt_send`, `contact_suppression`, `staff_link_delivery`; the suppression and resolver functions; `due_receipt_sends`, `due_contact_erasures` |
| `029_phase5_entities` | `resolve_entity` with the six new kinds |

Every new table with `tenant_id` gets `ENABLE ROW LEVEL SECURITY` and the `tenant_isolation` policy in its migration; `contact_suppression` gets row-level security with no policy. Explicit privileges for `dinebridge_app` (default privileges would otherwise grant full DML):

| Table | App role may |
|---|---|
| `tenant_secret` | `SELECT`, `INSERT`, `UPDATE (retired_at)` |
| `gateway_account` | `SELECT`, `INSERT`, `UPDATE`; no `DELETE` |
| `outlet_payment_settings` | `SELECT`, `INSERT`, `UPDATE`; no `DELETE` |
| `payment_attempt` | `SELECT`, `INSERT`, `UPDATE (status, provider_order_id, provider_payment_id, captured_paise, captured_method, failure_code, captured_at, closed_at, next_check_at, checks)`; a trigger refuses any change to a row that is `CAPTURED` or `UNAPPLIED` except `next_check_at` and `checks` |
| `gateway_event` | `SELECT`, `INSERT`; `reject_ledger_mutation()` on update and delete |
| `refund_request` | `SELECT`, `INSERT`, `UPDATE (status, plan, credit_note_id, completed_at)` |
| `gateway_refund` | `SELECT`, `INSERT`, `UPDATE (status, provider_refund_id, failure_code, settled_method, settled_note, settled_by_id, accepted_at, processed_at, next_check_at)` |
| `receipt_send` | `SELECT`, `INSERT`, `UPDATE` of the status, queue, provider, document and erasure columns; no `DELETE` |
| `contact_suppression` | nothing |
| `staff_link_delivery` | `SELECT`, `INSERT`, `UPDATE (status)` |

Rollout:

1. Deploy migrations, code and the `jobs` service with `EMAIL_CHANNEL=memory`, `WHATSAPP_CHANNEL=memory`, `STAFF_LINK_DELIVERY=manual`. Every outlet has `online_payments = 'OFF'`. Nothing changes for anyone.
2. Platform setup, once: generate `SECRETS_KEYS` and `CONTACT_HASH_KEY`; verify the sending domain and leave the SES sandbox; create the WhatsApp Business Account, register the number and submit `bill_receipt_v1`; point both providers' callbacks at the hook routes. Switch `EMAIL_CHANNEL=ses` first, then `STAFF_LINK_DELIVERY=email`, then `WHATSAPP_CHANNEL=whatsapp_cloud` when the template is approved. Each is independent; a channel that is off simply hides its field.
3. Deploy the Content-Security-Policy change in report-only mode against a test-mode checkout, then enforce it.
4. Per outlet (it must already be on phase 4's `DINEBRIDGE` billing): the owner connects test keys, runs the test payment, sees the three ticks; replaces them with live keys, runs the ₹1 live test and sees it refunded; switches on.
5. Pilot rule: for the first week of an outlet the "Needs attention" list is read daily by the platform operator as well.
6. Fallback: `online_payments = 'OFF'` hides the pay button at once (the public config changes and guests' apps refetch). Attempts in flight finish or are refunded by the job. `GATEWAY_KILL_SWITCH=1` on the deployment does the same for every outlet.

Code lives in `api/payments/` (`gateway.py`, `razorpay.py`, `fake.py`, `gateway_factory.py`, `attempts.py`, `refunds.py`, `hooks.py`, `views.py`), `api/receipts/` (`channels.py`, `ses.py`, `whatsapp.py`, `memory.py`, `senders.py`, `queue.py`, `views.py`), `api/secrets.py` and `api/jobs.py`. `api/billing/payments.py` changes only as the first table of this document says.

## Tests

Added to the pytest suite; no test calls a real provider.

| Suite | Checks |
|---|---|
| Secrets | Round trip; a ciphertext moved to another row, tenant or purpose fails; a wrong key version fails; rotation re-encrypts every row, is re-runnable and leaves `check_secrets` green; `SecretValue` cannot be printed, formatted or serialised; no API response in the whole route table contains a sealed value (a sentinel secret is planted and every staff GET is scanned); `.reveal(` appears only in the allow-listed files |
| Log redaction | Each new pattern, in a log line, in exception text and in a Sentry event |
| Razorpay adapter | Against recorded HTTP exchanges (`tests/fixtures/razorpay/http/*.json`): order creation fields, capture of an authorised payment, refund with `receipt`, error mapping. `verify_callback` against the documented formula with known vectors; a tampered order ID, payment ID or signature fails; comparison is constant-time (`hmac.compare_digest`) |
| Webhooks: recorded payloads | `tests/fixtures/razorpay/webhooks/*.json` (one per subscribed event; taken from Razorpay's sample payloads and marked `synthetic` until replaced by captures from a test account). Each body is signed in the test with a test secret, so signatures are real. Valid → 200 and the expected transition; a flipped byte → 400; wrong secret → 400; missing header → 400; the previous secret inside and outside its window; unknown slug and bad signature give byte-identical responses; oversized body → 413 |
| Attempt state machine | Every row of the state table and the case table of section 3, each driven three ways (webhook, browser confirm, job) |
| Exactly once | Real commits: the same capture delivered by webhook, confirm and job at once from three threads yields one `payment` row, one `tip` row, one `bill.paid`, one visit close. Fifty duplicate webhooks yield one. Property test (hypothesis): any interleaving and repetition of `{authorised, failed, captured, expiry, cash payment, cancel}` events leaves P1–P6 and phase 4's C9 true and never changes a `CAPTURED` attempt |
| Part payments | Two guests paying halves at once both succeed; a third amount that does not fit gets `AMOUNT_NOT_AVAILABLE`; cash recorded during an online attempt leads to `UNAPPLIED` and a refund; the paying tender closes the visit whichever it is |
| Refunds | Credit note with gateway and cash tenders; rejection leads to `NEEDS_ATTENTION` and tender replacement; a crash between the gateway call and transaction 2 (simulated) is completed by the job exactly once; tip-only refund; refund above the captured amount refused; `refund.failed` after acceptance and settlement by another method |
| Tips | Limits; presets rounding; service-charge variant; attribution equals phase 4's for the same visit; a tip never appears in any bill total or tax column |
| Receipts | Request needs a `PAID` bill, a ticked consent and a valid contact; every row of the limits table; a duplicate request sends nothing; suppressed and throttled requests are indistinguishable from accepted ones; retry schedule; an uncertain outcome is never retried; a resend counts against the cap; status callbacks out of order never move a status backwards; hard bounce, complaint and STOP suppress across tenants; erasure nulls the three contact columns and the forget link works once; stored bytes hash to `document_sha256` and equal what the fake channel received; the private storage has no `url` and is not reachable under `/uploads/` |
| Team links | With `email`, the response has no URL and the memory channel holds one message containing a working link; `FAILED` when the channel raises; the old link is void after "Send again"; limits |
| Isolation | The schema, row and route isolation suites pick up the new tables and staff routes; added: a guest cannot read or confirm another table's attempt, another visit's of the same table, or another tenant's; a hook slug of tenant A cannot affect an attempt of tenant B even with B's order ID in a correctly signed body (`UNKNOWN_ORDER`); `due_*` functions are not executable by `dinebridge_app` and return only IDs; `dinebridge_jobs` with no tenant set reads no row of any business table; `contact_suppression` is unreadable by the app role; an outlet cannot use another tenant's gateway account, nor another outlet's with a different GSTIN |
| Roles | Each row of "who can do what" |
| Jobs | Each loop with a frozen clock: schedules, backoff, advisory lock stand-by, sweeps |
| Playwright (`frontend/e2e`, fake gateway and memory channels) | Owner connects an account, runs the test payment and switches on. Guest pays in full with a tip: the bill shows paid, the cashier's screen updates without reload, the table frees. "Pay but never come back": the cashier's screen still updates. Declined then retried. Checkout closed. Two phones split a bill. Cash taken during an online attempt: the guest sees the refund message. Receipt prompt: the button is disabled until a contact and the tick are present; email and WhatsApp arrive in the memory channel with the PDF; the second request for the same contact sends nothing. Manager issues a credit note with a gateway refund. Team member added: the link arrives in the memory mailbox and sets a password. All on a 390 × 844 viewport, plus the staff flows on desktop |

## Done when

- An owner pastes test keys, sees "Connected — test mode", completes the ₹1 test payment with three ticks, replaces the keys with live ones and switches the outlet on; no API response, log line or Sentry event in that session contains the key secret or the webhook secret (asserted by the sentinel test, and checked by hand once against a real Razorpay test account).
- A guest at a table with an issued bill of ₹2,577.00 pays it with a ₹100 tip on the fake gateway; the bill is `PAID`, the visit `CLOSED`, one `payment` of 257700 and one `tip` of 10000 exist, the cashier's screen changed without a reload, and the waiter who served sees the tip.
- The same payment delivered as a webhook five times, a browser confirm and a job poll produces exactly one payment row.
- A payment captured after its bill was settled in cash is `UNAPPLIED`, a refund is requested from the gateway within 15 seconds, and no billing row changed.
- With the browser closed immediately after paying, the bill is paid within 60 seconds with webhooks on and within 90 seconds with webhooks off.
- A guest ticks the box, enters an email and a number, and one email and one WhatsApp message with the same PDF reach the test channels; asking again sends nothing; 30 days later (clock moved) the contact columns are NULL.
- A hard bounce at one restaurant stops a receipt to the same address at another.
- A new team member receives their setup link by email and the API response that created them contains no link.
- `check_billing_integrity` (C1–C11, S1–S4, P1–P6) exits zero in CI after the whole suite, and `check_secrets` exits zero.
- On real devices with a Razorpay test account: UPI Intent completes on Android Chrome; the behaviour on iPhone Safari and in two in-app browsers is recorded and the fallback text shown where Intent does not work.
- The outbox worker's container has no `SECRETS_KEYS` and its role can execute none of the `due_*` functions.

## 13. Compliance notes and sources

Checked on **2026-11-29** by web search and page fetch. This section is not legal advice. Items in the second table are open facts with the default the design uses until they are answered.

### Verified

| Point | What the design relies on | Source |
|---|---|---|
| Razorpay order | `amount` in the currency subunit; `receipt` optional, at most 40 characters; `notes` up to 15 pairs; `partial_payment` defaults to false. Order states `created` → `attempted` → `paid`; an order stays `paid` after a refund | razorpay.com/docs/payments/payment-gateway/web-integration/standard/integration-steps/ |
| Checkout | Script `https://checkout.razorpay.com/v1/checkout.js`; options `key`, `order_id`, `handler`, `modal.ondismiss`; success returns `razorpay_payment_id`, `razorpay_order_id`, `razorpay_signature`; `callback_url` bypasses `handler`; `open()` must follow a user action | Same page |
| Payment signature | `generated_signature = hmac_sha256(order_id + "|" + razorpay_payment_id, secret)` with the key secret, using the order ID stored on the server, not the one returned by Checkout | Same page |
| Payment states and capture | `created`, `authorized`, `captured`, `failed`; capture can be automatic (dashboard setting) or by the capture API; an authorised payment not captured is auto-refunded (the refund API page says within 3 days) | Same page; razorpay.com/docs/api/refunds/ |
| Webhook signature | Header `X-Razorpay-Signature`; HMAC-SHA256 with the webhook secret over the raw body ("Do not parse or cast the webhook request body"); after a secret change, retried older events are signed with the old secret | razorpay.com/docs/webhooks/validate-test/ |
| Webhook duplicates and order | `x-razorpay-event-id` is unique per event; the same event may be delivered more than once; the order of events "may not be followed at all times" | Same page |
| Webhook delivery | A 2xx response is required within 5 seconds; failures are retried with exponential backoff for 24 hours; a webhook that keeps failing for 24 hours is disabled and must be re-enabled in the dashboard; separate URLs for live and test mode; ports 80 and 443 only | razorpay.com/docs/webhooks/best-practices/ (via search excerpt); razorpay.com/docs/webhooks/ |
| Checking status without a webhook | Razorpay recommends a fetch call when a webhook has not arrived in time | razorpay.com/docs/webhooks/ |
| Refunds | `POST /v1/payments/:id/refund`; `amount` optional (full when omitted), minimum ₹1.00; `speed: normal` takes 5–7 working days; `receipt` is unique per payment and "treated as an idempotency key"; statuses `pending`, `processed`, `failed`; refunds are paid from the merchant's Razorpay balance and fail when it is insufficient; payments older than six months cannot be refunded normally; only `captured` payments can be refunded | razorpay.com/docs/api/refunds/create-normal/; razorpay.com/docs/api/refunds/ |
| UPI Collect | "NPCI is sunsetting UPI Collect across all devices and operating systems effective 28 February 2026"; Standard Checkout offers UPI Intent on mobile and mobile web and dynamic QR on desktop | razorpay.com/docs/payments/payment-methods/upi/faqs |
| Route | Route splits incoming funds from the platform's account to linked accounts, with linked-account settlement on its own schedule. It is the model in which the platform's account receives the money, which is why it is not used | razorpay.com/docs/payments/route/ (via search excerpt) |
| RBI payment aggregators | The Reserve Bank of India (Regulation of Payment Aggregators) Directions, 2025 were issued on 15 September 2025 and took effect at once; an aggregator must hold customer funds in an escrow account with a scheduled commercial bank, separate from its own funds; non-bank aggregators needed to apply for authorisation by 31 December 2025. The RBI page shows the direction as updated on 11 November 2026 | rbi.org.in Master Direction page (ID 12896, via search); RBI press release; Cyril Amarchand Mangaldas client alert, October 2025 |
| Design consequence | DineBridge never receives, holds or settles guest money: the gateway order is created with the restaurant's keys, the payer pays the restaurant's Razorpay account, and Razorpay (the authorised aggregator) settles to the restaurant's bank. DineBridge therefore does not perform the collect-and-settle activity the directions regulate | Reasoned from the above; see the first item of the next table |
| DPDP commencement | The DPDP Rules, 2025 were notified on 13–14 November 2025 in three tranches: Board provisions at once; consent-manager registration on 14 November 2026; the substantive duties (notice, consent, security safeguards, breach reporting, data-principal rights) on **14 May 2027** | AZB & Partners and Shardul Amarchand Mangaldas updates, November 2025; PIB release |
| DPDP consent and erasure | Consent must be free, specific, informed and unambiguous with a clear affirmative action; notice of the data and purpose comes with or before the request; withdrawing must be as easy as giving; data is erased when the purpose is served or consent is withdrawn unless a law requires keeping it | Secondary summaries of sections 5, 6 and 8 of the Act (DSCI notice guide; KPMG; law-firm notes). The enacted text was not read directly |
| WhatsApp pricing model | Per delivered message since 1 July 2025; categories marketing, utility, authentication (templates) and service; the rate depends on the recipient's country code; utility templates inside an open customer-service window were free until 1 October 2026 and are charged since; volume tiers apply to utility and authentication | developers.facebook.com/documentation/business-messaging/whatsapp/pricing |
| WhatsApp template categories | A utility template follows a user action or request, has no promotional intent, and is specific to the user (order confirmations and refund notices are the documented examples); Meta may re-categorise a utility template as marketing with one day's notice and sends a `template_category_update` webhook | developers.facebook.com/documentation/business-messaging/whatsapp/templates/template-categorization |
| WhatsApp opt-in | A business must obtain opt-in before messaging a person and must make clear that the person is opting in to messages from the business; a website form is an accepted method; opt-out requests must be honoured | developers.facebook.com/documentation/business-messaging/whatsapp/getting-opt-in (via search excerpt) |
| WhatsApp statuses and media | Status webhooks carry `sent`, `delivered`, `read`, `failed`, with errors in `statuses[].errors`, and are not guaranteed to arrive in order; a PDF may be up to 100 MB as media; an uploaded media ID lasts 30 days | Meta status-webhook and media references (via search excerpt) |
| SES events | Bounce, complaint and delivery events are published to SNS through a configuration set; the account-level suppression list stops later sends to addresses that hard-bounced or complained | docs.aws.amazon.com/ses/latest/dg (event publishing; suppression list) |

### To confirm

| # | Open fact | Default in this design |
|---|---|---|
| 1 | With counsel: that a software provider whose restaurants each contract directly with an authorised payment aggregator, and which never touches the funds, needs no authorisation under the 2025 Directions; and the current text after the November 2026 update | Proceed; the platform holds no merchant account of its own |
| 2 | PCI DSS: the self-assessment type for a merchant using Razorpay Standard Checkout. Razorpay's material says the flow keeps raw card details off the merchant backend and that SAQ A eligibility is conditional and must be confirmed with the acquirer. The merchant is the restaurant; DineBridge serves the page that loads the checkout script and so can affect its security | Treated as SAQ A for the restaurant, **to confirm** with Razorpay or the acquirer; DineBridge keeps the paying page free of other third-party scripts under a strict Content-Security-Policy and never receives a card field |
| 3 | UPI Intent from iPhone Safari and from in-app browsers; which apps open | Fallback text and "pay at the counter"; recorded in device tests before the pilot |
| 4 | Whether Razorpay returns or lets us find an existing order by `receipt`; whether an order expires by itself; how late a payment can be authorised on an order; whether the webhook carries any signed timestamp; the hosts Checkout needs in a Content-Security-Policy; that the `rzp_test_`/`rzp_live_` prefixes are stable; replay window (the FAQ says 15 days, another page 7) | As written in sections 2–4 and 11; none changes the state machine |
| 5 | Meta: India utility rate (reported about ₹0.115 plus GST), document-header size limit for templates (reports differ between 10 MB and 100 MB; a bill PDF is under 200 KB), and whether one platform number may send receipts for many restaurants | Platform number; cost budgeted at ₹0.15 a message |
| 6 | AWS: SES price per message in the chosen region, sandbox-exit lead time, and the bounce and complaint rates that trigger review (commonly quoted as 5% and 0.1%) | Alert at those rates |
| 7 | With counsel: who is the data fiduciary for the receipt contact; whether the reported one-year minimum retention in the DPDP Rules applies to it; whether a ticked box plus button meets "clear affirmative action"; the wording of the notice and the grievance contact | Restaurant as fiduciary, DineBridge as processor; 30 days; the text of section 7 |
| 8 | With a chartered accountant (phase 4, item 5, restated): a voluntary tip collected by card or UPI together with the bill and passed to staff is outside the value of supply | Yes; never taxed, never on the invoice |

## Dependencies on, and conflicts with, the phase 4 design

| Phase 4 text | This design | Action |
|---|---|---|
| Section 6 seam: attempt statuses `CREATED`/`SUCCEEDED`/`FAILED`/`EXPIRED` | Six statuses with `PENDING`, `CAPTURED`, `UNAPPLIED` | Supersedes; no phase 4 table is affected |
| Section 6 seam: `PaymentGateway` with `create_attempt`, `parse_webhook`, `refund` | Seven methods, instance bound to an account | Supersedes |
| Section 6: methods `CARD_ONLINE`, `UPI_ONLINE` | Adds `OTHER_ONLINE` | One more value in the widened `CHECK` |
| Section 6: `received_by_id` nullable from phase 5 | Also `tip.recorded_by_id`, and `PaymentService.record(actor=None)` must write audit rows with a NULL actor | Phase 4's implementation should not assume an actor in `record` |
| Section 4 void preconditions | Adds "no attempt in `CREATED` or `PENDING`" | One check added in phase 5's migration and code |
| Section 5 "Refunds: only under a full credit note" and open question 7 ("partial credit notes arrive with gateway refunds in phase 5") | Partial credit notes are **not** delivered; gateway refunds serve full credit notes, tips and unapplied captures | **Conflict to settle with the owner** (open question 4) |
| Section 6 "On a `PAID` bill a reversal is accepted only together with its replacement" | Not usable for a refund row; a failed gateway refund is settled by annotation on `gateway_refund` | Phase 6 reads `settled_method` |
| Section 7 "stores the exact bytes … through the same storage, under a private prefix" | A separate private root or bucket, because the existing storage is public | Phase 2's storage module gains `get_private_storage()` |
| Section 8: `payment.recorded` not on the guest list | Added to it | Guest frames stay `{id, type}` |
| Open question 3 (waiters taking payment) | Still no: any phone at the table can pay online; cash stays with the till | None |

## Open questions for the product owner

Work proceeds on the recommended default for each.

| # | Question | Recommended default |
|---|---|---|
| 1 | Should several guests be able to split a bill by amount from their own phones | Yes, on by default (`allow_part_payment`); per-dish splitting stays out |
| 2 | Tip presets and default | "No tip" selected; 5%, 7.5% and 10% shown as rupee amounts; the owner can change them |
| 3 | When a bill is refunded, is the online tip returned too | No, unless the manager ticks it |
| 4 | Is a full credit note enough for refunds after online payment, or is refunding a single dish needed now | Full only. Refunding one dish is separate billing work that changes phase 4's ledger |
| 5 | WhatsApp sender: DineBridge's number for all restaurants, or each restaurant's own | DineBridge's number; the platform pays Meta and recovers it in the subscription |
| 6 | Who pays for WhatsApp receipts, and is there a monthly cap per outlet | Included up to 300 a day per outlet; revisit with real volumes |
| 7 | How long is a guest's email or number kept | 30 days, then erased (subject to counsel, item 7 above) |
| 8 | May a cashier send a receipt for a guest who dictates their contact at the till | Yes, with "the guest asked for this" recorded |
| 9 | Should staff be able to reset a forgotten password themselves by email | Not in this phase; a manager issues the link, which now arrives by email |
| 10 | Should methods other than cards and UPI (net banking, wallets) be offered | No; only cards and UPI are shown, others are credited if the restaurant's account allows them |
| 11 | May an outlet go live without a working webhook | Yes, with a visible warning; payments are confirmed by polling within about a minute |
| 12 | Should the guest choose which staff member a tip is for | No; it follows who served, shown by first name |
