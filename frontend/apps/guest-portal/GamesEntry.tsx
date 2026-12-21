import { Component, lazy, Suspense, useEffect, useRef, useState, type ReactNode } from 'react'
import type { TableView } from '@dinebridge/types'
import './games-shell.css'

// The games code is its own lazily loaded chunk inside its own error boundary: if it fails to
// load or throws, this tab says so and the rest of the guest app is untouched. With games off the
// chunk is never requested, because this component is never rendered.
const GamesTab = lazy(() => import('./games/GamesTab'))

class Boundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed ? <p className="games-unavailable" role="status">Games are not available right now.</p> : this.props.children
  }
}

function totals(view: TableView | null) {
  const lines = (view?.orders || []).flatMap(order => order.lines)
  return {
    making: lines.reduce((sum, line) => sum + line.queued_qty + line.preparing_qty, 0),
    ready: lines.reduce((sum, line) => sum + line.ready_qty, 0),
    served: lines.reduce((sum, line) => sum + line.served_qty, 0),
    waiter: view?.requests.find(request => request.status === 'ACKNOWLEDGED')?.acknowledged_name || '',
  }
}

// Ordering stays on screen while a game is open: a strip with the table's order state (from the
// same /table snapshot the rest of the app uses), and a banner over the game when food is ready,
// has arrived, or a waiter has answered the table's call.
export default function GamesEntry({ tableView, onOpenTable }: { tableView: TableView | null; onOpenTable: () => void }) {
  const [banner, setBanner] = useState('')
  const now = totals(tableView)
  const last = useRef<ReturnType<typeof totals> | null>(null)
  useEffect(() => {
    const before = last.current
    last.current = now
    if (!before || !tableView) return
    if (now.served > before.served) setBanner('Your food has arrived.')
    else if (now.ready > before.ready) setBanner('Your food is on its way.')
    else if (now.waiter && now.waiter !== before.waiter) setBanner(`${now.waiter} is on the way.`)
  }, [now.making, now.ready, now.served, now.waiter]) // eslint-disable-line react-hooks/exhaustive-deps
  const strip = tableView?.visit?.status === 'CHECKOUT' ? 'Bill requested'
    : now.ready > 0 ? 'Food is ready'
      : now.making > 0 ? `${now.making} ${now.making === 1 ? 'dish' : 'dishes'} being prepared`
        : now.served > 0 ? 'Everything ordered has been served' : 'Nothing ordered yet'
  return <div className="games-shell">
    <button type="button" className="order-strip" data-testid="order-strip" onClick={onOpenTable}><span>{strip}</span><span className="order-strip-go">Our table ›</span></button>
    {banner && <div className="games-banner" role="alert" data-testid="games-banner"><span>{banner}</span><button type="button" onClick={() => setBanner('')}>Keep playing</button><button type="button" onClick={() => { setBanner(''); onOpenTable() }}>See our table</button></div>}
    <Boundary><Suspense fallback={<p className="games-unavailable">Loading games…</p>}><GamesTab /></Suspense></Boundary>
  </div>
}
