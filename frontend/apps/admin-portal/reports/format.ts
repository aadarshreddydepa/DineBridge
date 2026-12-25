import { rupees } from '@dinebridge/ui/money'

export type ReportRow = Record<string, number | string | null>
export const number = (value: number) => value.toLocaleString('en-IN', { maximumFractionDigits: 1 })
export const show = (field: string, value: number) => field.endsWith('_paise') ? rupees(value) : value.toLocaleString('en-IN')

// Room on an axis for "₹1.2L", not for "₹1,20,000.00".
export function shortRupees(paise: number) {
  const value = Math.abs(paise / 100)
  const [size, unit] = value >= 1e7 ? [1e7, 'Cr'] : value >= 1e5 ? [1e5, 'L'] : value >= 1e3 ? [1e3, 'k'] : [1, '']
  return `${paise < 0 ? '−' : ''}₹${Number((value / size).toFixed(1))}${unit}`
}

const part = (day: Date, options: Intl.DateTimeFormatOptions) => day.toLocaleDateString('en-IN', { ...options, timeZone: 'UTC' })
// '2026-12-11' -> "11 Dec 2026", "Fri 11 Dec 2026" or "11 Dec". Anything else (an hour, a name) is left alone.
export function dateLabel(value: unknown, style: 'long' | 'weekday' | 'short' = 'long') {
  const text = String(value)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(text)) return text
  const day = new Date(text + 'T00:00:00Z')
  return [style === 'weekday' && part(day, { weekday: 'short' }), part(day, { day: 'numeric' }), part(day, { month: 'short' }),
    style !== 'short' && text.slice(0, 4)].filter(Boolean).join(' ')
}
export const rangeLabel = (from: string, to: string) => from === to ? dateLabel(from, 'weekday') : `${dateLabel(from)} to ${dateLabel(to)}`

export const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
export const hourLabel = (hour: number) => `${String(hour).padStart(2, '0')}:00`
