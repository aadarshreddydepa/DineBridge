import { useEffect, useState } from 'react'
import { api } from '@dinebridge/api-client'
import { rupees } from '@dinebridge/ui/money'
import { Bars, Donut, sumBy } from './charts'
import { hourLabel, number, WEEKDAYS, type ReportRow } from './format'
import { AverageBill, byWeekday, dishName, methodName } from './ReportCharts'

type Insights = { items: ReportRow[]; payments: ReportRow[]; hours: ReportRow[] }

// The few facts worth acting on, in words.
function standouts({ items, hours }: Insights, days: number) {
  const facts: { label: string; value: string; detail: string }[] = []
  const average = (row: ReportRow) => Number(row.orders) / Number(row.business_days)
  const busiest = hours.reduce<ReportRow | null>((top, row) => average(row) > (top ? average(top) : 0) ? row : top, null)
  if (busiest) facts.push({ label: 'Busiest hour', value: `${days > 1 ? WEEKDAYS[Number(busiest.weekday) - 1].slice(0, 3) + ' ' : ''}${hourLabel(Number(busiest.hour))}`,
    detail: `${number(average(busiest))} ${average(busiest) === 1 ? 'order' : 'orders'}${days > 7 ? ' on average' : ''}` })
  const weekdays = byWeekday(hours, 'net_sales_paise').sort((a, b) => a.value - b.value)
  const [quietest, best] = [weekdays[0], weekdays[weekdays.length - 1]]
  if (days >= 14 && best.value > 0) facts.push({ label: 'Quietest day', value: quietest.label,
    detail: `${rupees(Math.round(quietest.value))} on average, ${Math.round((1 - quietest.value / best.value) * 100)}% below ${best.label}` })
  const sales = items.reduce((sum, row) => sum + Number(row.net_paise), 0)
  const top = [...items].sort((a, b) => Number(b.billed_units) - Number(a.billed_units))[0]
  if (top && Number(top.billed_units) > 0) facts.push({ label: 'Best seller', value: dishName(top),
    detail: `${number(Number(top.billed_units))} sold${sales > 0 ? `, ${Math.round(Number(top.net_paise) / sales * 100)}% of menu sales` : ''}` })
  const unsold = items.filter(row => Number(row.billed_units) === 0).length
  if (days >= 7 && unsold > 0) facts.push({ label: 'Not sold', value: `${unsold} ${unsold === 1 ? 'dish' : 'dishes'}`,
    detail: 'Check the photo and price, or take them off the menu' })
  return facts
}

// The graphs an owner looks at first, gathered from the reports that hold the detail.
export default function OverviewInsights({ root, query, rows, days, allOutlets }: {
  root: string; query: string; rows: ReportRow[]; days: number; allOutlets: boolean
}) {
  const [found, setFound] = useState<Insights | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let mounted = true
    const read = (name: string) => api.get<{ rows: ReportRow[] }>(`${root}/${name}?${query}`).then(report => report.rows)
    Promise.all([read('items'), read('payments'), allOutlets ? [] : read('hours')])
      .then(([items, payments, hours]) => { if (mounted) setFound({ items, payments, hours }) })
      .catch(() => { if (mounted) setFailed(true) })
    return () => { mounted = false }
  }, [root, query, allOutlets])

  if (failed) return <p className="staff-muted">The dish, payment and weekday graphs did not load. Refresh the report to try again.</p>
  if (!found) return <div className="report-loading" role="status">Loading more graphs…</div>
  const facts = standouts(found, days)
  const weekly = days >= 7
  return <>
    {facts.length > 0 && <section className="report-standouts" aria-label="What stands out">
      {facts.map(fact => <div key={fact.label}><span>{fact.label}</span><strong>{fact.value}</strong><small>{fact.detail}</small></div>)}
    </section>}
    <div className="report-charts">
      <Donut title="Sales by category" caption="Which part of the menu brings in the money, after menu discounts." data={sumBy(found.items, row => String(row.category), 'net_paise')} />
      <Donut title="How guests paid" caption="Payments received, before refunds." data={sumBy(found.payments.filter(row => row.kind === 'PAYMENT'), methodName, 'amount_paise')} />
      <Bars title="Best sellers" caption="Top eight dishes by menu value on issued bills." format={rupees} data={found.items.map(row => ({ label: dishName(row), value: Number(row.net_paise) }))} />
      {!allOutlets && (weekly
        ? <Bars title="Sales by weekday" caption="Average for one day, before tax." format={rupees} ordered data={byWeekday(found.hours, 'net_sales_paise')} />
        : <Bars title="Orders by hour" caption="Hours with at least one order." ordered
          data={sumBy(found.hours, row => hourLabel(Number(row.hour)), 'orders').filter(point => point.value > 0).sort((a, b) => a.label.localeCompare(b.label))} />)}
      <AverageBill rows={rows} labelField="day" sales="issued_taxable_paise" />
    </div>
  </>
}
