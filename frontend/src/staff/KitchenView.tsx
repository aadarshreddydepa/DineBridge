import { useEffect, useRef, useState } from 'react'
import { Bell, BellOff, ChefHat, MoreHorizontal, Undo2 } from 'lucide-react'
import { api } from '../api'
import StaffModal from '../StaffModal'
import type { Act, QueueLine, Tasks } from './types'
import { ageLabel, ageSeconds, firstName, type Urgency } from './time'

type Ticket = {
  orderId: string; tableLabel: string; displayRef: string; releasedAt: string; staffOrder: boolean
  seen: boolean; dueAt: string | null; lines: QueueLine[]
}
type Moved = { line_id: string; revision: number }

const cooking = (line: QueueLine) => line.queued_qty + line.preparing_qty

// One ticket per order. The queue is already first in, first out by release time, and a Map keeps
// that order. An order with nothing left to cook leaves the board: it is at the pass.
function ticketsOf(queue: QueueLine[]): Ticket[] {
  const byOrder = new Map<string, Ticket>()
  for (const line of queue) {
    const ticket = byOrder.get(line.order_id) || {
      orderId: line.order_id, tableLabel: line.table_label, displayRef: line.display_ref, releasedAt: line.released_at,
      staffOrder: line.source === 'STAFF', seen: !!line.seen_at, dueAt: null, lines: [],
    }
    ticket.lines.push(line)
    if (cooking(line) > 0 && line.expected_ready_at && (!ticket.dueAt || line.expected_ready_at > ticket.dueAt)) ticket.dueAt = line.expected_ready_at
    byOrder.set(line.order_id, ticket)
  }
  return [...byOrder.values()].filter(ticket => ticket.lines.some(line => cooking(line) > 0))
}

// Minutes since the kitchen could first see the ticket, against the longest estimate among what
// is still cooking: amber from 75% of it, red once past it. Without estimates: 10 and 20 minutes.
// Not the "due" time: that slides later whenever the kitchen stalls, so it can never be overdue.
function ticketUrgency(ticket: Ticket, now: number): Urgency {
  const minutes = ageSeconds(ticket.releasedAt, now) / 60
  const limit = Math.max(0, ...ticket.lines.filter(line => cooking(line) > 0).map(line => line.estimate_max_minutes))
  const [warn, late] = limit ? [limit * 0.75, limit] : [10, 20]
  return minutes > late ? 'late' : minutes >= warn ? 'warn' : 'calm'
}

const clock = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })

