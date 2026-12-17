export const ITEM_METRICS = {
  billed_units: { label: 'Billed quantity', title: 'Most billed dishes', category: 'Billed quantity by category', caption: 'Units on issued bills.', money: false },
  net_paise: { label: 'Net menu value', title: 'Dishes by net menu value', category: 'Billed menu value by category', caption: 'Issued bill line values after menu discounts.', money: true },
  served_units: { label: 'Served quantity', title: 'Most served dishes', category: 'Served quantity by category', caption: 'Units marked served, including items not yet billed.', money: false },
  cancelled_units: { label: 'Cancelled quantity', title: 'Most cancelled dishes', category: 'Cancelled quantity by category', caption: 'Units cancelled in the selected period.', money: false },
} as const
export type ItemMetric = keyof typeof ITEM_METRICS
