import { useState } from 'react'
import BillingSettingsPanel from './BillingSettings'
import LegalProfilePanel from './LegalProfile'
import OnlinePaymentSettings from './OnlinePaymentSettings'
import type { Outlet } from '@dinebridge/workspace/types'
import './billing-setup.css'

// The two billing panels of Settings. Saving the legal profile changes what the other panel may
// offer (the switch, the next number), so it reloads.
export default function BillingSetup({ outlet, outlets, onChanged, onNotify }: {
  outlet: Outlet; outlets: Outlet[]; onChanged: () => void; onNotify: (message: string, kind?: 'success' | 'error') => void
}) {
  const [reloadKey, setReloadKey] = useState(0)
  const canEdit = outlet.roles.includes('OWNER')
  return <>
    <LegalProfilePanel key={`profile-${outlet.id}`} outlet={outlet} outlets={outlets} canEdit={canEdit} onNotify={onNotify} onSaved={() => { setReloadKey(value => value + 1); onChanged() }} />
    <BillingSettingsPanel key={`settings-${outlet.id}`} outletId={outlet.id} canEdit={canEdit} reloadKey={reloadKey} onChanged={onChanged} onNotify={onNotify} />
    <OnlinePaymentSettings key={`online-${outlet.id}`} outletId={outlet.id} canEdit={canEdit} reloadKey={reloadKey} />
  </>
}
