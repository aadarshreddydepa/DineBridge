import { rupees } from '@dinebridge/ui/money'
import { METHOD_LABEL } from '@dinebridge/types/billing'
import type { ReportName } from '@dinebridge/workspace/reports/modules'
import { Bars, COLORS, Donut, sumBy, Trend } from './charts'
import { ADJUSTMENT_NAMES, DURATION_NAMES } from './DetailedReport'
import { hourLabel, number, WEEKDAYS, type ReportRow } from './format'
import { ITEM_METRICS, type ItemMetric } from './itemMetrics'

const minutes = (value: number) => `${number(value)} min`
export const methodName = (row: ReportRow) => METHOD_LABEL[String(row.method) as keyof typeof METHOD_LABEL] || String(row.method)

// The same weekday can fall more often than another in a range, so weekdays are compared by their average.
export function byWeekday(rows: ReportRow[], field: string) {
  return WEEKDAYS.flatMap((label, index) => {
    const slots = rows.filter(row => row.weekday === index + 1)
    return slots.length ? [{ label, value: slots.reduce((sum, row) => sum + Number(row[field]), 0) / Number(slots[0].business_days) }] : []
  })
}

// Bills before tax, and before credits, divided by their number.
export function AverageBill({ rows, labelField, sales }: { rows: ReportRow[]; labelField: string; sales: string }) {
  if (rows.length < 2) return null
  return <Trend title="Average bill" caption="Before tax and before credits. It rises when tables add a starter, a drink or a second order."
    rows={rows.map(row => ({ [labelField]: row[labelField], average: Number(row.bills) > 0 ? Number(row[sales]) / Number(row.bills) : null }))}
    labelField={labelField} series={[{ field: 'average', label: 'Average bill', color: COLORS[2] }]} />
}

// Each day beside an earlier one. From a week up it is the same weekday, so a Saturday meets a Saturday.
function withPrevious(rows: ReportRow[], previous: ReportRow[], days: number) {
  const sales = new Map([...previous, ...rows].map(row => [row.day, row.net_sales_paise]))
  return rows.map(row => {
    const before = new Date(`${row.day}T00:00:00Z`)
    before.setUTCDate(before.getUTCDate() - days)
    return { ...row, previous_paise: sales.get(before.toISOString().slice(0, 10)) ?? null }
  })
}

