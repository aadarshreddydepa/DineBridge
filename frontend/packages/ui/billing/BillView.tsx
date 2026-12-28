import type { ReactNode } from 'react'
import { amount, percent, rupees } from '../money'
import { BILL_WORDS, DOCUMENT_TITLE, METHOD_LABEL, type Bill, type BillLine, type Figures } from '@dinebridge/types/billing'
import './billing.css'

// The bill as the 80 mm roll prints it: the same words, order and measures as bill.html and
// thermal.css in apps/api/api/billing/templates/billing/v2. Change them together. Before issue it
// is an estimate, with no seller or number. Read-only, and shared by the staff portal and the guest
// app. Every number comes from the API.
export default function BillView({ figures, bill, estimate = false }: { figures: Figures; bill?: Bill | null; estimate?: boolean }) {
  const taxInvoice = figures.document_type === 'TAX_INVOICE'
  const stateTax = figures.uses_utgst ? 'UTGST' : 'SGST'
  const discount = figures.adjustments.find(entry => entry.kind === 'BILL_DISCOUNT')
  const seller = bill?.seller
  const words = { ...BILL_WORDS, paid: 'PAID', ...seller?.bill_words }
  const cancelled = bill?.status === 'VOID'
  // A mistake and its correction cancel out: neither is printed.
  const tenders = bill?.payments.filter(payment => !payment.reversed && !payment.reverses_payment_id) || []
  return <div className="bill-roll"><div className={`bill-view ${cancelled ? 'void' : ''}`} data-testid="bill-view">
    {bill && figures.document_type === 'BILL_OF_SUPPLY' && <p className="bill-composition">composition taxable person, not eligible to collect tax on supplies</p>}
    {seller && <header>
      {seller.logo_url && <img src={seller.logo_url} alt="" />}
      <strong>{seller.trade_name}</strong>
      {seller.bill_header && <p>{seller.bill_header}</p>}
      <div className="bill-legal">{[
        seller.legal_name !== seller.trade_name && seller.legal_name,
        seller.address_line1, seller.address_line2,
        [[seller.city, seller.state_name].filter(Boolean).join(', '), seller.pincode].filter(Boolean).join(' '),
        seller.phone, seller.email,
        seller.gstin ? `GSTIN: ${seller.gstin}` : seller.pan && `PAN: ${seller.pan}`,
        `FSSAI Lic. No. ${seller.fssai_number}`,
        ...(seller.certificates || []).map(entry => `${entry.label}: ${entry.number}`),
      ].filter(Boolean).map((part, index) => <p key={index}>{part}</p>)}</div>
    </header>}
    <section className="bill-document">
      <strong className="bill-title" data-testid="bill-title">{estimate ? 'Estimate' : DOCUMENT_TITLE[figures.document_type] || 'Bill'}</strong>
      {cancelled && <p className="bill-cancelled" data-testid="bill-status">CANCELLED</p>}
      {bill && <dl>
        <Row label="No." id="bill-number">{bill.invoice_number}</Row>
        <Row label="Date">{printedTime(bill.issued_at, bill.timezone)}</Row>
        <Row label={words.table}>{bill.table_label}</Row>
        {bill.replaces_invoice_number && <Row label="Replaces">{bill.replaces_invoice_number}</Row>}
        {taxInvoice && <Row label="Place of supply">{bill.seller.state_name} ({bill.seller.state_code})</Row>}
      </dl>}
      {bill && (bill.buyer.name || bill.buyer.gstin) && <div className="bill-buyer">
        <strong>Billed to</strong>
        {bill.buyer.name && <p>{bill.buyer.name}</p>}
        {bill.buyer.address && <p>{bill.buyer.address}</p>}
        {bill.buyer.gstin && <p>GSTIN: {bill.buyer.gstin}</p>}
      </div>}
    </section>
    <div className="bill-lines">{printedLines(figures.lines).map(line => {
      const complimentary = line.unit_price_paise * line.complimentary_qty
      const itemDiscount = line.line_discount_paise - complimentary
      return <div className="bill-line" key={line.line_no} data-testid="bill-line">
        <div>{line.item_name}{line.variant_name && line.variant_name !== 'Regular' ? `, ${line.variant_name}` : ''}
          <small>{line.quantity} × {amount(line.unit_price_paise)}, SAC {line.hsn_sac}</small>
          {line.modifiers_text && <small>{line.modifiers_text}</small>}
          {line.complimentary_qty > 0 && <small data-testid="line-complimentary">Complimentary × {line.complimentary_qty}: -{amount(complimentary)}</small>}
          {itemDiscount > 0 && <small>Item discount: -{amount(itemDiscount)}</small>}
        </div>
        <span>{amount(line.gross_paise)}</span>
      </div>
    })}</div>
    <dl className="bill-totals">
      <Row label={words.subtotal}>{amount(figures.gross_paise)}</Row>
      {figures.line_discount_paise > 0 && <Row label="Complimentary and item discounts">-{amount(figures.line_discount_paise)}</Row>}
      {figures.bill_discount_paise > 0 && <Row id="bill-discount"
        label={discount?.method === 'PERCENT' && discount.value_bp ? `Discount (${percent(discount.value_bp)})` : 'Discount'}>-{amount(figures.bill_discount_paise)}</Row>}
      {figures.service_charge_paise > 0 && <Row label="Service charge (voluntary)" id="bill-service-charge">{amount(figures.service_charge_paise)}</Row>}
      {taxInvoice && <Row label="Taxable value">{amount(figures.taxable_paise)}</Row>}
      {taxInvoice && figures.tax_groups.map(group => <div className="bill-tax" key={`${group.rate_bp}-${group.hsn_sac}`} data-testid="bill-tax-group">
        <Row label={`CGST @ ${percent(group.rate_bp / 2)}`}>{amount(group.cgst_paise)}</Row>
        <Row label={`${stateTax} @ ${percent(group.rate_bp / 2)}`}>{amount(group.sgst_paise + group.utgst_paise)}</Row>
      </div>)}
      {figures.round_off_paise !== 0 && <Row label="Round-off">{figures.round_off_paise > 0 ? '+' : ''}{amount(figures.round_off_paise)}</Row>}
      <Row label={words.total} id="bill-total" className="bill-total">{rupees(figures.total_paise)}</Row>
    </dl>
    {(bill || figures.prices_include_tax) && <div className="bill-notes">
      {bill && <p>{bill.total_words}</p>}
      {figures.prices_include_tax && <p>Prices are inclusive of GST</p>}
      {bill && taxInvoice && <p>Tax is not payable on reverse charge</p>}
    </div>}
    {bill && (tenders.length > 0 || bill.due_paise > 0 || bill.status === 'PAID' || bill.credit_note) && <section className="bill-payment">
      <strong>Payment</strong>
      <dl data-testid="bill-tenders">{tenders.map(payment => {
        const label = payment.method === 'OTHER' ? payment.reference : payment.method === 'CARD_OFFLINE' ? 'Card' : METHOD_LABEL[payment.method]
        return <Row key={payment.id} label={<>{payment.credit_note_id ? `Refund (${label})` : label}
          {payment.method !== 'OTHER' && payment.reference && <small> {payment.reference}</small>}</>}>{amount(payment.amount_paise)}</Row>
      })}</dl>
      {bill.due_paise > 0 && <dl><Row label="Amount due" id="bill-due" className="bill-due">{rupees(bill.due_paise)}</Row></dl>}
      {bill.status === 'PAID' && bill.paid_at && <p className="bill-paid" data-testid="bill-status">{words.paid} {printedTime(bill.paid_at, bill.timezone)}</p>}
      {bill.credit_note && <p data-testid="bill-credit-note">{bill.seller.registration_type === 'REGULAR' ? 'Credit Note' : 'Refund Note'} {bill.credit_note.credit_note_number} dated {printedTime(bill.credit_note.issued_at, bill.timezone)}</p>}
    </section>}
    {bill && <footer>
      {bill.seller.bill_footer && <p className="bill-thanks">{bill.seller.bill_footer}</p>}
      <p>This is a computer-generated document and does not require a signature.</p>
    </footer>}
  </div></div>
}

