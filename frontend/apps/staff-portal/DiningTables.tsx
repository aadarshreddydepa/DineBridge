import { confirmAction } from '@dinebridge/ui/confirmAction'
import { useState, type FormEvent } from 'react'
import { Armchair, Plus, Trash2 } from 'lucide-react'
import { ApiError } from '@dinebridge/api-client'
import StaffModal from '@dinebridge/workspace/StaffModal'
import type { FloorTable } from '@dinebridge/workspace/types'

export type DiningTable = FloorTable

// What the table is waiting for, and only that: a line of zeros says nothing.
function waitingFor(table: DiningTable) {
  if (!table.visit_id) return 'Ready for guests'
  const { unseen_orders: orders = 0, open_requests: requests = 0 } = table
  return [orders > 0 && `${orders} new order${orders === 1 ? '' : 's'}`, requests > 0 && `${requests} request${requests === 1 ? '' : 's'}`]
    .filter(Boolean).join(', ') || 'Nothing waiting'
}

export default function DiningTables({ tables, selectedId, canManage, onSelect, onCreate, onDelete, onError }: {
  tables: DiningTable[]; selectedId: string | null; canManage: boolean
  onSelect: (table: DiningTable) => void; onCreate: (label: string, capacity: number) => Promise<void>
  onDelete: (table: DiningTable) => Promise<void>; onError: (message: string) => void
}) {
  const [modalOpen, setModalOpen] = useState(false)
  const [label, setLabel] = useState('')
  const [capacity, setCapacity] = useState('4')
  const [busy, setBusy] = useState(false)
  const [showRequired, setShowRequired] = useState(false)
  const [nameError, setNameError] = useState('')
  const seats = Number(capacity)
  const invalidSeats = !Number.isInteger(seats) || seats < 1 || seats > 20
  async function submit(event: FormEvent) {
    event.preventDefault(); setShowRequired(true)
    if (!label.trim() || invalidSeats) return
    setBusy(true)
    try { await onCreate(label.trim(), seats); setModalOpen(false); setLabel(''); setCapacity('4'); setShowRequired(false) }
    catch (failure) {
      if (failure instanceof ApiError && failure.code === 'TABLE_NAME_TAKEN') setNameError(failure.message)
      else onError((failure as Error).message)
    }
    finally { setBusy(false) }
  }
  const first = tables.length === 0
  const form = (
    <form className="staff-dialog-form" onSubmit={submit} noValidate>
      <label>
        <span>Table name <span className="staff-required" aria-hidden="true">*</span></span>
        <input value={label} onChange={event => { setLabel(event.target.value); setNameError('') }} placeholder="e.g. Table 01"
          maxLength={80} data-dialog-autofocus required aria-invalid={!!nameError || (showRequired && !label.trim())} />
        {nameError && <small className="staff-field-error" role="alert">{nameError}</small>}
        {showRequired && !label.trim() && <small className="staff-field-error">Enter a table name.</small>}
      </label>
      <label>
        <span>Seating capacity <span className="staff-required" aria-hidden="true">*</span></span>
        <input type="number" min="1" max="20" value={capacity} onChange={event => setCapacity(event.target.value)}
          required aria-invalid={showRequired && invalidSeats} />
        {showRequired && invalidSeats && <small className="staff-field-error">Enter a capacity from 1 to 20.</small>}
      </label>
      <div className={first ? 'first-table-action' : 'staff-modal-actions'}>
        {!first && <button type="button" className="staff-secondary" onClick={() => setModalOpen(false)}>Cancel</button>}
        <button className="staff-primary" disabled={busy}>
          {first && <Plus size={16} aria-hidden="true" />}
          {busy ? 'Saving…' : first ? 'Add table' : 'Save table'}
        </button>
      </div>
    </form>
  )

  if (first) return (
    <section className="staff-panel first-table">
      <h2>{canManage ? 'Add your first table' : 'No tables yet'}</h2>
      <p className="staff-muted">{canManage
        ? 'Give the table a name and seat count to generate its QR code for guest orders.'
        : 'Ask an owner or manager to add tables for this outlet.'}</p>
      {canManage && form}
    </section>
  )

  return <>
    <div className="staff-section-head">
      <h2>Your tables</h2>
      {canManage && <button className="staff-primary" onClick={() => { setShowRequired(false); setNameError(''); setModalOpen(true) }}>
        <Plus size={16} /> Add table
      </button>}
    </div>
    <div className="table-grid">{tables.map(table => <article className={`table-card ${selectedId === table.id ? 'selected' : ''}`} key={table.id}><div className="table-card-top"><span className={`table-status ${table.status?.toLowerCase() || 'available'}`}>{table.status === 'CHECKOUT' ? 'Billing' : table.status === 'PENDING' ? 'To confirm' : table.visit_id ? 'Dining' : 'Available'}</span>{canManage && <button className="table-delete" onClick={async () => { if ((await confirmAction('Delete table', `The QR code for ${table.label} will stop working. You can reuse the table name later.`, { danger: true }))) void onDelete(table) }} aria-label={`Delete ${table.label}`}><Trash2 size={15} /></button>}</div><button className="table-card-main" onClick={() => onSelect(table)}><strong>{table.label}</strong><span className="table-seating"><Armchair size={16} aria-hidden="true" />{table.seating_capacity} {table.seating_capacity === 1 ? 'seat' : 'seats'}</span><small>{waitingFor(table)}</small></button></article>)}</div>
    {modalOpen && canManage && <StaffModal title="Add dining table" onClose={() => setModalOpen(false)}>{form}</StaffModal>}
  </>
}
