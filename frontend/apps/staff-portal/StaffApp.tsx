import { confirmAction } from '@dinebridge/ui/confirmAction'
import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useWorkspace, Workspace } from '@dinebridge/workspace/Workspace'
import Account from '@dinebridge/workspace/Account'
import { CreditCard, Printer, UtensilsCrossed, X } from 'lucide-react'
import type { Act, FloorTable, QueueLine, Tasks } from '@dinebridge/workspace/types'
import { QRCodeSVG } from 'qrcode.react'
import { api, ApiError } from '@dinebridge/api-client'
import type { Config, Order } from '@dinebridge/types'
import DiningTables from './DiningTables'
import { useEventStream, type StreamEvent } from '@dinebridge/api-client/useEventStream'
import { useKitchenAlert } from './useKitchenAlert'
import BillsList from './staff/BillsList'
import OnlinePaymentHistory from './staff/OnlinePaymentHistory'
import FloorView from './staff/FloorView'
import KitchenView, { ticketsOf } from './staff/KitchenView'
import StaffOrder from './staff/StaffOrder'
import TableSheet from './staff/TableSheet'
import UpiClaims from './staff/UpiClaims'
import VisitBill from './staff/VisitBill'
import WaiterView from './staff/WaiterView'
import { useServerClock } from './staff/time'
import './staff/service.css'

const GamesPanel = lazy(() => import('./staff/GamesPanel'))

type Table = FloorTable
type ServiceRequest = { id: string; visit_id: string; table_label: string; kind: 'WAITER' | 'BILL'; requested_at: string }
type Reconciliation = { id: string; status: 'OPEN' | 'CHECKOUT' | 'CLOSED'; submitted_subtotal_paise: number; effective_subtotal_paise: number; order_count: number; outstanding_units: number; open_service_requests: number }
type VisitDetail = { visit_id: string; orders: Order[]; reconciliation: Reconciliation }

const VISIT_STATUS: Record<Reconciliation['status'], string> = { OPEN: 'Ordering', CHECKOUT: 'Billing', CLOSED: 'Closed' }
const money = (paise: number) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(paise / 100)

