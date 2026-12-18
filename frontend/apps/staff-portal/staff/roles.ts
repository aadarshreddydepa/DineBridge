import type { View } from './types'

// Which screens a person is offered, from the roles they hold at the outlet. This is presentation
// only: every API route checks roles itself.
export const VIEW_LABEL: Record<View, string> = {
  floor: 'Floor', kitchen: 'Kitchen', waiter: 'Waiter', tables: 'Tables', menu: 'Menu', reports: 'Reports', settings: 'Settings', account: 'Account',
}
const NAV_ORDER: View[] = ['floor', 'kitchen', 'waiter', 'tables', 'menu', 'reports', 'settings', 'account']
// Where a person lands: the first of these they are offered.
const LANDING_ORDER: View[] = ['floor', 'waiter', 'kitchen', 'tables', 'account']

export function viewsFor(roles: string[], reportsEnabled = false): View[] {
  const offered = new Set<View>(['account'])  // own password, sessions and sign-out: everyone
  if (roles.includes('OWNER') || roles.includes('MANAGER')) NAV_ORDER.forEach(view => offered.add(view))
  if (roles.includes('KITCHEN')) offered.add('kitchen')
  if (roles.includes('WAITER')) offered.add('waiter')
  if (roles.includes('CASHIER')) offered.add('tables')
  return NAV_ORDER.filter(view => offered.has(view) && (view !== 'reports' || reportsEnabled))
}

export const landingView = (views: View[]): View => LANDING_ORDER.find(view => views.includes(view)) || 'account'

const isView = (name: string | null): name is View => !!name && (NAV_ORDER as string[]).includes(name)

// /staff/kitchen -> 'kitchen'; /staff or anything unknown -> null
export function viewFromPath(pathname: string): View | null {
  const name = pathname.replace(/^\/staff\/?/, '').split('/')[0]
  return isView(name) ? name : null
}
export const pathOfView = (view: View) => `/staff/${view}`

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

// The phone's bottom bar shows at most five buttons: with more views, four and "More".
export function splitForBar<T>(entries: T[]): { bar: T[]; more: T[] } {
  return entries.length > 5 ? { bar: entries.slice(0, 4), more: entries.slice(4) } : { bar: entries, more: [] }
}
