import { useEffect, useState } from 'react'
import type { VisitGate } from '@dinebridge/types'

const CHOICES: { value: VisitGate; label: string; detail: string }[] = [
  { value: 'NONE', label: 'No check', detail: 'A table\'s first order goes straight to the kitchen.' },
  { value: 'ACCEPT_FIRST_ORDER', label: 'Confirm the first order', detail: 'The first order of a table waits until a team member accepts the table with one tap.' },
  { value: 'STAFF_OPENS', label: 'Team opens the table', detail: 'Guests can order only after a team member has opened their table.' },
]

// How the restaurant makes sure an order comes from guests who are really at the table.
export default function GateSetting({ gate, busy, onSave }: { gate: VisitGate; busy: boolean; onSave: (gate: VisitGate) => void }) {
  // Kept until it is the saved setting: a refresh after one save must not undo the next choice.
  const [draft, setDraft] = useState<VisitGate | null>(null)
  useEffect(() => setDraft(current => current === gate ? null : current), [gate])
  const choice = draft ?? gate
  return <div className="staff-form" data-testid="gate-setting">
    <div className="setting-row"><span><strong>Starting a table</strong><small>Takes effect for the next visit that starts.</small></span></div>
    <div className="gate-choices" role="radiogroup" aria-label="Starting a table">{CHOICES.map(option => <label key={option.value} className={choice === option.value ? 'chosen' : ''}>
      <input type="radio" name="visit-gate" value={option.value} checked={choice === option.value} onChange={() => setDraft(option.value)} />
      <span><strong>{option.label}</strong><small>{option.detail}</small></span>
    </label>)}</div>
    <button type="button" className="staff-primary" disabled={busy || choice === gate} onClick={() => onSave(choice)}>Save</button>
  </div>
}
