// Money on billing screens. The API sends integer paise and computes every figure; nothing here
// calculates tax. The menu keeps its own whole-rupee formatter (formatMoney in MenuBrowser.tsx).
const twoDecimals = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2 })

// 257700 -> "₹2,577.00"; -3600 -> "-₹36.00". Always two decimals, Indian digit grouping.
export const rupees = (paise: number) => twoDecimals.format(paise / 100)

// 257700 -> "2,577.00": the rows of a printed bill, which carry no rupee sign.
export const amount = (paise: number) => rupees(paise).replace('₹', '')

// 500 -> "5%"; 250 -> "2.5%"; 1800 -> "18%"
export const percent = (basisPoints: number) => `${Number((basisPoints / 100).toFixed(2))}%`

// What a person typed as rupees ("1,500", "172.5") -> paise, or null when it is not an amount.
// Works on the digits, not on a float: 0.29 * 100 is 28.999999999999996.
export function paiseFrom(text: string): number | null {
  const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(text.replace(/[,\s₹]/g, ''))
  if (!match) return null
  return Number(match[1]) * 100 + Number((match[2] || '').padEnd(2, '0'))
}

// What a person typed as a percentage ("10", "7.5") -> basis points, or null.
export function basisPointsFrom(text: string): number | null {
  const match = /^(\d{1,3})(?:\.(\d{1,2}))?$/.exec(text.trim().replace(/%$/, ''))
  if (!match) return null
  return Number(match[1]) * 100 + Number((match[2] || '').padEnd(2, '0'))
}
