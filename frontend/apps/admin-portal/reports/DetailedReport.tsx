import { rupees } from '@dinebridge/ui/money'
import { dateLabel, type ReportRow } from './format'

type Totals = Record<string, number | null>
type Column = readonly [field: string, label: string]
export const DETAILED_TABS = [
  ['service', 'Kitchen and service'], ['tables', 'Tables'], ['staff', 'Staff'],
  ['adjustments', 'Discounts and cancellations'],
] as const
export type DetailedName = typeof DETAILED_TABS[number][0]

export function isDetailed(name: string): name is DetailedName {
  return DETAILED_TABS.some(([key]) => key === name)
}

export const DURATION_NAMES: Record<string, string> = {
  KITCHEN_WAIT: 'Kitchen wait', PREPARATION: 'Preparation', PASS_WAIT: 'Pass wait', ORDER_TO_TABLE: 'Order to table',
  CALL_RESPONSE: 'Waiter response', CALL_RESOLUTION: 'Waiter call resolution', TABLE_ACCEPTANCE: 'Table acceptance',
  VISIT_DURATION: 'Visit duration',
}
export const ADJUSTMENT_NAMES: Record<string, string> = {
  BILL_DISCOUNT: 'Bill discount', LINE_DISCOUNT: 'Item discount', COMPLIMENTARY: 'Complimentary',
  BILL_CANCELLED: 'Cancelled bill', CREDIT_NOTE: 'Credit note', ITEM_CANCELLED: 'Cancelled item',
}
const TABLE_COLUMNS = [
  ['table_label', 'Table'], ['visits', 'Closed visits'], ['rejected_visits', 'Rejected visits'],
  ['paid_visits', 'Paid visits'], ['turns_per_day', 'Paid turns per day'],
  ['average_visit_seconds', 'Average visit'], ['sales_paise', 'Sales before tax'],
  ['bills', 'Bills'], ['average_bill_paise', 'Average bill'],
] as const
const STAFF_COLUMNS = [
  ['staff_name', 'Staff member'], ['role', 'Role'], ['prepared_units', 'Units prepared'], ['served_units', 'Units served'],
  ['average_pass_seconds', 'Average pass wait'], ['answered_calls', 'Calls answered'], ['average_call_seconds', 'Average response'],
  ['cancelled_units', 'Units cancelled'], ['discounts', 'Discounts granted'], ['discounts_paise', 'Discount value'],
  ['voided_bills', 'Bills cancelled'], ['tip_shares', 'Tip shares'], ['tips_paise', 'Net attributed tips'],
] as const
const DURATION_COLUMNS = [
  ['kind', 'Measure'], ['samples', 'Samples'], ['average_seconds', 'Average'], ['median', 'Median'],
  ['p90', '90th percentile'], ['maximum_seconds', 'Maximum'],
] as const
const ADJUSTMENT_TOTAL_COLUMNS = [
  ['kind', 'Type'], ['entries', 'Entries'], ['units', 'Units'], ['amount_paise', 'Value'],
] as const
const ADJUSTMENT_COLUMNS = [
  ['kind', 'Type'], ['day', 'Business date'], ['document_number', 'Document'], ['item', 'Item and portion'],
  ['reason', 'Reason'], ['granted_by', 'Staff member'], ...ADJUSTMENT_TOTAL_COLUMNS.slice(1),
] as const

function format(field: string, value: ReportRow[string] | undefined): string {
  if (value == null || value === '') return '—'
  if (typeof value === 'string') return field === 'day' ? dateLabel(value, 'weekday') : value
  if (field.endsWith('_paise')) return rupees(value)
  if (field.endsWith('_seconds')) return value >= 60 ? `${Math.floor(value / 60)}m ${value % 60}s` : `${value}s`
  return value.toLocaleString('en-IN')
}

