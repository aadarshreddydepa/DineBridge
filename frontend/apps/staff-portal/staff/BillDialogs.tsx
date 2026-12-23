import Picker from '@dinebridge/ui/Picker'
import { useState, type FormEvent, type ReactNode } from 'react'
import { QRCodeSVG } from 'qrcode.react'
import StaffModal from '@dinebridge/workspace/StaffModal'
import { METHOD_LABEL, type AdjustmentKind, type Bill, type BillLine, type Payment, type PaymentMethod, type VisitBill } from '@dinebridge/types/billing'
import { basisPointsFrom, paiseFrom, percent, rupees } from '@dinebridge/ui/money'
import { servedNames, useAttemptKey } from './PaymentSheet'

const METHODS: PaymentMethod[] = ['CASH', 'UPI_OFFLINE', 'CARD_OFFLINE', 'OTHER']
export const KIND_LABEL: Record<AdjustmentKind, string> = {
  BILL_DISCOUNT: 'Discount on the bill', LINE_DISCOUNT: 'Discount on one item', COMPLIMENTARY: 'Complimentary item', SERVICE_CHARGE: 'Service charge (voluntary)',
}

// The frame of every small dialog here. `error` is what the API said to the last attempt: it
// stays in the dialog until the next attempt or until the dialog closes.
function Dialog({ title, testId, submitLabel, busy, disabled, error, danger, onClose, onSubmit, children }: {
  title: string; testId: string; submitLabel: string; busy: boolean; disabled?: boolean; error: string; danger?: boolean
  onClose: () => void; onSubmit: () => void; children: ReactNode
}) {
  return <StaffModal title={title} onClose={onClose}>
    <form className="staff-dialog-form vb-dialog" data-testid={testId} onSubmit={(event: FormEvent) => { event.preventDefault(); if (!disabled && !busy) onSubmit() }}>
      {children}
      {error && <div className="staff-alert error vb-error" role="alert" data-testid={`${testId}-error`}>{error}</div>}
      <div className="staff-modal-actions"><button type="button" className="staff-secondary vb-action" onClick={onClose}>{danger ? 'Keep as it is' : 'Cancel'}</button><button type="submit" className={`staff-primary vb-action ${danger ? 'danger' : ''}`} disabled={busy || disabled} data-testid={`${testId}-submit`}>{submitLabel}</button></div>
    </form>
  </StaffModal>
}

// Which adjustments this person may add: everything for owners and managers; for a cashier the
// service charge, and a percentage off the bill up to the outlet's limit.
export function kindsFor(canManage: boolean, settings: VisitBill['settings'], active: AdjustmentKind[]): AdjustmentKind[] {
  const kinds: AdjustmentKind[] = []
  if (settings.service_charge_enabled && !active.includes('SERVICE_CHARGE')) kinds.push('SERVICE_CHARGE')
  if ((canManage || settings.cashier_discount_limit_bp > 0) && !active.includes('BILL_DISCOUNT')) kinds.push('BILL_DISCOUNT')
  if (canManage) kinds.push('LINE_DISCOUNT', 'COMPLIMENTARY')
  return kinds
}

