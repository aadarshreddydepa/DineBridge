import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { Bell, BellRing, X } from 'lucide-react'
import type { GuestRequest } from '@dinebridge/types'
import './guest-table.css'

const CHIPS: { reason: string; label: string }[] = [
  { reason: 'WATER', label: 'Water' }, { reason: 'CUTLERY', label: 'Cutlery' }, { reason: 'OTHER', label: 'Something else' },
]

// The guest's one-tap call, in the header on every tab. The first tap sends the call at once;
// what it is about is offered afterwards and added to the same call. What the pill says comes
// from the table snapshot: a name appears only once that waiter has tapped "On my way".
export default function CallWaiter({ request, sending, disabled, onCall, onBill }: {
  request: GuestRequest | null; sending: boolean; disabled: boolean
  onCall: (reasons?: string[], note?: string) => Promise<boolean>; onBill: () => void
}) {
  const [open, setOpen] = useState(false)
  const [note, setNote] = useState('')
  const sheetOpen = open && !!request
  // The call was dealt with: its sheet goes with it, and must not come back with the next call.
  useEffect(() => { if (!request) { setOpen(false); setNote('') } }, [request?.id])
  useEffect(() => {
    if (!sheetOpen) return
    const oldOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false) }
    window.addEventListener('keydown', escape)
    return () => { document.body.style.overflow = oldOverflow; window.removeEventListener('keydown', escape) }
  }, [sheetOpen])
  if (!request) {
    return <button type="button" className="call-waiter" data-testid="call-waiter" disabled={disabled || sending}
      onClick={() => void onCall().then(sent => { if (sent) setOpen(true) })}><Bell size={17} aria-hidden /><span>{sending ? 'Calling…' : 'Call waiter'}</span></button>
  }
  const answered = request.status === 'ACKNOWLEDGED'
  return <>
    <button type="button" className={`call-waiter pill ${answered ? 'answered' : ''}`} data-testid="call-status" onClick={() => setOpen(true)}>
      <BellRing size={17} /><span>{answered ? `${request.acknowledged_name || 'Your waiter'} is on the way` : sending ? 'Calling…' : 'We\'ve told the team'}</span>
    </button>
    {/* Rendered at the top of the app, not inside the header: the header is its own layer and
        would leave the sheet underneath the bottom bar. */}
    {open && createPortal(<div className="sheet-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) setOpen(false) }}>
      <section className="sheet call-sheet" role="dialog" aria-modal="true" aria-label="Your call" data-testid="call-sheet">
        <div className="sheet-handle" />
        <button type="button" className="sheet-close" onClick={() => setOpen(false)} aria-label="Close"><X size={20} /></button>
        <div className="sheet-body">
          <span className="eyebrow">{answered ? 'ON THE WAY' : 'THE TEAM KNOWS'}</span>
          <h2>{answered ? `${request.acknowledged_name || 'Your waiter'} is coming to your table` : 'Someone will be with you shortly'}</h2>
          <p className="detail-description">Want to tell us what it is about? It helps us bring the right thing.</p>
          <div className="call-chips">
            {CHIPS.map(chip => <button type="button" key={chip.reason} className={request.reasons.includes(chip.reason) ? 'selected' : ''} disabled={sending || request.reasons.includes(chip.reason)} onClick={() => void onCall([chip.reason])}>{chip.label}</button>)}
            <button type="button" disabled={sending} onClick={() => { setOpen(false); onBill() }}>Bill</button>
          </div>
          {request.note ? <p className="call-note">“{request.note}”</p> : <>
            <label className="notes-label" htmlFor="call-note">Anything else?</label>
            <textarea id="call-note" maxLength={120} value={note} onChange={event => setNote(event.target.value)} placeholder="A short note for the team" />
            <button type="button" className="secondary-button" disabled={sending || !note.trim()} onClick={() => void onCall([], note.trim())}>Add note</button>
          </>}
        </div>
      </section>
    </div>, document.querySelector('.app') || document.body)}
  </>
}