function Row({ label, id, className, children }: { label: ReactNode; id?: string; className?: string; children: ReactNode }) {
  return <div className={className}><dt>{label}</dt><dd data-testid={id}>{children}</dd></div>
}

// Identical lines are printed as one, as document.py does.
function printedLines(lines: BillLine[]) {
  const shown = new Map<string, BillLine>()
  for (const line of lines) {
    const key = line.line_discount_paise || line.complimentary_qty ? String(line.line_no)
      : JSON.stringify([line.item_name, line.variant_name, line.modifiers_text, line.hsn_sac, line.tax_rate_bp, line.unit_price_paise])
    const same = shown.get(key)
    shown.set(key, same ? { ...same, quantity: same.quantity + line.quantity, gross_paise: same.gross_paise + line.gross_paise } : line)
  }
  return [...shown.values()]
}

// 24 Dec 2026, 10:31 PM by the restaurant's clock, whatever zone the phone is set to.
function printedTime(moment: string, timeZone: string) {
  const parts = new Intl.DateTimeFormat('en-US', { timeZone, day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: true }).formatToParts(new Date(moment))
  const part = Object.fromEntries(parts.map(({ type, value }) => [type, value]))
  return `${part.day} ${part.month} ${part.year}, ${part.hour}:${part.minute} ${part.dayPeriod}`
}
