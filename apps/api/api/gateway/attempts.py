"""Reservations, verified capture and reconciliation for issued bills."""
from contextlib import contextmanager
import logging

from django.db import transaction
from django.utils import timezone

from api.billing import payments, service
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.gateway import accounts, merchant_tests, refunds
from api.gateway.provider import GatewayError
from api.services import _check_key, audit, emit

log = logging.getLogger(__name__)
TERMINAL = {"CAPTURED", "UNAPPLIED"}
METHODS = {"card": "CARD_ONLINE", "upi": "UPI_ONLINE"}
PUBLIC = ("id", "status", "amount_paise", "tip_paise", "provider_order_id", "currency", "expires_at", "failure_code")


def _available(bill):
    # What another checkout holds, and what a guest says they have paid by UPI.
    reserved = one("""SELECT (coalesce((SELECT sum(amount_paise) FROM payment_attempt WHERE bill_id = %s
                                          AND status IN ('CREATED','PENDING') AND expires_at > now()), 0)
                             + coalesce((SELECT sum(amount_paise) FROM upi_claim WHERE bill_id = %s
                                         AND received IS NULL), 0))::bigint AS amount""",
                   [bill["id"], bill["id"]])["amount"]
    due = max(0, bill["total_paise"] - service.paid_paise(bill["id"])) if bill["status"] == "ISSUED" else 0
    return due, max(0, due - reserved)


def _bill(access):
    visible = service.guest_bill_in_force(access)
    return one("SELECT * FROM bill WHERE id = %s", [visible["id"]]) if visible else None


def snapshot(access):
    config = accounts.checkout_settings(access["outlet_id"])
    bill = _bill(access) if config else None
    if not bill or bill["status"] != "ISSUED" or access["revoked_at"]:
        return {"enabled": False}
    due, available = _available(bill)
    current = one("""SELECT * FROM payment_attempt WHERE bill_id = %s AND browser_access_id = %s
                     AND status IN ('CREATED','PENDING') AND expires_at > now() ORDER BY created_at DESC LIMIT 1""",
                  [bill["id"], access["id"]])
    return {"enabled": True, "bill_id": bill["id"], "due_paise": due, "available_paise": available,
            "allow_part_payment": config["allow_part_payment"], "tip_presets_bp": config["tip_presets_bp"],
            "tip_max_paise": config["tip_max_paise"], "tip_enabled": bool(config["tip_enabled"] and service.served_by(bill["visit_id"])),
            "attempt": view(current, access) if current else None}


def get(attempt_id):
    row = one("SELECT * FROM payment_attempt WHERE id = %s", [attempt_id])
    if not row:
        raise DomainError("ATTEMPT_NOT_FOUND", "Payment attempt not found.", 404)
    return row


def guest_attempt(access, attempt_id, *, write=False):
    # Use the bill's original visit so a phone may recover the result after settlement.
    row = one("""SELECT a.* FROM payment_attempt a JOIN bill b ON b.id = a.bill_id
                 JOIN dining_visit v ON v.id = b.visit_id
                 WHERE a.id = %s AND a.outlet_id = %s AND
                    (a.browser_access_id = %s OR (NOT %s AND v.table_id = %s AND v.visit_number = %s))""",
              [attempt_id, access["outlet_id"], access["id"], write, access["table_id"], access["expected_visit_number"]])
    if not row:
        raise DomainError("ATTEMPT_NOT_FOUND", "Payment attempt not found.", 404)
    return row


def view(row, access):
    data = {field: row[field] for field in PUBLIC}
    data["key_id"] = None
    if row["status"] in {"CREATED", "PENDING"} and row["expires_at"] <= timezone.now():
        data["status"] = "EXPIRED"
    if row["browser_access_id"] == access["id"] and data["status"] == "PENDING" and row["provider_order_id"]:
        data["key_id"] = one("SELECT public_key_id FROM gateway_account WHERE id = %s",
                             [row["gateway_account_id"]])["public_key_id"]
    else:
        data["provider_order_id"] = None
    return data


@contextmanager
def _locked_bill(bill_id):
    with transaction.atomic():
        previous = one("SELECT current_setting('app.online_bill_id', true) AS value")["value"]
        execute("SELECT set_config('app.online_bill_id', %s, true)", [str(bill_id)])
        yield payments._locked_bill(bill_id)
        execute("SELECT set_config('app.online_bill_id', %s, true)", [previous or ""])


