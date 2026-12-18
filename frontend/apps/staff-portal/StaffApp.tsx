import ThemeToggle from '@dinebridge/ui/ThemeToggle'
import { Fragment, lazy, Suspense, useEffect, useRef, useState, type FormEvent } from 'react'
import { QRCodeSVG } from 'qrcode.react'
import { ArrowRight, PanelLeftClose, PanelLeftOpen, Eye, EyeOff, BarChart3, ChefHat, ChevronDown, ClipboardList, ConciergeBell, CreditCard, LogOut, Menu as MenuIcon, MoreHorizontal, RefreshCw, Settings2, Store, UtensilsCrossed, Users, X } from 'lucide-react'
import { api, ApiError } from '@dinebridge/api-client'
import type { Config, Order } from '@dinebridge/types'
import type { TaxCategory } from '@dinebridge/types/billing'
import MenuStudio, { type CatalogueRow } from './MenuStudio'
import DiningTables from './DiningTables'
import StaffModal, { StaffToastContext, StaffToasts } from './StaffModal'
import Account from './Account'
import KitchenPace from './KitchenPace'
import { useEventStream, type StreamEvent } from '@dinebridge/api-client/useEventStream'
import { useKitchenAlert } from './useKitchenAlert'
import BillingSetup from './staff/BillingSetup'
import BillsList from './staff/BillsList'
import OnlinePaymentHistory from './staff/OnlinePaymentHistory'
import FloorView from './staff/FloorView'
import GateSetting from './staff/GateSetting'
import KitchenView, { ticketsOf } from './staff/KitchenView'
import NoAccess from './staff/NoAccess'
import { VIEW_LABEL, landingView, pathOfView, rememberView, resolveView, splitForBar, viewFromPath, viewsFor } from './staff/roles'
import StaffOrder from './staff/StaffOrder'
import TableSheet from './staff/TableSheet'
import VisitBill from './staff/VisitBill'
import WaiterView from './staff/WaiterView'
import { useServerClock } from './staff/time'
import type { Act, FloorTable, Outlet, QueueLine, StaffUser, Tasks, View } from './staff/types'
import ReportNavigation from './staff/reports/ReportNavigation'
import { GROUP_REPORTS, reportLocation, reportPath, reportQuery, type ReportFilters, type ReportName } from './staff/reports/modules'
import './staff.css'
import './staff/floor.css'

const GamesPanel = lazy(() => import('./staff/GamesPanel'))
const GamesSettings = lazy(() => import('./staff/GamesSettings'))
const Reports = lazy(() => import('./staff/reports/Reports'))

type Table = FloorTable
type ServiceRequest = { id: string; visit_id: string; table_label: string; kind: 'WAITER' | 'BILL'; requested_at: string }
type Reconciliation = { id: string; status: 'OPEN' | 'CHECKOUT' | 'CLOSED'; submitted_subtotal_paise: number; effective_subtotal_paise: number; order_count: number; outstanding_units: number; open_service_requests: number }
type VisitDetail = { visit_id: string; orders: Order[]; reconciliation: Reconciliation }

const money = (paise: number) => new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }).format(paise / 100)

function BrandMark() {
  return <svg className="bridge-mark" viewBox="0 0 36 36" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round">
    <path d="M4 26h28M6 21a12 12 0 0 1 24 0M12 21a6 6 0 0 1 12 0M18 9V5m-2 0h4" />
  </svg>
}

