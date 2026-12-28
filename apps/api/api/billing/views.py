"""Staff, guest and public routes of billing."""
from rest_framework.response import Response

from api.billing import config, document, links, receipts, service, upi, whatsapp
from api.billing.payments import PaymentService
from api.billing.serializers import (AdjustmentInput, BillingSettingsInput, BillListInput, CreditNoteInput,
                                     IssueInput, LegalProfileInput, PaymentInput, ReasonInput, ReverseInput,
                                     TaxCategoryInput, TaxCategoryUpdateInput, TipInput, UpiAnswerInput)
from api.db import one
from api.errors import DomainError
from api.security import limits
from api.security.policy import MANAGERS, AccessPolicy, guest_route, public_route, staff_route

OWNERS = frozenset({"OWNER"})
TILL = frozenset({"OWNER", "MANAGER", "CASHIER"})  # the people who handle money


@staff_route(["GET", "PUT"], entity="outlet", roles=TILL, limit=limits.BILLING_CONFIG)
def legal_profile(request, principal, target, outlet_id):
    """GET: owner, manager, cashier. PUT: the owner alone."""
    if request.method == "PUT":
        AccessPolicy.require_role(target, OWNERS)
        serializer = LegalProfileInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(config.save_legal_profile(target.tenant_id, outlet_id, principal.id, serializer.validated_data))
    return Response(config.profile_response(target.tenant_id, outlet_id))


@staff_route(["POST"], entity="outlet", roles=OWNERS, limit=limits.BILL_PDF_STAFF, pdf=True)
def legal_profile_preview(request, principal, target, outlet_id):
    """A made-up bill on paper, as the profile in the owner's form would print it. Saves nothing."""
    serializer = LegalProfileInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    template = _template(request, outlet_id)
    profile = config.checked_profile(target.tenant_id, serializer.validated_data)
    sample = service.sample_bill(outlet_id, profile, principal.full_name)
    return document.pdf_response(document.render_loaded(sample, template), "SAMPLE")


@staff_route(["GET", "PATCH"], entity="outlet", limit=limits.BILLING_CONFIG)
def billing_settings(request, principal, target, outlet_id):
    """GET: every staff role (the screens need the mode and the service charge). PATCH: the owner."""
    if request.method == "PATCH":
        AccessPolicy.require_role(target, OWNERS)
        serializer = BillingSettingsInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(config.save_settings(target.tenant_id, outlet_id, principal.id, serializer.validated_data))
    return Response(config.settings_response(target.tenant_id, outlet_id))


# Tax categories belong to the tenant: only a tenant-wide owner creates or renames one.
@staff_route(["POST"], entity="outlet", roles=OWNERS, scope="tenant", limit=limits.BILLING_CONFIG)
def tax_category_create(request, principal, target, outlet_id):
    serializer = TaxCategoryInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    created = config.create_tax_category(target.tenant_id, outlet_id, principal.id, serializer.validated_data)
    return Response(created, status=201)


@staff_route(["PATCH"], entity="tax_category", roles=OWNERS, scope="tenant", limit=limits.BILLING_CONFIG)
def tax_category_update(request, principal, target, tax_category_id):
    serializer = TaxCategoryUpdateInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(config.update_tax_category(target.tenant_id, tax_category_id, principal.id,
                                               serializer.validated_data))


@staff_route(["GET", "POST"], entity="visit", limit=limits.BILL_WRITE)
def visit_bill(request, principal, target, visit_id):
    """GET: the estimate while the visit is open, the bill once one is issued; every staff role.
    POST: issue the bill; owner, manager, cashier."""
    status = 200
    if request.method == "POST":
        AccessPolicy.require_role(target, TILL)
        serializer = IssueInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        _, created = service.issue(visit_id, principal.id, data["expected_total_paise"], {
            "name": data["buyer_name"].strip(), "gstin": data["buyer_gstin"], "address": data["buyer_address"].strip()})
        status = 201 if created else 200
    return Response(_staff_whatsapp(service.visit_bill(visit_id), target), status=status)


@staff_route(["POST"], entity="visit", roles=TILL)
def adjustments(request, principal, target, visit_id):
    serializer = AdjustmentInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    service.add_adjustment(visit_id, principal.id, target.roles, serializer.validated_data)
    return Response(service.visit_bill(visit_id), status=201)


