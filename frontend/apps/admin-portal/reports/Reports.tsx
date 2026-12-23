import Picker from '@dinebridge/ui/Picker'
import { useEffect, useState, type FormEvent } from 'react'
import { api, apiUrl } from '@dinebridge/api-client'
import { rupees } from '@dinebridge/ui/money'
import { METHOD_LABEL } from '@dinebridge/types/billing'
import { GroupOverview, HoursReport, ItemsReport, OverviewReport, OverviewSummary } from './OperatingReports'
import DetailedReport, { isDetailed, type ReportRow } from './DetailedReport'
import TaxReport, { type TaxDocument } from './TaxReport'
import { GROUP_REPORTS, REPORT_MODULES, type ReportName, type ReportFilters } from '@dinebridge/workspace/reports/modules'
import ReportCharts from './ReportCharts'
import * as ToggleGroup from '@radix-ui/react-toggle-group'
import { Download, RefreshCw, CalendarDays } from 'lucide-react'
import './reports.css'

function dateStart(today: string, days: number) {
  const date = new Date(today + 'T00:00:00Z')
  date.setUTCDate(date.getUTCDate() - days + 1)
  return date.toISOString().slice(0, 10)
}

const GROUP_COLUMNS: Partial<Record<ReportName, string[][]>> = {
  sales: [['net_sales_paise', 'Sales before tax'], ['billed_paise', 'Billed'], ['collected_paise', 'Collected'],
    ['outstanding_paise', 'Outstanding']],
  payments: [['collected_paise', 'Collected'], ['tips_paise', 'Tips']],
  tax: [['taxable_paise', 'Taxable value'], ['tax_paise', 'Tax'], ['billed_paise', 'Bill value']],
  items: [['billed_units', 'Billed'], ['net_paise', 'Net value'], ['credited_units', 'Credited'], ['served_units', 'Served']],
}
type DateRange = Pick<ReportFilters, 'from' | 'to' | 'grain'>
type Values = Record<string, number>
type Report = DateRange & {
  today: string; totals: Values; rows: ReportRow[]
  adjustment_totals?: Record<string, Values>
  outlets?: Record<string, number | string>[]; comparison?: Values | null; documents?: TaxDocument[]; tax_totals?: Record<string, Values>
}

const SALES_COLUMNS = [
  ['bills', 'Bills'], ['gross_paise', 'Gross'], ['complimentary_paise', 'Complimentary'],
  ['line_discount_paise', 'Line discounts'], ['bill_discount_paise', 'Bill discounts'],
  ['net_paise', 'Net menu value'], ['service_charge_paise', 'Voluntary service charge'],
  ['tax_in_prices_paise', 'Tax included in prices'], ['taxable_paise', 'Taxable value'],
  ['tax_paise', 'Tax'], ['round_off_paise', 'Round-off'], ['billed_paise', 'Billed'],
  ['credit_notes', 'Credit notes'], ['credited_paise', 'Credited'],
  ['credited_taxable_paise', 'Credited taxable value'], ['credited_tax_paise', 'Credited tax'],
  ['net_sales_paise', 'Sales before tax'], ['collected_paise', 'Collected'], ['outstanding_paise', 'Outstanding'],
]
const PAYMENT_LABELS: Record<string, string> = { PAYMENT: 'Payment', REFUND: 'Refund', REVERSAL: 'Reversal', TIP: 'Tip' }
const show = (field: string, value: number) => field.endsWith('_paise') ? rupees(value) : value.toLocaleString('en-IN')

