import Picker from '@dinebridge/ui/Picker'
import { confirmAction } from '@dinebridge/ui/confirmAction'
import { useEffect, useState } from 'react'
import { api } from '@dinebridge/api-client'
import type { Order } from '@dinebridge/types'
import StaffModal from '@dinebridge/workspace/StaffModal'
import { PendingCard } from './TaskCard'
import type { Act, FloorTable, StaffUser, Tasks } from '@dinebridge/workspace/types'
import { firstName } from './time'

export function tableState(table: FloorTable) {
  if (table.status === 'PENDING') return 'Waiting for confirmation'
  if (table.status === 'CHECKOUT') return 'Checkout'
  if (table.open_requests > table.bill_requests) return 'Calling'
  if (table.ready_units > 0) return 'Food ready'
  if (table.bill_requests > 0) return 'Bill requested'
  if (table.status === 'OPEN') return table.order_count ? 'Dining' : 'Seated'
  return 'Free'
}

// Everything staff do with one table. Waiters and managers share it; what a role may not do is
// not shown, and the API refuses it anyway.
export default function TableSheet({ table, tables, tasks, me, canManage, now, busy, act, onClose, onAddOrder, onViewQr, onRotateQr }: {
  table: FloorTable; tables: FloorTable[]; tasks: Tasks | null; me: StaffUser; canManage: boolean; now: number; busy: boolean
  act: Act; onClose: () => void; onAddOrder?: (table: FloorTable) => void
  onViewQr?: (table: FloorTable) => void; onRotateQr?: (table: FloorTable) => void
}) {
  const [orders, setOrders] = useState<Order[]>([])
  const [loaded, setLoaded] = useState(false)   // whether orders is what the table has now
  const [moveTo, setMoveTo] = useState('')
  useEffect(() => {
    let live = true
    setLoaded(false)
    if (!table.visit_id) { setOrders([]); return }
    api.get<{ orders: Order[] }>(`/api/v1/staff/visits/${table.visit_id}/orders`).then(result => { if (live) { setOrders(result.orders); setLoaded(true) } }).catch(() => {})
    return () => { live = false }
  }, [table.visit_id, table.order_count, table.status, table.ready_units])

  const duty = tasks?.duty || []
  const onDuty = duty.some(entry => entry.user_id === me.id)
  const waiter = duty.find(entry => entry.user_id === table.waiter_id)
  const pending = tasks?.pending_visits.find(visit => visit.visit_id === table.visit_id)
  const freeTables = tables.filter(other => other.id !== table.id && !other.visit_id)
  // The API releases a table only while nothing live is on it (409 VISIT_HAS_ORDERS otherwise), so
  // the button is offered only then: no orders at all, or every unit of every order cancelled.
  const canRelease = table.status === 'OPEN' && (table.order_count === 0
    || (loaded && orders.every(order => order.lines.every(line => line.quantity === line.cancelled_qty))))
  const setWaiter = (userId: string | null, done: string) => act(() => api.put(`/api/v1/staff/tables/${table.id}/waiter`, { user_id: userId }), done)

  return <StaffModal title={table.label} onClose={onClose} wide>
    <div className="sheet-body-staff" data-testid="table-sheet">
      <p className="sheet-state" data-testid="table-state">{tableState(table)} · {table.seating_capacity} seats · {waiter ? `${firstName(waiter.full_name)}'s table` : 'No waiter'}</p>

      {pending && tasks && <PendingCard visit={pending} now={now} timings={tasks.timings} busy={busy}
        onAccept={() => void act(() => api.post(`/api/v1/staff/visits/${pending.visit_id}/accept`, {}), `${table.label} accepted.`)}
        onReject={reason => void act(() => api.post(`/api/v1/staff/visits/${pending.visit_id}/void`, { reason }), `${table.label} rejected.`).then(done => { if (done) onClose() })} />}

      {orders.map(order => <div className="sheet-order" key={order.id}>
        <strong>Order {order.display_ref}{order.source === 'STAFF' && <em>Added by the team</em>}{order.held && <em>Held</em>}</strong>
        {order.lines.map(line => <p key={line.id}>{line.quantity} × {line.item_name}{line.cancelled_qty ? ` (${line.cancelled_qty} cancelled)` : ''}{line.notes && <q>{line.notes}</q>}</p>)}
      </div>)}
      {table.status === 'OPEN' && !orders.length && <p className="sf-hint">Seated. Nothing ordered yet.</p>}
      {table.status === 'CHECKOUT' && <p className="sf-hint">Billing has started. Finish or cancel it under Tables.</p>}

      <div className="sheet-actions">
        {!table.visit_id && <button type="button" className="staff-primary sf-wide" data-testid="open-table" disabled={busy} onClick={() => void act(() => api.post(`/api/v1/staff/tables/${table.id}/open`, {}), `${table.label} is open.`)}>Open table</button>}
        {onAddOrder && (!table.visit_id || table.status === 'OPEN') && <button type="button" className="staff-primary sf-wide" data-testid="add-order" disabled={busy} onClick={() => onAddOrder(table)}>Add order</button>}
        {canRelease && <button type="button" className="staff-secondary sf-wide" data-testid="release-table" disabled={busy} onClick={async () => {
          if ((await confirmAction('Release table', `Guests at ${table.label} will need to scan again. You can only release a table with no orders.`))) void act(() => api.post(`/api/v1/staff/visits/${table.visit_id}/void`, { reason: 'Table released' }), `${table.label} released.`).then(done => { if (done) onClose() })
        }}>Release table</button>}
      </div>

      <h3 className="sheet-heading">Waiter</h3>
      {canManage ? <label className="sf-field">Whose table is this?
        <Picker data-testid="assign-waiter" value={waiter ? waiter.user_id : ''} disabled={busy} onChange={event => void setWaiter(event.target.value || null, 'Table assigned.')}>
          <option value="">Nobody</option>
          {duty.map(entry => <option key={entry.user_id} value={entry.user_id}>{entry.full_name} ({entry.table_ids.length} tables)</option>)}
        </Picker></label>
        : table.waiter_id === me.id ? <button type="button" className="staff-secondary sf-wide" data-testid="drop-table" disabled={busy} onClick={() => void setWaiter(null, 'Table dropped.')}>Drop this table</button>
        : <button type="button" className="staff-secondary sf-wide" data-testid="take-table" disabled={busy || !onDuty || !!waiter} onClick={() => void setWaiter(me.id, `${table.label} is yours.`)}>{waiter ? `${firstName(waiter.full_name)} has this table` : onDuty ? 'Take this table' : 'Go on duty to take tables'}</button>}

      {canManage && (table.status === 'OPEN' || table.status === 'PENDING') && <>
        <h3 className="sheet-heading">Move the party</h3>
        <div className="sheet-move"><Picker data-testid="move-target" value={moveTo} onChange={event => setMoveTo(event.target.value)} aria-label="Move to table">
          <option value="">Choose a free table</option>
          {freeTables.map(other => <option key={other.id} value={other.id}>{other.label} ({other.seating_capacity} seats)</option>)}
        </Picker>
        <button type="button" className="staff-primary" data-testid="move-table" disabled={busy || !moveTo} onClick={() => void act(() => api.post(`/api/v1/staff/visits/${table.visit_id}/move`, { to_table_id: moveTo }), 'Party moved. Their phones follow.').then(done => { if (done) onClose() })}>Move</button></div>
      </>}

      {canManage && onViewQr && onRotateQr && <div className="sheet-actions quiet"><button type="button" className="staff-secondary" disabled={busy} onClick={() => onViewQr(table)}>View / print QR</button><button type="button" className="staff-secondary" disabled={busy} onClick={() => onRotateQr(table)}>Regenerate QR</button></div>}
    </div>
  </StaffModal>
}
