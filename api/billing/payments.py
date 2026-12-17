"""Money received for a bill, recorded by staff: cash, a card machine, a UPI app.

PaymentService.record is the only code that inserts a payment that pays a bill, and the only place
a bill becomes PAID after issue; phase 5 calls the same function from a verified gateway webhook.
Nothing here updates or deletes: a mistake is a negative row pointing at the row it cancels, a
refund is a negative row under a credit note. Tips are kept apart from the bill, in their own tables.
"""
from django.db import transaction

from api.billing import numbering, service
from api.billing.tax import allocate
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.services import _check_key, audit, emit
from api.staff import locked_visit


def _locked_bill(bill_id):
    """The lock order of every billing transaction: table, visit, then the bill row.
    Returns (target, table, visit, bill)."""
    found = one("SELECT visit_id FROM bill WHERE id = %s", [bill_id])
    if not found:
        raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
    target, table, visit = locked_visit(found["visit_id"])
    bill = one("SELECT * FROM bill WHERE id = %s FOR UPDATE", [bill_id])
    if not bill:
        # Readable but not lockable: the context has no member of the tenant (a guest's request).
        raise DomainError("BILL_NOT_FOUND", "Bill not found.", 404)
    return target, table, visit, bill


def _tender(tender_no, method, amount_paise, reference="", reverses_payment_id=None, reason=None):
    """One payment row a request writes under its key, as _replayed compares it."""
    return (tender_no, method, amount_paise, reference or "", _text(reverses_payment_id), reason)


def _text(identifier):
    """An ID as text, or None: a caller may pass a UUID or its text."""
    return str(identifier) if identifier else None


def _replayed(bill, idempotency_key, payments=(), tip=None):
    """Whether this key has already written exactly this request for this bill: the request is a
    retry and writes nothing. payments: the rows the request writes under its key, each made by
    _tender. tip: the tip it writes under its key, as (amount_paise, method, the one person it is
    for or None, the number of the tender it arrived with or None), or None.

    A key that wrote for another bill, or wrote anything else for this one (another amount, method,
    reference, reason or tip), belongs to a different request: 409, and nothing is written. Without
    this a retry that differs from the first attempt would be answered as if it had been recorded."""
    written = all_rows("""SELECT bill_id, tender_no, method, amount_paise, reference, reverses_payment_id, reason
                          FROM payment WHERE outlet_id = %s AND idempotency_key = %s ORDER BY tender_no""",
                       [bill["outlet_id"], idempotency_key])
    tips = all_rows("""SELECT t.bill_id, t.amount_paise, t.method,
                              (SELECT s.staff_user_id FROM tip_share s
                               WHERE s.tip_id = t.id AND s.basis = 'MANUAL') AS staff_user_id,
                              (SELECT p.tender_no FROM payment p WHERE p.id = t.payment_id) AS tender_no
                       FROM tip t WHERE t.outlet_id = %s AND t.idempotency_key = %s""",
                    [bill["outlet_id"], idempotency_key])
    if not written and not tips:
        return False
    same = (all(row["bill_id"] == bill["id"] for row in written + tips)
            and [(row["tender_no"], row["method"], row["amount_paise"], row["reference"],
                  _text(row["reverses_payment_id"]), row["reason"]) for row in written] == list(payments)
            and [(row["amount_paise"], row["method"], _text(row["staff_user_id"]), row["tender_no"]) for row in tips]
            == ([(tip[0], tip[1], _text(tip[2]), tip[3])] if tip else []))
    if not same:
        raise DomainError("IDEMPOTENCY_CONFLICT", "That key belongs to a different request.", 409)
    return True


def _business_date(outlet_id):
    return one("SELECT outlet_business_date(%s, now()) AS day", [outlet_id])["day"]


def _insert_payment(bill, actor_id, key, tender_no, method, amount_paise, reference="", **causes):
    row = {"tenant_id": bill["tenant_id"], "outlet_id": bill["outlet_id"], "bill_id": bill["id"], "method": method,
           "amount_paise": amount_paise, "reference": reference or "", "received_by_id": actor_id,
           "business_date": _business_date(bill["outlet_id"]), "idempotency_key": key, "tender_no": tender_no,
           **causes}
    return one(f"INSERT INTO payment({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))}) RETURNING id",
               list(row.values()))["id"]


