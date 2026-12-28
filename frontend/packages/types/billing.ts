// Shapes of the billing API (docs/api.md, "Billing"). Amounts are integer paise.
export type RegistrationType = 'REGULAR' | 'COMPOSITION' | 'UNREGISTERED'
export type BillingMode = 'EXTERNAL' | 'DINEBRIDGE'
export type BillTemplate = 'A4' | 'THERMAL_80'
export type AdjustmentKind = 'BILL_DISCOUNT' | 'LINE_DISCOUNT' | 'COMPLIMENTARY' | 'SERVICE_CHARGE'
export type PaymentMethod = 'CASH' | 'CARD_OFFLINE' | 'UPI_OFFLINE' | 'OTHER' | 'CARD_ONLINE' | 'UPI_ONLINE' | 'OTHER_ONLINE'
export type Certificate = { label: string; number: string; valid_until?: string }

// What an outlet calls four words on its bills. An absent word keeps its usual name.
export type BillWord = 'table' | 'subtotal' | 'total' | 'paid'
export type BillWords = Partial<Record<BillWord, string>>

export type TaxCategory = { id: string; code: string; name: string; rate_bp: number; hsn_sac: string; active: boolean }
export type GstState = { code: string; name: string; uses_utgst: boolean }

export type LegalProfile = {
  outlet_id: string; registration_type: RegistrationType; legal_name: string; trade_name: string
  gstin: string | null; pan: string | null; fssai_number: string
  address_line1: string; address_line2: string; city: string; state_code: string; state_name: string; pincode: string
  phone: string; email: string; certificates: Certificate[]; bill_header: string; bill_footer: string
  bill_words: BillWords; bill_logo_asset_id: string | null; serves_alcohol: boolean; version: number; updated_at: string
}
export type LegalProfileInput = Omit<LegalProfile, 'outlet_id' | 'state_name' | 'version' | 'updated_at'> & { expected_version: number | null }
// GET and PUT /staff/outlets/{id}/legal-profile
export type LegalProfileResponse = { outlet_id: string; profile: LegalProfile | null; states: GstState[]; suggested_legal_name: string }

export type BillingSettings = {
  billing_mode: BillingMode; prices_include_tax: boolean; default_tax_category_id: string | null; round_to_rupee: boolean
  service_charge_enabled: boolean; service_charge_bp: number; tip_enabled: boolean; cashier_discount_limit_bp: number
  invoice_prefix: string; credit_note_prefix: string; einvoice_applicable: boolean; default_bill_template: BillTemplate
  share_link_days: number; day_start: string; upi_id: string; version: number
}
// GET and PATCH /staff/outlets/{id}/billing-settings
export type BillingSettingsResponse = {
  outlet_id: string; settings: BillingSettings; tax_categories: TaxCategory[]
  missing: ('LEGAL_PROFILE' | 'DEFAULT_TAX_CATEGORY')[]
  next_invoice_number: string | null; next_credit_note_number: string | null
}