def reserve(access, amount, tip, key):
    _check_key(key)
    initial = _bill(access)
    if not initial or not accounts.checkout_settings(access["outlet_id"]):
        raise DomainError("ONLINE_PAYMENTS_OFF", "Online payment is unavailable for this bill.", 409)
    with _locked_bill(initial["id"]) as (_, _, visit, bill):
        if visit["table_id"] != access["table_id"] or visit["visit_number"] != access["expected_visit_number"]:
            raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
        config = accounts.checkout_settings(bill["outlet_id"])
        if not config:
            raise DomainError("ONLINE_PAYMENTS_OFF", "Online payment is unavailable for this bill.", 409)
        prior = one("SELECT * FROM payment_attempt WHERE outlet_id = %s AND idempotency_key = %s",
                    [bill["outlet_id"], key])
        if prior:
            if (prior["bill_id"], prior["browser_access_id"], prior["amount_paise"], prior["tip_paise"]) != (
                    bill["id"], access["id"], amount, tip):
                raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to another payment.", 409)
            return prior, False
        if bill["status"] != "ISSUED" or visit["status"] != "CHECKOUT":
            raise DomainError("BILL_NOT_ISSUED", "This bill is no longer open for payment.", 409)
        due, available = _available(bill)
        if amount > available or (not config["allow_part_payment"] and amount != due):
            raise DomainError("AMOUNT_NOT_AVAILABLE", "Choose an amount currently available on this bill.", 409,
                              {"available_paise": available})
        if tip and (not config["tip_enabled"] or tip > config["tip_max_paise"] or not service.served_by(visit["id"])):
            raise DomainError("TIP_NOT_ALLOWED", "That tip is unavailable for this bill.", 422)
        if one("""SELECT count(*) AS n FROM payment_attempt WHERE bill_id = %s
                   AND created_at >= now() - interval '1 hour'""", [bill["id"]])["n"] >= 20:
            raise DomainError("RATE_LIMITED", "Too many payment attempts for this bill.", 429)
        saved = one("""INSERT INTO payment_attempt(tenant_id, outlet_id, bill_id, gateway_account_id,
                       browser_access_id, amount_paise, tip_paise, idempotency_key, next_check_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,now() + interval '15 seconds')
                       ON CONFLICT (outlet_id, idempotency_key) DO NOTHING RETURNING *""",
                    [bill["tenant_id"], bill["outlet_id"], bill["id"], config["gateway_account_id"], access["id"], amount, tip, key])
        if not saved:
            raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to another payment.", 409)
        emit(saved["tenant_id"], saved["outlet_id"], [_event(saved, "payment.attempt_created")], bill["visit_id"])
        return saved, True


def _event(attempt, kind):
    return kind, {"attempt_id": str(attempt["id"]), "bill_id": str(attempt["bill_id"]),
                  "amount_paise": attempt["amount_paise"], "status": attempt["status"]}


def _order_args(attempt):
    return {"receipt": attempt["id"].hex, "amount_paise": attempt["amount_paise"] + attempt["tip_paise"]}


def _attach_order(attempt_id, order):
    execute("""UPDATE payment_attempt SET provider_order_id = %s,
               status = CASE WHEN status = 'CREATED' AND expires_at > now() THEN 'PENDING' ELSE status END,
               failure_code = CASE WHEN status IN ('CREATED','PENDING') THEN NULL ELSE failure_code END
               WHERE id = %s AND (provider_order_id IS NULL OR provider_order_id = %s)""",
            [order.provider_order_id, attempt_id, order.provider_order_id])


def create_order(attempt):
    if attempt["status"] != "CREATED" or attempt["provider_order_id"]:
        return attempt
    claimed = one("""UPDATE payment_attempt SET order_started_at = now() WHERE id = %s
                     AND order_started_at IS NULL AND status = 'CREATED' AND expires_at > now() RETURNING *""",
                  [attempt["id"]])
    if not claimed:
        return get(attempt["id"])
    try:
        with accounts.gateway(claimed["gateway_account_id"]) as gateway:
            order = gateway.create_order(**_order_args(claimed), notes={"dinebridge_attempt": str(claimed["id"])})
    except GatewayError:
        # The provider may have accepted the POST. Recovery only looks up the immutable receipt.
        execute("""UPDATE payment_attempt SET failure_code = 'GATEWAY_UNAVAILABLE'
                   WHERE id = %s AND status = 'CREATED'""", [claimed["id"]])
        return get(claimed["id"])
    _attach_order(claimed["id"], order)
    return get(claimed["id"])


