import { useId, useLayoutEffect, useRef, useState, type CSSProperties, type PointerEvent, type ReactNode } from 'react'
import { rupees } from '@dinebridge/ui/money'
import { dateLabel, number, shortRupees, type ReportRow } from './format'

export type Point = { label: string; value: number }
export type Series = { field: string; label: string; color: string; dashed?: boolean }
// Fixed order: neighbouring colours stay apart for colour-blind readers in both themes.
export const COLORS = [1, 2, 3, 4, 5, 6].map(slot => `var(--chart-${slot})`)
const amount = (row: ReportRow, field: string) => row[field] == null || !Number.isFinite(Number(row[field])) ? null : Number(row[field])

export function sumBy(rows: ReportRow[], label: (row: ReportRow) => string, field: string): Point[] {
  const groups = new Map<string, number>()
  for (const row of rows) {
    const value = amount(row, field)
    if (value != null) groups.set(label(row), (groups.get(label(row)) || 0) + value)
  }
  return [...groups].map(([label, value]) => ({ label, value }))
}

export function Chart({ title, caption, wide, children }: { title: string; caption: string; wide?: boolean; children: ReactNode }) {
  return <section className={wide ? 'report-chart report-trend' : 'report-chart'} aria-label={title}>
    <h3>{title}</h3><p>{caption}</p>{children}
  </section>
}

// The drawing is laid out in real pixels, so its text is the page's text at every width.
export function useWidth() {
  const box = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  useLayoutEffect(() => {
    const element = box.current
    if (!element) return
    const observer = new ResizeObserver(() => setWidth(element.clientWidth))
    observer.observe(element)
    setWidth(element.clientWidth)
    return () => observer.disconnect()
  }, [])
  return [box, width] as const
}

// Round steps an eye can add up: 1, 2 or 5 times a power of ten.
export function ticks(low: number, high: number, whole = false) {
  const rough = (high - low) / 4 || 1
  const power = 10 ** Math.floor(Math.log10(rough))
  const step = Math.max([1, 2, 5, 10].find(size => size * power >= rough)! * power, whole ? 1 : 0)
  const first = Math.floor(low / step), last = Math.ceil(high / step)
  return Array.from({ length: last - first + 1 }, (_, index) => (first + index) * step)
}

function Bar({ value, low, span }: { value: number; low: number; span: number }) {
  return <span className="report-bar-track" aria-hidden="true">
    <span className="report-bar-zero" style={{ left: `${-low / span * 100}%` }} />
    <span className={value < 0 ? 'report-bar-fill negative' : 'report-bar-fill'}
      style={{ left: `${(Math.min(0, value) - low) / span * 100}%`, width: `${Math.abs(value) / span * 100}%` }} />
  </span>
}

// Ranked, or in the given order when the order itself means something (weekdays).
export function Bars({ title, caption, data, format = number, ordered = false, wide = false }: {
  title: string; caption: string; data: Point[]; format?: (value: number) => string; ordered?: boolean; wide?: boolean
}) {
  const known = data.filter(point => Number.isFinite(point.value))
  const points = ordered ? known : known.filter(point => point.value !== 0).sort((a, b) => Math.abs(b.value) - Math.abs(a.value)).slice(0, 8)
  const low = Math.min(0, ...points.map(point => point.value))
  const high = Math.max(0, ...points.map(point => point.value))
  const span = high - low || 1
  return <Chart title={title} caption={caption} wide={wide}>
    {points.some(point => point.value !== 0) ? <ol className="report-bars">
      {points.map((point, index) => <li key={point.label + index}>
        <div><span>{point.label}</span><strong>{format(point.value)}</strong></div>
        <Bar value={point.value} low={low} span={span} />
      </li>)}
    </ol> : <p className="report-chart-empty">No non-zero values for this metric in the selected period.</p>}
  </Chart>
}

