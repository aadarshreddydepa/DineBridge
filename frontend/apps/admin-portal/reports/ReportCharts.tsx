import { useId, useState, type CSSProperties } from 'react'
import { rupees } from '@dinebridge/ui/money'
import { METHOD_LABEL } from '@dinebridge/types/billing'
import { ADJUSTMENT_NAMES, DURATION_NAMES, type ReportRow } from './DetailedReport'
import type { ReportName } from '@dinebridge/workspace/reports/modules'
import { ITEM_METRICS, type ItemMetric } from './itemMetrics'

type Point = { label: string; value: number }
type Series = { field: string; label: string; color: string }
const COLORS = ['var(--series)', '#47b6cc', 'var(--comparison)', '#609de6', '#dd5872', '#ae80ee']
const number = (value: number) => value.toLocaleString('en-IN', { maximumFractionDigits: 1 })
const money = (value: number) => rupees(value)
const amount = (row: ReportRow, field: string) => row[field] == null ? null : Number(row[field])
const sumBy = (rows: ReportRow[], label: (row: ReportRow) => string, field: string): Point[] => {
  const groups = new Map<string, number>()
  for (const row of rows) {
    const value = amount(row, field)
    if (value != null && Number.isFinite(value)) groups.set(label(row), (groups.get(label(row)) || 0) + value)
  }
  return [...groups].map(([label, value]) => ({ label, value }))
}

function Bar({ value, low, span }: { value: number; low: number; span: number }) {
  return <span className="report-bar-track" aria-hidden="true">
    <span className="report-bar-zero" style={{ left: `${-low / span * 100}%` }} />
    <span className={value < 0 ? 'report-bar-fill negative' : 'report-bar-fill'}
      style={{ left: `${(Math.min(0, value) - low) / span * 100}%`, width: `${Math.abs(value) / span * 100}%` }} />
  </span>
}

function Bars({ title, caption, data, format = number }: {
  title: string; caption: string; data: Point[]; format?: (value: number) => string
}) {
  const points = data.filter(point => Number.isFinite(point.value)).sort((a, b) => Math.abs(b.value) - Math.abs(a.value)).slice(0, 8)
  const low = Math.min(0, ...points.map(point => point.value))
  const high = Math.max(0, ...points.map(point => point.value))
  const span = high - low || 1
  return <section className="report-chart" aria-label={title}>
    <h3>{title}</h3><p>{caption}</p>
    {points.some(point => point.value !== 0) ? <ol className="report-bars">
      {points.map((point, index) => <li key={point.label + index}>
        <div><span>{point.label}</span><strong>{format(point.value)}</strong></div>
        <Bar value={point.value} low={low} span={span} />
      </li>)}
    </ol> : <p className="report-chart-empty">No non-zero values for this metric in the selected period.</p>}
  </section>
}

function Donut({ title, caption, data, format = money }: {
  title: string; caption: string; data: Point[]; format?: (value: number) => string
}) {
  const positive = data.filter(point => Number.isFinite(point.value) && point.value > 0).sort((a, b) => b.value - a.value)
  const points = positive.length <= 6 ? positive : [
    ...positive.slice(0, 5), { label: 'Other categories', value: positive.slice(5).reduce((sum, point) => sum + point.value, 0) },
  ]
  const total = points.reduce((sum, point) => sum + point.value, 0)
  let end = 0
  const gradient = points.map((point, index) => {
    const start = end
    end += point.value / total * 100
    return `${COLORS[index % COLORS.length]} ${start}% ${end}%`
  }).join(', ')
  return <section className="report-chart" aria-label={title}>
    <h3>{title}</h3><p>{caption}</p>
    {total > 0 ? <div className="report-donut-layout">
      <div className="report-donut" role="img" aria-label={`${title}. Total ${format(total)}. Category amounts and percentages are listed alongside.`}
        style={{ background: `conic-gradient(${gradient})` }}>
        <div><span>Total</span><strong>{format(total)}</strong></div>
      </div>
      <ol className="report-chart-legend">{points.map((point, index) => <li key={point.label}
        style={{ '--chart-color': COLORS[index % COLORS.length] } as CSSProperties}>
        <span className="report-chart-dot" aria-hidden="true" />
        <span>{point.label}<small>{format(point.value)}</small></span>
        <strong>{(point.value / total * 100).toFixed(1)}%</strong>
      </li>)}</ol>
    </div> : <p className="report-chart-empty">No positive values to show as a share for this period.</p>}
  </section>
}

