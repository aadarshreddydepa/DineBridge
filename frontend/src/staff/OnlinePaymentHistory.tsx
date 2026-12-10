import { useEffect, useState } from 'react'
import { api } from '../api'
import { rupees } from '../money'

type Attempt = { id: string; invoice_number: string; status: string; amount_paise: number; tip_paise: number
  failure_code: string | null; refund_status: string | null }
const LABELS: Record<string, string> = {
  CREATED: 'Preparing', PENDING: 'Awaiting payment', CAPTURED: 'Confirmed', UNAPPLIED: 'Could not be applied',
  FAILED: 'Cancelled or declined', EXPIRED: 'Expired',
}
const REFUNDS: Record<string, string> = {
  REQUESTED: 'Requested', ACCEPTED: 'Processing', PROCESSED: 'Returned', FAILED: 'Needs attention', REJECTED: 'Needs attention',
}

export default function OnlinePaymentHistory({ outletId, tick }: { outletId: string; tick: number }) {
  const path = `/api/v1/staff/outlets/${outletId}/online-payments`
  const [rows, setRows] = useState<Attempt[]>([])
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    if (!open) return
    let alive = true
    api.get<{ attempts: Attempt[] }>(path).then(found => {
      if (alive) setRows(found.attempts)
    }).catch(failure => { if (alive) setError((failure as Error).message) })
    return () => { alive = false }
  }, [open, path, tick, refresh])

  async function action(row: Attempt, operation: 'cancel' | 'recheck') {
    setBusy(true); setError('')
    try { await api.post(`${path}/${row.id}/${operation}`, {}); setRefresh(value => value + 1) }
    catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  return <details className="staff-panel" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Online payment activity</summary>
    {open && <div className="staff-form">
      <button type="button" className="staff-secondary" onClick={() => setRefresh(value => value + 1)}>Refresh activity</button>
      {error && <p className="staff-alert error" role="alert">{error}</p>}
      {!rows.length ? <p>No online attempts to show.</p> : <ul>{rows.map(row => <li key={row.id}>
        <p>{row.invoice_number} · {rupees(row.amount_paise)} · {LABELS[row.status] || row.status}
          {row.tip_paise > 0 && ` · Tip ${rupees(row.tip_paise)}`}
          {row.refund_status && ` · Refund ${REFUNDS[row.refund_status] || row.refund_status}`}</p>
        {['CREATED', 'PENDING', 'EXPIRED'].includes(row.status) && <button type="button" className="staff-secondary"
          disabled={busy} onClick={() => void action(row, 'recheck')}>Check again</button>}
        {['CREATED', 'PENDING'].includes(row.status) && <button type="button" className="staff-secondary"
          disabled={busy} onClick={() => { if (window.confirm('Cancel this payment attempt?')) void action(row, 'cancel') }}>Cancel attempt</button>}
      </li>)}</ul>}
    </div>}
  </details>
}