export function Donut({ title, caption, data, format = rupees, ordered = false }: {
  title: string; caption: string; data: Point[]; format?: (value: number) => string; ordered?: boolean
}) {
  const positive = data.filter(point => Number.isFinite(point.value) && point.value > 0)
  if (!ordered) positive.sort((a, b) => b.value - a.value)
  const points = positive.length <= 6 ? positive : [
    ...positive.slice(0, 5), { label: 'Everything else', value: positive.slice(5).reduce((sum, point) => sum + point.value, 0) },
  ]
  const color = (index: number) => index === 5 && positive.length > 6 ? 'var(--chart-rest)' : COLORS[index]
  const total = points.reduce((sum, point) => sum + point.value, 0)
  let end = 0
  return <Chart title={title} caption={caption}>
    {total > 0 ? <div className="report-donut-layout">
      <div className="report-donut" role="img" aria-label={`${title}. Total ${format(total)}. Amounts and percentages are listed alongside.`}>
        <svg viewBox="0 0 120 120" aria-hidden="true">{points.map((point, index) => {
          const share = point.value / total * 100, start = end
          end += share
          return <circle key={point.label} cx="60" cy="60" r="51" pathLength="100" stroke={color(index)}
            strokeDasharray={`${points.length > 1 ? Math.max(share - 0.9, 0.4) : 100} 100`} strokeDashoffset={-start} />
        })}</svg>
        <div><span>Total</span><strong>{format(total)}</strong></div>
      </div>
      <ol className="report-chart-legend">{points.map((point, index) => <li key={point.label}
        style={{ '--chart-color': color(index) } as CSSProperties}>
        <span className="report-chart-dot" aria-hidden="true" />
        <span>{point.label}<small>{format(point.value)}</small></span>
        <strong>{(point.value / total * 100).toFixed(1)}%</strong>
      </li>)}</ol>
    </div> : <p className="report-chart-empty">No positive values to show as a share for this period.</p>}
  </Chart>
}

