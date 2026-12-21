"""Durable returns to the original payment method."""
from django.db import transaction

from api.billing import payments
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.gateway import accounts
from api.gateway.provider import GatewayError
from api.services import _check_key, audit, emit
from psycopg.types.json import Jsonb


def due(worker_connection, batch_size=50):
    return worker_connection.execute("SELECT tenant_id, refund_id FROM due_gateway_refunds(%s)", [batch_size]).fetchall()


def _insert(request_id, attempt, payment_id, amount, *, automatic):
    return one("""INSERT INTO gateway_refund(tenant_id, outlet_id, refund_request_id, attempt_id, gateway_account_id,
                    automatic, provider_payment_id, amount_paise) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
               [attempt["tenant_id"], attempt["outlet_id"], request_id, attempt["id"], attempt["gateway_account_id"],
                automatic, payment_id, amount])["id"]


def _enqueue_automatic(attempt, captured, kind, reason):
    key = f"return:{attempt['gateway_account_id']}:{captured.provider_payment_id}"
    request = one("""INSERT INTO refund_request(tenant_id, outlet_id, kind, reason, idempotency_key)
                     VALUES (%s,%s,%s,%s,%s)
                     ON CONFLICT (outlet_id, idempotency_key) DO NOTHING RETURNING id""",
                  [attempt["tenant_id"], attempt["outlet_id"], kind, reason, key])
    if request:
        _insert(request["id"], attempt, captured.provider_payment_id, captured.amount_paise, automatic=True)


def enqueue_unapplied(attempt, captured):
    _enqueue_automatic(attempt, captured, "UNAPPLIED", "Captured payment could not be applied")


def enqueue_test_return(attempt, captured):
    _enqueue_automatic(attempt, captured, "TEST", "Automatic return of the live merchant test payment")


def begin_credit(bill_id, actor_id, reason, offline, key):
    _check_key(key)
    reason = reason.strip()
    if not reason:
        raise DomainError("REASON_REQUIRED", "Say why this bill is being credited.", 422)
    with transaction.atomic():
        target, _, _, bill = payments._locked_bill(bill_id)
        prior = one("""SELECT * FROM refund_request WHERE outlet_id = %s AND idempotency_key = %s""",
                    [bill["outlet_id"], key])
        if prior:
            if prior["bill_id"] != bill_id or prior["reason"] != reason or prior["plan"] != offline:
                raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to another refund.", 409)
            return prior
        if bill["status"] != "PAID" or one("SELECT 1 AS found FROM credit_note WHERE bill_id = %s", [bill_id]):
            raise DomainError("BILL_NOT_PAYABLE", "Only a paid bill without a credit note can be refunded.", 409)
        if one("""SELECT 1 AS found FROM refund_request WHERE bill_id = %s AND kind = 'CREDIT_NOTE'
                   AND status IN ('OPEN','NEEDS_ATTENTION')""", [bill_id]):
            raise DomainError("REFUND_IN_PROGRESS", "A refund is already being processed for this bill.", 409)
        sources = all_rows("""SELECT a.*, p.amount_paise AS tender_paise FROM payment p JOIN payment_attempt a ON a.id = p.attempt_id
                             WHERE p.bill_id = %s AND p.amount_paise > 0 ORDER BY p.received_at, p.id""", [bill_id])
        if not sources:
            raise DomainError("NO_ONLINE_PAYMENT", "This bill has no online tender to refund.", 409)
        total = sum(row["tender_paise"] for row in sources)
        if total + sum(row["amount_paise"] for row in offline) != bill["total_paise"]:
            raise DomainError("REFUND_MISMATCH", "Enter only the amount returned at the counter. Online tenders are returned automatically.", 422,
                              {"counter_paise": bill["total_paise"] - total})
        request = one("""INSERT INTO refund_request(tenant_id, outlet_id, bill_id, kind, reason, requested_by_id,
                        idempotency_key, plan) VALUES (%s,%s,%s,'CREDIT_NOTE',%s,%s,%s,%s) RETURNING *""",
                      [target["tenant_id"], target["outlet_id"], bill_id, reason, actor_id, key, Jsonb(offline)])
        for row in sources:
            _insert(request["id"], row, row["provider_payment_id"], row["tender_paise"], automatic=False)
        audit(target["tenant_id"], target["outlet_id"], actor_id, "payments.refund_requested", "bill", bill_id,
              after={"online_paise": total})
        return request


def begin_tip_return(bill_id, tip_id, actor_id, reason, key):
    _check_key(key)
    if not reason:
        raise DomainError("REASON_REQUIRED", "Say why the tip is being returned.", 422)
    with transaction.atomic():
        target, _, _, bill = payments._locked_bill(bill_id)
        prior = one("SELECT * FROM refund_request WHERE outlet_id = %s AND idempotency_key = %s", [bill["outlet_id"], key])
        if prior:
            if prior["tip_id"] != tip_id or prior["bill_id"] != bill_id or prior["reason"] != reason:
                raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to another refund.", 409)
            return prior
        tip = one("""SELECT a.*, t.amount_paise AS tip_amount FROM tip t JOIN payment p ON p.id = t.payment_id
                     JOIN payment_attempt a ON a.id = p.attempt_id WHERE t.id = %s AND t.bill_id = %s
                       AND t.amount_paise > 0 AND NOT EXISTS (SELECT 1 FROM tip undo WHERE undo.reverses_tip_id = t.id)""",
                  [tip_id, bill_id])
        if not tip:
            raise DomainError("TIP_NOT_REFUNDABLE", "This tip is unavailable for an online return.", 409)
        if one("SELECT id FROM refund_request WHERE tip_id = %s AND status <> 'CANCELLED'", [tip_id]):
            raise DomainError("REFUND_IN_PROGRESS", "A return has already been requested for this tip.", 409)
        request = one("""INSERT INTO refund_request(tenant_id, outlet_id, bill_id, tip_id, kind, reason, requested_by_id,
                        idempotency_key) VALUES (%s,%s,%s,%s,'TIP',%s,%s,%s) RETURNING *""",
                      [target["tenant_id"], target["outlet_id"], bill_id, tip_id, reason, actor_id, key])
        _insert(request["id"], tip, tip["provider_payment_id"], tip["tip_amount"], automatic=False)
        audit(target["tenant_id"], target["outlet_id"], actor_id, "tip.refund_requested", "tip", tip_id,
              reason=reason, after={"amount_paise": tip["tip_amount"]})
        return request


def _credit_tip(request):
    _, _, _, bill = payments._locked_bill(request["bill_id"])
    locked = one("SELECT status FROM refund_request WHERE id = %s FOR UPDATE", [request["id"]])
    if locked["status"] in {"COMPLETED", "CANCELLED"}:
        return
    if not one("SELECT id FROM tip WHERE reverses_tip_id = %s", [request["tip_id"]]):
        events = payments._reverse_tip(bill, request["requested_by_id"], f"tip-return:{request['id']}", request["tip_id"])[0]
        emit(bill["tenant_id"], bill["outlet_id"], events, bill["visit_id"])
    execute("UPDATE refund_request SET status = 'COMPLETED', completed_at = now() WHERE id = %s", [request["id"]])


def _finish(request_id, *, recovery_actor=None):
    request = one("SELECT * FROM refund_request WHERE id = %s", [request_id])
    if request["status"] in {"COMPLETED", "CANCELLED"}:
        return
    rows = all_rows("""SELECT g.*, p.method FROM gateway_refund g
                       LEFT JOIN payment p ON p.attempt_id = g.attempt_id AND p.amount_paise > 0
                       WHERE refund_request_id = %s ORDER BY g.id""", [request_id])
    if any(row["status"] in {"FAILED", "REJECTED"} for row in rows):
        execute("UPDATE refund_request SET status = 'NEEDS_ATTENTION' WHERE id = %s AND status = 'OPEN'", [request_id])
        return
    if not rows or any(row["status"] != "PROCESSED" for row in rows):
        return
    if request["kind"] not in {"CREDIT_NOTE", "TIP"}:
        execute("""UPDATE refund_request SET status = 'COMPLETED', completed_at = now()
                   WHERE id = %s AND status IN ('OPEN','NEEDS_ATTENTION')""", [request_id])
        return

    actor_id = recovery_actor or request["requested_by_id"]
    tenders = [*request["plan"], *[{"method": row["method"], "amount_paise": row["amount_paise"],
                "reference": row["provider_refund_id"], "attempt_id": row["attempt_id"], "gateway_refund_id": row["id"]}
                for row in rows]]
    # The initiating manager authorized the refund. A revocation before credit issuance is surfaced
    # as an attention item rather than using an owner-level connection to bypass membership checks.
    try:
        with transaction.atomic():
            prior_staff = one("SELECT current_setting('app.staff_id', true) AS value")["value"]
            execute("SELECT set_config('app.staff_id', %s, true)", [str(actor_id)])
            if request["kind"] == "TIP":
                _credit_tip({**request, "requested_by_id": actor_id})
            else:
                payments.PaymentService.credit_note(request["bill_id"], actor_id, request["reason"], tenders,
                                                     request["idempotency_key"], gateway_request_id=request_id,
                                                     recovery_requester=request["requested_by_id"] if recovery_actor else None)
            execute("SELECT set_config('app.staff_id', %s, true)", [prior_staff or ""])
    except DomainError:
        execute("UPDATE refund_request SET status = 'NEEDS_ATTENTION' WHERE id = %s AND status = 'OPEN'", [request_id])


def _apply(refund_id, state):
    with transaction.atomic():
        row = one("SELECT * FROM gateway_refund WHERE id = %s FOR UPDATE", [refund_id])
        matches = (row["provider_payment_id"], row["amount_paise"]) == (state.provider_payment_id, state.amount_paise)
        if not matches or (row["provider_refund_id"] and row["provider_refund_id"] != state.provider_refund_id):
            raise GatewayError("REFUND_MISMATCH")
        if row["status"] == "PROCESSED" or (row["status"] == "FAILED" and state.status != "PROCESSED"):
            return row["refund_request_id"]
        status = {"PROCESSED": "PROCESSED", "FAILED": "FAILED"}.get(state.status, "ACCEPTED")
        execute("""UPDATE gateway_refund SET provider_refund_id = %s, status = %s, accepted_at = coalesce(accepted_at, now()),
                   processed_at = CASE WHEN %s = 'PROCESSED' THEN now() END,
                   next_check_at = CASE WHEN %s = 'ACCEPTED' THEN now() + interval '60 seconds' END,
                   failure_code = CASE WHEN %s = 'FAILED' THEN 'REFUND_FAILED' END WHERE id = %s""",
                [state.provider_refund_id, status, status, status, status, refund_id])
        return row["refund_request_id"]


def apply_provider_refund(account_id, state):
    row = one("""SELECT id FROM gateway_refund WHERE gateway_account_id = %s AND provider_refund_id = %s""",
              [account_id, state.provider_refund_id])
    if not row and isinstance(state.receipt, str) and len(state.receipt) == 32:
        row = one("""SELECT id FROM gateway_refund WHERE gateway_account_id = %s AND provider_payment_id = %s
                     AND replace(id::text,'-','') = %s AND amount_paise = %s""",
                  [account_id, state.provider_payment_id, state.receipt, state.amount_paise])
    if row:
        request_id = _apply(row["id"], state)
        # The webhook transaction holds a refund lock. Issue the credit note after commit to keep
        # the established bill-before-refund lock order.
        transaction.on_commit(lambda: _finish(request_id))
    return bool(row)


def process(refund_id):
    row = one("""UPDATE gateway_refund SET next_check_at = now() + interval '60 seconds', lease_count = lease_count + 1
                 WHERE id = %s AND next_check_at <= now() RETURNING *""", [refund_id])
    if not row:
        completed = one("SELECT refund_request_id FROM gateway_refund WHERE id = %s AND status = 'PROCESSED'", [refund_id])
        if completed:
            _finish(completed["refund_request_id"])
        return
    receipt = row["id"].hex
    try:
        with accounts.gateway(row["gateway_account_id"]) as gateway:
            state = gateway.fetch_refund(provider_payment_id=row["provider_payment_id"], receipt=receipt)
            if not state and row["status"] == "REQUESTED":
                state = gateway.refund(provider_payment_id=row["provider_payment_id"], amount_paise=row["amount_paise"],
                                       receipt=receipt)
        if state:
            request_id = _apply(row["id"], state)
            _finish(request_id)
    except GatewayError as exc:
        terminal = (exc.code in {"REFUND_MISMATCH", "PROVIDER_REJECTED"} or row["lease_count"] >= 12)
        if terminal and row["status"] == "REQUESTED":
            execute("""UPDATE gateway_refund SET status = 'REJECTED', failure_code = %s, next_check_at = NULL
                       WHERE id = %s AND status = 'REQUESTED'""", [exc.code, row["id"]])
            _finish(row["refund_request_id"])
        else:
            execute("""UPDATE gateway_refund SET failure_code = %s,
                       next_check_at = now() + interval '5 minutes' WHERE id = %s AND status IN ('REQUESTED','ACCEPTED')""",
                    [exc.code, row["id"]])


@transaction.atomic
def recover(outlet_id, request_id, actor_id):
    """Reauthorize only local accounting. Never call the provider or replay a transfer."""
    link = one("""SELECT bill_id FROM refund_request WHERE id = %s AND outlet_id = %s
                  AND kind IN ('CREDIT_NOTE','TIP')""", [request_id, outlet_id])
    if not link:
        raise DomainError("REFUND_NOT_FOUND", "Refund request not found.", 404)
    target, _, _, _ = payments._locked_bill(link["bill_id"])
    request = one("SELECT * FROM refund_request WHERE id = %s FOR UPDATE", [request_id])
    if request["status"] == "COMPLETED":
        return
    rows = all_rows("SELECT status FROM gateway_refund WHERE refund_request_id = %s FOR UPDATE", [request_id])
    if request["status"] != "NEEDS_ATTENTION" or not rows or any(r["status"] != "PROCESSED" for r in rows):
        raise DomainError("REFUND_UNCONFIRMED", "Verify all returns with the provider first.", 409)
    _finish(request_id, recovery_actor=actor_id)
    if one("SELECT status FROM refund_request WHERE id = %s", [request_id])["status"] != "COMPLETED":
        raise DomainError("REFUND_UNRESOLVED", "Could not finalize this return. Review the bill and tenders.", 409)
    audit(target["tenant_id"], outlet_id, actor_id, "payments.refund_recovered", "bill", link["bill_id"],
          before={"requested_by_id": str(request["requested_by_id"])}, after={"request_id": str(request_id)})
