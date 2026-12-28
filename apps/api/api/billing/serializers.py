"""Inputs of the billing routes."""
from rest_framework import serializers

PREFIX = r"^[A-Z0-9]{1,4}$"


class CertificateInput(serializers.Serializer):
    label = serializers.CharField(max_length=40)
    number = serializers.CharField(max_length=60)
    valid_until = serializers.DateField(required=False, allow_null=True)


class BillWordsInput(serializers.Serializer):
    table = serializers.CharField(max_length=24, allow_blank=True, required=False)
    subtotal = serializers.CharField(max_length=24, allow_blank=True, required=False)
    total = serializers.CharField(max_length=24, allow_blank=True, required=False)
    paid = serializers.CharField(max_length=24, allow_blank=True, required=False)


class LegalProfileInput(serializers.Serializer):
    # null or absent: the outlet has no profile yet. Otherwise the version the form was loaded with.
    expected_version = serializers.IntegerField(min_value=1, allow_null=True, required=False, default=None)
    registration_type = serializers.ChoiceField(choices=["REGULAR", "COMPOSITION", "UNREGISTERED"])
    legal_name = serializers.CharField(max_length=200)
    trade_name = serializers.CharField(max_length=200)
    gstin = serializers.CharField(max_length=15, allow_null=True, allow_blank=True, required=False, default=None)
    pan = serializers.RegexField(r"^[A-Z]{5}[0-9]{4}[A-Z]$", allow_null=True, required=False, default=None)
    fssai_number = serializers.RegexField(r"^[0-9]{14}$")
    address_line1 = serializers.CharField(max_length=200)
    address_line2 = serializers.CharField(max_length=200, allow_blank=True, required=False, default="")
    city = serializers.CharField(max_length=100)
    state_code = serializers.RegexField(r"^[0-9]{2}$")
    pincode = serializers.RegexField(r"^[1-9][0-9]{5}$")
    phone = serializers.CharField(max_length=40, allow_blank=True, required=False, default="")
    email = serializers.EmailField(max_length=254, allow_blank=True, required=False, default="")
    certificates = CertificateInput(many=True, required=False, default=list)
    bill_header = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")
    bill_footer = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")
    # What this outlet calls four words on its bills. Absent or blank: the usual word.
    bill_words = BillWordsInput(required=False, default=dict)
    bill_logo_asset_id = serializers.UUIDField(allow_null=True, required=False, default=None)
    serves_alcohol = serializers.BooleanField(required=False, default=False)

    def validate_gstin(self, value):
        return (value or "").strip().upper() or None

    def validate_certificates(self, value):
        if len(value) > 6:
            raise serializers.ValidationError("A bill can carry at most 6 certificates.")
        return value


class BillingSettingsInput(serializers.Serializer):
    expected_version = serializers.IntegerField(min_value=1)
    acknowledge_service_charge_notice = serializers.BooleanField(required=False)
    billing_mode = serializers.ChoiceField(choices=["EXTERNAL", "DINEBRIDGE"], required=False)
    prices_include_tax = serializers.BooleanField(required=False)
    default_tax_category_id = serializers.UUIDField(allow_null=True, required=False)
    round_to_rupee = serializers.BooleanField(required=False)
    service_charge_enabled = serializers.BooleanField(required=False)
    service_charge_bp = serializers.IntegerField(min_value=0, max_value=2000, required=False)
    tip_enabled = serializers.BooleanField(required=False)
    cashier_discount_limit_bp = serializers.IntegerField(min_value=0, max_value=10000, required=False)
    invoice_prefix = serializers.RegexField(PREFIX, required=False)
    credit_note_prefix = serializers.RegexField(PREFIX, required=False)
    einvoice_applicable = serializers.BooleanField(required=False)
    default_bill_template = serializers.ChoiceField(choices=["A4", "THERMAL_80"], required=False)
    share_link_days = serializers.IntegerField(min_value=1, max_value=90, required=False)
    day_start = serializers.TimeField(required=False)
    upi_id = serializers.RegexField(r"^[A-Za-z0-9._-]{2,64}@[A-Za-z][A-Za-z0-9.-]{1,63}\Z", allow_blank=True, required=False,
                                    error_messages={"invalid": "Enter a UPI ID such as restaurant@okhdfcbank."})


class TaxCategoryInput(serializers.Serializer):
    code = serializers.RegexField(r"^[A-Z0-9_]{2,20}$")
    name = serializers.CharField(max_length=120)
    rate_bp = serializers.IntegerField(min_value=0, max_value=4000)
    hsn_sac = serializers.RegexField(r"^[0-9]{4,8}$")

    def validate_rate_bp(self, value):
        if value % 2:
            raise serializers.ValidationError("The rate must be an even number of basis points, so that CGST and "
                                              "SGST are equal halves.")
        return value


class TaxCategoryUpdateInput(serializers.Serializer):
    name = serializers.CharField(max_length=120, required=False)
    active = serializers.BooleanField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Provide name or active.")
        return attrs