export default function KitchenView({ queue, tasks, now, busy, streamLive, alert, act }: {
  queue: QueueLine[]; tasks: Tasks | null; now: number; busy: boolean; streamLive: boolean
  alert: { muted: boolean; toggle: () => void }; act: Act
}) {
  const [undoable, setUndoable] = useState<{ label: string; moves: Moved[] } | null>(null)
  const [partial, setPartial] = useState<QueueLine | null>(null)
  const [amount, setAmount] = useState(1)
  const undoTimer = useRef(0)
  const pressTimer = useRef(0)
  const longPressed = useRef(false)

  // A wall screen must not go dark. The lock is lost whenever the tab is hidden, so ask again.
  useEffect(() => {
    let lock: WakeLockSentinel | null = null
    let gone = false
    const keepAwake = () => {
      // A lock granted after the view has closed is given straight back.
      if (!document.hidden) navigator.wakeLock?.request('screen').then(sentinel => { if (gone) void sentinel.release().catch(() => {}); else lock = sentinel }).catch(() => {})
    }
    keepAwake()
    document.addEventListener('visibilitychange', keepAwake)
    return () => { gone = true; document.removeEventListener('visibilitychange', keepAwake); void lock?.release().catch(() => {}) }
  }, [])
  useEffect(() => () => { window.clearTimeout(undoTimer.current); window.clearTimeout(pressTimer.current) }, [])

  function offerUndo(label: string, moves: Moved[]) {
    setUndoable({ label, moves })
    window.clearTimeout(undoTimer.current)
    undoTimer.current = window.setTimeout(() => setUndoable(null), 10000)
  }
  const nextState = (line: QueueLine) => line.queued_qty > 0 ? 'PREPARING' as const : 'READY' as const
  const unitsToMove = (line: QueueLine) => line.queued_qty > 0 ? line.queued_qty : line.preparing_qty

  async function moveLine(line: QueueLine, quantity = unitsToMove(line)) {
    const to_state = nextState(line)
    const result = await act(() => api.patch<{ revision: number }>(`/api/v1/staff/lines/${line.line_id}/progress`, { to_state, quantity, expected_revision: line.revision }))
    if (result) offerUndo(`${quantity} × ${line.item_name} ${to_state === 'PREPARING' ? 'started' : 'ready'}`, [{ line_id: line.line_id, revision: result.revision }])
  }
  async function moveTicket(ticket: Ticket, to_state: 'PREPARING' | 'READY') {
    const result = await act(() => api.post<{ moved: Moved[] }>(`/api/v1/staff/orders/${ticket.orderId}/progress`, { to_state }))
    if (result) offerUndo(`${ticket.tableLabel}: ${to_state === 'PREPARING' ? 'all started' : 'all ready'}`, result.moved)
  }
  async function undo() {
    const pending = undoable
    if (!pending) return
    setUndoable(null)
    for (const move of pending.moves) {
      if (!await act(() => api.post(`/api/v1/staff/lines/${move.line_id}/undo`, { expected_revision: move.revision }))) break
    }
  }
  function openPartial(line: QueueLine) { setAmount(1); setPartial(line) }
  // A long press opens the stepper for part of a line; the "more" button beside it does the same.
  function pressStart(line: QueueLine) {
    longPressed.current = false
    pressTimer.current = window.setTimeout(() => { longPressed.current = true; openPartial(line) }, 550)
  }
  function tapLine(line: QueueLine) {
    if (longPressed.current) { longPressed.current = false; return }
    void moveLine(line)
  }

  const tickets = ticketsOf(queue)
  const warnAfter = tasks?.timings.DELIVERY_WARN_SECONDS ?? 120
  return <section className="kds" data-testid="kitchen-view" aria-busy={!tasks}>
    <header className="kds-head">
      <h2>{tickets.length} {tickets.length === 1 ? 'ticket' : 'tickets'}</h2>
      <div className="kds-head-actions">
        <span className="staff-muted" data-testid="stream-status">{streamLive ? 'Live' : 'Updates every 10 seconds'}</span>
        <button type="button" className="tap" onClick={alert.toggle} aria-pressed={!alert.muted} aria-label={alert.muted ? 'Turn the new-order sound on' : 'Turn the new-order sound off'}>{alert.muted ? <BellOff size={20} /> : <Bell size={20} />}</button>
      </div>
    </header>
    {tickets.length ? <div className="kds-grid">{tickets.map(ticket => {
      const startable = ticket.lines.some(line => line.queued_qty > 0)
      const urgency = ticketUrgency(ticket, now)
      return <article className={`kds-ticket ${urgency}`} data-testid="ticket" key={ticket.orderId}>
        <button type="button" className="kds-ticket-head" onClick={() => { if (!ticket.seen) void act(() => api.post(`/api/v1/staff/orders/${ticket.orderId}/seen`, {})) }}>
          <strong className="kds-table">{ticket.tableLabel}</strong>
          <span className="kds-tags">{!ticket.seen && <b className="kds-tag new">New</b>}{ticket.staffOrder && <b className="kds-tag">Staff order</b>}</span>
          <span className="kds-ref">Order {ticket.displayRef}</span>
          <span className="kds-age">{urgency === 'late' ? 'Overdue · ' : urgency === 'warn' ? 'Waiting · ' : ''}{ageLabel(ageSeconds(ticket.releasedAt, now))}{ticket.dueAt ? ` · due ${clock(ticket.dueAt)}` : ''}</span>
        </button>
        <ul className="kds-lines">{ticket.lines.map(line => <li key={line.line_id} className={cooking(line) ? '' : 'done'}>
          <div className="kds-line-row">
            <button type="button" className="kds-line" data-testid="ticket-line" disabled={busy || !cooking(line)} onClick={() => tapLine(line)} onPointerDown={() => pressStart(line)} onPointerUp={() => window.clearTimeout(pressTimer.current)} onPointerLeave={() => window.clearTimeout(pressTimer.current)}>
              <span className="kds-qty">{cooking(line) || line.ready_qty}</span>
              <span className="kds-item">{line.item_name}<small>{line.variant_name}</small>{line.modifiers.map(modifier => <small key={modifier.group_name + modifier.option_name}>+ {modifier.option_name}</small>)}</span>
              <span className="kds-stage">{line.queued_qty > 0 ? `${line.queued_qty} to start` : line.preparing_qty > 0 ? `${line.preparing_qty} cooking` : 'At the pass'}</span>
            </button>
            {unitsToMove(line) > 1 && <button type="button" className="tap" disabled={busy} onClick={() => openPartial(line)} aria-label={`Move only some of ${line.item_name}`}><MoreHorizontal size={20} /></button>}
          </div>
          {line.notes && <p className="kds-note">{line.notes}</p>}
        </li>)}</ul>
        <button type="button" className="kds-all" data-testid="ticket-all" disabled={busy} onClick={() => void moveTicket(ticket, startable ? 'PREPARING' : 'READY')}>{startable ? 'Start all' : 'All ready'}</button>
      </article>
    })}</div> : <div className="staff-empty"><ChefHat size={32} /><h3>All clear in the kitchen</h3><p>New orders show up here on their own.</p></div>}

    <section className="kds-pass" data-testid="pass">
      <h3>At the pass</h3>
      {tasks?.deliveries.length ? <ul>{tasks.deliveries.map(task => {
        const waited = ageSeconds(task.created_at, now)
        return <li key={task.id} className={!task.assigned_to_id && waited >= warnAfter ? 'late' : ''}>
          <strong>{task.table_label}</strong>
          <span>{task.lines.map(line => `${line.ready_qty} × ${line.item_name}`).join(', ')}</span>
          <em>{task.assigned_to_id ? `${firstName(task.assigned_to_name)}${task.status === 'ACKNOWLEDGED' ? ' is coming' : ''}` : 'No runner'}</em>
        </li>
      })}</ul> : <p className="staff-muted">Nothing is waiting to be carried.</p>}
    </section>

    {undoable && <div className="kds-undo" role="status" data-testid="undo-bar"><span>{undoable.label}</span><button type="button" onClick={() => void undo()}><Undo2 size={18} /> Undo</button></div>}
    {partial && <StaffModal title={`${partial.item_name}: how many?`} onClose={() => setPartial(null)}>
      <div className="kds-stepper">
        <button type="button" className="tap" onClick={() => setAmount(Math.max(1, amount - 1))} aria-label="One fewer">−</button>
        <strong data-testid="partial-amount">{amount}</strong>
        <button type="button" className="tap" onClick={() => setAmount(Math.min(unitsToMove(partial), amount + 1))} aria-label="One more">+</button>
      </div>
      <button type="button" className="staff-primary sf-wide" disabled={busy} onClick={() => { const line = partial; setPartial(null); void moveLine(line, amount) }}>{nextState(partial) === 'PREPARING' ? `Start ${amount}` : `${amount} ready`}</button>
    </StaffModal>}
  </section>
}