function StaffLogin({ onLogin }: { onLogin: (user: StaffUser) => void }) {
  const [email, setEmail] = useState('')
  const [visible, setVisible] = useState(false)
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError('')
    try { onLogin(await api.post<StaffUser>('/api/v1/staff/login', { email, password })) }
    catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }
  return <div className="staff-login-page">
    <div className="staff-login-aside">
      <div className="staff-login-brand"><BrandMark /> DineBridge</div>
      <div className="login-story">
        <h1>Every table.<br /><em>In good hands.</em></h1>
        <p>From the first order to the final bill, keep your whole team in sync.</p>
      </div>
    </div>
    <div className="staff-login-form-wrap"><ThemeToggle />
      <form className="staff-login-form" onSubmit={submit}>
        <div className="staff-mobile-brand"><BrandMark /> DineBridge</div>
        <span className="staff-kicker">STAFF PORTAL</span>
        <h2>Welcome back</h2>
        <p>Sign in to your restaurant workspace.</p>
        <label>Email address<input type="email" autoComplete="username" value={email} onChange={event => setEmail(event.target.value)} required placeholder="you@restaurant.com" /></label>
        <label htmlFor="staff-password">Password</label>
        <div className="password-entry">
          <input id="staff-password" type={visible ? 'text' : 'password'} autoComplete="current-password" value={password} onChange={event => setPassword(event.target.value)} required placeholder="Enter your password" />
          <button type="button" aria-label={visible ? 'Hide password' : 'Show password'} onClick={() => setVisible(value => !value)}>
            {visible ? <EyeOff size={19} /> : <Eye size={19} />}
          </button>
        </div>
        {error && <div className="staff-alert error" role="alert">{error}</div>}
        <button type="submit" className="staff-primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'} <ArrowRight size={17} /></button>
        <small>Need access? Ask your restaurant owner to add you.</small>
      </form>
    </div>
  </div>
}