export default function ReportCharts({ name, rows, outlets, taxTotals, adjustmentTotals, previous = [], days = 1, itemMetric = 'billed_units' }: {
  itemMetric?: ItemMetric
  name: ReportName; rows: ReportRow[]; outlets?: ReportRow[]; previous?: ReportRow[]; days?: number
  taxTotals?: Record<string, Record<string, number>>
  adjustmentTotals?: Record<string, Record<string, number>>
}) {
  let charts
  if (name === 'overview' && outlets) {
    charts = <>
      <Bars title="Sales by outlet" caption="Up to eight outlets ranked by absolute sales before tax, including credits." data={outlets.map(row => ({ label: String(row.outlet_name), value: Number(row.net_sales_paise) }))} format={rupees} />
      <Bars title="Orders by outlet" caption="Up to eight outlets ranked by orders for the selected business dates." data={outlets.map(row => ({ label: String(row.outlet_name), value: Number(row.orders) }))} />
    </>
  } else if (name === 'overview' || name === 'sales') {
    const compared = previous.length > 0
    const weeks = Math.floor(days / 7)
    const earlier = weeks > 1 ? `${weeks} weeks before` : weeks ? 'a week before' : days > 1 ? `${days} days before` : 'the day before'
    charts = <>
      <Trend key={name} title="Sales and collections over time" caption={compared
        ? `Sales before tax and money collected, each on its own date. The dashed line is sales ${earlier}.`
        : 'Sales before tax and money collected, each on its own date.'}
        rows={compared ? withPrevious(rows, previous, weeks * 7 || days) : rows} labelField={name === 'overview' ? 'day' : 'period'} series={[
          { field: 'net_sales_paise', label: 'Sales before tax', color: COLORS[0] },
          { field: 'collected_paise', label: 'Collected', color: COLORS[1] },
          ...(compared ? [{ field: 'previous_paise', label: `Sales ${earlier}`, color: 'var(--chart-rest)', dashed: true }] : []),
        ]} />
      {name === 'sales' && <>
        <AverageBill rows={rows} labelField="period" sales="taxable_paise" />
        <Bars wide title="Discounts and credits" caption="What came off the menu price in this period." format={rupees} data={[
          ['complimentary_paise', 'Complimentary dishes'], ['line_discount_paise', 'Item discounts'],
          ['bill_discount_paise', 'Bill discounts'], ['credited_taxable_paise', 'Credit notes before tax'],
        ].map(([field, label]) => ({ label, value: rows.reduce((sum, row) => sum + Number(row[field] || 0), 0) }))} />
      </>}
    </>
  } else if (name === 'payments') {
    charts = <>
      <Donut title="Gross receipts by payment method" caption="Recorded positive payments before refunds and reversals. Net collections remain in the totals."
        data={sumBy(rows.filter(row => row.kind === 'PAYMENT'), methodName, 'amount_paise')} />
      <Bars title="Refunds and reversals by method" caption="Absolute amounts returned or reversed during this period." format={rupees}
        data={sumBy(rows.filter(row => row.kind === 'REFUND' || row.kind === 'REVERSAL'), methodName, 'amount_paise').map(point => ({ ...point, value: Math.abs(point.value) }))} />
    </>
  } else if (name === 'tax') {
    const bills = taxTotals?.BILL
    charts = <>
      <Donut title="Tax components on issued bills" caption="Tax charged on bills in this period. Credit note offsets are listed in the tax report."
        data={['cgst_paise', 'sgst_paise', 'utgst_paise'].map(field => ({ label: field.replace('_paise', '').toUpperCase(), value: bills?.[field] || 0 }))} />
      <Bars title="Tax charged by rate" caption="Issued bill tax grouped by GST rate." format={rupees}
        data={sumBy(rows.filter(row => row.kind === 'BILL' && row.registration_type === 'REGULAR'), row => `${Number(row.rate_bp) / 100}% GST`, 'tax_paise')} />
    </>
  } else if (name === 'items') {
    const metric = ITEM_METRICS[itemMetric]
    const format = metric.money ? rupees : number
    charts = <>
      <Bars title={metric.title} caption={`Top eight dishes. ${metric.caption}`} format={format}
        data={rows.map(row => ({ label: dishName(row), value: Number(row[itemMetric]) }))} />
      <Donut title={metric.category} caption={metric.caption} format={format}
        data={sumBy(rows, row => String(row.category), itemMetric)} />
    </>
  } else if (name === 'hours') {
    const hours = sumBy(rows, row => hourLabel(Number(row.hour)), 'orders').sort((a, b) => a.label.localeCompare(b.label))
    const open = hours.slice(hours.findIndex(hour => hour.value > 0), hours.length - [...hours].reverse().findIndex(hour => hour.value > 0))
    charts = <>
      <Trend title="Hourly order volume" caption="Total orders by local hour across the selected business dates."
        rows={open.map(point => ({ hour: point.label, orders: point.value }))} labelField="hour" money={false} columns
        series={[{ field: 'orders', label: 'Orders', color: COLORS[0] }]} />
      {new Set(rows.map(row => row.weekday)).size > 1 && <>
        <Bars title="Sales by weekday" caption="Average for one day, before tax. The shortest bar is the best day for an offer." format={rupees} ordered data={byWeekday(rows, 'net_sales_paise')} />
        <Bars title="Orders by weekday" caption="Average for one day. Use it to plan how many people are on shift." ordered data={byWeekday(rows, 'orders')} />
      </>}
    </>
  } else if (name === 'service') {
    const days = [...new Set(rows.map(row => row.day).filter(Boolean))]
    const daily = (day: ReportRow[string], kind: string) => {
      const seconds = rows.find(row => row.day === day && row.kind === kind)?.average_seconds
      return seconds == null ? null : Number(seconds) / 60
    }
    charts = <>
      <Bars wide title="Average service timings" caption="Completed samples in minutes, using the report’s timing exclusions." format={minutes}
        data={rows.filter(row => !row.day && row.average_seconds != null).map(row => ({
          label: DURATION_NAMES[String(row.kind)] || String(row.kind), value: Number(row.average_seconds) / 60,
        }))} />
      {days.length > 1 && <Trend title="Minutes from kitchen to table" caption="Average cooking time, and how long finished dishes waited to be carried out." money={false}
        rows={days.map(day => ({ day, prep: daily(day, 'PREPARATION'), pass: daily(day, 'PASS_WAIT') }))} labelField="day" series={[
          { field: 'prep', label: 'Preparation', color: COLORS[0] }, { field: 'pass', label: 'Pass wait', color: COLORS[1] },
        ]} />}
    </>
  } else if (name === 'tables') {
    charts = <>
      <Bars title="Sales before tax by table" caption="Top eight tables by absolute sales value, including credits." format={rupees}
        data={rows.map(row => ({ label: String(row.table_label), value: Number(row.sales_paise) }))} />
      <Bars title="Closed visits by table" caption="Top eight tables by completed visits."
        data={rows.map(row => ({ label: String(row.table_label), value: Number(row.visits) }))} />
    </>
  } else if (name === 'staff') {
    charts = <>
      <Bars title="Units served by staff" caption="Top eight team members by recorded served units."
        data={rows.map(row => ({ label: String(row.staff_name), value: Number(row.served_units) }))} />
      <Bars title="Net attributed tips by staff" caption="Recorded tip shares, including reversals." format={rupees}
        data={rows.map(row => ({ label: String(row.staff_name), value: Number(row.tips_paise) }))} />
    </>
  } else {
    const entries = Object.entries(adjustmentTotals || {})
    charts = <>
      <Bars title="Adjustment values by type" caption="Values recorded for each type. Categories can refer to the same bill." format={rupees}
        data={entries.map(([kind, values]) => ({ label: ADJUSTMENT_NAMES[kind] || kind, value: values.amount_paise || 0 }))} />
      <Bars title="Adjustment entries by type" caption="Counts of discounts, complimentary items and cancellations."
        data={entries.map(([kind, values]) => ({ label: ADJUSTMENT_NAMES[kind] || kind, value: values.entries || 0 }))} />
    </>
  }
  return <div className="report-charts">{charts}</div>
}

export const dishName = (row: ReportRow) => row.variant_name && row.variant_name !== 'Regular' ? `${row.item_name}, ${row.variant_name}` : String(row.item_name)
