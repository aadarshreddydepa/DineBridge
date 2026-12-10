import { useState } from 'react'
import { rupees } from '../../money'

type Row = Record<string, number | string | null>
const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

const ITEM_COLUMNS = [
  ['billed_units', 'Billed'], ['complimentary_units', 'Complimentary'], ['net_paise', 'Net value'],
  ['credited_units', 'Credited'], ['credited_net_paise', 'Credited value'],
  ['served_units', 'Served'], ['cancelled_units', 'Cancelled'],
]
const show = (field: string, value: number) => field.endsWith('_paise') ? rupees(value) : value.toLocaleString('en-IN')

export function ItemsReport({ rows, totals }: { rows: Row[]; totals: Record<string, number> }) {
  const [sort, setSort] = useState('billed_units')
  const [filter, setFilter] = useState('')
  const visible = rows.filter(row => [row.item_name, row.variant_name, row.category].some(
    value => String(value).toLocaleLowerCase().includes(filter.trim().toLocaleLowerCase()),
  )).sort((one, two) => Number(two[sort]) - Number(one[sort]))
  if (!rows.length) return <p className="staff-muted">No items in this period.</p>

  return <>
    <div className="reports-item-controls staff-form">
      <label>Find an item<input type="search" value={filter} onChange={event => setFilter(event.target.value)} /></label>
      <label>Sort by<select value={sort} onChange={event => setSort(event.target.value)}>
        <option value="billed_units">Billed quantity</option><option value="net_paise">Net value</option>
        <option value="served_units">Served quantity</option>
      </select></label>
    </div>
    {visible.length === 0 ? <p role="status">No items match your search.</p> : <div className="reports-table" tabIndex={0} role="region" aria-label="Item breakdown">
      <table>
        <thead><tr><th scope="col">Item and portion</th><th scope="col">Category</th>{ITEM_COLUMNS.map(([key, label]) =>
          <th key={key} scope="col">{label}</th>)}</tr></thead>
        <tbody>{visible.map(row => <tr key={row.offering_id}>
          <th scope="row">{row.item_name} · {row.variant_name}</th><td>{row.category}</td>
          {ITEM_COLUMNS.map(([key]) => <td key={key}>{show(key, Number(row[key]))}</td>)}
        </tr>)}</tbody>
        <tfoot><tr><th scope="row">Outlet total</th><td />{ITEM_COLUMNS.map(([key]) => <td key={key}>{show(key, totals[key])}</td>)}</tr></tfoot>
      </table>
    </div>}
  </>
}

const hourLabel = (hour: number) => `${String(hour).padStart(2, '0')}:00`
const average = (row: Row) => Number(row.orders) / Number(row.business_days)
const showAverage = (value: number) => value.toLocaleString('en-IN', { maximumFractionDigits: 1 })

export function HoursReport({ rows, totals }: { rows: Row[]; totals: Record<string, number> }) {
  const hours = Array.from({ length: 24 }, (_, hour) => hour)
  const bySlot = new Map(rows.map(row => [`${row.weekday}:${row.hour}`, row]))
  const peak = rows.reduce<Row | undefined>((busiest, row) => !busiest || average(row) > average(busiest) ? row : busiest, undefined)
  const busiest = peak ? average(peak) : 0

  return <>
    <div className="reports-totals">
      <div><span>Orders</span><strong>{totals.orders.toLocaleString('en-IN')}</strong></div>
      <div><span>Busiest hour</span><strong>{peak && busiest > 0 ? `${WEEKDAYS[Number(peak.weekday) - 1]} ${hourLabel(Number(peak.hour))}` : '—'}</strong></div>
      <div><span>Units ordered</span><strong>{totals.ordered_units.toLocaleString('en-IN')}</strong></div>
    </div>
    {totals.orders > 0 ? <>
      <p className="staff-muted">Average orders per hour, grouped by the outlet’s business day. Hours use local time.</p>
      <div className="reports-table reports-hours" tabIndex={0} role="region" aria-label="Rush hours">
        <table>
          <thead><tr><th scope="col">Business day</th>{hours.map(hour => <th key={hour} scope="col">{hourLabel(hour)}</th>)}</tr></thead>
          <tbody>{WEEKDAYS.map((day, index) => <tr key={day}>
            <th scope="row">{day}</th>
            {hours.map(hour => {
              const row = bySlot.get(`${index + 1}:${hour}`)
              const count = row ? average(row) : 0
              return <td key={hour} data-intensity={count ? Math.ceil(4 * count / busiest) : 0}>{row ? showAverage(count) : '—'}</td>
            })}
          </tr>)}</tbody>
        </table>
      </div>
    </> : <p className="staff-muted">No orders in this period.</p>}
  </>
}

const OVERVIEW_COLUMNS = [
  ['net_sales_paise', 'Sales before tax'], ['billed_paise', 'Billed'], ['collected_paise', 'Collected'],
  ['outstanding_paise', 'Outstanding'], ['orders', 'Orders'], ['ordered_units', 'Units ordered'],
  ['bills', 'Bills'], ['tips_paise', 'Tips'],
]

export function OverviewReport({ rows, totals, comparison }: {
  rows: Row[]; totals: Record<string, number>; comparison: Record<string, number> | null
}) {
  if (!rows.length) return <p className="staff-muted">No activity in this period.</p>
  const count = totals.bills - totals.credit_notes
  const averageBill = count > 0 ? Math.round(totals.net_sales_paise / count) : null
  return <>
    <div className="reports-totals" aria-label="Outlet overview">
      {OVERVIEW_COLUMNS.map(([key, label]) => {
        const change = comparison && totals[key] - comparison[key]
        return <div key={key}><span>{label}</span><strong>{show(key, totals[key])}</strong>
          {change != null && <small>{change > 0 ? '+' : change < 0 ? '−' : ''}{show(key, Math.abs(change))} vs prior period</small>}
        </div>
      })}
      <div><span>Average bill before tax</span><strong>{averageBill == null ? '—' : rupees(averageBill)}</strong></div>
    </div>
    <h3>Daily activity</h3>
    <div className="reports-table" tabIndex={0} role="region" aria-label="Daily activity">
      <table>
        <thead><tr><th scope="col">Business date</th>{OVERVIEW_COLUMNS.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
        <tbody>{rows.map(row => <tr key={row.day}><th scope="row">{row.day}</th>
          {OVERVIEW_COLUMNS.map(([key]) => <td key={key}>{show(key, Number(row[key]))}</td>)}</tr>)}</tbody>
      </table>
    </div>
  </>
}

export function GroupOverview({ outlets, totals, columns = OVERVIEW_COLUMNS, title = 'All outlets overview' }: {
  outlets: Row[]; totals: Record<string, number>; columns?: string[][]; title?: string
}) {
  if (!outlets.length) return <p className="staff-muted">No outlets in this restaurant group.</p>
  return <div className="reports-table" tabIndex={0} role="region" aria-label={title}>
    <table>
      <thead><tr><th scope="col">Outlet</th>{columns.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
      <tbody>{outlets.map(outlet => <tr key={outlet.outlet_id}>
        <th scope="row">{outlet.outlet_name}</th>
        {columns.map(([key]) => <td key={key}>{show(key, Number(outlet[key]))}</td>)}
      </tr>)}</tbody>
      <tfoot><tr><th scope="row">All outlets</th>{columns.map(([key]) => <td key={key}>{show(key, totals[key])}</td>)}</tr></tfoot>
    </table>
  </div>
}
