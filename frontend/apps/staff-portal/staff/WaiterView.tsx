import { useState } from 'react'
import { CircleCheck, Coffee } from 'lucide-react'
import { api } from '@dinebridge/api-client'
import StaffModal from '@dinebridge/workspace/StaffModal'
import { ticketsOf } from './KitchenView'
import { PendingCard, TaskCard, canTake, taskPath, type TaskKind } from './TaskCard'
import { tableState } from './TableSheet'
import type { Act, AnyTask, DeliveryTask, FloorTable, Outlet, QueueLine, ReadyLine, StaffUser, Tasks } from '@dinebridge/workspace/types'
import { firstName } from './time'
import { useTaskAlert } from './useTaskAlert'

type Entry = { kind: TaskKind; task: AnyTask }
// "Served" covers what this card listed, not whatever is at the pass when the tap arrives: the server
// refuses (409) if less than this is ready now and leaves anything plated since for a new task.
const servedLines = (task: DeliveryTask) => Object.fromEntries(task.lines.map(line => [line.line_id, line.ready_qty]))
const oldestFirst = (a: Entry, b: Entry) => a.task.created_at.localeCompare(b.task.created_at)

// The waiter's phone: what is mine to do now, what anyone may take, and my tables.
export default function WaiterView({ queue, outlet, me, tables, tasks, now, busy, act, playAlert, onOpenTable }: {
  queue: QueueLine[]; outlet: Outlet; me: StaffUser; tables: FloorTable[]; tasks: Tasks | null; now: number; busy: boolean
  act: Act; playAlert: () => void; onOpenTable: (table: FloorTable) => void
}) {
  const [tab, setTab] = useState<'tasks' | 'tables'>('tasks')
  const [editing, setEditing] = useState(false)
  const duty = tasks?.duty || []
  const onDuty = duty.some(entry => entry.user_id === me.id)
  const all: Entry[] = tasks ? [...tasks.requests.map(task => ({ kind: 'call' as const, task })), ...tasks.deliveries.map(task => ({ kind: 'delivery' as const, task }))] : []
  const mine = all.filter(entry => entry.task.assigned_to_id === me.id)
  // Unanswered calls, then unanswered deliveries, then what I have already answered; oldest first in each.
  const waiting = [...mine.filter(entry => entry.task.status === 'OPEN' && entry.kind === 'call').sort(oldestFirst), ...mine.filter(entry => entry.task.status === 'OPEN' && entry.kind === 'delivery').sort(oldestFirst)]
  const answered = mine.filter(entry => entry.task.status === 'ACKNOWLEDGED').sort(oldestFirst)
  const grabs = tasks ? all.filter(entry => entry.task.assigned_to_id !== me.id && canTake(entry.kind, entry.task, me.id, now, tasks.timings)).sort(oldestFirst) : []
  const myTables = tables.filter(table => table.waiter_id === me.id)
  const myVisits = new Set(myTables.map(table => table.visit_id))
  const cooking = ticketsOf(queue.filter(line => myVisits.has(line.visit_id) && line.queued_qty + line.preparing_qty > 0))
  const pendingMine = tasks?.pending_visits.filter(visit => visit.waiter_id === me.id) || []
  // A table to confirm whose waiter is nobody, or nobody on duty, is anyone's to confirm.
  const pendingOpen = tasks?.pending_visits.filter(visit => visit.waiter_id !== me.id && !duty.some(entry => entry.user_id === visit.waiter_id)) || []
  const assigned = pendingMine.length + waiting.length + answered.length
  const available = pendingOpen.length + grabs.length
  useTaskAlert(!tasks ? null : onDuty ? [...waiting.map(entry => entry.task.id), ...pendingMine.map(visit => visit.visit_id)] : [], playAlert)

  const card = ({ kind, task }: Entry) => tasks && <TaskCard key={task.id} kind={kind} task={task} me={me.id} now={now} timings={tasks.timings} busy={busy}
    onClaim={() => void act(() => api.post(taskPath(kind, task.id, 'claim'), {}))}
    onDone={() => void act(() => kind === 'call' ? api.post(taskPath(kind, task.id, 'resolve'), {}) : api.post(taskPath(kind, task.id, 'served'), { lines: servedLines(task as DeliveryTask) }))}
    onRelease={() => void act(() => api.post(taskPath(kind, task.id, 'release'), {}), 'Back in the pool.')}
    onServeLine={(line: ReadyLine) => void act(() => api.patch(`/api/v1/staff/lines/${line.line_id}/progress`, { to_state: 'SERVED', quantity: line.ready_qty, expected_revision: line.revision }))} />
  const pendingCard = (visit: Tasks['pending_visits'][number]) => tasks && <PendingCard key={visit.visit_id} visit={visit} now={now} timings={tasks.timings} busy={busy}
    onAccept={() => void act(() => api.post(`/api/v1/staff/visits/${visit.visit_id}/accept`, {}), `${visit.table_label} accepted.`)}
    onReject={reason => void act(() => api.post(`/api/v1/staff/visits/${visit.visit_id}/void`, { reason }), `${visit.table_label} rejected.`)} />

  return <section className="waiter" data-testid="waiter-view">
    <header className="waiter-head">
      {onDuty ? <div className="waiter-tabs" role="tablist" aria-label="Waiter views">
        <button type="button" role="tab" aria-selected={tab === 'tasks'} className={tab === 'tasks' ? 'active' : ''} onClick={() => setTab('tasks')}>
          Tasks{assigned > 0 && <b>{assigned}</b>}
        </button>
        <button type="button" role="tab" aria-selected={tab === 'tables'} className={tab === 'tables' ? 'active' : ''} onClick={() => setTab('tables')}>Tables</button>
      </div> : <h2>My shift</h2>}
      <label className="duty-switch"><span>{onDuty ? 'On duty' : 'Off duty'}</span>
        <button type="button" className="staff-setting-toggle" role="switch" aria-checked={onDuty} aria-label="On duty" data-testid="duty-switch" disabled={busy || !tasks}
          onClick={() => void act(() => api.put(`/api/v1/staff/outlets/${outlet.id}/duty`, { on_duty: !onDuty }), onDuty ? 'You are off duty.' : 'You are on duty.')}><span /></button></label>
    </header>
    {!onDuty ? <div className="staff-empty waiter-off" data-testid="off-duty"><Coffee size={28} aria-hidden />Go on duty to receive tasks.</div> : <>
      {tab === 'tasks' ? <>
        <section className="waiter-assigned">
          <div className="waiter-section-head">
            <h3>My tables <small>{myTables.length}</small></h3>
            <button type="button" className="task-minor" data-testid="edit-tables" onClick={() => setEditing(true)}>Edit</button>
          </div>
          <div className="waiter-chips">{myTables.length ? myTables.map(table =>
            <button type="button" key={table.id} onClick={() => onOpenTable(table)}>
              {table.label}<small>{tableState(table)}</small>
            </button>) : <span className="sf-hint">Tap Edit to select your tables.</span>}</div>
        </section>
        {assigned > 0 && <>
          <h3 className="waiter-title">Now</h3>
          <div className="task-list" data-testid="now-list">{pendingMine.map(pendingCard)}{waiting.map(card)}{answered.map(card)}</div>
        </>}
        {available > 0 && <>
          <h3 className="waiter-title">Up for grabs</h3>
          <div className="task-list" data-testid="grab-list">{pendingOpen.map(pendingCard)}{grabs.map(card)}</div>
        </>}
        {cooking.length > 0 && <>
          <h3 className="waiter-title">In the kitchen</h3>
          <div className="task-list">{cooking.map(ticket =>
            <article key={ticket.orderId} className="waiter-progress">
              <header><strong>{ticket.tableLabel}</strong><span>Order {ticket.displayRef}</span></header>
              {ticket.lines.map(line => <div key={line.line_id}>
                <span>{line.item_name}{line.variant_name !== 'Regular' && ` (${line.variant_name})`}</span>
                <small>
                  {line.queued_qty > 0 && <span>{line.queued_qty} queued</span>}
                  {line.preparing_qty > 0 && <span>{line.preparing_qty} preparing</span>}
                </small>
              </div>)}
            </article>)}</div>
        </>}
        {!assigned && !available && !cooking.length && <p className="waiter-clear" role="status"><CircleCheck size={17} aria-hidden />No pending tasks</p>}
      </> : <div className="task-list" data-testid="my-tables">{myTables.length ? myTables.map(table => <button type="button" className="waiter-table" key={table.id} onClick={() => onOpenTable(table)}><strong>{table.label}</strong><span>{tableState(table)}</span></button>) : <div className="staff-empty compact">You have no tables. Take some under Tasks → Edit.</div>}</div>}
    </>}
    {editing && <StaffModal title="My tables" onClose={() => setEditing(false)}>
      <div className="table-checklist">{tables.map(table => {
        const holder = duty.find(entry => entry.user_id === table.waiter_id && entry.user_id !== me.id)
        const checked = table.waiter_id === me.id
        return <label key={table.id} className={holder ? 'held' : ''}><input type="checkbox" checked={checked} disabled={busy || !!holder}
          onChange={() => void act(() => api.put(`/api/v1/staff/tables/${table.id}/waiter`, { user_id: checked ? null : me.id }))} />
          <span>{table.label}</span><small>{holder ? firstName(holder.full_name) : checked ? 'Yours' : 'Free'}</small></label>
      })}</div>
      <button type="button" className="staff-primary sf-wide" onClick={() => setEditing(false)}>Done</button>
    </StaffModal>}
  </section>
}
