"""What a bill in force forbids. A bill is in force while it is ISSUED or PAID (not VOID).

This module imports nothing but the database helpers, so api/lines.py and api/staff.py can use it
without an import cycle. The database repeats every rule here (migration 024); these checks exist
so that the API answers 409 with a sentence instead of failing on a trigger."""
from api.db import one
from api.errors import DomainError


def bill_in_force(visit_id):
    """The visit's bill that is not void, if any."""
    return one("SELECT id, status, invoice_number FROM bill WHERE visit_id = %s AND status <> 'VOID'", [visit_id])


def _refuse(bill):
    raise DomainError("BILL_ISSUED", f"Bill {bill['invoice_number']} has been issued for this table. "
                      "A manager must void it before the order can change.", 409, {"bill_id": str(bill["id"])})


def require_no_bill(visit_id):
    bill = bill_in_force(visit_id)
    if bill:
        _refuse(bill)


def require_order_unbilled(order_id):
    """For code that holds an order line: the line's visit must have no bill in force."""
    bill = one("""SELECT b.id, b.invoice_number FROM bill b JOIN orders o ON o.visit_id = b.visit_id
                  WHERE o.id = %s AND b.status <> 'VOID'""", [order_id])
    if bill:
        _refuse(bill)