export default function Reports({ outletId, tenantId, name, filters, onNavigate }: {
  outletId: string
  tenantId?: string
  name: ReportName
  filters: ReportFilters
  onNavigate: (name: ReportName, filters?: ReportFilters, replace?: boolean) => void
}) {
  const allOutlets = !!tenantId && filters.scope === 'all' && GROUP_REPORTS.has(name)
  const [draft, setDraft] = useState<DateRange>(filters)
  const [draftScope, setDraftScope] = useState(filters.scope)
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [result, setResult] = useState<{ path: string; report: Report; updated: string } | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const [refresh, setRefresh] = useState(0)
  const range = filters
  const module = REPORT_MODULES.find(module => module.id === name)!
  const path = allOutlets ? `/api/v1/staff/tenants/${tenantId}/reports/${name}`
    : `/api/v1/staff/outlets/${outletId}/reports/${name}`
  const params = new URLSearchParams({ grain: range.grain })
  if (range.from) params.set('from', range.from)
  if (range.to) params.set('to', range.to)
  const pathWithRange = `${path}?${params}`
  const report = result?.path === pathWithRange ? result.report : null

  useEffect(() => {
    let mounted = true
    let inFlight = false
    let today = ''
    let previousRange: DateRange | null = null
    setDraft({ from: filters.from, to: filters.to, grain: filters.grain })
    setDraftScope(filters.scope)
    setResult(null)
    function load() {
      if (inFlight || document.hidden) return
      inFlight = true
      api.get<Omit<Report, 'rows'> & { rows?: ReportRow[] }>(pathWithRange).then(result => {
        if (!mounted) return
        today = result.today
        // The group overview returns outlet totals without daily rows.
        const report = { ...result, rows: result.rows ?? [] }
        setResult({ path: pathWithRange, report, updated: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) })
        setError('')
        const priorRange = previousRange
        const nextRange = { from: result.from, to: result.to, grain: result.grain }
        previousRange = nextRange
        setDraft(current => !priorRange || (current.from === priorRange.from && current.to === priorRange.to && current.grain === priorRange.grain)
          ? nextRange : current)
      }).catch(failure => { if (mounted) { setResult(null); setError((failure as Error).message) } })
        .finally(() => { inFlight = false; if (mounted) setBusy(false) })
    }
    setBusy(true)
    setError('')
    load()
    const timer = window.setInterval(() => {
      if (!range.to || !today || range.to >= today) load()
    }, 30_000)
    function onVisibility() { if (!document.hidden) load() }
    document.addEventListener('visibilitychange', onVisibility)
    return () => { mounted = false; window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisibility) }
  }, [pathWithRange, refresh])

  useEffect(() => {
    if (filters.scope === 'all' && !allOutlets) onNavigate(name, { ...filters, scope: 'outlet' }, true)
  }, [filters.scope, allOutlets, name, tenantId])

  function apply(event: FormEvent) {
    event.preventDefault()
    onNavigate(name, { ...filters, ...draft, scope: draftScope })
  }

  function resetDates() {
    setDraft({ from: report?.today || '', to: report?.today || '', grain: 'day' })
    setDraftScope(filters.scope)
    onNavigate(name, { ...filters, from: '', to: '', grain: 'day' })
  }

  const exportLink = report && apiUrl(`${path}/export?${new URLSearchParams({ from: report.from, to: report.to, grain: report.grain })}`)
  const dirty = !busy && (draft.from !== (filters.from || report?.from || '') ||
    draft.to !== (filters.to || report?.to || '') || draft.grain !== filters.grain || draftScope !== filters.scope)

  return <section className="staff-panel reports-panel">
    <header className="report-module-head">
      <div><p className="report-breadcrumb">Reports <span aria-hidden="true">/</span> {allOutlets ? 'All outlets' : 'This outlet'}</p>
        <h2>{module.label}</h2><p>{module.description}</p></div>
      <div className="report-header-actions">
        <button type="button" className="staff-secondary" disabled={busy} onClick={() => { setBusy(true); setResult(null); setRefresh(value => value + 1) }}><RefreshCw size={15} aria-hidden /> Refresh report</button>
        {exportLink && <a className="staff-secondary reports-export" href={exportLink} download><Download size={15} aria-hidden /> {name === 'items' ? 'Export full report' : 'Download CSV'}</a>}
      </div>
    </header>
    {report?.today && <div className="report-shortcuts">
      <span><CalendarDays size={16} aria-hidden /> {report.from === report.to ? report.from : `${report.from} – ${report.to}`}</span>
      <ToggleGroup.Root type="single" aria-label="Quick date ranges" disabled={busy}
        value={String([1, 7, 30].find(days => report.to === report.today && report.from === dateStart(report.today, days)) || '')}
        onValueChange={choice => {
          if (!choice) return
          if (choice === '1') resetDates()
          else onNavigate(name, { ...filters, from: dateStart(report.today, Number(choice)), to: report.today })
        }}>
        <ToggleGroup.Item value="1">Today</ToggleGroup.Item>
        <ToggleGroup.Item value="7">Last 7 days</ToggleGroup.Item>
        <ToggleGroup.Item value="30">Last 30 days</ToggleGroup.Item>
      </ToggleGroup.Root>
    </div>}
    {report && name === 'overview' && !allOutlets && report.rows.length > 0 &&
      <OverviewSummary totals={report.totals} comparison={report.comparison || null} />}
    <div className="reports-controls">
      <div className="staff-form report-module-picker">
        <label>Report<Picker value={name} onChange={event => onNavigate(event.target.value as ReportName)}>
          {REPORT_MODULES.map(module => <option key={module.id} value={module.id}>{module.label}</option>)}
        </Picker></label>
      </div>
      <button type="button" className="report-filter-toggle" aria-expanded={filtersOpen} aria-controls="report-filter-form" onClick={() => setFiltersOpen(value => !value)}>
        <strong>Filters {dirty ? '· Pending changes' : ''}</strong><span>{filtersOpen ? 'Hide' : 'Show'}</span>
      </button>
      <form id="report-filter-form" data-open={filtersOpen} className="staff-form reports-filters" aria-label="Report filters" onSubmit={apply}>
        <div className="report-filter-heading"><strong>Filter report</strong><span>{tenantId ? 'Choose your dates and scope, then apply.' : 'Choose your dates, then apply.'}</span></div>
        {tenantId && <label className="reports-scope">Report scope<Picker value={draftScope} disabled={busy} onChange={event => setDraftScope(event.target.value as ReportFilters['scope'])}>
          <option value="outlet">This outlet</option><option value="all" disabled={!GROUP_REPORTS.has(name)}>All outlets</option>
        </Picker>{!GROUP_REPORTS.has(name) && <small>Available per outlet</small>}</label>}
        <label className="reports-date">From<input type="date" required disabled={busy} value={draft.from} onChange={event => setDraft({ ...draft, from: event.target.value })} /></label>
        <label className="reports-date">To<input type="date" required disabled={busy} min={draft.from || undefined} value={draft.to} onChange={event => setDraft({ ...draft, to: event.target.value })} /></label>
        {name === 'sales' && <label className="reports-grain">Group by<Picker value={draft.grain} onChange={event => setDraft({ ...draft, grain: event.target.value as DateRange['grain'] })}>
          <option value="day">Day</option><option value="week">Week</option><option value="month">Month</option>
        </Picker></label>}
        <div className="reports-actions">
          <button type="submit" className="staff-primary" disabled={!dirty || !draft.from || !draft.to || draft.from > draft.to}>Apply filters</button>
          <button type="button" className="staff-secondary" onClick={resetDates}>Current business day</button>
        </div>
      </form>
    </div>
    {dirty && <p className="report-filter-notice" role="status">Filter changes are pending. Apply filters to update the report and CSV export.</p>}
    {report && <p className="report-applied-range" role="status">Showing {report.from} to {report.to} · {allOutlets ? 'All outlets' : 'This outlet'} · Updated {result?.updated}</p>}
    {busy && !report && <div className="report-loading" role="status">Loading report…</div>}
    {error && <p className="staff-alert error" role="alert">{error}</p>}
    {report && <>
      {name !== 'items' && (report.rows.length > 0 || !!report.outlets?.length) && <ReportCharts key={pathWithRange} name={name} rows={report.rows} outlets={allOutlets ? report.outlets : undefined}
        taxTotals={report.tax_totals} adjustmentTotals={report.adjustment_totals} />}
      {allOutlets && name !== 'overview' && <>
        <h3>By outlet</h3>
        <GroupOverview outlets={report.outlets || []} totals={report.totals} columns={GROUP_COLUMNS[name]} title="Report by outlet" />
      </>}
      {allOutlets && name === 'overview' ? <GroupOverview outlets={report.outlets || []} totals={report.totals} />
        : name === 'tax' && report.tax_totals ? <TaxReport rows={report.rows} documents={report.documents || []}
        totals={report.tax_totals} net={report.totals} />
        : name === 'overview' ? <OverviewReport rows={report.rows} totals={report.totals} comparison={report.comparison || null} />
        : name === 'items' ? <ItemsReport key={pathWithRange} rows={report.rows} />
        : isDetailed(name) ? <DetailedReport name={name} rows={report.rows} totals={report.totals} adjustmentTotals={report.adjustment_totals} />
        : name === 'hours' ? <HoursReport rows={report.rows} totals={report.totals} /> : <>
        <div className="reports-totals">
          {(name === 'sales' ? [['net_sales_paise', 'Sales before tax'], ['billed_paise', 'Billed'], ['collected_paise', 'Collected'], ['outstanding_paise', 'Outstanding']]
            : [['collected_paise', 'Collected'], ['tips_paise', 'Tips']]).map(([field, label]) =>
            <div key={field}><span>{label}</span><strong>{report.rows.length ? show(field, report.totals[field]) : '—'}</strong></div>)}
        </div>
        {report.rows.length === 0 ? <p className="staff-muted">No {name === 'sales' ? 'bills' : 'payments or tips'} in this period.</p> :
          <div className="reports-table" tabIndex={0} role="region" aria-label={name === 'sales' ? 'Sales breakdown' : 'Payments breakdown'}>
            {name === 'sales' ? <table>
              <thead><tr><th scope="col">Period starting</th>{SALES_COLUMNS.map(([field, label]) => <th scope="col" key={field}>{label}</th>)}</tr></thead>
              <tbody>{report.rows.map(row => <tr key={row.period}>
                <th scope="row">{row.period}</th>{SALES_COLUMNS.map(([field]) => <td key={field}>{show(field, Number(row[field]))}</td>)}
              </tr>)}</tbody>
              <tfoot><tr><th scope="row">Total</th>{SALES_COLUMNS.map(([field]) => <td key={field}>{show(field, report.totals[field])}</td>)}</tr></tfoot>
            </table> : <table>
              <thead><tr><th scope="col">Method</th><th scope="col">Entry</th><th scope="col">Count</th><th scope="col">Amount</th></tr></thead>
              <tbody>{report.rows.map(row => <tr key={`${row.method}:${row.kind}`}>
                <th scope="row">{METHOD_LABEL[row.method as keyof typeof METHOD_LABEL] || row.method}</th>
                <td>{PAYMENT_LABELS[String(row.kind)]}</td><td>{row.entries}</td><td>{rupees(Number(row.amount_paise))}</td>
              </tr>)}</tbody>
            </table>}
          </div>}
      </>}
    </>}
  </section>
}
