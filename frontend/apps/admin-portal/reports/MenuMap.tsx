import type { CSSProperties } from 'react'
import { rupees } from '@dinebridge/ui/money'
import { Chart, COLORS, ticks, useWidth } from './charts'
import { number, shortRupees, type ReportRow } from './format'
import { dishName } from './ReportCharts'

const GROUPS = [
  { title: 'Sells often, higher value', advice: 'Keep these where guests see them first.' },
  { title: 'Higher value, sells less', advice: 'Give these a better photo, or ask the team to suggest them.' },
  { title: 'Sells often, lower value', advice: 'Offer a larger portion, a side or a drink with these.' },
  { title: 'Sells less, lower value', advice: 'Think about replacing these.' },
]
const middle = (values: number[]) => {
  const sorted = [...values].sort((a, b) => a - b), half = Math.floor(sorted.length / 2)
  return sorted.length % 2 ? sorted[half] : (sorted[half - 1] + sorted[half]) / 2
}
const HEIGHT = 300, TOP = 16, FLOOR = 258

// Every dish by how often it sells and what one brings in. The lines are the middle dish each way.
export default function MenuMap({ rows }: { rows: ReportRow[] }) {
  const [box, width] = useWidth()
  const dishes = rows.filter(row => Number(row.billed_units) > 0)
    .map(row => ({ name: dishName(row), units: Number(row.billed_units), value: Number(row.net_paise) / Number(row.billed_units) }))
  if (dishes.length < 4) return null
  const units = middle(dishes.map(dish => dish.units)), value = middle(dishes.map(dish => dish.value))
  const group = (dish: typeof dishes[number]) => dish.units >= units ? dish.value >= value ? 0 : 2 : dish.value >= value ? 1 : 3
  const across = ticks(0, Math.max(...dishes.map(dish => dish.units)), true), up = ticks(0, Math.max(...dishes.map(dish => dish.value)))
  const left = 58, right = Math.max(left + 1, width - 14)
  const x = (count: number) => left + count / across[across.length - 1] * (right - left)
  const y = (paise: number) => FLOOR - paise / up[up.length - 1] * (FLOOR - TOP)
  return <Chart title="Your menu at a glance" wide
    caption="Each dot is a dish: further right sells more often, higher up brings in more each time. Food cost is not recorded, so this is value, not profit.">
    <div ref={box}>{width > 0 && <svg className="menu-map" viewBox={`0 0 ${width} ${HEIGHT}`} height={HEIGHT} aria-hidden="true">
      {up.map(tick => <g key={tick}><line x1={left} x2={right} y1={y(tick)} y2={y(tick)} className={tick ? 'report-chart-grid' : 'report-chart-zero'} />
        <text x={left - 10} y={y(tick) + 4} textAnchor="end">{shortRupees(tick)}</text></g>)}
      {across.map(tick => <text key={tick} x={x(tick)} y={FLOOR + 22} textAnchor="middle">{number(tick)}</text>)}
      <text x={right} y={HEIGHT - 2} textAnchor="end">Sold</text>
      <line x1={x(units)} x2={x(units)} y1={TOP} y2={FLOOR} className="report-chart-cursor" />
      <line x1={left} x2={right} y1={y(value)} y2={y(value)} className="report-chart-cursor" />
      {dishes.map((dish, index) => <circle key={index} cx={x(dish.units)} cy={y(dish.value)} r="7" fill={COLORS[group(dish)]}>
        <title>{`${dish.name}: ${number(dish.units)} sold, ${rupees(Math.round(dish.value))} each`}</title></circle>)}
    </svg>}</div>
    <div className="menu-groups">{GROUPS.map(({ title, advice }, index) => {
      const members = dishes.filter(dish => group(dish) === index).sort((a, b) => b.units * b.value - a.units * a.value)
      return members.length > 0 && <div key={title} style={{ '--chart-color': COLORS[index] } as CSSProperties}>
        <h4><span className="report-chart-dot" aria-hidden="true" />{title}</h4>
        <p>{members.slice(0, 5).map(dish => dish.name).join(', ')}{members.length > 5 && ` and ${members.length - 5} more`}</p>
        <small>{advice}</small>
      </div>
    })}</div>
  </Chart>
}
