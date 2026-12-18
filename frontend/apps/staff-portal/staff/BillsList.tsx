import { useEffect, useState } from 'react'
import { api } from '@dinebridge/api-client'
import type { BillSummary } from '@dinebridge/types/billing'
import { rupees } from '@dinebridge/ui/money'
import StaffModal from '@dinebridge/workspace/StaffModal'
import VisitBill, { pdfUrl } from './VisitBill'
import type { Act, StaffUser } from '@dinebridge/workspace/types'

const STATUS: Record<BillSummary['status'], string> = { ISSUED: 'Issued', PAID: 'Paid', VOID: 'Cancelled' }

// The business day's bills by number, for work after a table has closed: reprint, share, add a
// tip, correct a tender, issue a credit note. Opening a row shows the visit's bill panel.
export default function BillsList({ outletId, me, canBill, canManage, tick, busy, act }: {
  outletId: string; me: StaffUser; canBill: boolean; canManage: boolean; tick: number; busy: boolean; act: Act
}) {
  const [date, setDate] = useState('')  // '' is today's business date, which the server knows
  const [day, setDay] = useState<{ business_date: string; bills: BillSummary[] } | null>(null)
  const [error, setError] = useState('')
  const [openVisit, setOpenVisit] = useState<BillSummary | null>(null)
  useEffect(() => {
    let live = true
    api.get<{ business_date: string; bills: BillSummary[] }>(`/api/v1/staff/outlets/${outletId}/bills${date ? `?date=${date}` : ''}`)
      .then(next => { if (live) { setDay(next); setError('') } }).catch(failure => { if (live) setError((failure as Error).message) })
    return () => { live = false }
  }, [outletId, date, tick])
  useEffect(() => { setOpenVisit(null); setDate(''); setDay(null) }, [outletId])

  const selected = day?.bills.find(row => row.id === openVisit?.id) ?? openVisit
  const replacement = day?.bills.find(row => row.visit_id === selected?.visit_id && row.status !== 'VOID')
  return <section className="staff-panel" data-testid="bills-list">
    <div className="staff-panel-head"><div><span className="staff-kicker">{date ? 'BILLS OF THE DAY' : 'TODAY\'S BILLS'}</span><h2>Bills</h2></div>
      <label className="vb-date">Business day<input type="date" value={date || day?.business_date || ''} onChange={event => { setDate(event.target.value); setDay(null) }} data-testid="bills-date" /></label></div>
    {error && <div className="staff-alert error" role="alert">{error}</div>}
    {day?.bills.length ? day.bills.map(bill => <button type="button" className="request-row vb-bill-row" key={bill.id} onClick={() => setOpenVisit(bill)} data-testid="bill-row">
      <span className="queue-table">{bill.table_label}</span>
      <span><strong>{bill.invoice_number}</strong><small>{new Date(bill.issued_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}{bill.credit_note_number ? ` · credit note ${bill.credit_note_number}` : ''}</small></span>
      <span className={`bill-status ${bill.status.toLowerCase()}`}>{STATUS[bill.status] || bill.status}</span>
      <b>{rupees(bill.total_paise)}{bill.status === 'ISSUED' && bill.due_paise > 0 ? ` · ${rupees(bill.due_paise)} due` : ''}</b>
    </button>) : <div className="staff-empty compact">{day ? 'No bills on this day.' : error ? 'The bills could not be loaded.' : 'Loading…'}</div>}
    {selected && <StaffModal title={`Bill ${selected.invoice_number} · ${selected.table_label}`} onClose={() => setOpenVisit(null)} wide>
      {selected.status === 'VOID' ? <section className="staff-form">
        <strong>Cancelled · {rupees(selected.total_paise)}</strong>
        <a className="staff-secondary" href={pdfUrl(selected.id, 'A4')} target="_blank" rel="noreferrer">Download cancelled invoice</a>
        {replacement && <button className="staff-primary" onClick={() => setOpenVisit(replacement)}>Open replacement {replacement.invoice_number}</button>}
      </section> : <VisitBill key={selected.id} expectedBillId={selected.id} visitId={selected.visit_id} me={me} canBill={canBill} canManage={canManage} tick={tick} busy={busy} act={act} />}
    </StaffModal>}
  </section>
}
