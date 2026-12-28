import { Check } from 'lucide-react'
import { api } from '@dinebridge/api-client'
import { confirmAction } from '@dinebridge/ui/confirmAction'
import { rupees } from '@dinebridge/ui/money'
import type { Act, UpiClaim } from '@dinebridge/workspace/types'
import { ageLabel, ageSeconds } from './time'
import { useTaskAlert } from './useTaskAlert'

// Guests who say they have paid by UPI, on every screen of the people who handle money. DineBridge
// cannot see the restaurant's bank account: nothing is paid until someone here has looked.
export default function UpiClaims({ claims, now, busy, act, playAlert }: {
  claims: UpiClaim[] | null; now: number; busy: boolean; act: Act; playAlert: () => void
}) {
  useTaskAlert(claims?.map(claim => claim.id) ?? null, playAlert)
  if (!claims?.length) return null
  const answer = (claim: UpiClaim, received: boolean, message: string) => void act(() =>
    api.post(`/api/v1/staff/bills/${claim.bill_id}/upi-claim`, { claim_id: claim.id, received }), message)
  return <section className="upi-claims" aria-label="UPI payments to check">{claims.map(claim => <article key={claim.id} data-testid="upi-claim">
    <div><strong role="alert">{claim.table_label} says they paid {rupees(claim.amount_paise)} by UPI</strong>
      <small>{claim.invoice_number}, {ageLabel(ageSeconds(claim.claimed_at, now))} ago. Look for the money in your bank app. A guest's screenshot is not proof.</small></div>
    <button type="button" className="staff-primary" disabled={busy} data-testid="upi-received" onClick={async () => {
      if (await confirmAction('Money received', `You have seen ${rupees(claim.amount_paise)} arrive in the restaurant's account. This records the payment for ${claim.table_label}.`)) answer(claim, true, `${claim.table_label} paid by UPI.`)
    }}><Check size={18} /> Money received</button>
    <button type="button" className="staff-secondary" disabled={busy} data-testid="upi-not-received" onClick={() => answer(claim, false, `${claim.table_label} has been told that the payment was not found.`)}>Not received</button>
  </article>)}</section>
}