def apply_capture(attempt_id, captured, *, from_webhook=False):
    if captured.status != "CAPTURED":
        return
    initial = get(attempt_id)
    if initial["purpose"] == "TEST":
        return merchant_tests.apply_capture(attempt_id, captured, from_webhook=from_webhook)
    with _locked_bill(initial["bill_id"]) as (_, _, visit, bill):
        attempt = one("SELECT * FROM payment_attempt WHERE id = %s FOR UPDATE", [attempt_id])
        if attempt["provider_order_id"] != captured.provider_order_id:
            raise GatewayError("ORDER_MISMATCH")
        if attempt["status"] in TERMINAL:
            if attempt["provider_payment_id"] != captured.provider_payment_id:
                refunds.enqueue_unapplied(attempt, captured)
            return
        failure = None
        if captured.currency != "INR" or captured.amount_paise != attempt["amount_paise"] + attempt["tip_paise"]:
            failure = "CAPTURE_MISMATCH"
            log.error("Online capture differed from its order", extra={"attempt_id": str(attempt_id)})
        elif bill["status"] != "ISSUED" or attempt["amount_paise"] > bill["total_paise"] - service.paid_paise(bill["id"]):
            failure = "BILL_NOT_PAYABLE"
        elif attempt["tip_paise"] and not service.served_by(bill["visit_id"]):
            failure = "TIP_NOT_ALLOWED"
        method = METHODS.get(captured.method, "OTHER_ONLINE")
        status = "UNAPPLIED" if failure else "CAPTURED"
        attempt = one("""UPDATE payment_attempt SET status = %s, failure_code = %s, provider_payment_id = %s,
                         captured_paise = %s, captured_method = %s, captured_at = now(), next_check_at = NULL
                         WHERE id = %s RETURNING *""",
                      [status, failure, captured.provider_payment_id, captured.amount_paise, method, attempt_id])
        if failure:
            refunds.enqueue_unapplied(attempt, captured)
        else:
            payments.PaymentService.record(bill["id"], [{"method": method, "amount_paise": attempt["amount_paise"],
                                                         "reference": captured.provider_payment_id}],
                                           {"amount_paise": attempt["tip_paise"]} if attempt["tip_paise"] else None,
                                           None, f"gw:{attempt_id}", attempt_id=attempt_id)
        kind = "payment.unapplied" if failure else "payment.captured_online"
        audit(attempt["tenant_id"], attempt["outlet_id"], None, kind, "bill", bill["id"],
              reason="gateway:razorpay", after={"attempt_id": str(attempt_id), "code": failure,
                                               "amount_paise": captured.amount_paise})
        emit(attempt["tenant_id"], attempt["outlet_id"], [_event(attempt, kind)], visit["id"])


def _reconcile(attempt, gateway, *, allow_create=True):
    if attempt["status"] in TERMINAL:
        return attempt, False
    if not attempt["provider_order_id"]:
        if not attempt["order_started_at"]:
            return (create_order(attempt), False) if allow_create else (attempt, True)
        found = gateway.lookup_order(**_order_args(attempt))
        if not found:
            return attempt, True
        _attach_order(attempt["id"], found)
        attempt = get(attempt["id"])
    states = gateway.fetch_order_payments(attempt["provider_order_id"])
    for state in states:
        if state.status == "CAPTURED":
            apply_capture(attempt["id"], state)
    return get(attempt["id"]), not any(state.status == "AUTHORISED" for state in states)


def recheck(attempt):
    if attempt["status"] in TERMINAL:
        return attempt
    with accounts.gateway(attempt["gateway_account_id"]) as gateway:
        return _reconcile(attempt, gateway)[0]


def confirm(attempt, order_id, payment_id, signature):
    with accounts.gateway(attempt["gateway_account_id"]) as gateway:
        if attempt["provider_order_id"] != order_id or not gateway.verify_callback(
                provider_order_id=order_id, provider_payment_id=payment_id, signature=signature):
            raise DomainError("INVALID_SIGNATURE", "The payment confirmation could not be verified.", 400)
        if attempt["purpose"] == "TEST":
            merchant_tests.note_browser_confirmation(attempt)
            attempt = get(attempt["id"])
        return _reconcile(attempt, gateway)[0]


