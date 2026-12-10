import { UtensilsCrossed } from 'lucide-react'
import type { StaffUser } from './types'

// Signed in, but active at no restaurant (removed from the team, or never added). Nothing else of
// the portal is shown: no navigation, no empty screens.
export default function NoAccess({ user, onSignOut }: { user: StaffUser; onSignOut: () => void }) {
  return <div className="staff-no-access" data-testid="no-access">
    <div>
      <UtensilsCrossed size={30} />
      <h1>No restaurant access</h1>
      <p><strong>{user.email}</strong> is signed in, but this account is not active at any restaurant. Ask your owner or manager to add you to the team again.</p>
      <button type="button" className="staff-primary sf-wide" data-testid="no-access-sign-out" onClick={onSignOut}>Sign out</button>
    </div>
  </div>
}
