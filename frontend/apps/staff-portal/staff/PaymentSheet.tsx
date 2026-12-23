import Picker from '@dinebridge/ui/Picker'
import { useRef, useState, type FormEvent } from 'react'
import StaffModal from '@dinebridge/workspace/StaffModal'
import { METHOD_LABEL, type Bill, type PaymentMethod, type VisitBill } from '@dinebridge/types/billing'
import { paiseFrom, rupees } from '@dinebridge/ui/money'
import { firstName } from './time'

type Tender = { method: PaymentMethod; amount: string; reference: string }
export type PaymentBody = {
  tenders: { method: PaymentMethod; amount_paise: number; reference: string }[]
  tip?: { amount_paise: number; tender_no: number; staff_user_id?: string }
}
const METHODS: PaymentMethod[] = ['CASH', 'UPI_OFFLINE', 'CARD_OFFLINE', 'OTHER']
const plain = (paise: number) => (paise / 100).toFixed(2)

// The Idempotency-Key of a request that records money, as StaffOrder keeps its own: one key per
// distinct request. A second press, or a retry after a lost answer, sends the same key and is
// recorded once; a request that was changed first is a new one and gets a new key (the API
// refuses an old key with a different body: 409 IDEMPOTENCY_CONFLICT).
export function useAttemptKey() {
  const attempt = useRef<{ signature: string; key: string } | null>(null)
  return (body: unknown) => {
    const signature = JSON.stringify(body)
    if (attempt.current?.signature !== signature) attempt.current = { signature, key: crypto.randomUUID() }
    return attempt.current.key
  }
}
export const servedNames = (servedBy: VisitBill['served_by']) => servedBy.length ? `: ${servedBy.map(person => firstName(person.full_name)).join(', ')}` : ''