function Trend({ title, caption, rows, labelField, series, format = money, columns = false }: {
  title: string; caption: string; rows: ReportRow[]; labelField: string; series: Series[]
  format?: (value: number) => string; columns?: boolean
}) {
  const id = useId()
  const [view, setView] = useState<'Trend' | 'Bars' | 'Data'>(columns ? 'Bars' : 'Trend')
  const [position, setPosition] = useState<number | null>(null)
  const points = rows.filter(row => row[labelField] != null).filter(row =>
    series.some(line => amount(row, line.field) != null && Number.isFinite(amount(row, line.field))),
  )
  const selected = Math.min(position ?? points.length - 1, points.length - 1)
  const values = points.flatMap(row => series.map(line => amount(row, line.field)).filter((value): value is number => value != null && Number.isFinite(value)))
  const low = Math.min(0, ...values)
  const high = Math.max(0, ...values)
  const span = high - low || 1
  const x = (index: number) => 90 + (points.length === 1 ? 300 : index / (points.length - 1) * 600)
  const y = (value: number) => 190 - (value - low) / span * 155
  const groupWidth = Math.min(58, 520 / Math.max(points.length, 1))
  const barWidth = groupWidth / series.length
  const row = points[selected]
  return <section className="report-chart report-trend" aria-label={title}>
    <h3>{title}</h3><p>{caption}</p>
    {points.length && values.some(value => value !== 0) ? <>
      {points.length > 1 && <div className="chart-switch" role="group" aria-label={title + ' view'}>
        {(['Trend', 'Bars', 'Data'] as const).map(mode => <button type="button" key={mode}
          aria-pressed={mode === view} onClick={() => setView(mode)}>{mode}</button>)}
      </div>}
      {view === 'Data' && points.length > 1 ? <div className="chart-data" tabIndex={0}>
        <table aria-label={title + ' values'}>
          <thead><tr><th>{columns ? 'Hour' : 'Period'}</th>{series.map(line => <th key={line.field}>{line.label}</th>)}</tr></thead>
          <tbody>{points.map((point, index) => <tr key={index}><th scope="row">{String(point[labelField])}</th>
            {series.map(line => {
              const value = amount(point, line.field)
              return <td key={line.field}>{value != null && Number.isFinite(value) ? format(value) : '—'}</td>
            })}</tr>)}</tbody>
        </table>
      </div> : points.length > 1 ? <svg key={view} viewBox="0 0 730 230" role="img" aria-labelledby={id}>
        <title id={id}>{title}. Use the period selector for exact values. The detailed report follows.</title>
        {[0, 0.5, 1].map(tick => {
          const value = low + span * tick
          return <g key={tick}><line x1="90" x2="690" y1={y(value)} y2={y(value)} className="report-chart-grid" />
            <text x="78" y={y(value) + 4} textAnchor="end">{format(value)}</text></g>
        })}
        {series.map((line, seriesIndex) => <g key={line.field}>
          {view === 'Bars' ? points.map((point, index) => {
            const value = amount(point, line.field)
            if (value == null || !Number.isFinite(value)) return null
            return <rect key={index} x={x(index) - groupWidth / 2 + barWidth * seriesIndex + barWidth * .06} y={Math.min(y(value), y(0))}
              width={barWidth * .88} style={{ animationDelay: 320 * index / points.length + 'ms', transformOrigin: value < 0 ? 'top' : 'bottom' }} height={Math.abs(y(value) - y(0))}
              fill={line.color} rx="2"><title>{point[labelField]} · {line.label} · {format(value)}</title></rect>
          }) : <>
            <path pathLength="1" d={points.map((point, index) => {
              const value = amount(point, line.field)
              return value == null || !Number.isFinite(value) ? '' : `${index === 0 || amount(points[index - 1], line.field) == null ? 'M' : 'L'} ${x(index)} ${y(value)}`
            }).join(' ')} fill="none" stroke={line.color} strokeWidth="2.5" />
            {points.map((point, index) => {
              const value = amount(point, line.field)
              return value == null || !Number.isFinite(value) ? null : <circle key={index} cx={x(index)} cy={y(value)} r={index === selected ? 5 : 2} fill={line.color}>
                <title>{point[labelField]} · {line.label} · {format(value)}</title></circle>
            })}
          </>}
        </g>)}
        {points.map((point, index) => <rect key={index} className="chart-hit"
          x={x(index) - Math.min(35, 300 / (points.length - 1))} y="28"
          width={Math.min(70, 600 / (points.length - 1))} height="168" fill="transparent"
          onClick={() => setPosition(index)}>
          <title>{[String(point[labelField]), ...series.map(line => {
            const value = amount(point, line.field)
            return line.label + ': ' + (value != null && Number.isFinite(value) ? format(value) : '—')
          })].join(' · ')}</title>
        </rect>)}
        <line pointerEvents="none" x1={x(selected)} x2={x(selected)} y1="28" y2="196" className="report-chart-cursor" />
        <text x="90" y="218">{String(points[0][labelField])}</text>
        <text x="690" y="218" textAnchor="end">{String(points[points.length - 1][labelField])}</text>
      </svg> : null}
      <div className="report-trend-selection" hidden={view === 'Data' && points.length > 1}>
        <label htmlFor={`${id}-period`}>{points.length === 1 ? 'Period' : columns ? 'Select hour' : 'Select period'}<strong>{String(row[labelField])}</strong></label>
        {points.length > 1 && <input id={`${id}-period`} type="range" min="0" max={Math.max(0, points.length - 1)} value={selected}
          disabled={points.length <= 1} onChange={event => setPosition(Number(event.target.value))}
          aria-valuetext={String(row[labelField])} />}
        <ul className={points.length === 1 ? 'period-bars' : undefined}>{series.map(line => {
          const value = amount(row, line.field)
          const valid = value !== null && Number.isFinite(value)
          return <li key={line.field} style={{ '--chart-color': line.color } as CSSProperties}>
            <span className="report-chart-dot" aria-hidden="true" />{line.label}
            <strong>{valid ? format(value) : '—'}</strong>
            {points.length === 1 && valid && <Bar value={value} low={low} span={span} />}
          </li>
        })}</ul>
      </div>
    </> : <p className="report-chart-empty">No non-zero values to plot in the selected period.</p>}
  </section>
}

