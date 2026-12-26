import { rupees } from '@dinebridge/ui/money'
import { Bars, COLORS, Donut, Trend } from './charts'
import { dateLabel, show, type ReportRow } from './format'

type Totals = Record<string, number>
export type GuestFacts = {
  orders_per_visit: ({ size: number } & Totals)[]
  pairs: { first_item: string; second_item: string; visits: number }[]
  later_items: { item_name: string; units: number }[]
}
const COLUMNS = [['visits', 'Closed visits'], ['reordered_visits', 'Ordered again'], ['orders', 'Orders'], ['bills', 'Bills'], ['sales_paise', 'Bills before tax']]
const share = (part: number, whole: number) => whole ? part / whole * 100 : 0

// What tables do during a visit: whether they order again, and what that adds to the bill.
export default function GuestReport({ rows, totals, orders_per_visit: sizes, pairs, later_items: later }: { rows: ReportRow[]; totals: Totals } & GuestFacts) {
  if (!rows.length) return <p className="staff-muted">No closed visits with an order in this period.</p>
  const spend = (group: typeof sizes) => {
    const bills = group.reduce((sum, size) => sum + size.bills, 0)
    return bills ? group.reduce((sum, size) => sum + size.sales_paise, 0) / bills : null
  }
  const once = spend(sizes.filter(entry => entry.size === 1)), more = spend(sizes.filter(entry => entry.size > 1))
  const name = (orders: number) => orders === 1 ? '1 order' : orders === 4 ? '4 or more orders' : `${orders} orders`
  const money = (value: number | null) => value == null ? '—' : rupees(Math.round(value))
  return <>
    <div className="reports-totals">
      <div><span>Closed visits</span><strong>{totals.visits.toLocaleString('en-IN')}</strong></div>
      <div><span>Ordered again</span><strong>{Math.round(share(totals.reordered_visits, totals.visits))}%</strong><small>{totals.reordered_visits.toLocaleString('en-IN')} visits with a second order</small></div>
      <div><span>Average bill, one order</span><strong>{money(once)}</strong><small>Before tax</small></div>
      <div><span>Average bill, two or more</span><strong>{money(more)}</strong>
        <small>{once != null && more != null ? `${rupees(Math.abs(Math.round(more - once)))} ${more >= once ? 'more' : 'less'} per visit` : 'Before tax'}</small></div>
    </div>
    <div className="report-charts">
      <Donut title="Orders per visit" caption="How many times a table ordered before it paid." ordered format={value => value.toLocaleString('en-IN')}
        data={sizes.map(size => ({ label: name(size.size), value: size.visits }))} />
      <Bars title="Average bill by number of orders" caption="Before tax. This is what a second order is worth to you." format={rupees} ordered
        data={sizes.filter(size => size.bills).map(size => ({ label: name(size.size), value: Math.round(size.sales_paise / size.bills) }))} />
      <Bars title="Ordered together" caption="Visits that had both dishes. Good pairs for a combo, or for the team to suggest."
        data={pairs.map(pair => ({ label: `${pair.first_item} with ${pair.second_item}`, value: pair.visits }))} />
      <Bars title="Added in a later order" caption="What tables ask for after their first order. Offer these before the plates are cleared."
        data={later.map(item => ({ label: item.item_name, value: item.units }))} />
      {rows.length > 1 && <Trend title="Tables that ordered again" caption="Share of the day’s visits with a second order, in percent." money={false} labelField="day"
        rows={rows.map(row => ({ day: row.day, share: share(Number(row.reordered_visits), Number(row.visits)) }))}
        series={[{ field: 'share', label: 'Ordered again, %', color: COLORS[0] }]} />}
    </div>
    <h3>By day</h3>
    <div className="reports-table" tabIndex={0} role="region" aria-label="Guest visits by day">
      <table>
        <thead><tr><th scope="col">Business date</th>{COLUMNS.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
        <tbody>{rows.map(row => <tr key={row.day}><th scope="row">{dateLabel(row.day, 'weekday')}</th>
          {COLUMNS.map(([key]) => <td key={key}>{show(key, Number(row[key]))}</td>)}</tr>)}</tbody>
        <tfoot><tr><th scope="row">Total</th>{COLUMNS.map(([key]) => <td key={key}>{show(key, totals[key])}</td>)}</tr></tfoot>
      </table>
    </div>
    <p className="staff-muted">Guests are not identified, so this report cannot say who has been here before.</p>
  </>
}
