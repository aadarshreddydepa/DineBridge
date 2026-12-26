import { ArrowLeft, ShoppingBag, UtensilsCrossed } from 'lucide-react'
import type { Order, OrderLine, TableView } from '@dinebridge/types'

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

function lineProgress(line: OrderLine) {
  const stages: [number, string][] = [
    [line.queued_qty, 'Queued'], [line.preparing_qty, 'Cooking'], [line.ready_qty, 'Ready'],
    [line.served_qty, 'Served'], [line.cancelled_qty, 'Cancelled'],
  ]
  return stages.filter(([count]) => count > 0)
    .map(([count, label]) => count === line.quantity ? label : `${count} ${label.toLowerCase()}`).join(' · ')
}

// How far the whole order has come: each stage fills by the share of dishes that reached it.
function OrderTrack({ lines }: { lines: OrderLine[] }) {
  const sum = (count: (line: OrderLine) => number) => lines.reduce((total, line) => total + count(line), 0)
  const all = sum(line => line.quantity - line.cancelled_qty)
  if (!all) return null
  const stages: [string, number][] = [
    ['Received', all],
    ['Cooking', sum(line => line.preparing_qty + line.ready_qty + line.served_qty)],
    ['Ready', sum(line => line.ready_qty + line.served_qty)],
    ['Served', sum(line => line.served_qty)],
  ]
  return <div className="order-track" aria-hidden="true">{stages.map(([label, reached]) =>
    <span key={label} data-reached={reached > 0}><i><b style={{ width: `${reached / all * 100}%` }} /></i>{label}</span>)}</div>
}

export default function TableOrders({ view, loading, error, onBack }: {
  view: TableView | null; loading: boolean; error: string; onBack: () => void
}) {
  const orders = view?.orders || []
  const pending = view?.visit?.status === 'PENDING'
  // Only the first load says "Loading": the snapshot is refetched every few seconds, and an empty
  // table must not flicker between "Loading" and "No orders yet" each time.
  const firstLoad = loading && !view
  return <section className="orders-page" data-testid="table-orders" data-visit-status={view?.visit?.status}>
    <button type="button" className="back-link" onClick={onBack}><ArrowLeft size={18} /> Back to menu</button>
    <h1>Kitchen progress</h1>
    {pending && <div className="notice" data-testid="pending-banner"><UtensilsCrossed size={18} /><span>Waiting for the team to confirm your table. Your order goes to the kitchen as soon as they do.</span></div>}
    {firstLoad && <div className="orders-loading">Loading your table…</div>}
    {error && <p className="inline-error">{error}</p>}
    {!orders.length && !firstLoad && <div className="orders-empty"><ShoppingBag size={38} strokeWidth={1.3} /><h3>No orders yet</h3><p>Whatever your table orders will appear here.</p><button type="button" className="secondary-button" onClick={onBack}>Explore the menu</button></div>}
    {orders.map(order => {
      const reference = `Order ${order.display_ref || order.id.slice(0, 8)}`
      const heading = order.held ? 'Waiting for the team' : readyLabel(order)
      return <article className="order-card" key={order.id} data-testid="order-card">
      <div className="order-card-head"><div>
        <h3>{heading || reference}</h3>
        {heading && <span className="order-ref">{reference}</span>}
        <span className="order-tags">{order.placed_from_this_phone && <b data-testid="tag-this-phone">From this phone</b>}{order.source === 'STAFF' && <b data-testid="tag-team">Added by the team</b>}</span>
      </div><span className="order-status" data-status={statusOf(order)}>{statusOf(order)}</span></div>
      {!order.held && <OrderTrack lines={order.lines} />}
      {order.lines.map(line => <div className="order-item" key={line.id}>
        <span>{line.quantity} × {line.item_name}{line.notes && <small>{line.notes}</small>}</span>
        {!order.held && <strong>{lineProgress(line)}</strong>}
      </div>)}
    </article>
    })}
  </section>
}
