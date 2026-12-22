import { confirmAction } from '@dinebridge/ui/confirmAction'
import { useEffect, useRef, useState } from 'react'
import { CreditCard, Download, Printer, Share2 } from 'lucide-react'
import { api, apiUrl } from '@dinebridge/api-client'
import BillView from '@dinebridge/ui/billing/BillView'
import WhatsAppReceipt from '@dinebridge/ui/billing/WhatsAppReceipt'
import { METHOD_LABEL, type BillDetail, type BillTemplate, type Blocker, type Payment, type VisitAdjustment, type VisitBill as VisitBillData } from '@dinebridge/types/billing'
import { percent, rupees } from '@dinebridge/ui/money'
import { AdjustmentDialog, CreditNoteDialog, KIND_LABEL, ReverseDialog, ShareDialog, TipDialog, VoidDialog, kindsFor } from './BillDialogs'
import PaymentSheet from './PaymentSheet'
import { firstName } from './time'
import type { Act, StaffUser } from '@dinebridge/workspace/types'
import './visit-bill.css'

const BLOCKER: Record<Blocker, string> = {
  BILLING_MODE_EXTERNAL: 'This outlet bills on its own system.',
  LEGAL_PROFILE_MISSING: 'The owner has not completed the legal profile in Settings.',
  TAX_SETTINGS_MISSING: 'The owner has not chosen a default tax category in Settings.',
  VISIT_NOT_IN_CHECKOUT: 'Start checkout to issue the bill.',
  OUTSTANDING_UNITS: 'Something is still in the kitchen or at the pass: serve or cancel every item first.',
  NO_BILLABLE_UNITS: 'Nothing on this table is billable.',
}
type Open = null | { kind: 'adjust' } | { kind: 'pay' } | { kind: 'void' } | { kind: 'credit' } | { kind: 'tip' }
  | { kind: 'reverse'; payment: Payment } | { kind: 'share'; link: { url: string; expires_at: string } }

const valueOf = (entry: VisitAdjustment) => entry.kind === 'COMPLIMENTARY' ? `${entry.units} on the house`
  : entry.value_bp != null ? percent(entry.value_bp) : rupees(entry.value_paise || 0)
export const pdfUrl = (billId: string, template: BillTemplate) => apiUrl(`/api/v1/staff/bills/${billId}/pdf?template=${template}`)