@staff_route(["DELETE"], entity="adjustment", roles=TILL)
def adjustment_remove(request, principal, target, adjustment_id):
    visit_id = service.remove_adjustment(adjustment_id, principal.id, target.roles)
    return Response(service.visit_bill(visit_id))


@staff_route(["GET"], entity="outlet", roles=TILL)
def outlet_bills(request, principal, target, outlet_id):
    serializer = BillListInput(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    return Response(service.outlet_bills(outlet_id, serializer.validated_data["date"], serializer.validated_data["status"]))


@staff_route(["GET"], entity="bill")
def bill_detail(request, principal, target, bill_id):
    return Response(_staff_whatsapp(service.bill_detail(bill_id), target))


def _staff_whatsapp(data, target):
    if target.roles & TILL and whatsapp.available(data.get("bill")):
        data["receipt_whatsapp"] = {"consent_version": whatsapp.CONSENT_VERSION}
    return data


def _key(request):
    return request.headers.get("Idempotency-Key", "")


def _answer(bill_id, created):
    return Response(service.bill_detail(bill_id), status=201 if created else 200)


@staff_route(["POST"], entity="bill", roles=TILL, limit=limits.BILL_WRITE)
def bill_payments(request, principal, target, bill_id):
    serializer = PaymentInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    return _answer(*PaymentService.record(bill_id, data["tenders"], data["tip"], principal.id, _key(request)))


@staff_route(["POST"], entity="bill", roles=TILL, limit=limits.BILL_WRITE)
def bill_upi_claim(request, principal, target, bill_id):
    """The till's answer to a guest who says they paid by UPI."""
    serializer = UpiAnswerInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    upi.answer(bill_id, data["claim_id"], principal.id, data["received"])
    return Response(service.bill_detail(bill_id))


@staff_route(["POST"], entity="payment", roles=MANAGERS, limit=limits.BILL_WRITE)
def payment_reverse(request, principal, target, payment_id):
    serializer = ReverseInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    return _answer(*PaymentService.reverse(payment_id, principal.id, data["reason"], data["replacement"], _key(request)))


@staff_route(["POST"], entity="bill", roles=TILL, limit=limits.BILL_WRITE)
def bill_tips(request, principal, target, bill_id):
    serializer = TipInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    return _answer(*PaymentService.tip(bill_id, data["amount_paise"], data["method"], data["staff_user_id"],
                                       principal.id, _key(request)))


@staff_route(["POST"], entity="bill", roles=MANAGERS, limit=limits.BILL_WRITE)
def bill_void(request, principal, target, bill_id):
    serializer = ReasonInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    service.void_bill(bill_id, principal.id, serializer.validated_data["reason"])
    return Response(service.bill_detail(bill_id))


@staff_route(["POST"], entity="bill", roles=MANAGERS, limit=limits.BILL_WRITE)
def bill_credit_note(request, principal, target, bill_id):
    serializer = CreditNoteInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if data["via"] == "GATEWAY":
        from api.gateway.refunds import begin_credit
        pending = begin_credit(bill_id, principal.id, data["reason"], data["refunds"], _key(request))
        if pending["status"] == "COMPLETED":
            return _answer(bill_id, False)
        return Response({"refund_request_id": pending["id"], "status": pending["status"]}, status=202)
    return _answer(*PaymentService.credit_note(bill_id, principal.id, data["reason"], data["refunds"], _key(request)))


@staff_route(["POST"], entity="visit", roles=MANAGERS, limit=limits.BILL_WRITE)
def visit_close_empty(request, principal, target, visit_id):
    service.close_empty(visit_id, principal.id)
    return Response({"visit_id": visit_id, "status": "CLOSED"})


def _template(request, outlet_id):
    """The template a PDF route renders: ?template=, or the outlet's default. A printing
    preference, not content: both templates print the same stored fields."""
    wanted = request.query_params.get("template") or one(
        "SELECT default_bill_template FROM outlet_billing_settings WHERE outlet_id = %s",
        [outlet_id])["default_bill_template"]
    if wanted not in document.TEMPLATES:
        raise DomainError("INVALID_TEMPLATE", "Choose the A4 or the THERMAL_80 template.", 422)
    return wanted


@staff_route(["GET"], entity="bill", pdf=True)
def bill_pdf(request, principal, target, bill_id):
    """The bill as a PDF, for every staff role of the outlet. Void bills too: they print CANCELLED."""
    # A GET: the decorator's limit counts writes only, so this one is counted here. Looked up on
    # the module at call time, so a test can replace it.
    limits.BILL_PDF_STAFF.hit(principal.id)
    template = _template(request, target.outlet_id)
    number = one("SELECT invoice_number FROM bill WHERE id = %s", [bill_id])["invoice_number"]
    return document.pdf_response(document.render(bill_id, template), number)


@staff_route(["POST", "DELETE"], entity="bill", roles=TILL, limit=limits.BILL_WRITE)
def bill_share_links(request, principal, target, bill_id):
    """POST: a new link (its URL is shown once). DELETE: revoke every link of the bill."""
    if request.method == "DELETE":
        return Response({"revoked": links.revoke_all(bill_id, principal.id)})
    return Response(links.create(bill_id, principal.id, request), status=201)


# allow_revoked_for: a guest can still open the paid bill after the visit has closed and signed
# their phone out, until the access cookie itself expires.
@guest_route(["GET"], allow_revoked_for=("GET",))
def guest_bill(request, principal):
    data = service.guest_bill(principal.access)
    if data["bill"] and data["bill"]["status"] == "ISSUED":
        from api.gateway.accounts import checkout_settings
        direct = upi.for_guest(principal.access, data["bill"])
        if direct:
            data["upi"] = direct
        # Not while the till is looking for a UPI payment: the guest would pay the same bill twice.
        if checkout_settings(principal.access["outlet_id"]) and not (direct and direct["claim"] == "CHECKING"):
            data["online_payment"] = True
    if receipts.available(data["bill"]):
        data["receipt_email"] = {"consent_version": receipts.CONSENT_VERSION}
    if whatsapp.available(data["bill"]):
        data["receipt_whatsapp"] = {"consent_version": whatsapp.CONSENT_VERSION}
    return Response(data)


@guest_route(["POST"])
def guest_upi_paid(request, principal):
    """The guest says they have paid the bill by UPI. Rings at the till; records no payment."""
    limits.UPI_CLAIM.hit(principal.access["table_id"])
    upi.claim(principal.access)
    return Response({"claim": "CHECKING"}, status=202)


@guest_route(["POST"], allow_revoked_for=("POST",), limit=limits.RECEIPT_GUEST)
def guest_bill_receipt(request, principal):
    limits.RECEIPT_IP.hit(limits.client_ip(request))
    serializer = receipts.ReceiptInput(data=request.data)
    serializer.is_valid(raise_exception=True)
    access = principal.access
    current = service.guest_bill_in_force(access)
    bill = one("SELECT id, status, paid_at, seller_trade_name, invoice_number FROM bill WHERE id = %s",
               [current["id"]]) if current else None
    receipts.send(bill, access, serializer.validated_data["email"], serializer.validated_data["consent_version"])
    response = Response({"status": "ACCEPTED"}, status=202)
    response["Cache-Control"] = "no-store"
    return response


@guest_route(["GET"], allow_revoked_for=("GET",), pdf=True)
def guest_bill_pdf(request, principal):
    limits.BILL_PDF_GUEST.hit(principal.id)
    bill = service.guest_bill_in_force(principal.access)
    if not bill:
        raise DomainError("BILL_NOT_FOUND", "There is no bill for this table yet.", 404)
    template = _template(request, principal.access["outlet_id"])
    return document.pdf_response(document.render(bill["id"], template), bill["invoice_number"])


@public_route(["GET"], limit=limits.BILL_SHARE, pdf=True)
def shared_bill(request, token):
    """One bill, for whoever holds the link. Unknown, expired and revoked tokens look the same."""
    bill_id = links.resolve(token)
    bill = one("SELECT outlet_id, invoice_number FROM bill WHERE id = %s", [bill_id]) if bill_id else None
    if not bill:
        raise DomainError("NOT_FOUND", "Not found.", 404)
    return document.pdf_response(document.render(bill_id, _template(request, bill["outlet_id"])), bill["invoice_number"])