// Take payment for an issued bill: one tender or several. Only what is applied to the bill is
// sent; money above it is change (shown, never stored) or a tip (its own row, never on the bill).
// Nothing here is taken as paid: the panel behind shows the bill again once the API has answered.
export default function PaymentSheet({ bill, tipEnabled, servedBy, staff, busy, error, onClose, onSubmit }: {
  bill: Bill; tipEnabled: boolean; servedBy: VisitBill['served_by']; staff: VisitBill['staff']; busy: boolean; error: string
  onClose: () => void; onSubmit: (body: PaymentBody, idempotencyKey: string) => void
}) {
  const keyFor = useAttemptKey()
  const [tenders, setTenders] = useState<Tender[]>([{ method: 'CASH', amount: plain(bill.due_paise), reference: '' }])
  const [received, setReceived] = useState('')
  const [tip, setTip] = useState('')
  const [tipFor, setTipFor] = useState('')

  const amounts = tenders.map(tender => paiseFrom(tender.amount))
  const sum = amounts.reduce<number>((total, amount) => total + (amount || 0), 0)
  const left = bill.due_paise - sum
  const tipPaise = tip.trim() ? paiseFrom(tip) : 0
  const cashIndex = tenders.findIndex(tender => tender.method === 'CASH')
  const receivedPaise = received.trim() ? paiseFrom(received) : null
  const change = cashIndex >= 0 && receivedPaise !== null ? receivedPaise - (amounts[cashIndex] || 0) - (tipPaise || 0) : null
  const problem = bill.status !== 'ISSUED' ? 'This bill is no longer open for payment.'
    : amounts.some(amount => !amount) ? 'Enter an amount for every method.'
      : tenders.some(tender => tender.method === 'OTHER' && !tender.reference.trim()) ? 'Say what the other method is.'
        : left < 0 ? `That is ${rupees(-left)} more than is due. Money above the bill is change or a tip.`
          : tipPaise === null ? 'Enter the tip as an amount.'
            : received.trim() && receivedPaise === null ? 'Enter the cash received as an amount.'
              : change !== null && change < 0 ? 'The cash received is less than the cash amount.' : ''
  const change_ = (index: number, patch: Partial<Tender>) => setTenders(current => current.map((tender, at) => at === index ? { ...tender, ...patch } : tender))

  function submit(event: FormEvent) {
    event.preventDefault()
    if (problem || busy) return
    const body: PaymentBody = {
      tenders: tenders.map((tender, index) => ({ method: tender.method, amount_paise: amounts[index]!, reference: tender.reference.trim() })),
      ...(tipPaise ? { tip: { amount_paise: tipPaise, tender_no: Math.max(cashIndex, 0) + 1, ...(tipFor ? { staff_user_id: tipFor } : {}) } } : {}),
    }
    // The bill is part of what the key stands for: the same tenders for another bill are another request.
    onSubmit(body, keyFor([bill.id, body]))
  }

  return <StaffModal title={`Take payment · ${bill.invoice_number}`} onClose={onClose} wide>
    <form className="staff-dialog-form vb-pay" onSubmit={submit} data-testid="payment-sheet">
      <div className="vb-due"><span>Due</span><strong data-testid="payment-due">{rupees(bill.due_paise)}</strong></div>
      {tenders.map((tender, index) => <div className="vb-tender" key={index} data-testid="tender-row">
        <label><span>Method</span><Picker value={tender.method} onChange={event => change_(index, { method: event.target.value as PaymentMethod })} data-testid="tender-method">{METHODS.map(method => <option key={method} value={method}>{METHOD_LABEL[method]}</option>)}</Picker></label>
        <label><span>Amount (₹)</span><input value={tender.amount} onChange={event => change_(index, { amount: event.target.value })} inputMode="decimal" required aria-invalid={!amounts[index]} data-testid="tender-amount" /></label>
        <label><span>{tender.method === 'OTHER' ? 'Which method' : tender.method === 'CASH' ? 'Note (optional)' : 'Reference (optional)'}</span><input value={tender.reference} onChange={event => change_(index, { reference: event.target.value })} maxLength={100} data-testid="tender-reference" /></label>
        {tenders.length > 1 && <button type="button" className="staff-secondary vb-action" onClick={() => setTenders(current => current.filter((_, at) => at !== index))} aria-label={`Remove method ${index + 1}`}>Remove</button>}
      </div>)}
      <button type="button" className="staff-secondary vb-action" disabled={left <= 0 || tenders.length >= 10} onClick={() => setTenders(current => [...current, { method: 'UPI_OFFLINE', amount: plain(Math.max(left, 0)), reference: '' }])} data-testid="add-tender">Add another method</button>
      {left > 0 && <p className="vb-hint" data-testid="payment-left">{rupees(left)} will still be due after this.</p>}
      {cashIndex >= 0 && <label><span>Cash received (₹, optional)</span><input value={received} onChange={event => setReceived(event.target.value)} inputMode="decimal" data-testid="cash-received" />
        {change !== null && change >= 0 && <small className="vb-change" data-testid="cash-change">Change to give back: {rupees(change)}</small>}</label>}
      {tipEnabled && <div className="vb-tip"><label><span>Tip (₹, optional)</span><input value={tip} onChange={event => setTip(event.target.value)} inputMode="decimal" data-testid="tip-amount" /><small>A gift to the team. It is not part of the bill and is not taxed.</small></label>
        <label><span>Tip is for</span><Picker value={tipFor} onChange={event => setTipFor(event.target.value)} data-testid="tip-for"><option value="">Served staff (automatic){servedNames(servedBy)}</option>{staff.map(person => <option key={person.user_id} value={person.user_id}>{person.full_name}</option>)}</Picker></label></div>}
      {problem && <small className="staff-field-error" role="alert" data-testid="payment-problem">{problem}</small>}
      {error && <div className="staff-alert error vb-error" role="alert" data-testid="payment-error">{error}</div>}
      <div className="staff-modal-actions"><button type="button" className="staff-secondary vb-action" onClick={onClose}>Cancel</button>
        <button type="submit" className="staff-primary vb-action" disabled={busy || !!problem} data-testid="confirm-payment">{left === 0 ? `Record ${rupees(sum)} and close table` : `Record ${rupees(sum)}`}</button></div>
    </form>
  </StaffModal>
}
