import type { Outlet, StaffUser, View } from './types'
import ThemeToggle from '@dinebridge/ui/ThemeToggle'
import { Fragment, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { ArrowRight, PanelLeftClose, PanelLeftOpen, Eye, EyeOff, BarChart3, ChefHat, ChevronDown, ClipboardList, ConciergeBell, LogOut, Menu as MenuIcon, ArrowLeftRight, RefreshCw, Settings2, Store, Users } from 'lucide-react'
import { api, ApiError } from '@dinebridge/api-client'
import StaffModal, { StaffToastContext, StaffToasts } from './StaffModal'
import NoAccess from './NoAccess'
import { VIEW_LABEL, landingView, pathOfView, rememberView, resolveView, viewFromPath, workspaceViews } from './roles'
import ReportNavigation from './reports/ReportNavigation'
import { GROUP_REPORTS, reportLocation, reportPath, reportQuery, type ReportFilters, type ReportName } from './reports/modules'
import './staff.css'
import './floor.css'

function BrandMark() {
  return <svg className="bridge-mark" viewBox="0 0 36 36" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round">
    <path d="M4 26h28M6 21a12 12 0 0 1 24 0M12 21a6 6 0 0 1 12 0M18 9V5m-2 0h4" />
  </svg>
}

function StaffLogin({ admin, onLogin }: { admin: boolean; onLogin: (user: StaffUser) => void }) {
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
        <span className="staff-kicker">{admin ? 'ADMINISTRATION' : 'STAFF PORTAL'}</span>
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

function savedOutlet(userId: string) {
  try { return sessionStorage.getItem('dinebridge:outlet:' + userId) } catch { return null }
}

export function useWorkspace(admin: boolean) {
  const [user, setUser] = useState<StaffUser | null>(null)
  const [checking, setChecking] = useState(true)
  const [outlets, setOutlets] = useState<Outlet[]>([])
  const [outletId, setOutletId] = useState('')
  const [reportRoute, setReportRoute] = useState(reportLocation)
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
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  useEffect(() => { if (!notice && !error) return; const timer = window.setTimeout(() => { setNotice(''); setError('') }, 4500); return () => window.clearTimeout(timer) }, [notice, error])
  const [switchOutletOpen, setSwitchOutletOpen] = useState(false)
  const outlet = outlets.find(entry => entry.id === outletId)
  const canManage = !!outlet?.roles.some(role => role === 'OWNER' || role === 'MANAGER')
  const viewKey = (admin ? 'admin:' : '') + outletId
  const roleKey = outlet?.roles.join(',') || ''

  const views = workspaceViews(outlet?.roles || [], !!user?.reports_enabled, admin)
  const shown = views.includes(section) ? section : landingView(views)
  const pageHeading = useRef<HTMLHeadingElement>(null)
  const focusHeading = useRef(false)
  useEffect(() => { void bootstrap() }, [])
  useEffect(() => {
    if (!window.location.hash) window.scrollTo({ top: 0, behavior: 'instant' })
    if (focusHeading.current) pageHeading.current?.focus({ preventScroll: true })
    focusHeading.current = false
  }, [shown])
  useEffect(() => {
    // After sign-in, an outlet switch, a role change, or Back / Forward: settle on a view this
    // person may see and make the address bar say so.
    if (!outlet) return
    const settle = () => {
      const wanted = viewFromPath(window.location.pathname)
      if (admin && !canManage) {
        window.location.replace('/staff')
        return
      }
      // Existing staff bookmarks keep their query, report module and settings anchor.
      if (!admin && canManage && wanted && ['menu', 'settings', 'reports', 'account'].includes(wanted)) {
        const target = new URL(window.location.href)
        target.pathname = target.pathname.replace(/^\/staff\/[^/]+/, pathOfView(wanted, true))
        window.location.replace(target)
        return
      }
      const view = resolveView(views, wanted, viewKey)
      setSectionState(view)
      const report = reportLocation()
      setReportRoute(report)
      if (view === 'reports') setReportsExpanded(true)
      const path = view === 'reports' ? reportPath(report.name) + reportQuery(report.filters) : pathOfView(view, admin)
      if (window.location.pathname + window.location.search !== path) window.history.replaceState(null, '', path)
    }
    settle()
    window.addEventListener('popstate', settle)
    return () => window.removeEventListener('popstate', settle)
  }, [outlet?.id, roleKey, user?.reports_enabled])
  async function bootstrap() {
    setChecking(true)
    try {
      const [person, available] = await Promise.all([api.get<StaffUser>('/api/v1/staff/me'), api.get<{ outlets: Outlet[] }>('/api/v1/staff/outlets')])
      setUser(person); setOutlets(available.outlets)
      const saved = savedOutlet(person.id)
      setOutletId(available.outlets.find(entry => entry.id === saved)?.id || available.outlets[0]?.id || '')
    } catch (failure) {
      if ((failure as ApiError).status !== 401) setError((failure as Error).message)
      setUser(null)
    } finally { setChecking(false) }
  }
  function navigateReport(name: ReportName, filters = reportRoute.filters, replace = false) {
    const normalized: ReportFilters = { ...filters, scope: GROUP_REPORTS.has(name) ? filters.scope : 'outlet' }
    const url = reportPath(name) + reportQuery(normalized)
    setReportRoute({ name, filters: normalized })
    setReportsExpanded(true)
    setSectionState('reports')

    if (outletId) rememberView(viewKey, 'reports')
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
    setSectionState(view)
    if (outletId) rememberView(viewKey, view)
    if (window.location.pathname !== pathOfView(view, admin)) window.history.pushState(null, '', pathOfView(view, admin))
  }
  async function logout() {
    try { await api.post('/api/v1/staff/logout', {}) } finally { setUser(null); setOutlets([]); setOutletId('') }
  }

  function fallback() {
    if (checking || (user && outlets.length)) return <div className="staff-loading"><BrandMark /><span>Opening your workspace…</span></div>
    if (!user) return <StaffLogin admin={admin} onLogin={() => void bootstrap()} />
    return <NoAccess user={user} onSignOut={() => void logout()} />
  }

  useEffect(() => {
    if (!user || !outletId) return
    try { sessionStorage.setItem('dinebridge:outlet:' + user.id, outletId) } catch { /* Storage is optional. */ }
  }, [user?.id, outletId])

  return { admin, user, setUser, outlet, outlets, outletId, setOutletId, views, shown, canManage,
    pageHeading, setSection, compact, toggleSidebar, reportsExpanded, setReportsExpanded,
    reportRoute, navigateReport, switchOutletOpen, setSwitchOutletOpen, logout, fallback,
    notice, setNotice, error, setError }
}

export function Workspace({ workspace, streamLive, kitchenCount = 0, onRefresh, children, overlays }: {
  workspace: ReturnType<typeof useWorkspace>
  streamLive: boolean
  kitchenCount?: number
  onRefresh: () => Promise<void>
  children: ReactNode
  overlays?: ReactNode
}) {
  const { admin, user, outlet, outlets, outletId, setOutletId, views, shown, canManage,
    pageHeading, setSection, compact, toggleSidebar, reportsExpanded, setReportsExpanded,
    reportRoute, navigateReport, switchOutletOpen, setSwitchOutletOpen, logout,
    notice, setNotice, error, setError } = workspace
  const [manualRefresh, setManualRefresh] = useState(false)
  async function refreshWorkspace() {
    setManualRefresh(true)
    try { await onRefresh() } finally { setManualRefresh(false) }
  }
  if (!user || !outlet || !views.length) return workspace.fallback()
  const destination = admin ? 'Operations' : 'Administration'
  const switchPortal = () => window.location.assign(admin ? '/staff' : '/admin')
  const icons: Record<View, typeof Store> = { floor: Store, kitchen: ChefHat, waiter: ConciergeBell, tables: ClipboardList, menu: MenuIcon, reports: BarChart3, settings: Settings2, account: Users }
  const nav = views.map(view => ({ id: view, label: view === 'account' && canManage ? 'Team' : VIEW_LABEL[view], icon: icons[view] }))
  const sidebarLabel = compact ? 'Expand sidebar' : 'Collapse sidebar'

  return <StaffToastContext.Provider value={{ error, notice, dismissError: () => setError(''), dismissNotice: () => setNotice('') }}>
    <div className="staff-app" data-compact-sidebar={compact}>
      <aside className="staff-sidebar">
        <div className="sidebar-heading">
          <div className="staff-sidebar-brand"><div><BrandMark /></div><span>DineBridge<small>{admin ? 'Administration' : 'Operations'}</small></span></div>
          <button type="button" className="sidebar-toggle" onClick={toggleSidebar} aria-controls="workspace-navigation"
            aria-expanded={!compact} aria-label={sidebarLabel} title={sidebarLabel}>
            {compact ? <PanelLeftOpen size={19} /> : <PanelLeftClose size={19} />}
          </button>
        </div>
        {canManage && <button type="button" className="portal-switch" title={destination}
          aria-label={destination} onClick={switchPortal}>
          <ArrowLeftRight size={17} /><span>{destination}</span>
        </button>}
        <div className="staff-sidebar-label">{admin ? 'ADMINISTRATION' : 'OPERATIONS'}</div>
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
        {children}
      </main>}</div>
    <nav className="staff-mobile-nav" data-testid="bottom-bar" aria-label="Staff workspace">
      {nav.map(entry => <button type="button" key={entry.id} data-testid={`bar-${entry.id}`}
        aria-current={shown === entry.id ? 'page' : undefined} className={shown === entry.id ? 'active' : ''}
        onClick={() => setSection(entry.id)}><entry.icon size={19} /><span>{entry.label}</span></button>)}
      {canManage && <button type="button" aria-label={destination} onClick={switchPortal}>
        <ArrowLeftRight size={19} /><span>{admin ? 'Ops' : 'Admin'}</span>
      </button>}
    </nav>
    {overlays}
    {switchOutletOpen && <StaffModal title="Choose outlet" onClose={() => setSwitchOutletOpen(false)}><div className="staff-outlet-options">{outlets.map(entry => <button key={entry.id} onClick={() => { setOutletId(entry.id); setSwitchOutletOpen(false) }}><strong>{entry.brand_name}</strong><small>{entry.name}</small></button>)}</div></StaffModal>}
    </div>
  </StaffToastContext.Provider>
}