def _money_event(event_type, bill, **ids):
    paid = service.paid_paise(bill["id"])
    return (event_type, {"bill_id": str(bill["id"]), "visit_id": str(bill["visit_id"]), **ids, "paid_paise": paid,
                         "due_paise": bill["total_paise"] - paid if bill["status"] == "ISSUED" else 0})


# --- tips --------------------------------------------------------------------------------------

def _tip_shares(bill, staff_user_id, amount_paise):
    """Who gets a tip: [(staff_user_id, paise, basis)]. One named person, or the people who served
    the visit in proportion to the units they served (largest remainder, first server first)."""
    if staff_user_id:
        member = one("""SELECT 1 AS found FROM staff_membership WHERE user_id = %s AND tenant_id = %s AND active
                        AND (outlet_id IS NULL OR outlet_id = %s) LIMIT 1""",
                     [staff_user_id, bill["tenant_id"], bill["outlet_id"]])
        if not member:
            raise DomainError("INVALID_STAFF", "Choose a member of this outlet's team.", 422)
        return [(staff_user_id, amount_paise, "MANUAL")]
    servers = service.served_by(bill["visit_id"])
    if not servers:
        raise DomainError("TIP_NEEDS_PERSON", "Nobody is recorded as having served this table. Name the person "
                          "the tip is for.", 409)
    shares = allocate(amount_paise, [server["units"] for server in servers])
    return [(server["user_id"], share, "SERVED_UNITS") for server, share in zip(servers, shares) if share]