export default function StaffApp() {
  const workspace = useWorkspace(false)
  const { user, setUser, outletId, outlet, canManage, views, shown, setError, setNotice } = workspace
  const [tables, setTables] = useState<Table[]>([])
  const [queue, setQueue] = useState<QueueLine[]>([])
  const [requests, setRequests] = useState<ServiceRequest[]>([])
  const [tasks, setTasks] = useState<Tasks | null>(null)
  const [config, setConfig] = useState<Config | null>(null)
  const [loadedDetail, setDetail] = useState<VisitDetail | null>(null)
  const [selectedTableId, setSelectedTableId] = useState<string | null>(null)
  // The table whose sheet is open on the waiter and floor screens. Kept as an ID so the sheet always shows the latest snapshot.
  const [sheetTableId, setSheetTableId] = useState('')
  const [orderTableId, setOrderTableId] = useState('')
  const [qr, setQr] = useState<{ url: string; label: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [billRef, setBillRef] = useState('')
  const [billAmount, setBillAmount] = useState('')
  const [billMethod, setBillMethod] = useState('')
  // Counts the refreshes: the bill panels refetch on each, so also on every stream event.
  const [tick, setTick] = useState(0)
  const [gameEventVersion, setGameEventVersion] = useState(0)

  const canBill = !!outlet?.roles.some(role => role === 'OWNER' || role === 'MANAGER' || role === 'CASHIER')
  const hearsKitchen = views.includes('kitchen')
  // Who bills this outlet: DineBridge (the bill panel) or the restaurant's own system (the external-bill form).
  const billsHere = config?.billing?.mode === 'DINEBRIDGE'
  const selectedTable = tables.find(table => table.id === selectedTableId)
  const selectedVisitId = selectedTable?.visit_id
  const detail = loadedDetail?.visit_id === selectedVisitId ? loadedDetail : null
  const detailRequest = useRef(0)
  const selectedVisitNow = useRef(selectedVisitId)
  selectedVisitNow.current = selectedVisitId
  useEffect(() => {
    if (selectedVisitId) void reloadDetail().catch(failure => setError((failure as Error).message))
  }, [selectedVisitId])
  // On a phone the open table sits below the list of tables: bring it into view.
  const visitPanel = useRef<HTMLElement>(null)
  useEffect(() => { if (selectedTableId) visitPanel.current?.scrollIntoView({ block: 'nearest' }) }, [selectedTableId])
  const sheetTable = tables.find(table => table.id === sheetTableId)
  const orderTable = tables.find(table => table.id === orderTableId)

  // A sheet left open belongs to the outlet and the person it was opened for.
  // So does the tasks snapshot: until this outlet's own has loaded there is none, and the task alert
  // takes the first one that loads as what was already there. The snapshots and the selected table
  // go too: the next person or outlet never sees the previous one's data, not even for a moment.
  useEffect(() => {
    setSheetTableId(''); setOrderTableId(''); setTasks(null)
    setTables([]); setQueue([]); setRequests([]); setSelectedTableId(null); setDetail(null)
  }, [outletId, user?.id])
  const refreshTimer = useRef(0)
  // The outlet on screen now, for a refresh that was still in flight when it changed.
  const outletNow = useRef(outletId)
  outletNow.current = outletId
  // Counts refreshes as they start: an answer that lands after a newer refresh began is dropped,
  // so a slow poll cannot put back what a later refetch already replaced.
  const refreshSeq = useRef(0)
  // Refreshes in flight, and whether a stream event asked for one more meanwhile.
  const refreshing = useRef(0)
  const refreshAgain = useRef(false)
  // The unseen-order total of the last refresh, and the outlet it was for.
  const unseenBefore = useRef<{ outlet: string; count: number } | null>(null)
  const kitchenAlert = useKitchenAlert()
  // Server time, ticking: ages and colours on the service screens never depend on this device's clock.
  const now = useServerClock(tasks?.now)
  // Until when a stream `order.placed` has already sounded for the refetch that follows it.
  const streamAlertUntil = useRef(0)
  const streamStatus = useEventStream(outletId && user ? `/api/v1/staff/outlets/${outletId}/events/stream` : null, onStreamEvent)
  // Only this boolean drives the poll below: a failing stream flips between connecting and down
  // every few seconds, and an interval recreated on each flip would never fire.
  const streamLive = streamStatus === 'live'
  useEffect(() => {
    if (!outletId || !user) return
    unseenBefore.current = null
    void refresh(outletId)
    // A refetch still waiting from a stream event belongs to the outlet or session being left.
    return () => { window.clearTimeout(refreshTimer.current); refreshAgain.current = false }
  }, [outletId, user?.id])
  useEffect(() => {
    if (!outletId || !user) return
    // With a live stream this is only a safety net; without one it is the old 10-second poll.
    const timer = window.setInterval(() => void refresh(outletId, true), streamLive ? 60000 : 10000)
    return () => window.clearInterval(timer)
  }, [outletId, user?.id, streamLive])

  async function refresh(id: string, quiet = false) {
    const seq = ++refreshSeq.current
    refreshing.current += 1
    try {
      const [tableData, queueData, requestData, outletConfig, taskData] = await Promise.all([
        api.get<{ tables: Table[] }>(`/api/v1/staff/outlets/${id}/tables`),
        api.get<{ lines: QueueLine[] }>(`/api/v1/staff/outlets/${id}/queue`),
        api.get<{ requests: ServiceRequest[] }>(`/api/v1/staff/outlets/${id}/service-requests`),
        api.config(id),
        api.get<Tasks>(`/api/v1/staff/outlets/${id}/tasks`),
      ])
      // Answers for an outlet that is no longer on screen are dropped.
      // So are answers overtaken by a refresh that started later: that one has newer snapshots.
      if (id !== outletNow.current || seq !== refreshSeq.current) return
      // Orders that arrive by polling (streams off, down, or this tab over the stream cap) must
      // sound too. Not on the first load after sign-in or an outlet switch: nothing to compare with.
      // Not when the stream has just sounded for the same order: one order, one beep.
      const unseen = tableData.tables.reduce((sum, table) => sum + Number(table.unseen_orders || 0), 0)
      const before = unseenBefore.current
      if (before && before.outlet === id && unseen > before.count && Date.now() > streamAlertUntil.current && hearsKitchen) kitchenAlert.play()
      unseenBefore.current = { outlet: id, count: unseen }
      setTick(value => value + 1)
      setTables(tableData.tables); setQueue(queueData.lines); setRequests(requestData.requests); setConfig(outletConfig); setTasks(taskData)
      // A background refresh leaves the message of a refused tap on screen (it dismisses itself).
      if (!quiet) setError('')
    } catch (failure) {
      // A revoked or expired session: return to sign-in instead of repeating an error every poll.
      if ((failure as ApiError).status === 401) { setUser(null); return }
      setError((failure as Error).message)
    } finally {
      refreshing.current -= 1
      // Stream events that arrived meanwhile get exactly one refresh, now.
      if (!refreshing.current && refreshAgain.current) { refreshAgain.current = false; if (outletNow.current) void refresh(outletNow.current, true) }
    }
  }
  function onStreamEvent(event: StreamEvent) {
    if (event.type.startsWith('games.') || event.type === 'outlet.games_settings_updated') {
      setGameEventVersion(value => value + 1)
    }
    // The new-order sound is the kitchen's: a waiter-only or cashier-only account does not hear it.
    if (event.type === 'order.placed' && hearsKitchen) { kitchenAlert.play(); streamAlertUntil.current = Date.now() + 5000 }
    // A burst of events (one order can emit several) becomes one refetch.
    window.clearTimeout(refreshTimer.current)
    refreshTimer.current = window.setTimeout(() => { if (refreshing.current) refreshAgain.current = true; else void refresh(outletId, true) }, 250)
  }
  async function action(work: () => Promise<unknown>, success: string, after?: () => Promise<void>) {
    setBusy(true); setError(''); setNotice('')
    try { await work(); setNotice(success); await refresh(outletId, true); if (after) await after(); return true }
    catch (failure) { setError((failure as Error).message); return false }
    finally { setBusy(false) }
  }
  // For the service screens: one request, then the fresh snapshots whether it worked or not
  // (a 409 means someone else got there first, and the screen must show what is true now).
  const act: Act = async (work, success = '') => {
    setBusy(true); setError(''); setNotice('')
    try { const result = await work(); if (success) setNotice(success); await refresh(outletId, true); return result }
    catch (failure) { await refresh(outletId, true); setError((failure as Error).message); return null }
    finally { setBusy(false) }
  }
  function openTable(table: Table) {
    if (table.id === selectedTableId) return
    setSelectedTableId(table.id); setDetail(null); setBillRef(''); setBillAmount(''); setBillMethod('')
  }
  async function reloadDetail() {
    if (!selectedVisitId || selectedVisitId !== selectedVisitNow.current) return
    const request = ++detailRequest.current
    try {
      const next = await api.get<VisitDetail>(`/api/v1/staff/visits/${selectedVisitId}/orders`)
      if (request === detailRequest.current && selectedVisitId === selectedVisitNow.current) setDetail(next)
    } catch (failure) {
      if (request === detailRequest.current && selectedVisitId === selectedVisitNow.current) throw failure
    }
  }
  async function createTable(label: string, seating_capacity: number) {
    const result = await api.post<{ qr_url: string; label: string }>(`/api/v1/staff/outlets/${outletId}/tables`, { label, seating_capacity })
    setQr({ url: result.qr_url, label: result.label }); await refresh(outletId, true); setNotice('Table created. Save or print its QR code.')
  }
  async function deleteTable(table: Table) {
    try {
      await api.delete(`/api/v1/staff/tables/${table.id}`)
      if (selectedTable?.id === table.id) { setSelectedTableId(null); setDetail(null) }
      await refresh(outletId, true); setNotice('Table removed. Its QR no longer works.')
    } catch (failure) { setError((failure as Error).message) }
  }
  async function rotateQr(table: Table) {
    if (!(await confirmAction('Regenerate QR', 'The current code and all printed copies will stop working immediately. Print the new code and place it at the table.', { danger: true }))) return
    setBusy(true); setError('')
    setSheetTableId('')
    try { const result = await api.post<{ qr_url: string }>(`/api/v1/staff/tables/${table.id}/rotate-qr`, {}); setQr({ url: result.qr_url, label: table.label }); setNotice('QR regenerated. The previous QR no longer works; print the new one.') }
    catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }
  async function viewQr(table: Table) {
    setBusy(true); setError('')
    try { const result = await api.get<{ qr_url: string }>(`/api/v1/staff/tables/${table.id}/qr`); setQr({ url: result.qr_url, label: table.label }) }
    catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  if (!user || !outlet) return workspace.fallback()
  return <Workspace workspace={workspace} polling={streamStatus === 'down'} kitchenCount={ticketsOf(queue).length}
    overlays={<>
    {sheetTable && <TableSheet table={sheetTable} tables={tables} tasks={tasks} me={user} canManage={canManage} now={now} busy={busy} act={act} onClose={() => setSheetTableId('')} onAddOrder={table => { setSheetTableId(''); setOrderTableId(table.id) }} onViewQr={table => { setSheetTableId(''); void viewQr(table) }} onRotateQr={rotateQr} />}
    {orderTable && <StaffOrder outletId={outletId} table={orderTable} config={config} onClose={() => setOrderTableId('')} onPlaced={order => { setOrderTableId(''); setNotice(`Order ${order.display_ref} is with the kitchen.`); void refresh(outletId, true) }} />}
    {qr && <TableQR brand={outlet.brand_name} label={qr.label} url={qr.url} onClose={() => setQr(null)} />}
    </>}>
        {canBill && <UpiClaims claims={tasks && tasks.upi_claims} now={now} busy={busy} act={act} playAlert={kitchenAlert.play} />}
        {shown === 'floor' && <FloorView outlet={outlet} me={user} tables={tables} tasks={tasks} config={config} now={now} busy={busy} act={act} playAlert={kitchenAlert.play} onOpenTable={table => setSheetTableId(table.id)} />}
        {shown === 'kitchen' && <KitchenView key={outletId} queue={queue} tasks={tasks} now={now} busy={busy} streamLive={streamLive} alert={kitchenAlert} act={act} />}
        {shown === 'waiter' && <WaiterView queue={queue} outlet={outlet} me={user} tables={tables} tasks={tasks} now={now} busy={busy} act={act} playAlert={kitchenAlert.play} onOpenTable={table => setSheetTableId(table.id)} />}
        {user.games_enabled && shown === 'floor' &&
          <Suspense fallback={null}><GamesPanel key={outletId} outletId={outletId} canManage={canManage}
            eventVersion={gameEventVersion} /></Suspense>}
        {shown === 'tables' && <div className={selectedTable ? 'tables-view open' : 'tables-view'}><div>{tasks && <DiningTables key={outletId} tables={tables} selectedId={selectedTable?.id || null} canManage={canManage} onSelect={table => void openTable(table)} onCreate={createTable} onDelete={deleteTable} onError={setError} />}</div>
          {selectedTable && <section className="visit-panel" ref={visitPanel}><header><h2>{selectedTable.label}</h2><button className="icon-button" onClick={() => { setSelectedTableId(null); setDetail(null) }} aria-label="Close table"><X size={18} /></button></header>{canManage && <div className="staff-head-actions"><button disabled={busy} onClick={() => void viewQr(selectedTable)}>View / print QR</button><button disabled={busy} onClick={() => void rotateQr(selectedTable)}>Regenerate QR</button></div>}{detail ? <><dl className="visit-summary"><div><dt>Status</dt><dd>{VISIT_STATUS[detail.reconciliation.status] || detail.reconciliation.status}</dd></div><div><dt>Orders</dt><dd>{detail.reconciliation.order_count}</dd></div><div><dt>Still to serve</dt><dd>{detail.reconciliation.outstanding_units}</dd></div><div><dt>Subtotal</dt><dd>{money(detail.reconciliation.effective_subtotal_paise)}</dd></div></dl>{detail.orders.map(order => <div className="visit-order" key={order.id}><div><strong>Order {order.display_ref}</strong><small>{new Date(order.placed_at || '').toLocaleString()}</small></div>{order.lines.map(line => <p key={line.id}>{line.quantity} × {line.item_name}{line.variant_name !== 'Regular' && ` (${line.variant_name})`}</p>)}{!order.seen_at && <button disabled={busy} onClick={() => void action(() => api.post(`/api/v1/staff/orders/${order.id}/seen`, {}), 'Order acknowledged.', reloadDetail)}>Acknowledge order</button>}</div>)}{billsHere ? <VisitBill key={detail.visit_id} visitId={detail.visit_id} me={user} canBill={canBill} canManage={canManage} tick={tick} busy={busy} act={act} onChanged={() => void reloadDetail().catch(() => {})} onClosed={() => { setDetail(null); setSelectedTableId(null) }} /> : canBill && <div className="billing-actions">{detail.reconciliation.status === 'OPEN' && <button className="staff-primary" disabled={busy} onClick={() => void action(() => api.post(`/api/v1/staff/visits/${detail.visit_id}/checkout`, {}), 'Checkout started.', reloadDetail)}><CreditCard size={17} /> Start checkout</button>}{detail.reconciliation.status === 'CHECKOUT' && <><button className="staff-secondary" disabled={busy} onClick={() => void action(() => api.post(`/api/v1/staff/visits/${detail.visit_id}/cancel-checkout`, {}), 'Ordering resumed.', reloadDetail)}>Return to ordering</button><form className="billing-form" onSubmit={event => { event.preventDefault(); void action(() => api.post(`/api/v1/staff/visits/${detail.visit_id}/complete-billing`, { external_bill_ref: billRef, external_total_paise: Math.round(Number(billAmount) * 100), payment_method_label: billMethod }), 'Billing completed. Table is ready for the next visit.', async () => { setDetail(null); setSelectedTableId(null) }) }}><h3>Complete external POS bill</h3><p>Serve or cancel every item and resolve requests first. The POS remains the payment source of truth.</p><input value={billRef} onChange={event => setBillRef(event.target.value)} placeholder="POS bill reference" required /><input type="number" min="0" step="0.01" value={billAmount} onChange={event => setBillAmount(event.target.value)} placeholder="Total paid (₹)" required /><input value={billMethod} onChange={event => setBillMethod(event.target.value)} placeholder="Payment method" required /><button className="staff-primary" disabled={busy}>Confirm completed bill</button></form></>}</div>}</> : <div className="staff-empty compact">{selectedVisitId ? 'Loading the visit…' : 'This table has no active visit.'}</div>}</section>}
          <div>{billsHere && canBill && <BillsList outletId={outletId} me={user} canBill={canBill} canManage={canManage} tick={tick} busy={busy} act={act} />}
          {billsHere && canBill && user.payments_enabled && <OnlinePaymentHistory canManage={canManage} key={outletId} outletId={outletId} tick={tick} />}
          {requests.length > 0 && <section className="staff-panel"><div className="staff-panel-head"><h2>Service requests</h2><span className="staff-muted">{requests.length} open</span></div>{requests.map(request => <div className="request-row" key={request.id}><span className="queue-table">{request.table_label}</span><span><strong>{request.kind === 'BILL' ? 'Bill requested' : 'Waiter requested'}</strong><small>{new Date(request.requested_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</small></span><button disabled={busy} onClick={() => void action(() => api.post(`/api/v1/staff/service-requests/${request.id}/resolve`, {}), 'Request resolved.', reloadDetail)}>Resolve</button></div>)}</section>}</div></div>}
        {shown === 'account' && <Account outletId={outletId} userId={user.id} canManage={canManage} isOwner={outlet.roles.includes('OWNER')} onNotify={(message, kind) => kind === 'error' ? setError(message) : setNotice(message)} />}
  </Workspace>
}

function TableQR({ brand, label, url, onClose }: {
  brand: string; label: string; url: string; onClose: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])

  return <dialog ref={ref} className="staff-qr-backdrop" aria-label={`Table QR for ${label}`}
    onCancel={onClose} onClick={event => { if (event.target === event.currentTarget) onClose() }}>
    <div className="staff-qr-modal">
      <button className="staff-qr-close" onClick={onClose} aria-label="Close QR"><X size={19} /></button>
      <div className="staff-qr-print">
        <div className="staff-qr-logo"><UtensilsCrossed size={18} aria-hidden="true" /> DineBridge</div>
        <h2>{brand}</h2>
        <strong>{label}</strong>
        <QRCodeSVG value={url} size={230} level="H" includeMargin title={`Order at ${label}`} />
        <p>Scan to order</p>
      </div>
      <button className="staff-primary" onClick={() => window.print()}><Printer size={17} /> Print table QR</button>
      <p className="staff-qr-hint">Keep this code at the table. Regenerate it if lost or copied.</p>
    </div>
  </dialog>
}
