import { ArrowLeft, Menu as MenuIcon, ShoppingBag, UtensilsCrossed } from 'lucide-react'
import GuestBillSection from './GuestBillSection'
import type { GuestBill } from '@dinebridge/types/billing'
import { formatMoney } from '@dinebridge/ui/MenuBrowser'
import type { Order, TableView } from '@dinebridge/types'
import './guest-table.css'

function readyLabel(order: Order) {
  // Only while something is still being made; a finished order keeps its normal heading.
  if (!order.expected_ready_at || order.lines.every(line => line.queued_qty + line.preparing_qty === 0)) return ''
  return `Ready around ${new Date(order.expected_ready_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`
}

function statusOf(order: Order) {
  if (order.held) return 'Waiting'
  if (order.lines.every(line => line.served_qty + line.cancelled_qty === line.quantity)) return 'Completed'
  if (order.lines.some(line => line.ready_qty > 0)) return 'Ready soon'
  return order.lines.some(line => line.preparing_qty > 0) ? 'Being prepared' : 'Received'
}

// "Your table": every order of the table's visit, whichever phone or team member placed it.
// A table is one bill, so everyone at it sees everything ordered at it, notes included.
export default function TableOrders({ view, bill, currency, loading, error, message, canCall, onBack, onCall, onBill, onPaymentChange }: {
  view: TableView | null; bill: GuestBill | null; currency: string; loading: boolean; error: string; message: string; canCall: boolean
  onBack: () => void; onCall: () => void; onBill: () => void; onPaymentChange: () => void
}) {
  const orders = view?.orders || []
  const pending = view?.visit?.status === 'PENDING'
  // Only the first load says "Loading": the snapshot is refetched every few seconds, and an empty
  // table must not flicker between "Loading" and "No orders yet" each time.
  const firstLoad = loading && !view
  // DineBridge issues this outlet's bills: the estimate, then the bill, replace the subtotal and the tax note.
  const billsHere = bill?.mode === 'DINEBRIDGE'
  return <section className="orders-page" data-testid="table-orders" data-visit-status={view?.visit?.status}>
    <button type="button" className="back-link" onClick={onBack}><ArrowLeft size={18} /> Back to menu</button>
    <span className="eyebrow">{view?.table_label ? `TABLE ${view.table_label}` : 'YOUR TABLE'}</span><h1>Your table</h1>
    <p className="orders-intro">Everything ordered at this table, from any phone. This page updates on its own.</p>
    {pending && <div className="notice" data-testid="pending-banner"><UtensilsCrossed size={18} /><span>Waiting for the team to confirm your table. Your order goes to the kitchen as soon as they do.</span></div>}
    {firstLoad && <div className="orders-loading">Loading your table…</div>}
    {error && <p className="inline-error">{error}</p>}
    {!orders.length && !firstLoad && !bill?.bill && <div className="orders-empty"><ShoppingBag size={38} strokeWidth={1.3} /><h3>No orders yet</h3><p>Whatever your table orders will appear here.</p><button type="button" className="secondary-button" onClick={onBack}>Explore the menu</button></div>}
    {orders.map(order => <article className="order-card" key={order.id} data-testid="order-card">
      <div className="order-card-head"><div>
        <span className="eyebrow">ORDER {order.display_ref || order.id.slice(0, 8)}</span>
        <h3>{order.held ? 'Waiting for the team' : readyLabel(order) || 'Made with care'}</h3>
        <span className="order-tags">{order.placed_from_this_phone && <b data-testid="tag-this-phone">From this phone</b>}{order.source === 'STAFF' && <b data-testid="tag-team">Added by the team</b>}</span>
      </div><span className="order-status">{statusOf(order)}</span></div>
      {order.lines.map(line => <div className="order-item" key={line.id}><span>{line.quantity} × {line.item_name}{line.notes ? <small> · “{line.notes}”</small> : null}</span><span>{formatMoney((line.base_unit_paise + line.modifier_unit_paise) * line.quantity, currency)}</span></div>)}
      <div className="order-total"><span>Total</span><strong>{formatMoney(order.subtotal_paise, currency)}</strong></div>
    </article>)}
    {!!orders.length && !billsHere && <div className="order-total table-total" data-testid="table-subtotal"><span>Table subtotal</span><strong>{formatMoney(view?.table_subtotal_paise || 0, currency)}</strong></div>}
    {!!orders.length && !billsHere && <p className="bill-note">Taxes and any service charges are handled by the restaurant at billing.</p>}
    <GuestBillSection data={bill} onPaymentChange={onPaymentChange} />
    <div className="order-actions"><button type="button" disabled={!canCall} onClick={onCall}><UtensilsCrossed size={17} /> Call a waiter</button>{!!orders.length && !pending && <button type="button" disabled={!canCall} onClick={onBill}><MenuIcon size={17} /> Ask for the bill</button>}</div>
    {message && <p className="service-message" role="status">{message}</p>}
  </section>
}
