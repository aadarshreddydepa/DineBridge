import { lazy, Suspense, useEffect, useState, type ReactNode } from 'react'
import { ClipboardList, CreditCard, Gamepad2, Palette, ReceiptText, Store } from 'lucide-react'
import type { Outlet, StaffUser } from '@dinebridge/workspace/types'
import BillingSettingsPanel from './BillingSettings'
import LegalProfilePanel from './LegalProfile'
import OnlinePaymentSettings from './OnlinePaymentSettings'
import './billing-setup.css'
import './settings.css'

const GamesSettings = lazy(() => import('./GamesSettings'))

// Fetch a form only on its first visit, then keep its draft across section changes.
function Panel({ active, children }: { active: boolean; children: ReactNode }) {
  const [visited, setVisited] = useState(active)
  useEffect(() => { if (active) setVisited(true) }, [active])
  return active || visited ? <div hidden={!active}>{children}</div> : null
}

export default function Settings({ user, outlet, outlets, ordering, identity, onChanged, onNotify }: {
  user: StaffUser; outlet: Outlet; outlets: Outlet[]; ordering: ReactNode; identity: ReactNode
  onChanged: () => void; onNotify: (message: string, kind?: 'success' | 'error') => void
}) {
  const [reloadKey, setReloadKey] = useState(0)
  const canEdit = outlet.roles.includes('OWNER')
  const [hash, setHash] = useState(window.location.hash)
  useEffect(() => {
    const sync = () => setHash(window.location.hash)
    window.addEventListener('hashchange', sync)
    return () => window.removeEventListener('hashchange', sync)
  }, [])

  const sections = [
    { id: 'settings-ordering', title: 'Ordering', icon: ClipboardList, content: ordering },
    { id: 'settings-identity', title: 'Restaurant identity', icon: Palette, content: identity },
    { id: 'games-settings-heading', title: 'Games', icon: Gamepad2, enabled: user.games_enabled === true,
      content: <Suspense fallback={<p role="status">Loading games…</p>}><GamesSettings outletId={outlet.id} /></Suspense> },
    { id: 'settings-legal', title: 'Legal profile', icon: Store,
      content: <LegalProfilePanel outlet={outlet} outlets={outlets} canEdit={canEdit} onNotify={onNotify}
        onSaved={() => { setReloadKey(value => value + 1); onChanged() }} /> },
    { id: 'settings-billing', title: 'Tax and billing', icon: ReceiptText,
      content: <BillingSettingsPanel outletId={outlet.id} canEdit={canEdit} reloadKey={reloadKey} onChanged={onChanged} onNotify={onNotify} /> },
    { id: 'settings-online-payments', title: 'Online payments', icon: CreditCard, enabled: user.payments_enabled === true,
      content: <OnlinePaymentSettings outletId={outlet.id} canEdit={canEdit} reloadKey={reloadKey} /> },
  ].filter(section => section.enabled !== false)
  const current = sections.find(section => '#' + section.id === hash) ?? sections[0]

  return <div className="staff-settings">
    <nav className="staff-settings-links" aria-label="Settings sections">
      {sections.map(({ id, title, icon: Icon }) => <a key={id} href={'#' + id} aria-current={current.id === id ? 'page' : undefined}>
        <Icon size={17} aria-hidden="true" />{title}
      </a>)}
    </nav>
    {sections.map(({ id, content }) => <Panel key={id} active={current.id === id}>{content}</Panel>)}
  </div>
}