export function AdjustmentDialog({ kinds, lines, canManage, settings, busy, error, onClose, onSubmit }: {
  kinds: AdjustmentKind[]; lines: BillLine[]; canManage: boolean; settings: VisitBill['settings']; busy: boolean; error: string
  onClose: () => void; onSubmit: (body: Record<string, unknown>) => void
}) {
  const [chosen, setKind] = useState<AdjustmentKind>(kinds[0])
  // The list can shrink while the dialog is open (another till added the service charge).
  const kind = kinds.includes(chosen) ? chosen : kinds[0]
  const [lineId, setLineId] = useState(lines[0]?.order_line_id || '')
  const [method, setMethod] = useState<'PERCENT' | 'FIXED'>('PERCENT')
  const [value, setValue] = useState('')
  const [units, setUnits] = useState('1')
  const [reason, setReason] = useState('')
  const discount = kind === 'BILL_DISCOUNT' || kind === 'LINE_DISCOUNT'
  const onLine = kind === 'LINE_DISCOUNT' || kind === 'COMPLIMENTARY'
  const line = lines.find(entry => entry.order_line_id === lineId)
  const basisPoints = method === 'PERCENT' ? basisPointsFrom(value) : null
  const paise = method === 'FIXED' ? paiseFrom(value) : null
  const overLimit = !canManage && kind === 'BILL_DISCOUNT' && (basisPoints || 0) > settings.cashier_discount_limit_bp
  const invalid = !kind || (discount && (method === 'PERCENT' ? !basisPoints || basisPoints > 10000 : !paise)) || overLimit
    || (onLine && !line) || (kind === 'COMPLIMENTARY' && (!Number.isInteger(Number(units)) || Number(units) < 1 || Number(units) > (line?.quantity || 0)))
    || (kind !== 'SERVICE_CHARGE' && reason.trim().length < 3)
  const body = () => kind === 'SERVICE_CHARGE' ? { kind }
    : kind === 'COMPLIMENTARY' ? { kind, order_line_id: lineId, units: Number(units), reason: reason.trim() }
      : { kind, ...(onLine ? { order_line_id: lineId } : {}), method, ...(method === 'PERCENT' ? { value_bp: basisPoints } : { value_paise: paise }), reason: reason.trim() }
  return <Dialog title="Change the bill" testId="adjustment-dialog" submitLabel="Add" busy={busy} disabled={invalid} error={error} onClose={onClose} onSubmit={() => onSubmit(body())}>
    <label><span>What</span><Picker value={kind || ''} onChange={event => setKind(event.target.value as AdjustmentKind)} data-testid="adjustment-kind">{kinds.map(option => <option key={option} value={option}>{KIND_LABEL[option]}</option>)}</Picker></label>
    {kind === 'SERVICE_CHARGE' && <p className="vb-hint" data-testid="service-charge-agreed">Add {percent(settings.service_charge_bp)} only if the guest has agreed to it. It is printed as “Service charge (voluntary)” and can be removed.</p>}
    {onLine && <label><span>Item</span><Picker value={lineId} onChange={event => setLineId(event.target.value)} data-testid="adjustment-line">{lines.map(entry => <option key={entry.order_line_id} value={entry.order_line_id}>{entry.quantity} × {entry.item_name} · {rupees(entry.gross_paise)}</option>)}</Picker></label>}
    {discount && <div className="staff-form-pair"><label><span>As</span><Picker value={method} onChange={event => { setMethod(event.target.value as 'PERCENT' | 'FIXED'); setValue('') }} disabled={!canManage} data-testid="adjustment-method"><option value="PERCENT">Percent</option><option value="FIXED">Amount (₹)</option></Picker></label>
      <label><span>{method === 'PERCENT' ? 'Percent off' : 'Amount off (₹)'}</span><input value={value} onChange={event => setValue(event.target.value)} inputMode="decimal" required data-dialog-autofocus data-testid="adjustment-value" /></label></div>}
    {overLimit && <small className="staff-field-error">A cashier may give up to {percent(settings.cashier_discount_limit_bp)}. Ask a manager for more.</small>}
    {kind === 'COMPLIMENTARY' && <label><span>Units on the house</span><input type="number" min="1" max={line?.quantity || 1} value={units} onChange={event => setUnits(event.target.value)} required data-testid="adjustment-units" /></label>}
    {kind !== 'SERVICE_CHARGE' && <label><span>Reason (kept on record, not shown to the guest)</span><input value={reason} onChange={event => setReason(event.target.value)} minLength={3} maxLength={200} required data-testid="adjustment-reason" /></label>}
  </Dialog>
}

// Cancel an issued bill before payment. The number stays used; the next bill takes the next one.
export function VoidDialog({ bill, busy, error, onClose, onSubmit }: { bill: Bill; busy: boolean; error: string; onClose: () => void; onSubmit: (reason: string) => void }) {
  const [reason, setReason] = useState('')
  return <Dialog title={`Cancel bill ${bill.invoice_number}`} testId="void-dialog" submitLabel="Cancel this bill" danger busy={busy} disabled={reason.trim().length < 3} error={error} onClose={onClose} onSubmit={() => onSubmit(reason.trim())}>
    <p className="vb-hint">The bill stays on record as cancelled and keeps its number. You can then change the order or its discounts and issue a new bill.</p>
    <label><span>Reason</span><input value={reason} onChange={event => setReason(event.target.value)} minLength={3} maxLength={300} required data-dialog-autofocus data-testid="void-reason" /></label>
  </Dialog>
}