export default function StaffApp() {
  const [user, setUser] = useState<StaffUser | null>(null)
  const [checking, setChecking] = useState(true)
  const [outlets, setOutlets] = useState<Outlet[]>([])
  const [outletId, setOutletId] = useState('')
  const [reportRoute, setReportRoute] = useState(reportLocation)
  const [manualRefresh, setManualRefresh] = useState(false)
  const [compact, setCompact] = useState(() => {
    try {
      const saved = localStorage.getItem('dinebridge:compact-sidebar')
      if (saved !== null) return saved === 'true'
    } catch { /* Storage is optional. */ }
    return window.matchMedia('(max-width: 820px)').matches
  })
  function toggleSidebar() {
    setCompact(!compact)
    try { localStorage.setItem('dinebridge:compact-sidebar', String(!compact)) } catch { /* Session only. */ }
  }
  const [reportsExpanded, setReportsExpanded] = useState(true)
  const [section, setSectionState] = useState<View>(() => viewFromPath(window.location.pathname) || 'floor')
  const [moreOpen, setMoreOpen] = useState(false)
  const [tables, setTables] = useState<Table[]>([])
  const [queue, setQueue] = useState<QueueLine[]>([])
  const [requests, setRequests] = useState<ServiceRequest[]>([])
  const [tasks, setTasks] = useState<Tasks | null>(null)
  const [catalogue, setCatalogue] = useState<CatalogueRow[]>([])
  const [taxCategories, setTaxCategories] = useState<TaxCategory[]>([])
  const [defaultTaxCategoryId, setDefaultTaxCategoryId] = useState<string | null>(null)
  const [config, setConfig] = useState<Config | null>(null)
  const [loadedDetail, setDetail] = useState<VisitDetail | null>(null)
  const [selectedTableId, setSelectedTableId] = useState<string | null>(null)
  // The table whose sheet is open on the waiter and floor screens. Kept as an ID so the sheet always shows the latest snapshot.
  const [sheetTableId, setSheetTableId] = useState('')
  const [orderTableId, setOrderTableId] = useState('')
  const [qr, setQr] = useState<{ url: string; label: string } | null>(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [pendingOrdering, setPendingOrdering] = useState(false)
  const [switchOutletOpen, setSwitchOutletOpen] = useState(false)
  const [brandName, setBrandName] = useState('')
  const [primaryColor, setPrimaryColor] = useState('#263b32')
  const [accentColor, setAccentColor] = useState('#d97a55')
  const [billRef, setBillRef] = useState('')
  const [billAmount, setBillAmount] = useState('')
  const [billMethod, setBillMethod] = useState('')
  // Counts the refreshes: the bill panels refetch on each, so also on every stream event.
  const [tick, setTick] = useState(0)
  const [gameEventVersion, setGameEventVersion] = useState(0)

  const outlet = outlets.find(entry => entry.id === outletId)
  const canManage = !!outlet?.roles.some(role => role === 'OWNER' || role === 'MANAGER')
  const canBill = !!outlet?.roles.some(role => role === 'OWNER' || role === 'MANAGER' || role === 'CASHIER')
  // The views this person is offered here, and the one on screen: never one they are not offered,
  // whatever the address bar says.
  const roleKey = outlet?.roles.join(',') || ''
  const views = viewsFor(outlet?.roles || [], user?.reports_enabled)
  const shown = views.includes(section) ? section : landingView(views)
  const pageHeading = useRef<HTMLHeadingElement>(null)
  const focusHeading = useRef(false)
  const moreButton = useRef<HTMLButtonElement>(null)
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
  const sheetTable = tables.find(table => table.id === sheetTableId)
  const orderTable = tables.find(table => table.id === orderTableId)

  useEffect(() => { void bootstrap() }, [])
  useEffect(() => { document.title = 'DineBridge · Staff Portal' }, [])
  useEffect(() => {
    if (!window.location.hash) window.scrollTo({ top: 0, behavior: 'instant' })
    if (focusHeading.current) pageHeading.current?.focus({ preventScroll: true })
    focusHeading.current = false
  }, [shown])
  useEffect(() => {
    if (!moreOpen) return
    function dismiss(event: KeyboardEvent) {
      if (event.key !== 'Escape') return
      setMoreOpen(false)
      moreButton.current?.focus()
    }
    window.addEventListener('keydown', dismiss)
    return () => window.removeEventListener('keydown', dismiss)
  }, [moreOpen])
  useEffect(() => {
    // After sign-in, an outlet switch, a role change, or Back / Forward: settle on a view this
    // person may see and make the address bar say so.
    if (!outlet) return
    const settle = () => {
      const view = resolveView(viewsFor(outlet.roles, user?.reports_enabled), viewFromPath(window.location.pathname), outlet.id)
      setSectionState(view); setMoreOpen(false)
      const report = reportLocation()
      setReportRoute(report)
      if (view === 'reports') setReportsExpanded(true)
      const path = view === 'reports' ? reportPath(report.name) + reportQuery(report.filters) : pathOfView(view)
      if (window.location.pathname + window.location.search !== path) window.history.replaceState(null, '', path)
    }
    settle()
    window.addEventListener('popstate', settle)
    return () => window.removeEventListener('popstate', settle)
  }, [outlet?.id, roleKey])
  // A sheet left open belongs to the outlet and the person it was opened for.
  // So does the tasks snapshot: until this outlet's own has loaded there is none, and the task alert
  // takes the first one that loads as what was already there. The snapshots and the selected table
  // go too: the next person or outlet never sees the previous one's data, not even for a moment.
  useEffect(() => {
    setSheetTableId(''); setOrderTableId(''); setTasks(null)
    setTables([]); setQueue([]); setRequests([]); setCatalogue([]); setTaxCategories([]); setDefaultTaxCategoryId(null); setSelectedTableId(null); setDetail(null)
  }, [outletId, user?.id])
  useEffect(() => { setPendingOrdering(!!config?.ordering_enabled) }, [config?.ordering_enabled, outletId])
  useEffect(() => { if (!notice && !error) return; const timer = window.setTimeout(() => { setNotice(''); setError('') }, 4500); return () => window.clearTimeout(timer) }, [notice, error])
  const refreshTimer = useRef(0)
  // The outlet on screen now, for a refresh that was still in flight when it changed.
  const outletNow = useRef(outletId)
  outletNow.current = outletId
  // The view on screen now: only the menu view needs the catalogue.
  const shownNow = useRef(shown)
  shownNow.current = shown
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
  // The catalogue is loaded when the menu view opens, and kept fresh by `refresh` while it is open.
  useEffect(() => { if (shown === 'menu' && canManage && outletId && user) void loadCatalogue(outletId) }, [shown, canManage, outletId, user?.id])
  useEffect(() => {
    if (!outletId || !user) return
    // With a live stream this is only a safety net; without one it is the old 10-second poll.
    const timer = window.setInterval(() => void refresh(outletId, true), streamLive ? 60000 : 10000)
    return () => window.clearInterval(timer)
  }, [outletId, user?.id, streamLive])

  async function bootstrap() {
    setChecking(true)
    try {
      const [person, available] = await Promise.all([api.get<StaffUser>('/api/v1/staff/me'), api.get<{ outlets: Outlet[] }>('/api/v1/staff/outlets')])
      setUser(person); setOutlets(available.outlets)
      setOutletId(current => available.outlets.some(entry => entry.id === current) ? current : available.outlets[0]?.id || '')
    } catch (failure) {
      if ((failure as ApiError).status !== 401) setError((failure as Error).message)
      setUser(null)
    } finally { setChecking(false) }
  }
  async function loadCatalogue(id: string) {
    try {
      const data = await api.get<{ items: CatalogueRow[]; tax_categories: TaxCategory[]; default_tax_category_id: string | null }>(`/api/v1/staff/outlets/${id}/catalogue`)
      if (id === outletNow.current) { setCatalogue(data.items); setTaxCategories(data.tax_categories || []); setDefaultTaxCategoryId(data.default_tax_category_id ?? null) }
    } catch (failure) {
      if ((failure as ApiError).status === 401) { setUser(null); return }
      setError((failure as Error).message)
    }
  }
  async function refreshWorkspace() {
    setManualRefresh(true)
    try {
      await refresh(outletId, true, true)
    } finally { setManualRefresh(false) }
  }
  async function refresh(id: string, quiet = false, notify = false) {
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
      if (!quiet) { setBrandName(outletConfig.display_name); setPrimaryColor(outletConfig.primary_color); setAccentColor(outletConfig.accent_color) }
      // A background refresh leaves the message of a refused tap on screen (it dismisses itself).
      if (!quiet) setError('')
      const selected = outlets.find(entry => entry.id === id)
      if (shownNow.current === 'menu' && selected?.roles.some(role => role === 'OWNER' || role === 'MANAGER')) await loadCatalogue(id)
      if (notify && id === outletNow.current && seq === refreshSeq.current) setNotice('Workspace refreshed.')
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
  function navigateReport(name: ReportName, filters = reportRoute.filters, replace = false) {
    const normalized: ReportFilters = { ...filters, scope: GROUP_REPORTS.has(name) ? filters.scope : 'outlet' }
    const url = reportPath(name) + reportQuery(normalized)
    setReportRoute({ name, filters: normalized })
    setReportsExpanded(true)
    setSectionState('reports')
    setMoreOpen(false)
    if (outletId) rememberView(outletId, 'reports')
    if (window.location.pathname + window.location.search !== url) {
      window.history[replace ? 'replaceState' : 'pushState'](null, '', url)
    }
    window.scrollTo({ top: 0, behavior: 'instant' })
  }

  function setSection(view: View) {
    if (view === 'reports') {
      navigateReport(reportRoute.name)
      return
    }
    focusHeading.current = shown !== view
    setSectionState(view); setMoreOpen(false)
    if (outletId) rememberView(outletId, view)
    if (window.location.pathname !== pathOfView(view)) window.history.pushState(null, '', pathOfView(view))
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
    if (!window.confirm('Regenerate this table QR? The previous QR will immediately stop working, including any printed copies. You must print and place the new QR at the table.')) return
    setBusy(true); setError('')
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
  async function logout() {
    try { await api.post('/api/v1/staff/logout', {}) } finally { setUser(null); setOutlets([]); setOutletId('') }
  }

  if (checking) return <div className="staff-loading"><BrandMark /><span>Opening your workspace…</span></div>
  if (!user) return <StaffLogin onLogin={() => void bootstrap()} />
  if (!outlets.length) return <NoAccess user={user} onSignOut={() => void logout()} />

  const icons: Record<View, typeof Store> = { floor: Store, kitchen: ChefHat, waiter: ConciergeBell, tables: ClipboardList, menu: MenuIcon, reports: BarChart3, settings: Settings2, account: Users }
  const nav = views.map(view => ({ id: view, label: view === 'account' && canManage ? 'Team' : VIEW_LABEL[view], icon: icons[view] }))
  const { bar, more } = splitForBar(nav)
  const kitchenCount = ticketsOf(queue).length
  const sidebarLabel = compact ? 'Expand sidebar' : 'Collapse sidebar'

  return <StaffToastContext.Provider value={{ error, notice, dismissError: () => setError(''), dismissNotice: () => setNotice('') }}>
    <div className="staff-app" data-compact-sidebar={compact}>
      <aside className="staff-sidebar">
        <div className="sidebar-heading">
          <div className="staff-sidebar-brand"><div><BrandMark /></div><span>DineBridge<small>Restaurant portal</small></span></div>
          <button type="button" className="sidebar-toggle" onClick={toggleSidebar} aria-controls="workspace-navigation"
            aria-expanded={!compact} aria-label={sidebarLabel} title={sidebarLabel}>
            {compact ? <PanelLeftOpen size={19} /> : <PanelLeftClose size={19} />}
          </button>
        </div>
        <div className="staff-sidebar-label">WORKSPACE</div>
        <nav id="workspace-navigation" aria-label="Staff workspace">{nav.map(entry => {
          const current = shown === entry.id
          const reports = entry.id === 'reports'
          const subnav = reports && current && reportsExpanded && !compact
          return <Fragment key={entry.id}>
            <button type="button" data-testid={`nav-${entry.id}`} aria-label={entry.label}
              title={compact ? entry.label : undefined} aria-expanded={reports && !compact ? subnav : undefined}
              aria-controls={subnav ? 'report-submodules' : undefined} aria-current={current ? 'page' : undefined}
              className={current ? 'active' : ''} onClick={() => {
                if (!reports || !current) setSection(entry.id)
                else if (compact) { toggleSidebar(); setReportsExpanded(true) }
                else setReportsExpanded(value => !value)
              }}>
              <entry.icon size={19} /><span>{entry.label}</span>
              {reports && !compact && <ChevronDown aria-hidden="true" size={15} className={subnav ? 'report-module-chevron expanded' : 'report-module-chevron'} />}
              {entry.id === 'kitchen' && kitchenCount > 0 && <b aria-hidden="true">{kitchenCount}</b>}
            </button>
            {subnav && <ReportNavigation compact query={reportQuery(reportRoute.filters)} name={reportRoute.name} onNavigate={navigateReport} />}
          </Fragment>
        })}</nav>
        <div className="staff-sidebar-bottom">
          <div className="staff-user-avatar">{(user.full_name || user.email).slice(0, 1).toUpperCase()}</div>
          <div><strong>{user.full_name || 'Team member'}</strong><small>{outlet?.roles.map(role => role[0] + role.slice(1).toLowerCase()).join(' · ') || 'Staff'}</small></div>
          <button onClick={() => void logout()} aria-label="Sign out" title="Sign out"><LogOut size={17} /></button>
        </div>
      </aside>
    <div className="staff-workspace"><header className="staff-topbar"><h1 tabIndex={-1} ref={pageHeading}>{nav.find(entry => entry.id === shown)?.label}</h1><div className="staff-top-actions"><ThemeToggle /><span className="sync-indicator" data-live={streamLive} title={streamLive ? 'Receiving live updates' : 'Checking for updates every 10 seconds'}>{streamLive ? 'Live' : 'Polling'}</span><div className="staff-outlet-identity"><Store size={17} /><span><strong>{outlet?.brand_name || "Restaurant"}</strong><small>{outlet?.name || "Outlet"}</small></span>{outlets.length > 1 && <button onClick={() => setSwitchOutletOpen(true)}>Switch</button>}</div>{shown !== 'reports' && <button className="staff-refresh" onClick={() => void refreshWorkspace()} disabled={manualRefresh || !outletId} aria-busy={manualRefresh} aria-label="Refresh workspace" title="Refresh workspace"><RefreshCw size={18} /></button>}</div></header>
      {!outlet && <div className="staff-empty">No active outlet is assigned to this staff account.</div>}
      {outlet && <main className="staff-main"><StaffToasts />
        {shown === 'floor' && <FloorView outlet={outlet} me={user} tables={tables} tasks={tasks} config={config} now={now} busy={busy} act={act} playAlert={kitchenAlert.play} onOpenTable={table => setSheetTableId(table.id)} />}
        {shown === 'kitchen' && <KitchenView key={outletId} queue={queue} tasks={tasks} now={now} busy={busy} streamLive={streamLive} alert={kitchenAlert} act={act} />}
        {shown === 'waiter' && <WaiterView outlet={outlet} me={user} tables={tables} tasks={tasks} now={now} busy={busy} act={act} playAlert={kitchenAlert.play} onOpenTable={table => setSheetTableId(table.id)} />}
        {user.games_enabled && (shown === 'floor' || shown === 'waiter' && outlet.roles.includes('WAITER')) &&
          <Suspense fallback={null}><GamesPanel key={outletId} outletId={outletId} canManage={canManage}
            eventVersion={gameEventVersion} /></Suspense>}
        {shown === 'tables' && <><DiningTables tables={tables} selectedId={selectedTable?.id || null} canManage={canManage} onSelect={table => void openTable(table)} onCreate={createTable} onDelete={deleteTable} onError={setError} />
          {selectedTable && <section className="staff-panel visit-panel"><div className="staff-panel-head"><div><span className="staff-kicker">TABLE DETAILS</span><h2>{selectedTable.label}</h2></div><div className="staff-head-actions">{canManage && <><button disabled={busy} onClick={() => void viewQr(selectedTable)}>View / print QR</button><button disabled={busy} onClick={() => void rotateQr(selectedTable)}>Regenerate QR</button></>}<button onClick={() => { setSelectedTableId(null); setDetail(null) }} aria-label="Close table"><X size={18} /></button></div></div>{detail ? <><div className="visit-summary"><div><small>STATUS</small><strong>{detail.reconciliation.status}</strong></div><div><small>ORDERS</small><strong>{detail.reconciliation.order_count}</strong></div><div><small>EFFECTIVE SUBTOTAL</small><strong>{money(detail.reconciliation.effective_subtotal_paise)}</strong></div><div><small>ITEMS OPEN</small><strong>{detail.reconciliation.outstanding_units}</strong></div></div>{detail.orders.map(order => <div className="visit-order" key={order.id}><div><strong>Order {order.display_ref}</strong><small>{new Date(order.placed_at || '').toLocaleString()}</small></div>{order.lines.map(line => <p key={line.id}>{line.quantity} × {line.item_name} · {line.variant_name}</p>)}{!order.seen_at && <button disabled={busy} onClick={() => void action(() => api.post(`/api/v1/staff/orders/${order.id}/seen`, {}), 'Order acknowledged.', reloadDetail)}>Acknowledge order</button>}</div>)}{billsHere ? <VisitBill key={detail.visit_id} visitId={detail.visit_id} me={user} canBill={canBill} canManage={canManage} tick={tick} busy={busy} act={act} onChanged={() => void reloadDetail().catch(() => {})} onClosed={() => { setDetail(null); setSelectedTableId(null) }} /> : canBill && <div className="billing-actions">{detail.reconciliation.status === 'OPEN' && <button className="staff-primary" disabled={busy} onClick={() => void action(() => api.post(`/api/v1/staff/visits/${detail.visit_id}/checkout`, {}), 'Checkout started.', reloadDetail)}><CreditCard size={17} /> Start checkout</button>}{detail.reconciliation.status === 'CHECKOUT' && <><button className="staff-secondary" disabled={busy} onClick={() => void action(() => api.post(`/api/v1/staff/visits/${detail.visit_id}/cancel-checkout`, {}), 'Ordering resumed.', reloadDetail)}>Return to ordering</button><form className="billing-form" onSubmit={event => { event.preventDefault(); void action(() => api.post(`/api/v1/staff/visits/${detail.visit_id}/complete-billing`, { external_bill_ref: billRef, external_total_paise: Math.round(Number(billAmount) * 100), payment_method_label: billMethod }), 'Billing completed. Table is ready for the next visit.', async () => { setDetail(null); setSelectedTableId(null) }) }}><h3>Complete external POS bill</h3><p>Serve or cancel every item and resolve requests first. The POS remains the payment source of truth.</p><input value={billRef} onChange={event => setBillRef(event.target.value)} placeholder="POS bill reference" required /><input type="number" min="0" step="0.01" value={billAmount} onChange={event => setBillAmount(event.target.value)} placeholder="Total paid (₹)" required /><input value={billMethod} onChange={event => setBillMethod(event.target.value)} placeholder="Payment method" required /><button className="staff-primary" disabled={busy}>Confirm completed bill</button></form></>}</div>}</> : <div className="staff-empty compact">{selectedVisitId ? 'Loading the visit…' : 'This table has no active visit.'}</div>}</section>}
          {billsHere && canBill && <BillsList outletId={outletId} me={user} canBill={canBill} canManage={canManage} tick={tick} busy={busy} act={act} />}
          {billsHere && canBill && user.payments_enabled && <OnlinePaymentHistory canManage={canManage} key={outletId} outletId={outletId} tick={tick} />}
          <section className="staff-panel"><div className="staff-panel-head"><div><span className="staff-kicker">GUEST CARE</span><h2>Service requests</h2></div><span className="staff-muted">{requests.length} open</span></div>{requests.length ? requests.map(request => <div className="request-row" key={request.id}><span className="queue-table">{request.table_label}</span><span><strong>{request.kind === 'BILL' ? 'Bill requested' : 'Waiter requested'}</strong><small>{new Date(request.requested_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</small></span><button disabled={busy} onClick={() => void action(() => api.post(`/api/v1/staff/service-requests/${request.id}/resolve`, {}), 'Request resolved.', reloadDetail)}>Resolve</button></div>) : <div className="staff-empty compact">No open service requests.</div>}</section></>}
        {shown === 'menu' && (canManage ? <MenuStudio key={outletId} outlet={outlet} catalogue={catalogue} taxCategories={taxCategories} defaultTaxCategoryId={defaultTaxCategoryId} onChanged={() => refresh(outletId, true)} onNotify={(message, kind) => kind === 'error' ? setError(message) : setNotice(message)} /> : <div className="staff-empty">Menu management is available to owners and managers.</div>)}
        {shown === 'account' && <Account outletId={outletId} userId={user.id} canManage={canManage} isOwner={outlet.roles.includes('OWNER')} onNotify={(message, kind) => kind === 'error' ? setError(message) : setNotice(message)} />}
        {shown === 'reports' && <Suspense fallback={<p role="status">Loading reports…</p>}><Reports key={outletId} outletId={outletId} name={reportRoute.name} filters={reportRoute.filters} onNavigate={navigateReport}
          tenantId={user.memberships?.some(membership => membership.tenant_id === outlet.tenant_id &&
            membership.outlet_id === null && membership.role === 'OWNER') ? outlet.tenant_id : undefined} /></Suspense>}
        {shown === 'settings' && (canManage ? <div className="staff-two-col staff-settings">
          <nav className="staff-settings-links" aria-label="Settings sections">
            <a href="#settings-ordering">Ordering</a>
            <a href="#settings-identity">Restaurant identity</a>
            {user.games_enabled && <a href="#games-settings-heading">Games</a>}
            <a href="#settings-legal">Legal profile</a>
            <a href="#settings-billing">Tax and billing</a>
            {user.payments_enabled && <a href="#settings-online-payments">Online payments</a>}
          </nav>
          <section className="staff-panel" id="settings-ordering"><div className="staff-panel-head"><div><span className="staff-kicker">CUSTOMER EXPERIENCE</span><h2>Ordering</h2></div></div><div className="setting-row"><span><strong>Accept new orders</strong><small>Guests can browse the menu even when ordering is paused.</small></span><div className="setting-actions"><button className="staff-setting-toggle" role="switch" aria-label="Accept new orders" aria-checked={pendingOrdering} onClick={() => setPendingOrdering(!pendingOrdering)} disabled={busy}><span /></button><button className="staff-primary" disabled={busy || pendingOrdering === !!config?.ordering_enabled} onClick={() => void action(() => api.patch(`/api/v1/staff/outlets/${outletId}/ordering`, { ordering_enabled: pendingOrdering }), `Ordering ${pendingOrdering ? 'enabled' : 'paused'}.`)}>Save</button></div></div><KitchenPace parallelism={config?.kitchen_parallelism ?? null} unitMinutes={config?.avg_unit_minutes ?? null} busy={busy} onSave={pace => void action(() => api.patch(`/api/v1/staff/outlets/${outletId}/ordering`, pace), 'Kitchen pace saved.')} /><GateSetting gate={config?.visit_gate || 'NONE'} busy={busy} onSave={gate => void action(() => api.patch(`/api/v1/staff/outlets/${outletId}/ordering`, { visit_gate: gate }), 'Saved. It applies to the next visit that starts.')} /></section><section className="staff-panel" id="settings-identity"><div className="staff-panel-head"><div><span className="staff-kicker">YOUR BRAND</span><h2>Restaurant identity</h2></div></div><form className="staff-form" onSubmit={event => { event.preventDefault(); void action(() => api.patch(`/api/v1/staff/outlets/${outletId}/branding`, { display_name: brandName, primary_color: primaryColor, accent_color: accentColor }), 'Branding saved.') }}><label>Display name<input value={brandName} onChange={event => setBrandName(event.target.value)} required /></label><div className="staff-form-pair"><label>Primary color<input type="color" value={primaryColor} onChange={event => setPrimaryColor(event.target.value)} /></label><label>Accent color<input type="color" value={accentColor} onChange={event => setAccentColor(event.target.value)} /></label></div><button className="staff-primary" disabled={busy}>Save branding</button></form></section>{user.games_enabled && <Suspense fallback={null}><GamesSettings key={outlet.id} outletId={outlet.id} /></Suspense>}<BillingSetup outlet={outlet} outlets={outlets} onChanged={() => void refresh(outletId, true)} onNotify={(message, kind) => kind === 'error' ? setError(message) : setNotice(message)} /></div> : <div className="staff-empty">Outlet settings are available to owners and managers.</div>)}
      </main>}</div>
    <nav className="staff-mobile-nav" data-testid="bottom-bar" aria-label="Staff workspace">{bar.map(entry => <button type="button" key={entry.id} data-testid={`bar-${entry.id}`} aria-current={shown === entry.id ? "page" : undefined} className={shown === entry.id ? 'active' : ''} onClick={() => setSection(entry.id)}><entry.icon size={19} /><span>{entry.label}</span></button>)}{more.length > 0 && <button type="button" data-testid="bar-more" ref={moreButton} aria-controls={moreOpen ? "staff-more-views" : undefined} className={more.some(entry => entry.id === shown) ? 'active' : ''} aria-expanded={moreOpen} onClick={() => setMoreOpen(!moreOpen)}><MoreHorizontal size={19} /><span>More</span></button>}</nav>
    {moreOpen && <>
      <div className="staff-more-backdrop" aria-hidden="true" onClick={() => setMoreOpen(false)} />
      <nav className="staff-more" id="staff-more-views" data-testid="more-menu" aria-label="More staff views">
        {more.map(entry => <button type="button" key={entry.id} aria-current={shown === entry.id ? 'page' : undefined}
          className={shown === entry.id ? 'active' : ''} onClick={() => setSection(entry.id)}><entry.icon size={20} />{entry.label}</button>)}
      </nav>
    </>}
    {sheetTable && <TableSheet table={sheetTable} tables={tables} tasks={tasks} me={user} canManage={canManage} now={now} busy={busy} act={act} onClose={() => setSheetTableId('')} onAddOrder={table => { setSheetTableId(''); setOrderTableId(table.id) }} onViewQr={table => { setSheetTableId(''); void viewQr(table) }} onRotateQr={table => { setSheetTableId(''); void rotateQr(table) }} />}
    {orderTable && <StaffOrder outletId={outletId} table={orderTable} config={config} onClose={() => setOrderTableId('')} onPlaced={order => { setOrderTableId(''); setNotice(`Order ${order.display_ref} is with the kitchen.`); void refresh(outletId, true) }} />}
    {switchOutletOpen && <StaffModal title="Choose outlet" onClose={() => setSwitchOutletOpen(false)}><div className="staff-outlet-options">{outlets.map(entry => <button key={entry.id} onClick={() => { setOutletId(entry.id); setSelectedTableId(null); setDetail(null); setSwitchOutletOpen(false) }}><strong>{entry.brand_name}</strong><small>{entry.name}</small></button>)}</div></StaffModal>}
    {qr && <div className="staff-qr-backdrop"><div className="staff-qr-modal"><button className="staff-qr-close" onClick={() => setQr(null)} aria-label="Close QR"><X size={19} /></button><div className="staff-qr-print"><div className="staff-qr-logo"><UtensilsCrossed size={18} /> DineBridge</div><h2>{outlet?.brand_name}</h2><p>Scan to order · {qr.label}</p><QRCodeSVG value={qr.url} size={230} level="H" includeMargin /><strong>{qr.label}</strong><small>Keep this code at the table. Regenerate it if it is lost or copied.</small></div><button className="staff-primary" onClick={() => window.print()}>Print table QR</button><p className="staff-qr-hint">You can view and print the current QR again from this table.</p></div></div>}
    </div>
  </StaffToastContext.Provider>
}
