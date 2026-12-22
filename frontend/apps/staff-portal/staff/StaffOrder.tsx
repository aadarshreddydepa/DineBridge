import { confirmAction } from '@dinebridge/ui/confirmAction'
import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { ArrowLeft, ShoppingBag } from 'lucide-react'
import { api, ApiError } from '@dinebridge/api-client'
import { CartSheet, ItemSheet, MenuList, addToCart, formatMoney, orderPayload } from '@dinebridge/ui/MenuBrowser'
import type { CartLine, Config, Menu, MenuItem, Order, Variant } from '@dinebridge/types'
import type { FloorTable } from '@dinebridge/workspace/types'

// A staff member enters an order for the guests at one table, with the same menu the guests see.
// The basket lives in memory only, never in localStorage: two tables cannot be mixed up.
export default function StaffOrder({ outletId, table, config, onClose, onPlaced }: {
  outletId: string; table: FloorTable; config: Config | null; onClose: () => void; onPlaced: (order: Order) => void
}) {
  const [menu, setMenu] = useState<Menu | null>(null)
  const [cart, setCart] = useState<CartLine[]>([])
  const [selected, setSelected] = useState<MenuItem | null>(null)
  const [cartOpen, setCartOpen] = useState(false)
  const [docked, setDocked] = useState(() => window.matchMedia('(min-width: 960px)').matches)
  useEffect(() => {
    const media = window.matchMedia('(min-width: 960px)')
    function resize() {
      setDocked(media.matches)
      if (media.matches) setCartOpen(false)
    }
    media.addEventListener('change', resize)
    return () => media.removeEventListener('change', resize)
  }, [])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  // The same basket sent twice (a retry after a lost answer) must stay one order.
  const attempt = useRef<{ signature: string; key: string } | null>(null)
  // Two taps before the button has been disabled send one request.
  const sending = useRef(false)

  useEffect(() => {
    let live = true
    api.menu(outletId).then(loaded => { if (live) setMenu(loaded) }).catch((failure: Error) => { if (live) setError(failure.message) })
    return () => { live = false }
  }, [outletId])

  function add(item: MenuItem, variant: Variant, optionIds: string[], notes: string, quantity: number) {
    setCart(current => addToCart(current, item, variant, optionIds, notes, quantity))
  }
  function changeQuantity(key: string, change: number) {
    setCart(current => current.map(line => line.key === key ? { ...line, quantity: Math.min(20, line.quantity + change) } : line).filter(line => line.quantity > 0))
  }
  async function close() {
    if (sending.current) return
    if (!cart.length || (await confirmAction('Discard order', `Your unsent items for ${table.label} will be lost.`, { danger: true }))) onClose()
  }
  async function submit() {
    if (sending.current || !cart.length) return
    const payload = orderPayload(cart)
    const signature = JSON.stringify(payload)
    if (attempt.current?.signature !== signature) attempt.current = { signature, key: crypto.randomUUID() }
    sending.current = true
    setBusy(true); setError('')
    try {
      onPlaced(await api.post<Order>(`/api/v1/staff/tables/${table.id}/orders`, payload, attempt.current.key))
    } catch (failure) {
      const problem = failure as ApiError
      if (problem.status && problem.status < 500) attempt.current = null
      if (problem.code === 'PRICE_CHANGED' || problem.code === 'ITEM_UNAVAILABLE') {
        setCart([]); setCartOpen(false)
        setError('The menu has just changed. Please enter the order again.')
        api.menu(outletId).then(setMenu).catch(() => {})
      } else setError(problem.message)
    } finally { sending.current = false; setBusy(false) }
  }

  const currency = config?.currency || 'INR'
  const theme = { '--brand': config?.primary_color || '#263b32', '--accent': config?.accent_color || '#d97a55' } as CSSProperties
  const count = cart.reduce((sum, line) => sum + line.quantity, 0)
  const subtotal = cart.reduce((sum, line) => sum + line.unitPrice * line.quantity, 0)
  return <div className="app staff-order" style={theme} role="dialog" aria-label={`Ordering for ${table.label}`} data-testid="staff-order">
    <header className="staff-order-bar">
      <button type="button" className="tap" disabled={busy} onClick={close} aria-label="Back to the table"><ArrowLeft size={22} /></button>
      <strong>Ordering for {table.label}</strong>
      {docked ? <span className="order-seats">{table.seating_capacity} {table.seating_capacity === 1 ? 'seat' : 'seats'}</span> :
      <button type="button" className="staff-order-basket" data-testid="staff-basket" disabled={!count} onClick={() => setCartOpen(true)}><ShoppingBag size={20} /> {count} · {formatMoney(subtotal, currency)}</button>}
    </header>
    {error && !cartOpen && (!docked || !count) && <p className="inline-error" role="alert">{error}</p>}
    <main className="main-shell" inert={busy || !!selected || cartOpen}>{menu ? <section className="menu-section"><MenuList cart={cart} menu={menu} currency={currency} onSelect={setSelected} /></section> : <p className="sf-hint">Loading the menu…</p>}</main>
    {selected && <ItemSheet key={selected.id} item={selected} currency={currency} onClose={() => setSelected(null)} onAdd={add} />}
    {(docked || cartOpen) && <CartSheet docked={docked} cart={cart} currency={currency} orderingEnabled hasAccess demoMode={false} onClose={() => setCartOpen(false)} onQuantity={changeQuantity} onSubmit={() => void submit()} busy={busy} error={error} />}
  </div>
}
