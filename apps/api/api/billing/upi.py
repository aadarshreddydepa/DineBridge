"""UPI paid straight into the restaurant's own bank account, with no payment gateway in between.

The guest's UPI app opens on a link that names the restaurant's UPI ID and the amount due. The money
never passes through DineBridge, and no news of it comes back either: the guest says "I have paid",
someone at the till looks in the restaurant's bank app, and only their answer records a payment."""
from urllib.parse import quote, urlencode

from django.db import transaction

from api import services
from api.billing import guard, payments, service
from api.db import all_rows, execute, one
from api.errors import DomainError
from api.services import audit, emit


def link(upi_id, payee, invoice_number, amount_paise):
    """What a UPI app opens, from a tap or a QR code. The bill's number goes in the note only: some
    apps refuse a second payment with the same `tr`, and a guest may have to try twice."""
    return "upi://pay?" + urlencode({
        "pa": upi_id, "pn": payee, "am": f"{amount_paise // 100}.{amount_paise % 100:02d}", "cu": "INR",
        "tn": f"Bill {invoice_number.replace('/', '-')}"}, safe="@", quote_via=quote)


def _upi_id(outlet_id):
    return one("SELECT upi_id FROM outlet_billing_settings WHERE outlet_id = %s", [outlet_id])["upi_id"]


def _open_claim(bill_id):
    return one("SELECT id FROM upi_claim WHERE bill_id = %s AND received IS NULL", [bill_id])


def for_guest(access, bill):
    """How a table pays its issued bill by UPI, or None where the outlet does not offer it.
    bill: service.bill_json. claim: CHECKING while the till has not answered, NOT_FOUND when it saw no money."""
    upi_id = _upi_id(access["outlet_id"])
    if not upi_id or access["revoked_at"]:
        return None
    last = one("""SELECT received FROM upi_claim WHERE bill_id = %s
                  ORDER BY received IS NOT NULL, claimed_at DESC LIMIT 1""", [bill["id"]])
    claim = None if not last or last["received"] else "CHECKING" if last["received"] is None else "NOT_FOUND"
    payee = bill["seller"]["trade_name"]
    return {"upi_id": upi_id, "payee": payee, "amount_paise": bill["due_paise"], "claim": claim,
            "link": link(upi_id, payee, bill["invoice_number"], bill["due_paise"])}


def claim(access):
    """A guest says they have paid what is due. One open claim per bill: a second phone changes nothing."""
    with transaction.atomic():
        # The table row first, like every change to a visit, so that this never crosses a payment or a void.
        table = one(services.TABLE_FOR_UPDATE, [access["table_id"]])
        services.locked_access(table, access["id"])
        visit = services.active_visit(table["id"])
        bill = guard.bill_in_force(visit["id"]) if visit else None
        if not bill or bill["status"] != "ISSUED":
            raise DomainError("BILL_NOT_ISSUED", "This bill is not open for payment.", 409)
        if not _upi_id(table["outlet_id"]):
            raise DomainError("UPI_OFF", "This restaurant does not take UPI here. Please ask a team member.", 409)
        if _open_claim(bill["id"]):
            return
        due = one("SELECT total_paise FROM bill WHERE id = %s", [bill["id"]])["total_paise"] - service.paid_paise(bill["id"])
        execute("""INSERT INTO upi_claim(tenant_id, outlet_id, bill_id, browser_access_id, amount_paise)
                   VALUES (%s, %s, %s, %s, %s)""",
                [table["tenant_id"], table["outlet_id"], bill["id"], access["id"], due])
        emit(table["tenant_id"], table["outlet_id"],
             [("payment.upi_claimed", {"bill_id": str(bill["id"]), "amount_paise": due})], visit["id"])


def open_claims(outlet_id):
    """What the till has to look for in its bank app, oldest first."""
    return all_rows(
        """SELECT c.id, c.bill_id, dt.label AS table_label, b.invoice_number, c.amount_paise, c.claimed_at
           FROM upi_claim c JOIN bill b ON b.id = c.bill_id AND b.status = 'ISSUED'
           JOIN dining_visit dv ON dv.id = b.visit_id JOIN dining_table dt ON dt.id = dv.table_id
           WHERE c.outlet_id = %s AND c.received IS NULL ORDER BY c.claimed_at, c.id""", [outlet_id])


def answer(bill_id, claim_id, actor_id, received):
    """The till's answer to a claim. received: the money is in the restaurant's account, so it is
    recorded as a UPI payment, which closes the table when nothing is left to pay."""
    with transaction.atomic():
        target, _, visit, _ = payments._locked_bill(bill_id)
        found = one("SELECT * FROM upi_claim WHERE id = %s AND bill_id = %s FOR UPDATE", [claim_id, bill_id])
        if not found:
            raise DomainError("UPI_CLAIM_NOT_FOUND", "Payment not found.", 404)
        if found["received"] is not None:
            if found["received"] != received:
                raise DomainError("ALREADY_ANSWERED", "Someone else has already answered this.", 409)
            return
        execute("UPDATE upi_claim SET received = %s, answered_at = now(), answered_by_id = %s WHERE id = %s",
                [received, actor_id, claim_id])
        if received:
            payments.PaymentService.record(bill_id, [{"method": "UPI_OFFLINE", "amount_paise": found["amount_paise"]}],
                                           None, actor_id, f"upi:{claim_id}")
            return
        audit(target["tenant_id"], target["outlet_id"], actor_id, "payment.upi_not_received", "bill", bill_id,
              after={"claim_id": str(claim_id), "amount_paise": found["amount_paise"]})
        emit(target["tenant_id"], target["outlet_id"],
             [("payment.upi_not_received", {"bill_id": str(bill_id)})], visit["id"])
