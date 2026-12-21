import { useState } from 'react'
import { Bell, Check, ReceiptText, UtensilsCrossed } from 'lucide-react'
import StaffModal from '@dinebridge/workspace/StaffModal'
import type { AnyTask, CallTask, DeliveryTask, PendingVisit, ReadyLine, Timings } from '@dinebridge/workspace/types'
import { ageLabel, ageSeconds, firstName, urgency } from './time'

export type TaskKind = 'call' | 'delivery'
const REASONS: Record<string, string> = { WATER: 'Water', CUTLERY: 'Cutlery', OTHER: 'Something else' }

export const taskPath = (kind: TaskKind, id: string, action: 'claim' | 'release' | 'assign' | 'resolve' | 'served') =>
  `/api/v1/staff/${kind === 'call' ? 'service-requests' : 'deliveries'}/${id}/${action}`

export const escalateAfter = (kind: TaskKind, timings: Timings) => kind === 'call' ? timings.CALL_ESCALATE_SECONDS : timings.DELIVERY_ESCALATE_SECONDS
const warnAfter = (kind: TaskKind, timings: Timings) => kind === 'call' ? timings.CALL_WARN_SECONDS : timings.DELIVERY_WARN_SECONDS

// The server's take-over rule (api/dispatch.py::claim), so "Take" is offered exactly when it will work.
export function canTake(kind: TaskKind, task: AnyTask, me: string, now: number, timings: Timings) {
  if (task.status !== 'OPEN') return false
  if (!task.assigned_to_id || task.assigned_to_id === me || !task.assignee_on_duty) return true
  return ageSeconds(task.assigned_at, now) >= escalateAfter(kind, timings)
}

export function taskTitle(kind: TaskKind, task: AnyTask) {
  if (kind === 'delivery') return 'Deliver'
  const call = task as CallTask
  if (call.kind === 'BILL') return 'Bill requested'
  return call.reasons.length ? `Call: ${call.reasons.map(reason => REASONS[reason] || reason).join(', ')}` : 'Call'
}

// One call or one delivery, for the person who holds it ("mine") or for anyone who may take it.
// Button sequence for the holder: "On my way" / "Got it", then "Done" / "Served".
export function TaskCard({ kind, task, me, now, timings, busy, onClaim, onDone, onRelease, onServeLine }: {
  kind: TaskKind; task: AnyTask; me: string; now: number; timings: Timings; busy: boolean
  onClaim: () => void; onDone: () => void; onRelease: () => void; onServeLine?: (line: ReadyLine) => void
}) {
  const mine = task.assigned_to_id === me
  const answered = task.status === 'ACKNOWLEDGED'
  const waited = ageSeconds(task.created_at, now)
  const level = answered ? 'calm' : urgency(waited, warnAfter(kind, timings), escalateAfter(kind, timings))
  const call = kind === 'call' ? task as CallTask : null
  const delivery = kind === 'delivery' ? task as DeliveryTask : null
  const Icon = delivery ? UtensilsCrossed : call?.kind === 'BILL' ? ReceiptText : Bell
  return <article className={`task-card ${level}`} data-testid={`task-${kind}`} data-status={task.status}>
    <div className="task-card-top">
      <strong className="task-table">{task.table_label}</strong>
      <div className="task-what"><span><Icon size={18} /> {taskTitle(kind, task)}</span>
        {call?.note && <q>{call.note}</q>}
        {delivery && <ul>{delivery.lines.map(line => <li key={line.line_id}>{line.ready_qty} × {line.item_name}{line.variant_name !== 'Regular' ? ` (${line.variant_name})` : ''}</li>)}</ul>}
        {!mine && task.assigned_to_id && <small>{answered ? `${firstName(task.assigned_to_name)} is on it` : `Given to ${firstName(task.assigned_to_name)}${task.assignee_on_duty ? '' : ', who is off duty'}`}</small>}
      </div>
      <span className="task-age" data-testid="task-age">{ageLabel(waited)}</span>
    </div>
    {mine && answered && <button type="button" className="task-main" data-testid="task-done" disabled={busy} onClick={onDone}><Check size={20} /> {delivery ? 'Served' : 'Done'}</button>}
    {mine && !answered && <button type="button" className="task-main" data-testid="task-claim" disabled={busy} onClick={onClaim}>{delivery ? 'Got it' : 'On my way'}</button>}
    {!mine && <button type="button" className="task-main take" data-testid="task-take" disabled={busy || !canTake(kind, task, me, now, timings)} onClick={onClaim}>Take</button>}
    {mine && answered && delivery && onServeLine && delivery.lines.length > 1 && <details className="task-lines"><summary>Carrying only part of it?</summary>
      {delivery.lines.map(line => <div key={line.line_id}><span>{line.ready_qty} × {line.item_name}</span><button type="button" className="task-minor" disabled={busy} onClick={() => onServeLine(line)}>Served</button></div>)}
    </details>}
    {mine && <button type="button" className="task-minor" data-testid="task-release" disabled={busy} onClick={onRelease}>Can't do it</button>}
  </article>
}

// A table whose guests are waiting for staff to confirm that they are really there.
export function PendingCard({ visit, now, timings, busy, onAccept, onReject }: {
  visit: PendingVisit; now: number; timings: Timings; busy: boolean; onAccept: () => void; onReject: (reason: string) => void
}) {
  const [asking, setAsking] = useState(false)
  const [other, setOther] = useState('')
  const waited = ageSeconds(visit.started_at, now)
  return <article className={`task-card ${waited >= timings.PENDING_WARN_SECONDS ? 'warn' : 'calm'}`} data-testid="pending-visit">
    <div className="task-card-top">
      <strong className="task-table">{visit.table_label}</strong>
      <div className="task-what"><span>Waiting for you to confirm</span>
        {visit.lines.length ? <ul>{visit.lines.map((line, index) => <li key={index}>{line.quantity} × {line.item_name}{line.notes && <q>{line.notes}</q>}</li>)}</ul> : <small>They called, and have not ordered yet.</small>}
      </div>
      <span className="task-age">{ageLabel(waited)}</span>
    </div>
    <button type="button" className="task-main" data-testid="pending-accept" disabled={busy} onClick={onAccept}><Check size={20} /> Accept</button>
    <button type="button" className="task-minor" data-testid="pending-reject" disabled={busy} onClick={() => setAsking(true)}>Not our guest</button>
    {asking && <StaffModal title={`Reject ${visit.table_label}?`} onClose={() => setAsking(false)}>
      <p className="sf-hint">Their order is cancelled and their phones must scan again.</p>
      <button type="button" className="staff-secondary sf-wide" disabled={busy} onClick={() => { setAsking(false); onReject('Nobody at the table') }}>Nobody at the table</button>
      <label className="sf-field">Other reason<input value={other} maxLength={300} onChange={event => setOther(event.target.value)} placeholder="What happened?" /></label>
      <button type="button" className="staff-primary sf-wide" disabled={busy || !other.trim()} onClick={() => { setAsking(false); onReject(other.trim()) }}>Reject with this reason</button>
    </StaffModal>}
  </article>
}
