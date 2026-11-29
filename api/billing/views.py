"""Staff, guest and public routes of billing."""
from rest_framework.response import Response

from api.billing import config, service
from api.billing.payments import PaymentService
from api.billing.serializers import (AdjustmentInput, BillingSettingsInput, BillListInput, CreditNoteInput,
                                     IssueInput, LegalProfileInput, PaymentInput, ReasonInput, ReverseInput,
                                     TaxCategoryInput, TaxCategoryUpdateInput, TipInput)
from api.security import limits
from api.security.policy import MANAGERS, AccessPolicy, staff_route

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
    return Response(service.visit_bill(visit_id), status=status)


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
    return Response(service.bill_detail(bill_id))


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
    return _answer(*PaymentService.credit_note(bill_id, principal.id, data["reason"], data["refunds"], _key(request)))


@staff_route(["POST"], entity="visit", roles=MANAGERS, limit=limits.BILL_WRITE)
def visit_close_empty(request, principal, target, visit_id):
    service.close_empty(visit_id, principal.id)
    return Response({"visit_id": visit_id, "status": "CLOSED"})
