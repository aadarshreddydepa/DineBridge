import Picker from '@dinebridge/ui/Picker'
import { confirmAction } from '@dinebridge/ui/confirmAction'
import { useEffect, useState } from 'react'
import { api } from '@dinebridge/api-client'
import { rupees } from '@dinebridge/ui/money'

type Attempt = { id: string; invoice_number: string; status: string; amount_paise: number; tip_paise: number
  request_status: string | null; refund_request_id: string | null; cleared: boolean; kind: string
  provider_payment_id: string | null; refund_error: string | null
  failure_code: string | null; refund_status: string | null }
const LABELS: Record<string, string> = {
  CREATED: 'Preparing', PENDING: 'Awaiting payment', CAPTURED: 'Confirmed', UNAPPLIED: 'Could not be applied',
  FAILED: 'Cancelled or declined', EXPIRED: 'Expired',
}
const REFUNDS: Record<string, string> = {
  REQUESTED: 'Requested', ACCEPTED: 'Processing', PROCESSED: 'Returned', FAILED: 'Needs attention', REJECTED: 'Needs attention',
}

export default function OnlinePaymentHistory({ outletId, tick, canManage }: { canManage: boolean; outletId: string; tick: number }) {
  const [page, setPage] = useState(1)
  const [more, setMore] = useState(false)
  const [filters, setFilters] = useState('')
  const path = `/api/v1/staff/outlets/${outletId}/online-payments`
  const [rows, setRows] = useState<Attempt[]>([])
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    if (!open) return
    let alive = true
    api.get<{ attempts: Attempt[]; more: boolean }>(`${path}?page=${page}&${filters}`).then(found => {
      if (alive) { setRows(found.attempts); setMore(found.more) }
    }).catch(failure => { if (alive) setError((failure as Error).message) })
    return () => { alive = false }
  }, [open, path, tick, refresh, page, filters])

  async function action(row: Attempt, operation: 'cancel' | 'recheck' | 'recover') {
    setBusy(true); setError('')
    try { await api.post(`${path}/${operation === 'recover' ? row.refund_request_id : row.id}/${operation}`, {}); setRefresh(value => value + 1) }
    catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  return <details className="staff-panel payment-history" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Online payment activity</summary>
    {open && <div className="staff-form">
      <form className="history-filters" onSubmit={event => {
        event.preventDefault()
        const query = new URLSearchParams()
        new FormData(event.currentTarget).forEach((value, key) => { if (value) query.set(key, String(value)) })
        setFilters(query.toString()); setPage(1); setRows([]); setError(''); setRefresh(value => value + 1)
      }}>
        <label>Invoice or payment reference<input name="search" type="search" maxLength={100} /></label>
        <label>Bill date<input name="day" type="date" /></label>
        <label>Refund<Picker name="refund"><option value="">All activity</option><option value="OPEN">In progress</option>
          <option value="NEEDS_ATTENTION">Needs attention</option><option value="COMPLETED">Completed</option></Picker></label>
        <button className="staff-primary">Search</button>
      </form>
      <button type="button" className="staff-secondary" onClick={() => setRefresh(value => value + 1)}>Refresh activity</button>
      {error && <p className="staff-alert error" role="alert">{error}</p>}
      {!rows.length ? <p>No online attempts to show.</p> : <ul>{rows.map(row => <li key={row.id}>
        <p>{row.provider_payment_id}</p>
        <p>{row.invoice_number} · {rupees(row.amount_paise)} · {LABELS[row.status] || row.status}
          {row.tip_paise > 0 && ` · Tip ${rupees(row.tip_paise)}`}
          {row.refund_status && ` · Refund ${REFUNDS[row.refund_status] || row.refund_status}`}</p>
        {row.request_status === 'NEEDS_ATTENTION' && <div className="staff-alert error">
          {row.cleared ? 'Money returned. The accounting entry is incomplete.' :
            `Check the return with the provider before taking further action. ${row.refund_error || ''}`}
          {canManage && row.cleared && ['CREDIT_NOTE', 'TIP'].includes(row.kind) &&
            <button className="staff-secondary" disabled={busy} onClick={async () => {
              if ((await confirmAction('Finalize return', 'This updates the accounting record for the confirmed return. No money will be sent.'))) void action(row, 'recover')
            }}>Finalize return</button>}
        </div>}
        {['CREATED', 'PENDING', 'EXPIRED'].includes(row.status) && <button type="button" className="staff-secondary"
          disabled={busy} onClick={() => void action(row, 'recheck')}>Check again</button>}
        {['CREATED', 'PENDING'].includes(row.status) && <button type="button" className="staff-secondary"
          disabled={busy} onClick={async () => { if ((await confirmAction('Cancel attempt', 'This will cancel the selected payment attempt.', { danger: true }))) void action(row, 'cancel') }}>Cancel attempt</button>}
      </li>)}</ul>}
      <div className="staff-head-actions">
        <button className="staff-secondary" disabled={page === 1} onClick={() => { setRows([]); setPage(page - 1) }}>Previous</button>
        <span>Page {page}</span>
        <button className="staff-secondary" disabled={!more} onClick={() => { setRows([]); setPage(page + 1) }}>Next</button>
      </div>
    </div>}
  </details>
}