def _insert_tip(bill, actor_id, key, amount_paise, method, shares, payment_id=None, reverses_tip_id=None):
    row = {"tenant_id": bill["tenant_id"], "outlet_id": bill["outlet_id"], "bill_id": bill["id"],
           "amount_paise": amount_paise, "method": method, "payment_id": payment_id,
           "reverses_tip_id": reverses_tip_id, "recorded_by_id": actor_id,
           "business_date": _business_date(bill["outlet_id"]), "idempotency_key": key}
    tip_id = one(f"INSERT INTO tip({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))}) RETURNING id",
                 list(row.values()))["id"]
    for staff_user_id, share, basis in shares:
        execute("""INSERT INTO tip_share(tip_id, staff_user_id, tenant_id, outlet_id, amount_paise, basis)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                [tip_id, staff_user_id, bill["tenant_id"], bill["outlet_id"], share, basis])
    return tip_id


def _record_tip(bill, actor_id, key, amount_paise, method, staff_user_id=None, payment_id=None, *, online=False):
    """Insert a tip with its shares. Returns the events."""
    if not online and not one("SELECT tip_enabled FROM outlet_billing_settings WHERE outlet_id = %s", [bill["outlet_id"]])["tip_enabled"]:
        raise DomainError("TIPS_DISABLED", "This outlet does not record tips.", 409)
    shares = _tip_shares(bill, staff_user_id, amount_paise)
    tip_id = _insert_tip(bill, actor_id, key, amount_paise, method, shares, payment_id=payment_id)
    audit(bill["tenant_id"], bill["outlet_id"], actor_id, "tip.recorded", "tip", tip_id,
          after={"bill_id": str(bill["id"]), "amount_paise": amount_paise, "method": method,
                 "basis": shares[0][2], "people": len(shares)})
    return [("tip.recorded", {"bill_id": str(bill["id"]), "tip_id": str(tip_id), "amount_paise": amount_paise})]


def _reverse_tip(bill, actor_id, key, tip_id):
    """A negative copy of a tip and of each of its shares. Returns (events, the original tip and shares)."""
    tip = one("SELECT * FROM tip WHERE id = %s", [tip_id])
    shares = all_rows("SELECT staff_user_id, amount_paise, basis FROM tip_share WHERE tip_id = %s", [tip_id])
    reversal_id = _insert_tip(bill, actor_id, key, -tip["amount_paise"], tip["method"],
                              [(share["staff_user_id"], -share["amount_paise"], share["basis"]) for share in shares],
                              reverses_tip_id=tip_id)
    audit(bill["tenant_id"], bill["outlet_id"], actor_id, "tip.recorded", "tip", reversal_id,
          after={"bill_id": str(bill["id"]), "amount_paise": -tip["amount_paise"], "reverses_tip_id": str(tip_id)})
    events = [("tip.recorded", {"bill_id": str(bill["id"]), "tip_id": str(reversal_id),
                                "amount_paise": -tip["amount_paise"]})]
    return events, tip, shares


def _live_tips(bill_id, payment_id=None):
    """Tips of a bill that have not been reversed; only those that arrived with one payment if given."""
    return all_rows("""SELECT t.id FROM tip t WHERE t.bill_id = %s AND t.amount_paise > 0
                         AND (%s::uuid IS NULL OR t.payment_id = %s)
                         AND NOT EXISTS (SELECT 1 FROM tip r WHERE r.reverses_tip_id = t.id)
                       ORDER BY t.recorded_at, t.id""", [bill_id, payment_id, payment_id])


def reverse_tips(bill, actor_id, key_prefix):
    """Reverse every tip still standing on a bill that is being voided. Returns the events."""
    events = []
    for number, tip in enumerate(_live_tips(bill["id"]), start=1):
        events += _reverse_tip(bill, actor_id, f"{key_prefix}-{number}", tip["id"])[0]
    return events


# --- the service ---------------------------------------------------------------------------------

class PaymentService:
    """Every function takes the request's Idempotency-Key and returns (bill_id, created): created is
    False when the key has already written this very request, in which case nothing is written.
    The same key with a different request is refused (409 IDEMPOTENCY_CONFLICT)."""

    @staticmethod
    def record(bill_id, tenders, tip, actor_id, idempotency_key, *, attempt_id=None):
        """Record what the guest handed over: one tender or several (a split), each
        {"method", "amount_paise", "reference"}, and optionally a tip {"amount_paise", "tender_no",
        "staff_user_id"} that arrived with one of them. The sum may never exceed what is due; only
        the amount applied to the bill is stored (change is not). When the payments reach the total,
        the bill is PAID and the visit closes in this same transaction."""
        _check_key(idempotency_key)
        carrier = (tip.get("tender_no") or 1) if tip else None
        if tip and carrier > len(tenders):
            raise DomainError("INVALID_TIP", "The tip names a tender that is not in this payment.", 422)
        with transaction.atomic():
            target, table, visit, bill = _locked_bill(bill_id)
            if _replayed(bill, idempotency_key,
                         [_tender(number, tender["method"], tender["amount_paise"], tender.get("reference", ""))
                          for number, tender in enumerate(tenders, start=1)],
                         tip and (tip["amount_paise"], tenders[carrier - 1]["method"], tip.get("staff_user_id"), carrier)):
                return bill_id, False
            if bill["status"] != "ISSUED":
                raise DomainError("BILL_NOT_ISSUED", "This bill is not open for payment.", 409)
            due = bill["total_paise"] - service.paid_paise(bill_id)
            offered = sum(tender["amount_paise"] for tender in tenders)
            if offered > due:
                raise DomainError("OVERPAYMENT", "That is more than what is due on this bill.", 409, {"due_paise": due})
            payment_ids = [_insert_payment(bill, actor_id, idempotency_key, number, tender["method"],
                                           tender["amount_paise"], tender.get("reference", ""), attempt_id=attempt_id)
                           for number, tender in enumerate(tenders, start=1)]
            audit(target["tenant_id"], target["outlet_id"], actor_id, "payment.recorded", "bill", bill_id,
                  after={"tenders": [{"method": tender["method"], "amount_paise": tender["amount_paise"]}
                                     for tender in tenders]})
            events = [_money_event("payment.recorded", bill, payment_ids=[str(entry) for entry in payment_ids])]
            if tip:
                events += _record_tip(bill, actor_id, idempotency_key, tip["amount_paise"],
                                      tenders[carrier - 1]["method"], tip.get("staff_user_id"), payment_ids[carrier - 1],
                                      online=attempt_id is not None)
            if offered == due:
                events += service.settle(target, table, visit, bill, actor_id)
            execute("SELECT bill_assert_consistent(%s)", [bill_id])
            emit(target["tenant_id"], target["outlet_id"], events, bill["visit_id"])
        return bill_id, True

    @staticmethod
    def reverse(payment_id, actor_id, reason, replacement, idempotency_key):
        """Cancel a wrong tender with a negative row. On an ISSUED bill the amount becomes due again.
        On a PAID bill a reversal is accepted only together with its replacement {"method",
        "reference"} for the same amount, so that what was received never leaves the total.
        A tip that arrived with the tender is reversed with it and, on a PAID bill, recorded again
        with the replacement for the same people."""
        _check_key(idempotency_key)
        reason = (reason or "").strip()
        found = one("SELECT bill_id FROM payment WHERE id = %s", [payment_id])
        if not found:
            raise DomainError("PAYMENT_NOT_FOUND", "Payment not found.", 404)
        with transaction.atomic():
            target, table, visit, bill = _locked_bill(found["bill_id"])
            payment = one("SELECT * FROM payment WHERE id = %s", [payment_id])
            if payment["attempt_id"]:
                raise DomainError("ONLINE_TENDER", "Refund this payment through the online refund flow.", 409)
            # What this request writes under its key: the reversal, and on a paid bill the replacement.
            writes = [_tender(1, payment["method"], -payment["amount_paise"], payment["reference"], payment["id"], reason)]
            if bill["status"] == "PAID" and replacement:
                writes.append(_tender(2, replacement["method"], payment["amount_paise"], replacement.get("reference", "")))
            if _replayed(bill, idempotency_key, writes):
                return bill["id"], False
            if payment["amount_paise"] < 0 or one("SELECT id FROM payment WHERE reverses_payment_id = %s", [payment_id]):
                raise DomainError("ALREADY_REVERSED", "This payment has already been reversed, or is itself a "
                                  "reversal or refund.", 409)
            if not reason:
                raise DomainError("REASON_REQUIRED", "Say why this payment is being reversed.", 422)
            if bill["status"] == "VOID":
                raise DomainError("BILL_NOT_ISSUED", "This bill is void.", 409)
            paid = bill["status"] == "PAID"
            if paid and one("SELECT id FROM credit_note WHERE bill_id = %s", [bill["id"]]):
                raise DomainError("BILL_CREDITED", "This bill has a credit note: its payments were refunded.", 409)
            if paid and not replacement:
                raise DomainError("REPLACEMENT_REQUIRED", "This bill is paid. Record how the amount was really "
                                  "paid in the same step.", 409)
            reversal_id = _insert_payment(bill, actor_id, idempotency_key, 1, payment["method"], -payment["amount_paise"],
                                          payment["reference"], reverses_payment_id=payment_id, reason=reason)
            replacement_id = None
            if paid:
                replacement_id = _insert_payment(bill, actor_id, idempotency_key, 2, replacement["method"],
                                                 payment["amount_paise"], replacement.get("reference", ""))
            events = [_money_event("payment.reversed", bill, payment_id=str(payment_id))]
            for number, standing in enumerate(_live_tips(bill["id"], payment_id), start=1):
                tip_events, tip, shares = _reverse_tip(bill, actor_id, f"{idempotency_key}#r{number}", standing["id"])
                events += tip_events
                if paid:
                    again = _insert_tip(bill, actor_id, f"{idempotency_key}#t{number}", tip["amount_paise"],
                                        replacement["method"],
                                        [(share["staff_user_id"], share["amount_paise"], share["basis"]) for share in shares],
                                        payment_id=replacement_id)
                    events.append(("tip.recorded", {"bill_id": str(bill["id"]), "tip_id": str(again),
                                                    "amount_paise": tip["amount_paise"]}))
            audit(target["tenant_id"], target["outlet_id"], actor_id, "payment.reversed", "payment", payment_id,
                  reason=reason, before={"method": payment["method"], "amount_paise": payment["amount_paise"]},
                  after={"reversal_id": str(reversal_id),
                         "replacement": {"id": str(replacement_id), "method": replacement["method"]} if paid else None})
            execute("SELECT bill_assert_consistent(%s)", [bill["id"]])
            emit(target["tenant_id"], target["outlet_id"], events, bill["visit_id"])
        return bill["id"], True

    @staticmethod
    def tip(bill_id, amount_paise, method, staff_user_id, actor_id, idempotency_key):
        """A tip by itself, against an ISSUED or PAID bill, until the end of the bill's business day."""
        _check_key(idempotency_key)
        with transaction.atomic():
            target, table, visit, bill = _locked_bill(bill_id)
            if _replayed(bill, idempotency_key, tip=(amount_paise, method, staff_user_id, None)):
                return bill_id, False
            if bill["status"] == "VOID":
                raise DomainError("BILL_NOT_ISSUED", "This bill is void.", 409)
            if _business_date(bill["outlet_id"]) != bill["business_date"]:
                raise DomainError("TIP_WINDOW_CLOSED", "A tip can be added only on the bill's business day.", 409)
            events = _record_tip(bill, actor_id, idempotency_key, amount_paise, method, staff_user_id)
            emit(target["tenant_id"], target["outlet_id"], events, bill["visit_id"])
        return bill_id, True

    @staticmethod
    def credit_note(bill_id, actor_id, reason, refunds, idempotency_key, *, gateway_request_id=None, recovery_requester=None):
        """Reverse a PAID bill in full: a credit note in its own number series and, in the same
        transaction, the refund tenders as negative payments that add up to the bill's total.
        The bill stays PAID and the visit stays closed."""
        _check_key(idempotency_key)
        reason = (reason or "").strip()
        with transaction.atomic():
            target, table, visit, bill = _locked_bill(bill_id)
            if _replayed(bill, idempotency_key,
                         [_tender(number, refund["method"], -refund["amount_paise"], refund.get("reference", ""), None, reason)
                          for number, refund in enumerate(refunds, start=1)]):
                return bill_id, False
            if gateway_request_id:
                request = one("""SELECT id FROM refund_request WHERE id = %s AND bill_id = %s
                                 AND requested_by_id = %s AND status IN ('OPEN','NEEDS_ATTENTION') FOR UPDATE""",
                              [gateway_request_id, bill_id, recovery_requester or actor_id])
                if not request:
                    raise DomainError("REFUND_NOT_FOUND", "Refund request not found.", 404)
            elif one("SELECT 1 AS found FROM payment WHERE bill_id = %s AND attempt_id IS NOT NULL LIMIT 1", [bill_id]):
                raise DomainError("ONLINE_TENDER", "Return the online tender through its original payment method.", 409)
            if one("SELECT id FROM credit_note WHERE bill_id = %s", [bill_id]):
                raise DomainError("ALREADY_CREDITED", "This bill already has a credit note.", 409)
            if bill["status"] != "PAID":
                raise DomainError("BILL_NOT_PAID", "Only a paid bill gets a credit note. Void an unpaid one instead.", 409)
            if not reason:
                raise DomainError("REASON_REQUIRED", "Say why this bill is being credited.", 422)
            if sum(refund["amount_paise"] for refund in refunds) != bill["total_paise"]:
                raise DomainError("REFUND_MISMATCH", "The refunds must add up to the bill's total.", 422,
                                  {"total_paise": bill["total_paise"]})
            outlet = one("""SELECT o.timezone, s.credit_note_prefix FROM outlet o
                            JOIN outlet_billing_settings s ON s.outlet_id = o.id WHERE o.id = %s""", [bill["outlet_id"]])
            issued_at = service.clock()
            fy = numbering.fy_start_year(issued_at, outlet["timezone"])
            series_id, serial, number = numbering.allocate(bill["tenant_id"], bill["outlet_id"], "CREDIT_NOTE", fy,
                                                           bill["issuer_key"], outlet["credit_note_prefix"])
            note_id = one(
                """INSERT INTO credit_note(tenant_id, outlet_id, bill_id, series_id, serial_no, credit_note_number,
                                           fy_start_year, issuer_key, issued_at, business_date, issued_by_id, reason,
                                           taxable_paise, cgst_paise, sgst_paise, utgst_paise, round_off_paise, total_paise)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, outlet_business_date(%s, %s), %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING id""",
                [bill["tenant_id"], bill["outlet_id"], bill_id, series_id, serial, number, fy, bill["issuer_key"],
                 issued_at, bill["outlet_id"], issued_at, actor_id, reason, bill["taxable_paise"], bill["cgst_paise"],
                 bill["sgst_paise"], bill["utgst_paise"], bill["round_off_paise"], bill["total_paise"]])["id"]
            for tender_no, refund in enumerate(refunds, start=1):
                _insert_payment(bill, actor_id, idempotency_key, tender_no, refund["method"], -refund["amount_paise"],
                                refund.get("reference", ""), credit_note_id=note_id, reason=reason,
                                attempt_id=refund.get("attempt_id"), gateway_refund_id=refund.get("gateway_refund_id"))
            if gateway_request_id:
                execute("""UPDATE refund_request SET status = 'COMPLETED', completed_at = now(), credit_note_id = %s
                           WHERE id = %s""", [note_id, gateway_request_id])
            execute("SELECT bill_assert_consistent(%s)", [bill_id])
            audit(target["tenant_id"], target["outlet_id"], actor_id, "credit_note.issued", "credit_note", note_id,
                  reason=reason, after={"bill_id": str(bill_id), "credit_note_number": number,
                                        "total_paise": bill["total_paise"]})
            emit(target["tenant_id"], target["outlet_id"],
                 [("credit_note.issued", {"bill_id": str(bill_id), "credit_note_id": str(note_id),
                                          "credit_note_number": number, "total_paise": bill["total_paise"]})],
                 bill["visit_id"])
        return bill_id, True