function ReportTable({ name, columns: [first, ...columns], rows, totals }: {
  name: string; columns: readonly Column[]; rows: ReportRow[]; totals?: Totals
}) {
  return <div className="reports-table reports-detail-table" tabIndex={0} role="region" aria-label={name}>
    <table>
      <thead><tr><th scope="col">{first[1]}</th>{columns.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
      <tbody>{rows.map((row, index) => <tr key={String(row.table_id ?? row.actor_id ?? `${row.kind ?? row.day}:${index}`)}>
        <th scope="row">{format(first[0], row[first[0]])}</th>
        {columns.map(([key]) => <td key={key} data-field={key}>{format(key, row[key])}</td>)}
      </tr>)}</tbody>
      {totals && <tfoot><tr><th scope="row">Outlet total</th>
        {columns.map(([key]) => <td key={key}>{format(key, totals[key])}</td>)}</tr></tfoot>}
    </table>
  </div>
}

function ServiceReport({ rows, totals }: { rows: ReportRow[]; totals: Totals }) {
  const durations = rows.filter(row => !row.day).map(row => ({ ...row, kind: DURATION_NAMES[String(row.kind)] }))
  const days = new Map<string, ReportRow>()
  for (const row of rows) {
    if (!row.day) continue
    const day = String(row.day)
    const existing = days.get(day) || { day }
    existing[row.kind === 'PREPARATION' ? 'prep_seconds' : 'pass_seconds'] = row.average_seconds
    days.set(day, existing)
  }
  const calls = totals.calls || 0
  const percent = (key: string) => calls ? `${Math.round((totals[key] || 0) * 100 / calls)}%` : '—'
  return <div className="reports-detail">
    <h3>Waiter calls</h3>
    <div className="reports-totals">
      <div><span>Calls received</span><strong>{calls.toLocaleString('en-IN')}</strong></div>
      <div><span>Calls answered</span><strong>{(totals.answered || 0).toLocaleString('en-IN')}</strong></div>
      <div><span>Answered within 60s</span><strong>{percent('within_60_seconds')}</strong></div>
      <div><span>Answered within 120s</span><strong>{percent('within_120_seconds')}</strong></div>
    </div>
    {durations.length === 0 ? <p className="staff-muted">No completed timings in this period.</p> : <>
      <h3>Service timings</h3>
      <p className="staff-muted">Percentiles appear from 20 samples. Timings over four hours are excluded from averages.</p>
      <ReportTable name="Service timings" columns={DURATION_COLUMNS} rows={durations} />
    </>}
    {days.size > 0 && <>
      <h3>Kitchen and pass by day</h3>
      <ReportTable name="Kitchen and pass by day" columns={[
        ['day', 'Business date'], ['prep_seconds', 'Average preparation'], ['pass_seconds', 'Average pass wait'],
      ]} rows={[...days.values()]} />
    </>}
  </div>
}

export default function DetailedReport({ name, rows, totals, adjustmentTotals = {} }: {
  name: DetailedName; rows: ReportRow[]; totals: Totals; adjustmentTotals?: Record<string, Totals>
}) {
  if (name === 'service') return <ServiceReport rows={rows} totals={totals} />
  if (name === 'tables') {
    return rows.length > 0 ? <ReportTable name="Table performance" columns={TABLE_COLUMNS} rows={rows} totals={totals} />
      : <p className="staff-muted">No tables to report in this period.</p>
  }
  if (name === 'staff') {
    return rows.length > 0 ? <ReportTable name="Staff activity" columns={STAFF_COLUMNS} rows={rows} totals={totals} />
      : <p className="staff-muted">No staff activity in this period.</p>
  }
  if (!rows.length) return <p className="staff-muted">No discounts, credit notes or cancellations in this period.</p>
  const items = rows.map(row => ({ ...row, kind: ADJUSTMENT_NAMES[String(row.kind)],
    item: [row.item_name, row.variant_name].filter(Boolean).join(', ') }))
  const breakdown = Object.entries(adjustmentTotals).map(([key, values]) => ({ ...values, kind: ADJUSTMENT_NAMES[key] }))
  return <div className="reports-detail">
    <h3>Totals by type</h3>
    <ReportTable name="Adjustment totals" columns={ADJUSTMENT_TOTAL_COLUMNS} rows={breakdown} />
    <h3>Adjustment and cancellation details</h3>
    <ReportTable name="Adjustment and cancellation details" columns={ADJUSTMENT_COLUMNS} rows={items} />
  </div>
}