def cancel(attempt, *, staff=False):
    if attempt["status"] not in ("CREATED", "PENDING"):
        return attempt
    with accounts.gateway(attempt["gateway_account_id"]) as gateway:
        current, can_cancel = _reconcile(attempt, gateway, allow_create=False)
    if not can_cancel:
        return current
    current = one("""UPDATE payment_attempt SET status = 'FAILED', failure_code = %s
                     WHERE id = %s AND status IN ('CREATED','PENDING') RETURNING *""",
                  ["CANCELLED_BY_STAFF" if staff else "CANCELLED_BY_GUEST", attempt["id"]])
    return current or get(attempt["id"])


def receive_event(account, event):
    with transaction.atomic():
        fresh = one("""INSERT INTO gateway_event(tenant_id, outlet_id, gateway_account_id, body_sha256, kind)
                       VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING 1 AS inserted""",
                    [account["tenant_id"], account["outlet_id"], account["gateway_account_id"], event.body_sha256, event.kind])
        if not fresh:
            return
        if event.refund:
            refunds.apply_provider_refund(account["gateway_account_id"], event.refund)
            return
        if not event.payment:
            return
        attempt = one("""SELECT id FROM payment_attempt WHERE gateway_account_id = %s AND provider_order_id = %s""",
                      [account["gateway_account_id"], event.payment.provider_order_id])
        if not attempt:
            return
        if event.kind == "PAYMENT_CAPTURED":
            apply_capture(attempt["id"], event.payment, from_webhook=True)
        elif event.kind == "PAYMENT_FAILED":
            execute("""UPDATE payment_attempt SET failure_code = 'DECLINED'
                       WHERE id = %s AND status = 'PENDING'""", [attempt["id"]])


def run_due(attempt_id):
    leased = one("""UPDATE payment_attempt SET
                     status = CASE WHEN status IN ('CREATED','PENDING') AND expires_at <= now() THEN 'EXPIRED' ELSE status END,
                     next_check_at = CASE WHEN created_at < now() - interval '7 days' THEN NULL
                         WHEN expires_at < now() - interval '1 day' THEN now() + interval '6 hours'
                         WHEN expires_at <= now() THEN now() + interval '15 minutes'
                         ELSE now() + interval '30 seconds' END
                     WHERE id = %s AND next_check_at <= now() RETURNING *""", [attempt_id])
    if leased:
        return recheck(leased)
    return None


def staff_history(outlet_id, *, page=1, search="", day=None, refund=""):
    return all_rows("""SELECT a.id, a.bill_id, b.invoice_number, a.status, a.amount_paise, a.tip_paise,
                              a.created_at, a.expires_at, a.failure_code, a.provider_payment_id,
                              latest.status AS refund_status, latest.request_status, latest.refund_request_id,
                              latest.failure_code AS refund_error, latest.kind, latest.cleared
                       FROM payment_attempt a JOIN bill b ON b.id = a.bill_id
                       LEFT JOIN LATERAL (
                         SELECT g.status, g.failure_code, g.refund_request_id, q.status AS request_status, q.kind,
                                NOT EXISTS (SELECT 1 FROM gateway_refund other WHERE other.refund_request_id = q.id
                                            AND other.status <> 'PROCESSED') AS cleared
                         FROM gateway_refund g JOIN refund_request q ON q.id = g.refund_request_id
                         WHERE g.attempt_id = a.id
                         ORDER BY (q.status = 'NEEDS_ATTENTION') DESC, (q.status = 'OPEN') DESC, g.created_at DESC, g.id
                         LIMIT 1
                       ) latest ON true
                       WHERE a.outlet_id = %s AND (%s::date IS NULL OR b.business_date = %s)
                         AND (%s = '' OR latest.request_status = %s)
                         AND strpos(lower(concat_ws(' ', b.invoice_number, a.provider_payment_id, a.provider_order_id)),
                                    lower(%s)) > 0
                       ORDER BY a.created_at DESC, a.id LIMIT 51 OFFSET %s""",
                    [outlet_id, day, day, refund, refund, search, (page - 1) * 50])