// Take back a tender recorded by mistake. On a paid bill the money must be re-recorded in the
// same step, so the bill never stops being paid.
export function ReverseDialog({ bill, payment, busy, error, onClose, onSubmit }: {
  bill: Bill; payment: Payment; busy: boolean; error: string; onClose: () => void; onSubmit: (body: Record<string, unknown>, idempotencyKey: string) => void
}) {
  const keyFor = useAttemptKey()
  const [reason, setReason] = useState('')
  const [method, setMethod] = useState<PaymentMethod>(payment.method === 'CASH' ? 'UPI_OFFLINE' : 'CASH')
  const [reference, setReference] = useState('')
  const paid = bill.status === 'PAID'
  function submit() {
    const body = { reason: reason.trim(), ...(paid ? { replacement: { method, reference: reference.trim() } } : {}) }
    onSubmit(body, keyFor([payment.id, body]))
  }
  return <Dialog title={`Reverse ${METHOD_LABEL[payment.method] || payment.method} ${rupees(payment.amount_paise)}`} testId="reverse-dialog" submitLabel="Reverse" danger busy={busy}
    disabled={reason.trim().length < 3 || (paid && method === 'OTHER' && !reference.trim())} error={error} onClose={onClose} onSubmit={submit}>
    <label><span>Reason</span><input value={reason} onChange={event => setReason(event.target.value)} minLength={3} maxLength={300} required data-dialog-autofocus data-testid="reverse-reason" /></label>
    {paid && <><p className="vb-hint">This bill is paid, so say how the {rupees(payment.amount_paise)} was really paid.</p>
      <div className="staff-form-pair"><label><span>Paid by</span><Picker value={method} onChange={event => setMethod(event.target.value as PaymentMethod)} data-testid="replacement-method">{METHODS.map(option => <option key={option} value={option}>{METHOD_LABEL[option]}</option>)}</Picker></label>
        <label><span>{method === 'OTHER' ? 'Which method' : 'Reference (optional)'}</span><input value={reference} onChange={event => setReference(event.target.value)} maxLength={100} /></label></div></>}
  </Dialog>
}

// After payment the only correction is a full credit note: the whole bill is reversed and refunded.
export function CreditNoteDialog({ bill, busy, error, onClose, onSubmit }: {
  bill: Bill; busy: boolean; error: string; onClose: () => void; onSubmit: (body: Record<string, unknown>, idempotencyKey: string) => void
}) {
  const keyFor = useAttemptKey()
  const [reason, setReason] = useState('')
  const [method, setMethod] = useState<PaymentMethod>('CASH')
  const [reference, setReference] = useState('')
  const onlineTotal = bill.payments.filter(payment => payment.amount_paise > 0 && !payment.reversed && payment.method.endsWith('_ONLINE'))
    .reduce((sum, payment) => sum + payment.amount_paise, 0)
  const counterTotal = bill.total_paise - onlineTotal
  function submit() {
    const body = { reason: reason.trim(), via: onlineTotal > 0 ? 'GATEWAY' : 'COUNTER',
      refunds: counterTotal > 0 ? [{ method, amount_paise: counterTotal, reference: reference.trim() }] : [] }
    onSubmit(body, keyFor([bill.id, body]))
  }
  return <Dialog title={`Credit note for ${bill.invoice_number}`} testId="credit-note-dialog" submitLabel={`Refund ${rupees(bill.total_paise)}`} danger busy={busy}
    disabled={reason.trim().length < 3 || (counterTotal > 0 && method === 'OTHER' && !reference.trim())} error={error} onClose={onClose} onSubmit={submit}>
    {onlineTotal > 0 ? <p className="vb-hint">Razorpay will return {rupees(onlineTotal)} to the original payment methods. The credit note is issued after the return clears.{counterTotal > 0 && ` Return ${rupees(counterTotal)} at the counter first.`}</p>
      : <p className="vb-hint">A credit note reverses the whole bill and gets its own number. It cannot be taken back. The table stays closed. Refund the guest {rupees(bill.total_paise)} first.</p>}
    <label><span>Reason</span><input value={reason} onChange={event => setReason(event.target.value)} minLength={3} maxLength={300} required data-dialog-autofocus data-testid="credit-note-reason" /></label>
    {counterTotal > 0 && <div className="staff-form-pair"><label><span>Refunded by</span><Picker value={method} onChange={event => setMethod(event.target.value as PaymentMethod)} data-testid="refund-method">{METHODS.map(option => <option key={option} value={option}>{METHOD_LABEL[option]}</option>)}</Picker></label>
      <label><span>{method === 'OTHER' ? 'Which method' : 'Reference (optional)'}</span><input value={reference} onChange={event => setReference(event.target.value)} maxLength={100} /></label></div>}
  </Dialog>
}

