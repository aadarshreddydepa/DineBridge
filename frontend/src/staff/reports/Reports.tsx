import { useEffect, useState, type FormEvent } from 'react'
import { api, apiUrl } from '../../api'
import { rupees } from '../../money'
import { METHOD_LABEL } from '../../billing/types'
import { GroupOverview, HoursReport, ItemsReport, OverviewReport } from './OperatingReports'
import DetailedReport, { DETAILED_TABS, isDetailed, type ReportRow } from './DetailedReport'
import TaxReport, { type TaxDocument } from './TaxReport'
import './reports.css'

const TABS = [
  ['overview', 'Overview'], ['sales', 'Sales'], ['payments', 'Payments'], ['tax', 'Tax'],
  ['items', 'Items'], ['hours', 'Rush hours'], ...DETAILED_TABS,
] as const
type ReportName = typeof TABS[number][0]
const GROUP_TABS: ReadonlySet<ReportName> = new Set(['overview', 'sales', 'payments', 'tax', 'items'])
const GROUP_COLUMNS: Partial<Record<ReportName, string[][]>> = {
  sales: [['net_sales_paise', 'Sales before tax'], ['billed_paise', 'Billed'], ['collected_paise', 'Collected'],
    ['outstanding_paise', 'Outstanding']],
  payments: [['collected_paise', 'Collected'], ['tips_paise', 'Tips']],
  tax: [['taxable_paise', 'Taxable value'], ['tax_paise', 'Tax'], ['billed_paise', 'Bill value']],
  items: [['billed_units', 'Billed'], ['net_paise', 'Net value'], ['credited_units', 'Credited'], ['served_units', 'Served']],
}
type DateRange = { from: string; to: string; grain: string }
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
const EMPTY_RANGE: DateRange = { from: '', to: '', grain: 'day' }
const show = (field: string, value: number) => field.endsWith('_paise') ? rupees(value) : value.toLocaleString('en-IN')

export default function Reports({ outletId, tenantId }: { outletId: string; tenantId?: string }) {
  const [allOutlets, setAllOutlets] = useState(false)
  const [name, setName] = useState<ReportName>('overview')
  const [range, setRange] = useState(EMPTY_RANGE)
  const [draft, setDraft] = useState(EMPTY_RANGE)
  const [result, setResult] = useState<{ path: string; report: Report } | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(true)
  const path = allOutlets && tenantId ? `/api/v1/staff/tenants/${tenantId}/reports/${name}`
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
    function load() {
      if (inFlight || document.hidden) return
      inFlight = true
      api.get<Report>(pathWithRange).then(result => {
        if (!mounted) return
        today = result.today
        setResult({ path: pathWithRange, report: result })
        setError('')
        setDraft(current => current.from ? current : { from: result.from, to: result.to, grain: result.grain })
      }).catch(failure => { if (mounted) setError((failure as Error).message) })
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
  }, [pathWithRange])

  function apply(event: FormEvent) {
    event.preventDefault()
    setRange(draft)
  }

  const exportLink = report && apiUrl(`${path}/export?${new URLSearchParams({ from: report.from, to: report.to, grain: report.grain })}`)
  return <section className="staff-panel reports-panel">
    <div className="staff-panel-head"><h2>{allOutlets ? 'Restaurant group reports' : 'Outlet reports'}</h2></div>
    {tenantId && <div className="staff-form reports-scope">
      <label>Report scope<select value={allOutlets ? 'all' : 'outlet'} onChange={event => {
        setAllOutlets(event.target.value === 'all')
        if (event.target.value === 'all' && !GROUP_TABS.has(name)) setName('overview')
      }}>
        <option value="outlet">This outlet</option><option value="all">All outlets</option>
      </select></label>
    </div>}
    <div className="reports-controls">
      <div className="reports-tabs" role="group" aria-label="Report">
        {TABS.filter(([key]) => !allOutlets || GROUP_TABS.has(key)).map(([key, label]) => <button type="button" className="staff-secondary" key={key}
          aria-pressed={name === key} onClick={() => setName(key)}>{label}</button>)}
      </div>
      <form className="staff-form" onSubmit={apply}>
        <label>From<input type="date" required value={draft.from} onChange={event => setDraft({ ...draft, from: event.target.value })} /></label>
        <label>To<input type="date" required min={draft.from || undefined} value={draft.to} onChange={event => setDraft({ ...draft, to: event.target.value })} /></label>
        {name === 'sales' && <label>Group by<select value={draft.grain} onChange={event => setDraft({ ...draft, grain: event.target.value })}>
          <option value="day">Day</option><option value="week">Week</option><option value="month">Month</option>
        </select></label>}
        <button type="submit" className="staff-primary">Apply dates</button>
      </form>
    </div>
    {busy && <p role="status">Loading report…</p>}
    {error && <p className="staff-alert error" role="alert">{error}</p>}
    {report && <>
      {exportLink && <a className="staff-secondary reports-export" href={exportLink} download>Download CSV</a>}
      {allOutlets && name !== 'overview' && <>
        <h3>By outlet</h3>
        <GroupOverview outlets={report.outlets || []} totals={report.totals} columns={GROUP_COLUMNS[name]} title="Report by outlet" />
      </>}
      {allOutlets && name === 'overview' ? <GroupOverview outlets={report.outlets || []} totals={report.totals} />
        : name === 'tax' && report.tax_totals ? <TaxReport rows={report.rows} documents={report.documents || []}
        totals={report.tax_totals} net={report.totals} />
        : name === 'overview' ? <OverviewReport rows={report.rows} totals={report.totals} comparison={report.comparison || null} />
        : name === 'items' ? <ItemsReport rows={report.rows} totals={report.totals} />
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