export default function ReportCharts({ name, rows, outlets, taxTotals, adjustmentTotals, itemMetric = 'billed_units' }: {
  itemMetric?: ItemMetric
  name: ReportName; rows: ReportRow[]; outlets?: ReportRow[]
  taxTotals?: Record<string, Record<string, number>>
  adjustmentTotals?: Record<string, Record<string, number>>
}) {
  let charts
  if (name === 'overview' && outlets) {
    charts = <>
      <Bars title="Sales by outlet" caption="Up to eight outlets ranked by absolute sales before tax, including credits." data={outlets.map(row => ({ label: String(row.outlet_name), value: Number(row.net_sales_paise) }))} format={money} />
      <Bars title="Orders by outlet" caption="Up to eight outlets ranked by orders for the selected business dates." data={outlets.map(row => ({ label: String(row.outlet_name), value: Number(row.orders) }))} />
    </>
  } else if (name === 'overview' || name === 'sales') {
    charts = <Trend key={name} title="Sales and collections over time" caption="Recorded business dates. Sales before tax and collections follow their own posting dates."
      rows={rows} labelField={name === 'overview' ? 'day' : 'period'} series={[
        { field: 'net_sales_paise', label: 'Sales before tax', color: COLORS[0] },
        { field: 'collected_paise', label: 'Collected', color: COLORS[2] },
      ]} />
  } else if (name === 'payments') {
    const label = (row: ReportRow) => METHOD_LABEL[String(row.method) as keyof typeof METHOD_LABEL] || String(row.method)
    charts = <>
      <Donut title="Gross receipts by payment method" caption="Recorded positive payments before refunds and reversals. Net collections remain in the totals."
        data={sumBy(rows.filter(row => row.kind === 'PAYMENT'), label, 'amount_paise')} />
      <Bars title="Refunds and reversals by method" caption="Absolute amounts returned or reversed during this period." format={money}
        data={sumBy(rows.filter(row => row.kind === 'REFUND' || row.kind === 'REVERSAL'), label, 'amount_paise').map(point => ({ ...point, value: Math.abs(point.value) }))} />
    </>
  } else if (name === 'tax') {
    const bills = taxTotals?.BILL
    charts = <>
      <Donut title="Tax components on issued bills" caption="Tax charged on bills in this period. Credit note offsets are listed in the tax report."
        data={['cgst_paise', 'sgst_paise', 'utgst_paise'].map(field => ({ label: field.replace('_paise', '').toUpperCase(), value: bills?.[field] || 0 }))} />
      <Bars title="Tax charged by rate" caption="Issued bill tax grouped by GST rate." format={money}
        data={sumBy(rows.filter(row => row.kind === 'BILL' && row.registration_type === 'REGULAR'), row => `${Number(row.rate_bp) / 100}% GST`, 'tax_paise')} />
    </>
  } else if (name === 'items') {
    const metric = ITEM_METRICS[itemMetric]
    const format = metric.money ? money : number
    charts = <>
      <Bars title={metric.title} caption={`Top eight dishes. ${metric.caption}`} format={format}
        data={rows.map(row => ({ label: `${row.item_name} · ${row.variant_name}`, value: Number(row[itemMetric]) }))} />
      <Donut title={metric.category} caption={metric.caption} format={format}
        data={sumBy(rows, row => String(row.category), itemMetric)} />
    </>
  } else if (name === 'hours') {
    const hours = sumBy(rows, row => String(row.hour).padStart(2, '0') + ':00', 'orders').sort((a, b) => a.label.localeCompare(b.label))
    charts = <Trend title="Hourly order volume" caption="Total orders by local hour across the selected business dates."
      rows={hours.map(point => ({ hour: point.label, orders: point.value }))} labelField="hour" format={number} columns
      series={[{ field: 'orders', label: 'Orders', color: COLORS[0] }]} />
  } else if (name === 'service') {
    charts = <Bars title="Average service timings" caption="Completed samples in minutes, using the report’s timing exclusions."
      format={value => `${number(value)} min`}
      data={rows.filter(row => !row.day && row.average_seconds != null).map(row => ({
        label: DURATION_NAMES[String(row.kind)] || String(row.kind), value: Number(row.average_seconds) / 60,
      }))} />
  } else if (name === 'tables') {
    charts = <>
      <Bars title="Sales before tax by table" caption="Top eight tables by absolute sales value, including credits." format={money}
        data={rows.map(row => ({ label: String(row.table_label), value: Number(row.sales_paise) }))} />
      <Bars title="Closed visits by table" caption="Top eight tables by completed visits."
        data={rows.map(row => ({ label: String(row.table_label), value: Number(row.visits) }))} />
    </>
  } else if (name === 'staff') {
    charts = <>
      <Bars title="Units served by staff" caption="Top eight team members by recorded served units."
        data={rows.map(row => ({ label: String(row.staff_name), value: Number(row.served_units) }))} />
      <Bars title="Net attributed tips by staff" caption="Recorded tip shares, including reversals." format={money}
        data={rows.map(row => ({ label: String(row.staff_name), value: Number(row.tips_paise) }))} />
    </>
  } else {
    const entries = Object.entries(adjustmentTotals || {})
    charts = <>
      <Bars title="Adjustment values by type" caption="Values recorded for each type. Categories can refer to the same bill." format={money}
        data={entries.map(([kind, values]) => ({ label: ADJUSTMENT_NAMES[kind] || kind, value: values.amount_paise || 0 }))} />
      <Bars title="Adjustment entries by type" caption="Counts of discounts, complimentary items and cancellations."
        data={entries.map(([kind, values]) => ({ label: ADJUSTMENT_NAMES[kind] || kind, value: values.entries || 0 }))} />
    </>
  }
  return <div className="report-charts">{charts}</div>
}