const HEIGHT = 250, TOP = 12, FLOOR = 214
export function Trend({ title, caption, rows, labelField, series, money = true, columns = false }: {
  title: string; caption: string; rows: ReportRow[]; labelField: string; series: Series[]; money?: boolean; columns?: boolean
}) {
  const id = useId()
  const [box, width] = useWidth()
  const [view, setView] = useState<'Trend' | 'Bars' | 'Data'>(columns ? 'Bars' : 'Trend')
  const [position, setPosition] = useState<number | null>(null)
  const format = money ? rupees : number
  const points = rows.filter(row => row[labelField] != null && series.some(line => amount(row, line.field) != null))
  // Until someone points at the chart it reads out the latest day, or the busiest hour.
  const start = columns ? points.reduce((top, row, index) => (amount(row, series[0].field) ?? 0) > (amount(points[top], series[0].field) ?? 0) ? index : top, 0) : points.length - 1
  const selected = Math.min(position ?? start, points.length - 1)
  const values = points.flatMap(row => series.map(line => amount(row, line.field)).filter(value => value != null))
  const scale = ticks(Math.min(0, ...values), Math.max(0, ...values), !money)
  const low = scale[0], span = scale[scale.length - 1] - low
  const left = 58, right = Math.max(left + 1, width - 14)
  // Columns need half a group of room at each end; a line starts on the axis.
  const inset = view === 'Bars' ? (right - left) / points.length / 2 : 0
  const x = (index: number) => left + inset + (points.length === 1 ? 0 : index / (points.length - 1) * (right - left - 2 * inset))
  const y = (value: number) => FLOOR - (value - low) / span * (FLOOR - TOP)
  const barWidth = Math.min(22, (right - left) / points.length * .72 / series.length)
  const every = Math.max(1, Math.ceil(points.length / Math.max(1, Math.floor((right - left) / 76))))
  const row = points[selected]

  function follow(event: PointerEvent<SVGSVGElement>) {
    const at = (event.clientX - event.currentTarget.getBoundingClientRect().left - left - inset) / (right - left - 2 * inset)
    setPosition(Math.max(0, Math.min(points.length - 1, Math.round(at * (points.length - 1)))))
  }
  const path = (field: string) => points.map((point, index) => {
    const value = amount(point, field)
    return value == null ? '' : `${index === 0 || amount(points[index - 1], field) == null ? 'M' : 'L'}${x(index).toFixed(1)} ${y(value).toFixed(1)}`
  }).join('')

  if (!points.length || !values.some(value => value !== 0)) return <Chart title={title} caption={caption} wide>
    <p className="report-chart-empty">No non-zero values to plot in the selected period.</p>
  </Chart>
  const single = points.length === 1
  return <Chart title={title} caption={caption} wide>
    {!single && <div className="chart-switch" role="group" aria-label={title + ' view'}>
      {(['Trend', 'Bars', 'Data'] as const).map(mode => <button type="button" key={mode}
        aria-pressed={mode === view} onClick={() => setView(mode)}>{mode}</button>)}
    </div>}
    <div className="report-trend-selection" hidden={view === 'Data' && !single}>
      <ul className={single ? 'period-bars' : undefined}>
        <li className="period-name"><strong>{dateLabel(row[labelField], 'weekday')}</strong></li>
        {series.map(line => {
          const value = amount(row, line.field)
          return <li key={line.field} style={{ '--chart-color': line.color } as CSSProperties}>
            <span className={line.dashed ? 'report-chart-dot dashed' : 'report-chart-dot'} aria-hidden="true" />{line.label}
            <strong>{value != null ? format(value) : '—'}</strong>
            {single && value != null && <Bar value={value} low={low} span={span} />}
          </li>
        })}</ul>
    </div>
    {!single && view === 'Data' && <div className="chart-data" tabIndex={0} role="region" aria-label={title + ' data'}>
      <table aria-label={title + ' values'}>
        <thead><tr><th scope="col">{columns ? 'Hour' : 'Period'}</th>{series.map(line => <th scope="col" key={line.field}>{line.label}</th>)}</tr></thead>
        <tbody>{points.map((point, index) => <tr key={index}><th scope="row">{dateLabel(point[labelField])}</th>
          {series.map(line => { const value = amount(point, line.field); return <td key={line.field}>{value != null ? format(value) : '—'}</td> })}</tr>)}</tbody>
      </table>
    </div>}
    <div ref={box} hidden={single || view === 'Data'}>
      {!single && view !== 'Data' && width > 0 && <svg key={view} viewBox={`0 0 ${width} ${HEIGHT}`} height={HEIGHT} role="img" aria-labelledby={id} onPointerMove={follow} onPointerDown={follow}>
        <title id={id}>{title}. Use the period selector for exact values. The detailed report follows.</title>
        {scale.map(value => <g key={value}>
          <line x1={left} x2={right} y1={y(value)} y2={y(value)} className={value === 0 ? 'report-chart-zero' : 'report-chart-grid'} />
          <text x={left - 10} y={y(value) + 4} textAnchor="end">{money ? shortRupees(value) : number(value)}</text>
        </g>)}
        <line x1={x(selected)} x2={x(selected)} y1={TOP} y2={FLOOR} className="report-chart-cursor" />
        {view === 'Trend' && low === 0 && <path className="report-area" d={`${path(series[0].field)}L${x(points.length - 1)} ${FLOOR}L${x(0)} ${FLOOR}Z`} fill={series[0].color} />}
        {series.map((line, at) => <g key={line.field}>
          {view === 'Bars' ? points.map((point, index) => {
            const value = amount(point, line.field)
            return value == null ? null : <rect key={index} x={x(index) - barWidth * series.length / 2 + barWidth * at + 1} y={Math.min(y(value), y(0))}
              width={Math.max(barWidth - 2, 1)} height={Math.abs(y(value) - y(0))} rx={Math.min(3, barWidth / 4)}
              fill={line.color} opacity={index === selected ? 1 : .78} style={{ transformOrigin: value < 0 ? 'top' : 'bottom' }} />
          }) : <>
            <path className="report-line" d={path(line.field)} stroke={line.color} strokeDasharray={line.dashed ? '3 5' : undefined} />
            {amount(row, line.field) != null && <circle cx={x(selected)} cy={y(amount(row, line.field)!)} r="5" fill={line.color} />}
          </>}
        </g>)}
        {points.map((point, index) => index % every === 0 && <text key={index} x={x(index)} y={HEIGHT - 10}
          textAnchor={view === 'Trend' && index === 0 ? 'start' : x(index) > right - 24 ? 'end' : 'middle'}>{dateLabel(point[labelField], 'short')}</text>)}
      </svg>}
    </div>
    {!single && view !== 'Data' && <input className="report-period" type="range" min="0" max={points.length - 1} value={selected}
      aria-label={columns ? 'Select hour' : 'Select period'} aria-valuetext={dateLabel(row[labelField])} onChange={event => setPosition(Number(event.target.value))} />}
  </Chart>
}