// The bill of one visit, from running estimate to paid bill. Everything shown comes from
// GET /staff/visits/{id}/bill, refetched on every `tick` (each refresh of the portal, so also on
// every stream event); every figure is the server's, and nothing is shown as done before the
// server has said so.
export default function VisitBill({ expectedBillId, visitId, me, canBill, canManage, tick, busy, act, onChanged, onClosed }: {
  expectedBillId?: string; visitId: string; me: StaffUser; canBill: boolean; canManage: boolean; tick: number; busy: boolean; act: Act
  onChanged?: () => void; onClosed?: () => void
}) {
  const [data, setData] = useState<VisitBillData | null>(null)
  const [error, setError] = useState('')
  // What the API said to the last request made here. Unlike the portal's toast it stays until the
  // next attempt, in the dialog that made the request or above the bill.
  const [refusal, setRefusal] = useState('')
  const [open, setOpen] = useState<Open>(null)
  const [buyerOpen, setBuyerOpen] = useState(false)
  const [buyer, setBuyer] = useState({ name: '', gstin: '', address: '' })
  // One request at a time from this panel, also for two taps that land before `busy` is drawn.
  const inFlight = useRef(false)

  useEffect(() => {
    let live = true
    api.get<VisitBillData>(`/api/v1/staff/visits/${visitId}/bill`).then(next => {
      if (!live) return
      setData(next); setError('')
      // Paid, perhaps at another till: the table is free again.
      if (onClosed && (next.visit_status === 'CLOSED' || next.visit_status === 'VOID')) onClosed()
    }).catch(failure => { if (live) setError((failure as Error).message) })
    return () => { live = false }
  }, [visitId, tick])
  useEffect(() => { setOpen(null); setRefusal(''); setBuyerOpen(false); setBuyer({ name: '', gstin: '', address: '' }) }, [visitId])

  if (error && !data) return <div className="staff-alert error" role="alert">{error}</div>
  if (!data) return <div className="staff-empty compact">Loading the bill…</div>

  if (expectedBillId && data.bill?.id !== expectedBillId) return <p role="alert">This invoice is no longer active. Close and reopen the bill list.</p>

  // One request, then the fresh snapshots whether it worked or not: a 409 (the bill changed, or
  // someone else was paid first) must leave the screen showing what is true now.
  async function run<T>(work: () => Promise<T>, success: string, keepOpen = false) {
    if (inFlight.current) return null
    inFlight.current = true
    setRefusal('')
    try {
      const result = await act(async () => {
        try { return await work() } catch (failure) { setRefusal((failure as Error).message); throw failure }
      }, success)
      if (result !== null) { if (!keepOpen) setOpen(null); onChanged?.() }
      return result
    } finally { inFlight.current = false }
  }
  const close = () => { setOpen(null); setRefusal('') }
  const show = (next: Exclude<Open, null>) => { setRefusal(''); setOpen(next) }
  const visit = `/api/v1/staff/visits/${visitId}`
  const { bill, preview } = data
  const ordering = data.visit_status === 'OPEN' || data.visit_status === 'CHECKOUT'
  const blockers = data.blockers.filter(code => !(code === 'VISIT_NOT_IN_CHECKOUT' && data.visit_status === 'OPEN'))
  const kinds = kindsFor(canManage, data.settings, data.adjustments.filter(entry => !entry.order_line_id).map(entry => entry.kind))
  const buyerMissing = data.buyer_details_required && (!buyer.name.trim() || !buyer.address.trim())
  const lineName = (id: string | null) => preview?.lines.find(line => line.order_line_id === id)?.item_name
  const standing = bill ? bill.payments.filter(payment => payment.amount_paise > 0 && !payment.reversed) : []

  async function issue() {
    if (!preview) return
    // A bill cannot be edited once it has its number: the total is confirmed first, and sent
    // along, so a bill that changed meanwhile is refused (409 BILL_CHANGED) instead of issued.
    if (!(await confirmAction('Issue bill', `Issue the bill for ${rupees(preview.total_paise)}? This uses the next bill number. The bill cannot be edited once issued.`))) return
    void run(() => api.post<VisitBillData>(`${visit}/bill`, {
      expected_total_paise: preview.total_paise,
      ...(buyer.name.trim() ? { buyer_name: buyer.name.trim() } : {}), ...(buyer.gstin.trim() ? { buyer_gstin: buyer.gstin.trim().toUpperCase() } : {}),
      ...(buyer.address.trim() ? { buyer_address: buyer.address.trim() } : {}),
    }), 'Bill issued.')
  }
  async function share() {
    if (!bill) return
    const link = await run(() => api.post<{ url: string; expires_at: string }>(`/api/v1/staff/bills/${bill.id}/share-links`, {}), '', true)
    if (link?.url) setOpen({ kind: 'share', link })
  }
  async function revoke() {
    if (!bill || !(await confirmAction('Revoke links', 'All shared links to this bill will stop working, including links already sent to guests.', { danger: true }))) return
    void run(() => api.delete(`/api/v1/staff/bills/${bill.id}/share-links`), 'Every link to this bill has stopped working.')
  }

  return <div className="vb" data-testid="visit-bill" data-state={bill ? bill.status : data.visit_status}>
    {error && <div className="staff-alert error" role="alert">{error}</div>}
    {refusal && !open && <div className="staff-alert error vb-error" role="alert" data-testid="bill-refusal">{refusal}</div>}
    {!bill && <>
      {preview ? <BillView figures={preview} estimate /> : <div className="staff-empty compact" data-testid="no-estimate">{blockers.length ? BLOCKER[blockers[0]] || blockers[0] : 'Nothing to bill yet.'}</div>}
      {preview && <p className="vb-hint">An estimate until the bill is issued: it follows the order and the changes below.</p>}
      {data.adjustments.length > 0 && <ul className="vb-adjustments" data-testid="adjustments">{data.adjustments.map(entry => <li key={entry.id} data-testid="adjustment-row">
        <span><strong>{KIND_LABEL[entry.kind] || entry.kind}{entry.order_line_id ? ` · ${lineName(entry.order_line_id) || 'item'}` : ''} · {valueOf(entry)}</strong><small>{firstName(entry.created_by_name)}{entry.reason ? ` · ${entry.reason}` : ''}</small></span>
        {ordering && canBill && (canManage || entry.created_by_id === me.id) && <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => void run(() => api.delete<VisitBillData>(`/api/v1/staff/adjustments/${entry.id}`), 'Removed.')} data-testid="remove-adjustment">Remove</button>}
      </li>)}</ul>}
      {preview && blockers.length > 0 && data.visit_status === 'CHECKOUT' && <ul className="vb-blockers" data-testid="blockers">{blockers.map(code => <li key={code}>{BLOCKER[code] || code}</li>)}</ul>}
      {canBill && ordering && <div className="vb-actions">
        {preview && kinds.length > 0 && <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => show({ kind: 'adjust' })} data-testid="add-adjustment">Discount, complimentary or service charge</button>}
        {data.visit_status === 'OPEN' && <button type="button" className="staff-primary vb-action" disabled={busy} onClick={() => void run(() => api.post(`${visit}/checkout`, {}), 'Checkout started.')} data-testid="start-checkout"><CreditCard size={17} /> Start checkout</button>}
        {data.visit_status === 'CHECKOUT' && <>
          <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => void run(() => api.post(`${visit}/cancel-checkout`, {}), 'Ordering resumed.')} data-testid="back-to-ordering">Back to ordering</button>
          <button type="button" className="staff-secondary vb-action" onClick={() => setBuyerOpen(!buyerOpen)} aria-expanded={buyerOpen || data.buyer_details_required} data-testid="buyer-toggle">Bill in a company name</button>
          {blockers.includes('NO_BILLABLE_UNITS') && canManage
            ? <button type="button" className="staff-primary vb-action" disabled={busy} onClick={async () => { if ((await confirmAction('Close without a bill', 'All items were cancelled. This will close the table.'))) void run(() => api.post(`${visit}/close-empty`, {}), 'Table closed without a bill.') }} data-testid="close-empty">Close without a bill</button>
            : <button type="button" className="staff-primary vb-action" disabled={busy || !preview || blockers.length > 0 || buyerMissing} onClick={issue} data-testid="issue-bill">Issue bill{preview ? ` · ${rupees(preview.total_paise)}` : ''}</button>}
        </>}
      </div>}
      {data.visit_status === 'CHECKOUT' && canBill && (buyerOpen || data.buyer_details_required) && <div className="staff-dialog-form vb-buyer" data-testid="buyer-details">
        {data.buyer_details_required && <p className="vb-hint">This bill is ₹50,000 or more before tax: the buyer's name and address are required.</p>}
        <label><span>Buyer's name</span><input value={buyer.name} onChange={event => setBuyer({ ...buyer, name: event.target.value })} maxLength={200} data-testid="buyer-name" /></label>
        <label><span>Buyer's GSTIN (optional)</span><input value={buyer.gstin} onChange={event => setBuyer({ ...buyer, gstin: event.target.value.toUpperCase() })} maxLength={15} autoCapitalize="characters" spellCheck={false} data-testid="buyer-gstin" /></label>
        <label><span>Buyer's address</span><input value={buyer.address} onChange={event => setBuyer({ ...buyer, address: event.target.value })} maxLength={500} data-testid="buyer-address" /></label>
      </div>}
    </>}
    {bill && <>
      <BillView figures={bill} bill={bill} />
      <div className="vb-actions">
        {bill.status === 'ISSUED' && canBill && <button type="button" className="staff-primary vb-action" disabled={busy} onClick={() => show({ kind: 'pay' })} data-testid="take-payment"><CreditCard size={17} /> Take payment · {rupees(bill.due_paise)}</button>}
        <a className="staff-secondary vb-action" href={pdfUrl(bill.id, 'THERMAL_80')} target="_blank" rel="noreferrer" data-testid="print-bill"><Printer size={16} /> Print (80 mm)</a>
        <a className="staff-secondary vb-action" href={pdfUrl(bill.id, 'A4')} target="_blank" rel="noreferrer" data-testid="download-bill"><Download size={16} /> Download (A4)</a>
        {canBill && <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => void share()} data-testid="share-bill"><Share2 size={16} /> Share</button>}
        {canBill && data.settings.tip_enabled && <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => show({ kind: 'tip' })} data-testid="add-tip">Add tip</button>}
        {bill.status === 'ISSUED' && canManage && <button type="button" className="staff-secondary vb-action danger" disabled={busy} onClick={() => show({ kind: 'void' })} data-testid="void-bill">Cancel bill</button>}
        {bill.status === 'PAID' && canManage && !bill.credit_note && <button type="button" className="staff-secondary vb-action danger" disabled={busy} onClick={() => show({ kind: 'credit' })} data-testid="credit-note">Credit note</button>}
      </div>
      {canBill && bill.status === 'PAID' && data.receipt_whatsapp && <WhatsAppReceipt key={bill.id}
        staffBillId={bill.id} consentVersion={data.receipt_whatsapp.consent_version} restaurant={bill.seller.trade_name} />}
      {canManage && !bill.credit_note && standing.length > 0 && <ul className="vb-adjustments" data-testid="tenders">{standing.map(payment => <li key={payment.id}>
        <span><strong>{METHOD_LABEL[payment.method] || payment.method} · {rupees(payment.amount_paise)}</strong><small>{payment.reference || new Date(payment.received_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</small></span>
        {!payment.method.endsWith('_ONLINE') && <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={() => show({ kind: 'reverse', payment })} data-testid="reverse-payment">Reverse</button>}
      </li>)}</ul>}
      {!!data.online_pending_paise && <p className="vb-hint">Online payment in progress for {rupees(data.online_pending_paise)}.</p>}
      {data.tips.filter(tip => tip.amount_paise > 0 && !tip.reversed).map(tip => <p className="vb-hint" key={tip.id} data-testid="tip-row">Tip {rupees(tip.amount_paise)} ({METHOD_LABEL[tip.method] || tip.method}): {tip.shares.map(share => `${firstName(share.full_name)} ${rupees(share.amount_paise)}`).join(', ')}
        {canManage && tip.method.endsWith('_ONLINE') && <button type="button" className="staff-secondary vb-action" disabled={busy} onClick={async () => {
          const reason = (await confirmAction('Return tip', `Return ${rupees(tip.amount_paise)} to the original payment method.`, { reason: true, danger: true }))
          if (reason) void run(() => api.post(`/api/v1/staff/bills/${bill.id}/tips/${tip.id}/refund`, { reason }, crypto.randomUUID()), 'Tip return requested.')
        }}>Return tip</button>}</p>)}
    </>}
    {data.previous_bills.length > 0 && <div className="vb-previous" data-testid="previous-bills"><span className="staff-kicker">PREVIOUS BILLS</span>{data.previous_bills.map(previous => <p key={previous.id}>
      <span><strong>{previous.invoice_number}</strong> · cancelled · {rupees(previous.total_paise)}<small>{previous.void_reason}</small></span>
      <a className="vb-link" href={pdfUrl(previous.id, 'A4')} target="_blank" rel="noreferrer" aria-label={`Download ${previous.invoice_number}`}>Download</a>
    </p>)}</div>}

    {open?.kind === 'adjust' && preview && <AdjustmentDialog kinds={kinds} lines={preview.lines} canManage={canManage} settings={data.settings} busy={busy} error={refusal} onClose={close}
      onSubmit={body => void run(() => api.post<VisitBillData>(`${visit}/adjustments`, body), 'Bill updated.')} />}
    {open?.kind === 'pay' && bill && <PaymentSheet bill={bill} tipEnabled={data.settings.tip_enabled} servedBy={data.served_by} staff={data.staff} busy={busy} error={refusal} onClose={close}
      onSubmit={(body, key) => void run(() => api.post<BillDetail>(`/api/v1/staff/bills/${bill.id}/payments`, body, key), 'Payment recorded.')} />}
    {open?.kind === 'void' && bill && <VoidDialog bill={bill} busy={busy} error={refusal} onClose={close}
      onSubmit={reason => void run(() => api.post<BillDetail>(`/api/v1/staff/bills/${bill.id}/void`, { reason }), 'Bill cancelled. Issue a new one when the table is ready.')} />}
    {open?.kind === 'reverse' && bill && <ReverseDialog bill={bill} payment={open.payment} busy={busy} error={refusal} onClose={close}
      onSubmit={(body, key) => void run(() => api.post<BillDetail>(`/api/v1/staff/payments/${open.payment.id}/reverse`, body, key), 'Payment reversed.')} />}
    {open?.kind === 'credit' && bill && <CreditNoteDialog bill={bill} busy={busy} error={refusal} onClose={close}
      onSubmit={(body, key) => void run(() => api.post<BillDetail>(`/api/v1/staff/bills/${bill.id}/credit-note`, body, key), body.via === 'GATEWAY' ? 'Refund requested. The credit note follows when the online return clears.' : 'Credit note issued.')} />}
    {open?.kind === 'tip' && bill && <TipDialog billId={bill.id} servedBy={data.served_by} staff={data.staff} busy={busy} error={refusal} onClose={close}
      onSubmit={(body, key) => void run(() => api.post<BillDetail>(`/api/v1/staff/bills/${bill.id}/tips`, body, key), 'Tip recorded.')} />}
    {open?.kind === 'share' && bill && <ShareDialog link={open.link} busy={busy} error={refusal} onClose={close} onRevoke={revoke} />}
  </div>
}