export function TipDialog({ billId, servedBy, staff, busy, error, onClose, onSubmit }: {
  billId: string; servedBy: VisitBill['served_by']; staff: VisitBill['staff']; busy: boolean; error: string
  onClose: () => void; onSubmit: (body: Record<string, unknown>, idempotencyKey: string) => void
}) {
  const keyFor = useAttemptKey()
  const [amount, setAmount] = useState('')
  const [method, setMethod] = useState<PaymentMethod>('CASH')
  const [tipFor, setTipFor] = useState('')
  const paise = paiseFrom(amount)
  function submit() {
    const body = { amount_paise: paise, method, ...(tipFor ? { staff_user_id: tipFor } : {}) }
    onSubmit(body, keyFor([billId, body]))
  }
  return <Dialog title="Record a tip" testId="tip-dialog" submitLabel={paise ? `Record tip of ${rupees(paise)}` : 'Record tip'} busy={busy} disabled={!paise} error={error} onClose={onClose} onSubmit={submit}>
    <p className="vb-hint">A tip is the guest's gift to the team. It is not part of the bill and is not taxed.</p>
    <div className="staff-form-pair"><label><span>Amount (₹)</span><input value={amount} onChange={event => setAmount(event.target.value)} inputMode="decimal" required data-dialog-autofocus data-testid="tip-dialog-amount" /></label>
      <label><span>Given by</span><Picker value={method} onChange={event => setMethod(event.target.value as PaymentMethod)} data-testid="tip-dialog-method">{METHODS.filter(option => option !== 'OTHER').map(option => <option key={option} value={option}>{METHOD_LABEL[option]}</option>)}</Picker></label></div>
    <label><span>Tip is for</span><Picker value={tipFor} onChange={event => setTipFor(event.target.value)} data-testid="tip-dialog-for"><option value="">Served staff (automatic){servedNames(servedBy)}</option>{staff.map(person => <option key={person.user_id} value={person.user_id}>{person.full_name}</option>)}</Picker></label>
  </Dialog>
}

// A link that opens this one bill's PDF without signing in, as a QR code and as text to copy.
export function ShareDialog({ link, busy, error, onClose, onRevoke }: { link: { url: string; expires_at: string }; busy: boolean; error: string; onClose: () => void; onRevoke: () => void }) {
  const [copied, setCopied] = useState(false)
  async function copy() {
    try { await navigator.clipboard.writeText(link.url); setCopied(true) } catch { setCopied(false) }
  }
  const until = new Date(link.expires_at)
  return <StaffModal title="Share this bill" onClose={onClose}>
    <div className="staff-dialog-form vb-dialog vb-share" data-testid="share-dialog">
      <QRCodeSVG value={link.url} size={200} level="M" includeMargin />
      <label><span>Link to the PDF</span><input value={link.url} readOnly onFocus={event => event.target.select()} data-testid="share-url" /></label>
      <p className="vb-hint">Anyone with this link can open the bill{Number.isNaN(until.getTime()) ? '' : ` until ${until.toLocaleDateString([], { dateStyle: 'medium' })}`}. Treat it like the bill itself.</p>
      {error && <div className="staff-alert error vb-error" role="alert">{error}</div>}
      <div className="staff-modal-actions"><button type="button" className="staff-secondary vb-action" disabled={busy} onClick={onRevoke} data-testid="revoke-links">Stop every link to this bill</button><button type="button" className="staff-primary vb-action" onClick={() => void copy()} data-testid="copy-link">{copied ? 'Copied' : 'Copy link'}</button></div>
    </div>
  </StaffModal>
}
