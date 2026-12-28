// Shapes of the staff API that more than one staff screen uses.
export type StaffUser = { id: string; email: string; full_name: string; games_enabled?: boolean; reports_enabled?: boolean; payments_enabled?: boolean; memberships?: { tenant_id: string; outlet_id: string | null; role: string }[] }
export type Outlet = { id: string; brand_id: string; tenant_id: string; name: string; brand_name: string; ordering_enabled: boolean; can_edit_brand: boolean; roles: string[] }
export type View = 'floor' | 'kitchen' | 'waiter' | 'tables' | 'menu' | 'reports' | 'settings' | 'account'

// GET /staff/outlets/{id}/tables
export type FloorTable = {
  id: string; label: string; seating_capacity: number; active: boolean; waiter_id: string | null
  visit_id: string | null; status: 'PENDING' | 'OPEN' | 'CHECKOUT' | null
  started_at: string | null; confirmed_at: string | null; checkout_at: string | null
  order_count: number; unseen_orders: number; open_requests: number; bill_requests: number
  ready_units: number; waiting_since: string | null
}

// GET /staff/outlets/{id}/queue: one row per order line that still has units to make or carry.
export type QueueLine = {
  line_id: string; order_id: string; visit_id: string; table_id: string; table_label: string
  display_ref: string; placed_at: string; released_at: string; source: 'CUSTOMER' | 'STAFF'; seen_at: string | null
  item_name: string; variant_name: string; notes: string; quantity: number
  queued_qty: number; preparing_qty: number; ready_qty: number; revision: number
  estimate_max_minutes: number; expected_ready_at: string | null
  modifiers: { group_name: string; option_name: string }[]
}

// GET /staff/outlets/{id}/tasks
type Task = {
  id: string; visit_id: string; table_id: string; table_label: string; status: 'OPEN' | 'ACKNOWLEDGED'
  created_at: string; assigned_to_id: string | null; assigned_to_name: string | null
  assigned_by_id: string | null; assigned_at: string | null; acknowledged_at: string | null
  assignee_on_duty: boolean
}
export type CallTask = Task & { kind: 'WAITER' | 'BILL'; reasons: string[]; note: string }
export type ReadyLine = { line_id: string; order_id: string; item_name: string; variant_name: string; ready_qty: number; revision: number }
export type DeliveryTask = Task & { lines: ReadyLine[] }
export type AnyTask = CallTask | DeliveryTask
export type PendingVisit = {
  visit_id: string; table_id: string; table_label: string; waiter_id: string | null; started_at: string
  lines: { order_id: string; display_ref: string; item_name: string; variant_name: string; quantity: number; notes: string }[]
}
export type DutyEntry = { user_id: string; full_name: string; on_duty_until: string; table_ids: string[] }
export type Timings = {
  CALL_WARN_SECONDS: number; CALL_ESCALATE_SECONDS: number
  DELIVERY_WARN_SECONDS: number; DELIVERY_ESCALATE_SECONDS: number; PENDING_WARN_SECONDS: number
  UNDO_OWN_SECONDS: number; UNDO_MANAGER_SECONDS: number; DUTY_HOURS: number; MAX_HELD_ORDERS: number
}
// A guest who says they have paid by UPI. Only owners, managers and cashiers get these.
export type UpiClaim = { id: string; bill_id: string; table_label: string; invoice_number: string; amount_paise: number; claimed_at: string }
export type Tasks = {
  requests: CallTask[]; deliveries: DeliveryTask[]; pending_visits: PendingVisit[]
  duty: DutyEntry[]; upi_claims: UpiClaim[]; timings: Timings; now: string
}

// Runs one request for a screen: shows the busy state, a success or error toast, and refetches the
// snapshots either way. Resolves to the response, or null when the request failed.
export type Act = <T>(work: () => Promise<T>, success?: string) => Promise<T | null>
