import { percent, rupees } from '../money'
import { BILL_WORDS, DOCUMENT_TITLE, METHOD_LABEL, type Bill, type Figures } from '@dinebridge/types/billing'
import './billing.css'

// A bill as figures: the estimate before issue, or an issued bill with its number and tenders.
// Read-only, and shared by the staff portal and the guest app. Every number comes from the API.
export default function BillView({ figures, bill, estimate = false }: { figures: Figures; bill?: Bill | null; estimate?: boolean }) {
  const lineDiscounts = figures.adjustments.filter(entry => entry.kind === 'LINE_DISCOUNT')
  const stateTax = figures.uses_utgst ? 'UTGST' : 'SGST'
  const showTax = figures.document_type === 'TAX_INVOICE'
  const seller = bill?.seller
  const words = { ...BILL_WORDS, ...seller?.bill_words }
  // A table already called "Table 06" is not printed as "Table Table 06".
  const table = bill && (bill.table_label.toLowerCase().startsWith(words.table.toLowerCase()) ? bill.table_label : `${words.table} ${bill.table_label}`)
  const address = seller && [seller.address_line1, seller.address_line2, seller.city, seller.pincode].filter(Boolean).join(', ')
  return <div className={`bill-view ${bill?.status === 'VOID' ? 'void' : ''}`} data-testid="bill-view">
    {seller && <header>
      {seller.logo_url && <img src={seller.logo_url} alt="" />}
      <strong>{seller.trade_name}</strong>
      {seller.bill_header && <p>{seller.bill_header}</p>}
      <small>{seller.legal_name !== seller.trade_name && <span>{seller.legal_name}</span>}
        {address && <span>{address}</span>}
        {seller.gstin && <span>GSTIN {seller.gstin}</span>}
        {seller.fssai_number && <span>FSSAI {seller.fssai_number}</span>}</small>
    </header>}
    <div className="bill-view-head">
      <strong><span data-testid="bill-title">{estimate ? 'Estimate' : DOCUMENT_TITLE[figures.document_type] || 'Bill'}</span>
        {bill && <span data-testid="bill-number">{bill.invoice_number}</span>}</strong>
      {bill && <span className={`bill-status ${bill.status.toLowerCase()}`} data-testid="bill-status">{bill.status === 'VOID' ? 'Cancelled' : bill.status === 'PAID' ? 'Paid' : 'Issued'}</span>}
    </div>
    {bill && <p className="bill-small">{table}, {new Date(bill.issued_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}</p>}
    {bill?.replaces_invoice_number && <p className="bill-small">Replaces {bill.replaces_invoice_number}</p>}
    {bill?.buyer.name && <p className="bill-small">Billed to {bill.buyer.name}{bill.buyer.gstin ? `, GSTIN ${bill.buyer.gstin}` : ''}</p>}
    <div className="bill-lines">{figures.lines.map(line => {
      const discount = lineDiscounts.find(entry => entry.order_line_id === line.order_line_id)
      return <div className="bill-line" key={line.order_line_id} data-testid="bill-line">
        <span>{line.quantity} × {line.item_name}{line.variant_name && line.variant_name !== 'Regular' ? ` (${line.variant_name})` : ''}
          {line.modifiers_text && <small>{line.modifiers_text}</small>}
          {line.complimentary_qty > 0 && <small data-testid="line-complimentary">Complimentary{line.complimentary_qty < line.quantity ? ` × ${line.complimentary_qty}` : ''}</small>}
          {discount && <small>Discount −{rupees(discount.amount_paise)}</small>}
        </span>
        <span>{rupees(line.gross_paise)}</span>
      </div>
    })}</div>
    <dl className="bill-totals">
      <div><dt>{words.subtotal}</dt><dd>{rupees(figures.gross_paise)}</dd></div>
      {figures.line_discount_paise > 0 && <div><dt>Complimentary and item discounts</dt><dd>−{rupees(figures.line_discount_paise)}</dd></div>}
      {figures.bill_discount_paise > 0 && <div data-testid="bill-discount"><dt>Discount</dt><dd>−{rupees(figures.bill_discount_paise)}</dd></div>}
      {figures.service_charge_paise > 0 && <div data-testid="bill-service-charge"><dt>Service charge (voluntary)</dt><dd>{rupees(figures.service_charge_paise)}</dd></div>}
      {showTax && <div><dt>Taxable value</dt><dd>{rupees(figures.taxable_paise)}</dd></div>}
      {showTax && figures.tax_groups.filter(group => group.rate_bp > 0).map(group => <div className="bill-tax" key={`${group.rate_bp}-${group.hsn_sac}`} data-testid="bill-tax-group">
        <dt>CGST @ {percent(group.rate_bp / 2)}<br />{stateTax} @ {percent(group.rate_bp / 2)}</dt>
        <dd>{rupees(group.cgst_paise)}<br />{rupees(group.sgst_paise + group.utgst_paise)}</dd>
      </div>)}
      {figures.round_off_paise !== 0 && <div><dt>Round-off</dt><dd>{figures.round_off_paise > 0 ? '+' : '−'}{rupees(Math.abs(figures.round_off_paise))}</dd></div>}
      <div className="bill-total"><dt>{words.total}</dt><dd data-testid="bill-total">{rupees(figures.total_paise)}</dd></div>
      {bill && bill.status !== 'VOID' && <div><dt>{words.paid}</dt><dd data-testid="bill-paid">{rupees(bill.paid_paise)}</dd></div>}
      {bill?.status === 'ISSUED' && <div className="bill-due"><dt>Due</dt><dd data-testid="bill-due">{rupees(bill.due_paise)}</dd></div>}
    </dl>
    {figures.prices_include_tax && <p className="bill-small">Prices are inclusive of GST.</p>}
    {bill && bill.payments.length > 0 && <ul className="bill-tenders" data-testid="bill-tenders">{bill.payments.map(payment => <li key={payment.id} className={payment.reversed || payment.amount_paise < 0 ? 'struck' : ''}>
      <span>{METHOD_LABEL[payment.method] || payment.method}{payment.reference ? `, ${payment.reference}` : ''}{payment.reverses_payment_id ? ' (reversal)' : payment.credit_note_id ? ' (refund)' : ''}</span>
      <span>{rupees(payment.amount_paise)}</span>
    </li>)}</ul>}
    {bill?.credit_note && <p className="bill-small bill-credit" data-testid="bill-credit-note">Credit note {bill.credit_note.credit_note_number}, {rupees(bill.credit_note.total_paise)}</p>}
    {seller?.bill_footer && <footer>{seller.bill_footer}</footer>}
  </div>
}
