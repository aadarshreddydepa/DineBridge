import type { View } from './types'

// Which screens a person is offered, from the roles they hold at the outlet. This is presentation
// only: every API route checks roles itself.
export const VIEW_LABEL: Record<View, string> = {
  floor: 'Floor', kitchen: 'Kitchen', waiter: 'Waiter', tables: 'Tables', menu: 'Menu', reports: 'Reports', settings: 'Settings', account: 'Account',
}
const NAV_ORDER: View[] = ['floor', 'kitchen', 'waiter', 'tables', 'menu', 'reports', 'settings', 'account']
// Where a person lands: the first of these they are offered.
const LANDING_ORDER: View[] = ['floor', 'waiter', 'kitchen', 'tables']

export function viewsFor(roles: string[], reportsEnabled = false): View[] {
  const offered = new Set<View>(['account'])  // own password, sessions and sign-out: everyone
  if (roles.includes('OWNER') || roles.includes('MANAGER')) NAV_ORDER.forEach(view => offered.add(view))
  if (roles.includes('KITCHEN')) offered.add('kitchen')
  if (roles.includes('WAITER')) offered.add('waiter')
  if (roles.includes('CASHIER')) offered.add('tables')
  return NAV_ORDER.filter(view => offered.has(view) && (view !== 'reports' || reportsEnabled))
}

export const landingView = (views: View[]): View => LANDING_ORDER.find(view => views.includes(view)) || views[0] || 'account'

const isView = (name: string | null): name is View => !!name && (NAV_ORDER as string[]).includes(name)

export function workspaceViews(roles: string[], reportsEnabled: boolean, admin: boolean) {
  const allowed = viewsFor(roles, reportsEnabled)
  const manager = allowed.includes('settings')
  const management: View[] = ['reports', 'menu', 'account', 'settings']
  if (admin) return manager ? management.filter(view => allowed.includes(view)) : []
  return manager ? allowed.filter(view => !management.includes(view)) : allowed
}

export function viewFromPath(pathname: string): View | null {
  const name = pathname.split('/')[2]
  if (name === 'team') return 'account'
  return isView(name) ? name : null
}

export function pathOfView(view: View, admin: boolean) {
  return admin ? `/admin/${view === 'account' ? 'team' : view}` : `/staff/${view}`
}

const storageKey = (outletId: string) => `dinebridge:staff-view:${outletId}`
export function rememberView(outletId: string, view: View) {
  try { localStorage.setItem(storageKey(outletId), view) } catch { /* private browsing: not remembered */ }
}
function rememberedView(outletId: string): View | null {
  try { const stored = localStorage.getItem(storageKey(outletId)); return isView(stored) ? stored : null } catch { return null }
}

// The view to show: the one in the address bar if this person may see it, otherwise the one they
// last used at this outlet, otherwise their landing view.
export function resolveView(views: View[], wanted: View | null, outletId: string): View {
  if (wanted && views.includes(wanted)) return wanted
  const last = rememberedView(outletId)
  return last && views.includes(last) ? last : landingView(views)
}