METHODS = ["CASH", "CARD_OFFLINE", "UPI_OFFLINE", "OTHER"]


class AdjustmentInput(serializers.Serializer):
    kind = serializers.ChoiceField(choices=["BILL_DISCOUNT", "LINE_DISCOUNT", "COMPLIMENTARY", "SERVICE_CHARGE"])
    order_line_id = serializers.UUIDField(required=False, allow_null=True)
    method = serializers.ChoiceField(choices=["PERCENT", "FIXED"], required=False, allow_null=True)
    value_bp = serializers.IntegerField(min_value=1, max_value=10000, required=False, allow_null=True)
    value_paise = serializers.IntegerField(min_value=1, max_value=10**10, required=False, allow_null=True)
    units = serializers.IntegerField(min_value=1, max_value=20, required=False, allow_null=True)
    reason = serializers.CharField(max_length=200, allow_blank=True, required=False, default="")

    def validate(self, attrs):
        kind = attrs["kind"]
        if kind in ("LINE_DISCOUNT", "COMPLIMENTARY") and not attrs.get("order_line_id"):
            raise serializers.ValidationError({"order_line_id": "Choose the dish this applies to."})
        if kind == "COMPLIMENTARY" and not attrs.get("units"):
            raise serializers.ValidationError({"units": "Say how many are complimentary."})
        if kind in ("BILL_DISCOUNT", "LINE_DISCOUNT"):
            value = {"PERCENT": "value_bp", "FIXED": "value_paise"}.get(attrs.get("method"))
            if not value or not attrs.get(value):
                raise serializers.ValidationError({"method": "A discount is PERCENT with value_bp or FIXED with value_paise."})
        return attrs


class IssueInput(serializers.Serializer):
    expected_total_paise = serializers.IntegerField(min_value=0)
    buyer_name = serializers.CharField(max_length=200, allow_blank=True, required=False, default="")
    buyer_gstin = serializers.CharField(max_length=15, allow_blank=True, required=False, default="")
    buyer_address = serializers.CharField(max_length=500, allow_blank=True, required=False, default="")

    def validate_buyer_gstin(self, value):
        from api.billing import gstin
        value = value.strip().upper()
        if value and not gstin.valid_buyer(value):
            raise serializers.ValidationError("This GSTIN is not well formed. Check it for a typing mistake.")
        return value


class BillListInput(serializers.Serializer):
    date = serializers.DateField(required=False, allow_null=True, default=None)
    status = serializers.ChoiceField(choices=["ISSUED", "PAID", "VOID"], required=False, allow_null=True, default=None)


class TenderInput(serializers.Serializer):
    method = serializers.ChoiceField(choices=METHODS)
    amount_paise = serializers.IntegerField(min_value=1, max_value=10**10)
    reference = serializers.CharField(max_length=100, allow_blank=True, required=False, default="")

    def validate(self, attrs):
        if attrs["method"] == "OTHER" and not attrs["reference"].strip():
            raise serializers.ValidationError({"reference": "Name the payment method."})
        return attrs


class TipWithPaymentInput(serializers.Serializer):
    amount_paise = serializers.IntegerField(min_value=1, max_value=10**10)
    tender_no = serializers.IntegerField(min_value=1, max_value=10, required=False, default=1)
    staff_user_id = serializers.UUIDField(required=False, allow_null=True, default=None)


class PaymentInput(serializers.Serializer):
    tenders = TenderInput(many=True)
    tip = TipWithPaymentInput(required=False, allow_null=True, default=None)

    def validate_tenders(self, value):
        if not 1 <= len(value) <= 10:
            raise serializers.ValidationError("A payment has 1 to 10 tenders.")
        return value


class ReplacementInput(serializers.Serializer):
    method = serializers.ChoiceField(choices=METHODS)
    reference = serializers.CharField(max_length=100, allow_blank=True, required=False, default="")

    def validate(self, attrs):
        if attrs["method"] == "OTHER" and not attrs["reference"].strip():
            raise serializers.ValidationError({"reference": "Name the payment method."})
        return attrs


class ReverseInput(serializers.Serializer):
    reason = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")
    replacement = ReplacementInput(required=False, allow_null=True, default=None)


class TipInput(serializers.Serializer):
    amount_paise = serializers.IntegerField(min_value=1, max_value=10**10)
    method = serializers.ChoiceField(choices=METHODS)
    staff_user_id = serializers.UUIDField(required=False, allow_null=True, default=None)


class UpiAnswerInput(serializers.Serializer):
    claim_id = serializers.UUIDField()
    received = serializers.BooleanField()


class ReasonInput(serializers.Serializer):
    reason = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")


class CreditNoteInput(serializers.Serializer):
    reason = serializers.CharField(max_length=300, allow_blank=True, required=False, default="")
    via = serializers.ChoiceField(["COUNTER", "GATEWAY"], required=False, default="COUNTER")
    refunds = TenderInput(many=True, required=False, default=list)

    def validate_refunds(self, value):
        if len(value) > 10:
            raise serializers.ValidationError("A credit note has at most 10 refund tenders.")
        return value