export type BillLine = {
  line_no: number; order_line_id: string; item_name: string; variant_name: string; modifiers_text: string
  hsn_sac: string; tax_rate_bp: number; unit_price_paise: number; quantity: number; complimentary_qty: number
  gross_paise: number; line_discount_paise: number; bill_discount_share_paise: number; net_paise: number
}
export type TaxGroup = {
  rate_bp: number; hsn_sac: string; base_paise: number; service_charge_share_paise: number
  taxable_paise: number; cgst_paise: number; sgst_paise: number; utgst_paise: number
}
export type AppliedAdjustment = {
  kind: AdjustmentKind; order_line_id: string | null; method: 'PERCENT' | 'FIXED' | null
  value_bp: number | null; value_paise: number | null; units: number | null; amount_paise: number
}
// What a bill comes to: the estimate before issue, and part of every issued bill.
export type Figures = {
  document_type: 'TAX_INVOICE' | 'BILL_OF_SUPPLY' | 'BILL'; prices_include_tax: boolean; round_to_rupee: boolean; uses_utgst: boolean
  lines: BillLine[]; tax_groups: TaxGroup[]; adjustments: AppliedAdjustment[]
  gross_paise: number; line_discount_paise: number; bill_discount_paise: number; net_paise: number; service_charge_paise: number
  taxable_paise: number; cgst_paise: number; sgst_paise: number; utgst_paise: number; round_off_paise: number; total_paise: number
}
// amount_paise is negative for a reversal or a refund.
export type Payment = {
  id: string; method: PaymentMethod; amount_paise: number; reference: string; received_at: string
  reverses_payment_id: string | null; credit_note_id: string | null; reversed: boolean
}
export type Bill = Figures & {
  id: string; visit_id: string; status: 'ISSUED' | 'PAID' | 'VOID'; invoice_number: string; sequence_in_visit: number
  replaces_invoice_number: string | null; table_label: string; issued_at: string; timezone: string; business_date: string
  // Everything after state_code is read from the snapshot frozen at issue, and may be absent there.
  seller: {
    registration_type: RegistrationType; legal_name: string; trade_name: string; gstin: string | null; fssai_number: string
    state_code: string; state_name: string | null; address_line1: string | null; address_line2: string | null; city: string | null; pincode: string | null
    phone: string | null; email: string | null; pan: string | null; certificates: Certificate[] | null; bill_header: string | null; bill_footer: string | null
    bill_words: BillWords | null; logo_url: string | null
  }
  buyer: { name: string | null; gstin: string | null; address: string | null }
  total_words: string
  paid_paise: number; due_paise: number; paid_at: string | null; voided_at: string | null; void_reason?: string | null
  payments: Payment[]
  credit_note: { id: string; credit_note_number: string; issued_at: string; total_paise: number; reason?: string } | null
}
// A name is null when the account behind it cannot be read any more.
export type Tip = {
  id: string; amount_paise: number; method: PaymentMethod; recorded_at: string; reverses_tip_id: string | null; reversed: boolean
  shares: { staff_user_id: string; full_name: string | null; amount_paise: number; basis: 'SERVED_UNITS' | 'MANUAL' }[]
}
export type VisitAdjustment = {
  id: string; kind: AdjustmentKind; order_line_id: string | null; method: 'PERCENT' | 'FIXED' | null
  value_bp: number | null; value_paise: number | null; units: number | null; reason: string
  created_by_id: string; created_by_name: string | null; created_at: string
}
export type Blocker = 'BILLING_MODE_EXTERNAL' | 'LEGAL_PROFILE_MISSING' | 'TAX_SETTINGS_MISSING' | 'VISIT_NOT_IN_CHECKOUT' | 'OUTSTANDING_UNITS' | 'NO_BILLABLE_UNITS'
// GET /staff/visits/{id}/bill, and the answer of every request that changes a visit's bill before it is issued.
export type VisitBill = {
  visit_id: string; visit_status: 'PENDING' | 'OPEN' | 'CHECKOUT' | 'CLOSED' | 'VOID'; table_label: string; mode: BillingMode
  preview: Figures | null; bill: Bill | null
  receipt_whatsapp?: { consent_version: string }
  adjustments: VisitAdjustment[]; payments: Payment[]; tips: Tip[]; online_pending_paise?: number
  previous_bills: { id: string; invoice_number: string; total_paise: number; issued_at: string; voided_at: string; void_reason: string | null }[]
  blockers: Blocker[]; buyer_details_required: boolean
  settings: { service_charge_enabled: boolean; service_charge_bp: number; tip_enabled: boolean; cashier_discount_limit_bp: number; default_bill_template: BillTemplate }
  served_by: { user_id: string; full_name: string | null; units: number }[]
  staff: { user_id: string; full_name: string }[]
}
// The answer of every request that acts on an issued bill.
export type BillDetail = { bill: Bill; tips: Tip[]; visit_closed: boolean }
export type BillSummary = {
  id: string; visit_id: string; invoice_number: string; status: 'ISSUED' | 'PAID' | 'VOID'; table_label: string
  total_paise: number; paid_paise: number; due_paise: number; issued_at: string; credit_note_number: string | null
}
// GET /api/v1/bill: the guest's own table.
export type GuestBill = {
  online_payment?: boolean
  // Paying the issued bill by UPI, straight to the restaurant. claim: what became of the guest's "I have paid".
  upi?: { upi_id: string; payee: string; amount_paise: number; link: string; claim: 'CHECKING' | 'NOT_FOUND' | null }
  receipt_email?: { consent_version: string }
  receipt_whatsapp?: { consent_version: string }
  mode: BillingMode; table_label: string; visit_status: 'OPEN' | 'CHECKOUT' | 'CLOSED' | null
  estimate: Figures | null; bill: Bill | null
}
// The `billing` part of GET /outlets/{id}/config: all of it is printed on every bill.
export type PublicBilling = {
  mode: BillingMode; prices_include_tax: boolean
  legal: { legal_name: string; trade_name: string; gstin: string | null; fssai_number: string; address: string; certificates: Certificate[] } | null
}

export const METHOD_LABEL: Record<PaymentMethod, string> = { CASH: 'Cash', CARD_OFFLINE: 'Card machine', UPI_OFFLINE: 'UPI', OTHER: 'Other', CARD_ONLINE: 'Card online', UPI_ONLINE: 'UPI online', OTHER_ONLINE: 'Online payment' }
export const BILL_WORDS: Record<BillWord, string> = { table: 'Table', subtotal: 'Subtotal', total: 'Total', paid: 'Paid' }
export const DOCUMENT_TITLE: Record<Figures['document_type'], string> = { TAX_INVOICE: 'Tax Invoice', BILL_OF_SUPPLY: 'Bill of Supply', BILL: 'Bill' }
