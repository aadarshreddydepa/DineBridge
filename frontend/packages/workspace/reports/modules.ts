export const REPORT_MODULES = [
  { id: 'overview', label: 'Overview', section: 'Business', description: 'Sales, orders, collections and comparisons for the selected period.' },
  { id: 'sales', label: 'Sales', section: 'Business', description: 'Sales trends, credits and outstanding bill values.' },
  { id: 'payments', label: 'Payments', section: 'Business', description: 'Payment methods, collections, refunds and tips.' },
  { id: 'tax', label: 'Tax', section: 'Business', description: 'Tax components, credit notes and document numbers.' },
  { id: 'items', label: 'Items', section: 'Operations', description: 'Dish quantities, menu value and service activity.' },
  { id: 'hours', label: 'Rush hours', section: 'Operations', description: 'Order volume by local hour and business day.' },
  { id: 'service', label: 'Kitchen and service', section: 'Operations', description: 'Preparation, pass waits and waiter response timings.' },
  { id: 'tables', label: 'Tables', section: 'People and tables', description: 'Closed visits, paid turns and sales by table.' },
  { id: 'guests', label: 'Guests', section: 'People and tables', description: 'How often tables order again, what they spend and which dishes go together.' },
  { id: 'staff', label: 'Staff', section: 'People and tables', description: 'Preparation, service, calls, discounts and attributed tips.' },
  { id: 'adjustments', label: 'Discounts and cancellations', section: 'People and tables', description: 'Discounts, complimentary items, credit notes and cancellations.' },
] as const

export type ReportName = typeof REPORT_MODULES[number]['id']
export type ReportFilters = { from: string; to: string; grain: 'day' | 'week' | 'month'; scope: 'outlet' | 'all' }
export const GROUP_REPORTS: ReadonlySet<ReportName> = new Set(['overview', 'sales', 'payments', 'tax', 'items'])
export const reportPath = (name: ReportName) => name === 'overview' ? '/admin/reports' : `/admin/reports/${name}`

export function reportLocation() {
  const part = window.location.pathname.split('/')[3]
  const name = REPORT_MODULES.find(module => module.id === part)?.id || 'overview'
  const query = new URLSearchParams(window.location.search)
  const grain = query.get('grain')
  const filters: ReportFilters = {
    from: query.get('from') || '', to: query.get('to') || '',
    grain: grain === 'week' || grain === 'month' ? grain : 'day',
    scope: query.get('scope') === 'all' ? 'all' : 'outlet',
  }
  return { name, filters }
}

export function reportQuery(filters: ReportFilters) {
  const query = new URLSearchParams()
  if (filters.from) query.set('from', filters.from)
  if (filters.to) query.set('to', filters.to)
  if (filters.grain !== 'day') query.set('grain', filters.grain)
  if (filters.scope === 'all') query.set('scope', 'all')
  return query.size ? `?${query}` : ''
}
