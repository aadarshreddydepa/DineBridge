import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { useWorkspace, Workspace } from '@dinebridge/workspace/Workspace'
import Account from '@dinebridge/workspace/Account'
import type { Outlet, StaffUser } from '@dinebridge/workspace/types'
import type { Config } from '@dinebridge/types'
import { useEventStream } from '@dinebridge/api-client/useEventStream'
import { api, ApiError } from '@dinebridge/api-client'
import type { TaxCategory } from '@dinebridge/types/billing'
import MenuStudio, { type CatalogueRow } from './MenuStudio'
import KitchenPace from './KitchenPace'
import BillingSetup from './BillingSetup'
import GateSetting from './GateSetting'

const GamesSettings = lazy(() => import('./GamesSettings'))
const Reports = lazy(() => import('./reports/Reports'))

export default function AdminApp() {
  const workspace = useWorkspace(true)
  if (!workspace.user || !workspace.outlet || !workspace.canManage) return workspace.fallback()
  return <Administration key={workspace.user.id + ':' + workspace.outletId}
    workspace={workspace} user={workspace.user} outlet={workspace.outlet} />
}

type Session = ReturnType<typeof useWorkspace>

// Remount on an outlet or user change so drafts and catalogue data never cross restaurants.
function Administration({ workspace, user, outlet }: {
  workspace: Session
  user: StaffUser
  outlet: Outlet
}) {
  const { setUser, outletId, outlets, shown, setNotice, setError,
    reportRoute, navigateReport } = workspace
  const [catalogue, setCatalogue] = useState<CatalogueRow[]>([])
  const [taxCategories, setTaxCategories] = useState<TaxCategory[]>([])
  const [defaultTaxCategoryId, setDefaultTaxCategoryId] = useState<string | null>(null)
  const [config, setConfig] = useState<Config | null>(null)
  const [busy, setBusy] = useState(false)
  const [pendingOrdering, setPendingOrdering] = useState(false)
  const [brandName, setBrandName] = useState('')
  const [primaryColor, setPrimaryColor] = useState('#263b32')
  const [accentColor, setAccentColor] = useState('#d97a55')
  useEffect(() => { setPendingOrdering(!!config?.ordering_enabled) }, [config?.ordering_enabled, outletId])

  const sequence = useRef(0)
  const refreshTimer = useRef(0)
  const stream = useEventStream(`/api/v1/staff/outlets/${outletId}/events/stream`, () => {
    window.clearTimeout(refreshTimer.current)
    refreshTimer.current = window.setTimeout(() => void refresh(), 250)
  })
  const streamLive = stream === 'live'
  useEffect(() => {
    void refresh()
    return () => { sequence.current++; window.clearTimeout(refreshTimer.current) }
  }, [shown])
  useEffect(() => {
    const timer = window.setInterval(() => void refresh(), streamLive ? 60000 : 10000)
    return () => window.clearInterval(timer)
  }, [shown, streamLive])

  async function refresh() {
    const seq = ++sequence.current
    try {
      // Public outlet configuration alone cannot detect a revoked session or a lost role.
      const [outletConfig, access] = await Promise.all([
        api.config(outletId), api.get<{ outlets: Outlet[] }>('/api/v1/staff/outlets'),
      ])
      if (seq !== sequence.current) return
      const current = access.outlets.find(entry => entry.id === outletId)
      if (!current?.roles.some(role => role === 'OWNER' || role === 'MANAGER')) {
        window.location.replace('/staff')
        return
      }
      if (!config) {
        setBrandName(outletConfig.display_name)
        setPrimaryColor(outletConfig.primary_color)
        setAccentColor(outletConfig.accent_color)
      }
      setConfig(outletConfig)
      if (shown === 'menu') {
        const data = await api.get<{ items: CatalogueRow[]; tax_categories: TaxCategory[]; default_tax_category_id: string | null }>(
          `/api/v1/staff/outlets/${outletId}/catalogue`)
        if (seq !== sequence.current) return
        setCatalogue(data.items)
        setTaxCategories(data.tax_categories || [])
        setDefaultTaxCategoryId(data.default_tax_category_id ?? null)
      }
    } catch (failure) {
      if (seq !== sequence.current) return
      if ((failure as ApiError).status === 401) setUser(null)
      else setError((failure as Error).message)
    }
  }

  async function action(work: () => Promise<unknown>, success: string) {
    setBusy(true); setError(''); setNotice('')
    try { await work(); setNotice(success); await refresh(); return true }
    catch (failure) { setError((failure as Error).message); return false }
    finally { setBusy(false) }
  }

  return <Workspace workspace={workspace} polling={stream === 'down'}>
        {shown === 'menu' && <MenuStudio key={outletId} outlet={outlet} catalogue={catalogue} taxCategories={taxCategories} defaultTaxCategoryId={defaultTaxCategoryId} onChanged={() => refresh()} onNotify={(message, kind) => kind === 'error' ? setError(message) : setNotice(message)} />}
        {shown === 'account' && <Account outletId={outletId} userId={user.id} canManage isOwner={outlet.roles.includes('OWNER')} onNotify={(message, kind) => kind === 'error' ? setError(message) : setNotice(message)} />}
        {shown === 'reports' && <Suspense fallback={<p role="status">Loading reports…</p>}><Reports key={outletId} outletId={outletId} name={reportRoute.name} filters={reportRoute.filters} onNavigate={navigateReport}
          tenantId={user.memberships?.some(membership => membership.tenant_id === outlet.tenant_id &&
            membership.outlet_id === null && membership.role === 'OWNER') ? outlet.tenant_id : undefined} /></Suspense>}
        {shown === 'settings' && config && <div className="staff-two-col staff-settings">
          <nav className="staff-settings-links" aria-label="Settings sections">
            <a href="#settings-ordering">Ordering</a>
            <a href="#settings-identity">Restaurant identity</a>
            {user.games_enabled && <a href="#games-settings-heading">Games</a>}
            <a href="#settings-legal">Legal profile</a>
            <a href="#settings-billing">Tax and billing</a>
            {user.payments_enabled && <a href="#settings-online-payments">Online payments</a>}
          </nav>
          <section className="staff-panel" id="settings-ordering"><div className="staff-panel-head"><div><span className="staff-kicker">CUSTOMER EXPERIENCE</span><h2>Ordering</h2></div></div><div className="setting-row"><span><strong>Accept new orders</strong><small>{config?.billing_ready === false
            ? <>Complete the <a href="#settings-legal">legal profile</a> and <a href="#settings-billing">tax settings</a> to enable ordering.</>
            : 'Guests can browse the menu even when ordering is paused.'}</small></span><div className="setting-actions"><button className="staff-setting-toggle" role="switch" aria-label="Accept new orders" aria-checked={pendingOrdering} onClick={() => setPendingOrdering(!pendingOrdering)} disabled={busy || config?.billing_ready === false}><span /></button><button className="staff-primary" disabled={busy || config?.billing_ready === false || pendingOrdering === !!config?.ordering_enabled} onClick={() => void action(() => api.patch(`/api/v1/staff/outlets/${outletId}/ordering`, { ordering_enabled: pendingOrdering }), `Ordering ${pendingOrdering ? 'enabled' : 'paused'}.`)}>Save</button></div></div><KitchenPace parallelism={config?.kitchen_parallelism ?? null} unitMinutes={config?.avg_unit_minutes ?? null} busy={busy} onSave={pace => void action(() => api.patch(`/api/v1/staff/outlets/${outletId}/ordering`, pace), 'Kitchen pace saved.')} /><GateSetting gate={config?.visit_gate || 'NONE'} busy={busy} onSave={gate => void action(() => api.patch(`/api/v1/staff/outlets/${outletId}/ordering`, { visit_gate: gate }), 'Saved. It applies to the next visit that starts.')} /></section><section className="staff-panel" id="settings-identity"><div className="staff-panel-head"><div><span className="staff-kicker">YOUR BRAND</span><h2>Restaurant identity</h2></div></div><form className="staff-form" onSubmit={event => { event.preventDefault(); void action(() => api.patch(`/api/v1/staff/outlets/${outletId}/branding`, { display_name: brandName, primary_color: primaryColor, accent_color: accentColor }), 'Branding saved.') }}><label>Display name<input value={brandName} onChange={event => setBrandName(event.target.value)} required /></label><div className="staff-form-pair"><label>Primary color<input type="color" value={primaryColor} onChange={event => setPrimaryColor(event.target.value)} /></label><label>Accent color<input type="color" value={accentColor} onChange={event => setAccentColor(event.target.value)} /></label></div><button className="staff-primary" disabled={busy}>Save branding</button></form></section>{user.games_enabled && <Suspense fallback={null}><GamesSettings key={outlet.id} outletId={outlet.id} /></Suspense>}<BillingSetup outlet={outlet} outlets={outlets} onChanged={() => void refresh()} onNotify={(message, kind) => kind === 'error' ? setError(message) : setNotice(message)} /></div>}
  </Workspace>
}
