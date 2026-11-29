import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { ArrowLeft, ArrowRight, Clock3, Coffee, Heart, Leaf, MapPin, Menu as MenuIcon, ShoppingBag, Sparkles, UtensilsCrossed } from 'lucide-react'
import { api, ApiError } from './api'
import { useEventStream, type StreamEvent } from './useEventStream'
import { demoConfig, demoMenu } from './demo'
import type { CartLine, Config, Menu, MenuItem, Order, Variant } from './types'
import { CartSheet, ItemSheet, MenuList, addToCart, formatMoney, orderPayload } from './MenuBrowser'

const params = new URLSearchParams(window.location.search)
const outletId = params.get('outlet') || ''
const demo = window.location.pathname === '/demo' || params.get('demo') === '1'
const storageKey = `dinebridge:cart:${demo ? 'demo' : outletId}`

function readCart(): CartLine[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(storageKey) || '[]')
    return Array.isArray(parsed) ? parsed as CartLine[] : []
  } catch { return [] }
}

function readyLabel(order: Order) {
  // Only while something is still being made; a finished order keeps its normal heading.
  if (!order.expected_ready_at || order.lines.every(line => line.queued_qty + line.preparing_qty === 0)) return ''
  return `Ready around ${new Date(order.expected_ready_at).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`
}

function Intro({ name, onClose }: { name: string; onClose: () => void }) {
  return <div className="intro" role="dialog" aria-label={`Welcome to ${name}`}>
    <div className="intro-glow" />
    <div className="intro-content">
      <div className="intro-mark"><UtensilsCrossed size={36} strokeWidth={1.5} /></div>
      <span className="eyebrow light intro-step one">YOUR TABLE IS READY</span>
      <h1 className="intro-step two">Welcome to<br /><em>{name}</em></h1>
      <p className="intro-step three">Good food is just a tap away.</p>
      <button className="intro-button intro-step four" onClick={onClose}>Explore the menu <ArrowRight size={17} /></button>
    </div>
    <span className="intro-bottom">FRESHLY MADE • HAPPILY SHARED</span>
  </div>
}

export default function App() {
  const [config, setConfig] = useState<Config | null>(demo ? demoConfig : null)
  const [menu, setMenu] = useState<Menu | null>(demo ? demoMenu : null)
  const [loading, setLoading] = useState(!demo && !!outletId)
  const [loadError, setLoadError] = useState('')
  const [tableLabel, setTableLabel] = useState(demo ? 'Table 08' : '')
  const [hasAccess, setHasAccess] = useState(demo)
  const [selectedItem, setSelectedItem] = useState<MenuItem | null>(null)
  const [cartOpen, setCartOpen] = useState(false)
  const [cart, setCart] = useState<CartLine[]>(readCart)
  const [activeTab, setActiveTab] = useState<'menu' | 'orders'>('menu')
  const [orders, setOrders] = useState<Order[]>([])
  const [orderLoading, setOrderLoading] = useState(false)
  const [orderError, setOrderError] = useState('')
  const [submitBusy, setSubmitBusy] = useState(false)
  const [submitError, setSubmitError] = useState('')
  const [serviceMessage, setServiceMessage] = useState('')
  const [introOpen, setIntroOpen] = useState(() => params.get('intro') === '1' || !sessionStorage.getItem(`dinebridge:intro:${demo ? 'demo' : outletId}`))

  useEffect(() => {
    if (demo || !outletId) return
    let live = true
    Promise.all([api.config(outletId), api.menu(outletId)]).then(([cfg, catalog]) => {
      if (!live) return
      setConfig(cfg); setMenu(catalog); setLoading(false)
      document.title = `${cfg.display_name} · Menu`
    }).catch((error: Error) => { if (live) { setLoadError(error.message); setLoading(false) } })
    api.access().then(access => { if (live && access.outlet_id === outletId) { setHasAccess(true); setTableLabel(access.table_label) } }).catch(() => {})
    return () => { live = false }
  }, [])

  useEffect(() => {
    if (demo || !outletId) return
    const refreshMenu = () => {
      if (document.hidden) return
      api.menu(outletId).then(setMenu).catch(() => {})
    }
    const onVisible = () => { if (!document.hidden) refreshMenu() }
    const timer = window.setInterval(refreshMenu, 30000)
    document.addEventListener('visibilitychange', onVisible)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisible) }
  }, [])

  useEffect(() => {
    if (!introOpen || !config) return
    const timer = window.setTimeout(() => closeIntro(), 2400)
    return () => window.clearTimeout(timer)
  }, [introOpen, config])

  useEffect(() => { localStorage.setItem(storageKey, JSON.stringify(cart)) }, [cart])
  useEffect(() => {
    if (!cartOpen && !selectedItem) return
    const oldOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') { setCartOpen(false); setSelectedItem(null) } }
    window.addEventListener('keydown', escape)
    return () => { document.body.style.overflow = oldOverflow; window.removeEventListener('keydown', escape) }
  }, [cartOpen, selectedItem])

  // restartKey: a browser that had not ordered is bound to no visit, so its stream carries only
  // menu changes. Reopening after the first order makes the server read the visit again.
  const streamStatus = useEventStream(hasAccess && !demo ? '/api/v1/events/stream' : null, onStreamEvent, { restartKey: orders.length ? 1 : 0, pauseWhenHidden: true })
  // Only this boolean drives the poll below, so connecting/down flips of a failing stream do not restart it.
  const streamLive = streamStatus === 'live'
  const streamWork = useRef({ timer: 0, menu: false, orders: false })
  useEffect(() => () => window.clearTimeout(streamWork.current.timer), [])
  useEffect(() => {
    if (activeTab !== 'orders' || demo || !hasAccess) return
    refreshOrders()
    const timer = window.setInterval(refreshOrders, streamLive ? 60000 : 15000)
    return () => window.clearInterval(timer)
  }, [activeTab, hasAccess, streamLive])

  function closeIntro() { setIntroOpen(false); sessionStorage.setItem(`dinebridge:intro:${demo ? 'demo' : outletId}`, '1') }
  async function refreshOrders() {
    setOrderLoading(true)
    try { const result = await api.orders(); setOrders(result.orders); setOrderError('') }
    catch (error) { setOrderError((error as Error).message) }
    finally { setOrderLoading(false) }
  }
  function onStreamEvent(event: StreamEvent) {
    // A burst of events (a reconnect can replay several) becomes one refetch of each kind.
    const work = streamWork.current
    // A stream that opens or resumes may have missed anything: menu changes too, since the
    // stream is closed while the tab is hidden.
    const reconnected = event.type === 'stream.open' || event.type === 'stream.resync'
    if (event.type === 'menu.changed' || reconnected) work.menu = true
    if (event.type !== 'menu.changed' && (activeTab === 'orders' || orders.length)) work.orders = true
    window.clearTimeout(work.timer)
    work.timer = window.setTimeout(() => {
      if (work.menu) api.menu(outletId).then(setMenu).catch(() => {})
      if (work.orders) void refreshOrders()
      work.menu = work.orders = false
    }, 250)
  }
  function addItem(item: MenuItem, variant: Variant, optionIds: string[], notes: string, quantity: number) {
    setCart(current => {
      const next = addToCart(current, item, variant, optionIds, notes, quantity)
      if (next === current) setSubmitError('Your order can contain up to 20 different items.')
      return next
    })
    setSubmitError('')
  }
  function changeQuantity(key: string, change: number) {
    setCart(current => current.map(line => line.key === key ? { ...line, quantity: Math.min(20, line.quantity + change) } : line).filter(line => line.quantity > 0))
    setSubmitError('')
  }
  async function submitOrder() {
    if (!cart.length || demo) return
    setSubmitBusy(true); setSubmitError('')
    const payload = orderPayload(cart)
    const signature = JSON.stringify(payload)
    const pendingKey = `dinebridge:pending:${outletId}`
    let pending: { signature: string; id: string } | null = null
    try { pending = JSON.parse(localStorage.getItem(pendingKey) || 'null') } catch { /* ignore stale state */ }
    const id = pending?.signature === signature ? pending.id : crypto.randomUUID()
    localStorage.setItem(pendingKey, JSON.stringify({ signature, id }))
    try {
      const order = await api.post<Order>('/api/v1/orders', payload, id)
      localStorage.removeItem(pendingKey)
      setCart([]); setCartOpen(false); setOrders(current => [order, ...current.filter(old => old.id !== order.id)]); setActiveTab('orders')
    } catch (error) {
      const failure = error as ApiError
      if (failure.status && failure.status < 500) localStorage.removeItem(pendingKey)
      if (failure.code === 'PRICE_CHANGED') {
        setSubmitError('A price changed. Review the updated basket total before ordering again.')
        api.menu(outletId).then(latest => {
          setMenu(latest)
          const offerings = latest.categories.flatMap(group => group.items.flatMap(item => item.variants))
          setCart(current => current.map(line => {
            const variant = offerings.find(option => option.offering_id === line.offeringId)
            if (!variant) return line
            const modifierPrice = variant.modifier_groups.flatMap(group => group.options).filter(option => line.optionIds.includes(option.id)).reduce((sum, option) => sum + option.price_delta_paise, 0)
            return { ...line, expectedVersion: variant.version, basePrice: variant.price_paise, unitPrice: variant.price_paise + modifierPrice }
          }))
        }).catch(() => setSubmitError('The price changed, but the refreshed menu could not load. Please try again.'))
      } else if (failure.code === 'ITEM_UNAVAILABLE') {
        setSubmitError('An item is no longer available. Please remove it from your basket.')
        api.menu(outletId).then(setMenu).catch(() => {})
      } else setSubmitError(failure.message)
    } finally { setSubmitBusy(false) }
  }
  async function requestService(kind: 'WAITER' | 'BILL') {
    setServiceMessage('Sending request…')
    try { await api.post('/api/v1/service-requests', { kind }); setServiceMessage(kind === 'WAITER' ? 'A team member is on their way.' : 'We have let the team know you are ready for the bill.') }
    catch (error) { setServiceMessage((error as Error).message) }
  }

  const cartCount = cart.reduce((sum, line) => sum + line.quantity, 0)
  const subtotal = cart.reduce((sum, line) => sum + line.unitPrice * line.quantity, 0)
  const theme = { '--brand': config?.primary_color || '#263b32', '--accent': config?.accent_color || '#d97a55' } as CSSProperties
  const currency = config?.currency || 'INR'
  const brandTagline = typeof config?.presentation?.tagline === 'string' ? config.presentation.tagline : 'EAT WELL. FEEL GOOD.'
  const heroKicker = typeof config?.presentation?.hero_kicker === 'string' ? config.presentation.hero_kicker : 'THE GOOD FOOD CLUB'
  const heroHeadline = typeof config?.presentation?.hero_headline === 'string' ? config.presentation.hero_headline : 'Stay a while.'
  const heroEmphasis = typeof config?.presentation?.hero_emphasis === 'string' ? config.presentation.hero_emphasis : 'Eat beautifully.'
  const heroCaption = typeof config?.presentation?.hero_caption === 'string' ? config.presentation.hero_caption : 'Fresh ingredients, thoughtful plates, and something lovely for every appetite.'

  if (!demo && !outletId) return <div className="setup-screen"><div className="setup-card"><div className="setup-icon"><UtensilsCrossed size={30} /></div><span className="eyebrow">WELCOME TO DINEBRIDGE</span><h1>Your table awaits.</h1><p>Scan the QR code on your table to open the restaurant's menu.</p><a className="primary-button" href="/demo">Preview the customer experience <ArrowRight size={18} /></a></div></div>
  if (loading) return <div className="loading-screen"><div className="loading-logo"><UtensilsCrossed size={27} /></div><p>Preparing your menu…</p><div className="loading-line" /></div>
  if (loadError || !config || !menu) return <div className="setup-screen"><div className="setup-card"><span className="eyebrow">COULD NOT LOAD MENU</span><h1>Let's try that again.</h1><p>{loadError || 'This menu is unavailable right now.'}</p><button className="primary-button" onClick={() => window.location.reload()}>Retry <ArrowRight size={18} /></button></div></div>

  return <div className="app" style={theme}>
    {introOpen && <Intro name={config.display_name} onClose={closeIntro} />}
    <header className="site-header"><div className="header-inner"><div className="brand-lockup">{config.logo_url ? <img src={config.logo_url} alt={config.display_name} className="brand-logo" /> : <div className="brand-symbol"><UtensilsCrossed size={19} strokeWidth={1.7} /></div>}<div><span className="brand-name">{config.display_name}</span><span className="brand-subtitle">{brandTagline}</span></div></div><div className="header-actions">{tableLabel && <span className="table-pill"><MapPin size={14} />{tableLabel}</span>}<button className="header-cart" onClick={() => setCartOpen(true)} aria-label={`Open basket with ${cartCount} items`}><ShoppingBag size={20} strokeWidth={1.8} />{cartCount > 0 && <span className="cart-badge">{cartCount}</span>}</button></div></div></header>

    <main className="main-shell">
      {activeTab === 'menu' ? <>
        <div className="welcome-line"><span>GOOD {new Date().getHours() < 12 ? 'MORNING' : new Date().getHours() < 17 ? 'AFTERNOON' : 'EVENING'} <span className="sun-dot">✳</span></span><span>Handmade with heart, served for you.</span></div>
        <section className="hero" style={{ backgroundImage: `linear-gradient(90deg, rgba(25,42,32,.84) 0%, rgba(25,42,32,.52) 45%, rgba(25,42,32,.08) 100%), url("${config.hero_url || '/images/hero.jpg'}")` }}><div className="hero-copy"><span className="hero-kicker"><span className="kicker-line" /> {heroKicker}</span><h1>{heroHeadline}<br /><em>{heroEmphasis}</em></h1><p>{heroCaption}</p><button onClick={() => document.getElementById('menu-section')?.scrollIntoView({ behavior: 'smooth' })}>Explore the menu <ArrowRight size={16} /></button></div><div className="hero-stamp"><Sparkles size={17} /> FRESH<br />DAILY</div></section>
        <div className="feature-strip"><div><span className="feature-icon"><Leaf size={18} /></span><span><strong>Fresh by nature</strong><small>Made with care, every day</small></span></div><div><span className="feature-icon"><Clock3 size={18} /></span><span><strong>Order at your pace</strong><small>Settle in and take your time</small></span></div><div><span className="feature-icon"><Heart size={18} /></span><span><strong>A little something for all</strong><small>Choices for every appetite</small></span></div></div>
        <section id="menu-section" className="menu-section"><div className="section-heading"><div><span className="eyebrow">THE MENU</span><h2>What sounds good?</h2></div><span className="section-squiggle">✦</span></div>{(!menu.ordering_enabled || config.delay_message) && <div className="notice"><Clock3 size={18} /><span>{config.delay_message || menu.delay_message || 'Ordering is paused for now. You can still explore the menu.'}</span></div>}
          <MenuList menu={menu} currency={currency} onSelect={setSelectedItem} />
        </section>
        <section className="help-banner"><div className="help-art"><Coffee size={34} strokeWidth={1.1} /></div><div><span className="eyebrow">HERE FOR YOU</span><h3>Need a hand?</h3><p>Our team is always happy to help at your table.</p></div><button onClick={() => requestService('WAITER')} disabled={!hasAccess || demo}>Call a waiter <ArrowRight size={17} /></button></section>{serviceMessage && <p className="service-message" role="status">{serviceMessage}</p>}
      </> : <section className="orders-page"><button className="back-link" onClick={() => setActiveTab('menu')}><ArrowLeft size={18} /> Back to menu</button><span className="eyebrow">YOUR TABLE</span><h1>Your orders</h1><p className="orders-intro">Good things are on their way. This page updates on its own.</p>{orderLoading && !orders.length && <div className="orders-loading">Loading your orders…</div>}{orderError && <p className="inline-error">{orderError}</p>}{!orders.length && !orderLoading && <div className="orders-empty"><ShoppingBag size={38} strokeWidth={1.3} /><h3>No orders yet</h3><p>Your freshly made picks will appear here.</p><button className="secondary-button" onClick={() => setActiveTab('menu')}>Explore the menu</button></div>}{orders.map(order => <article className="order-card" key={order.id}><div className="order-card-head"><div><span className="eyebrow">ORDER {order.display_ref || order.id.slice(0, 8)}</span><h3>{readyLabel(order) || 'Made with care'}</h3></div><span className="order-status">{order.lines.every(line => line.served_qty + line.cancelled_qty === line.quantity) ? 'Completed' : order.lines.some(line => line.ready_qty > 0) ? 'Ready soon' : order.lines.some(line => line.preparing_qty > 0) ? 'Being prepared' : 'Received'}</span></div>{order.lines.map(line => <div className="order-item" key={line.id}><span>{line.quantity} × {line.item_name}</span><span>{formatMoney((line.base_unit_paise + line.modifier_unit_paise) * line.quantity, currency)}</span></div>)}<div className="order-total"><span>Total</span><strong>{formatMoney(order.subtotal_paise, currency)}</strong></div></article>)}{!!orders.length && <div className="order-actions"><button onClick={() => requestService('WAITER')}><UtensilsCrossed size={17} /> Call a waiter</button><button onClick={() => requestService('BILL')}><MenuIcon size={17} /> Ask for the bill</button></div>}{serviceMessage && <p className="service-message" role="status">{serviceMessage}</p>}</section>}
    </main>
    <footer className="site-footer"><div><span className="footer-symbol"><UtensilsCrossed size={17} /></span><strong>{config.display_name}</strong><span>Good food, good company.</span></div><small>Powered by DineBridge</small></footer>
    {cartCount > 0 && activeTab === 'menu' && <div className="floating-cart"><button onClick={() => setCartOpen(true)}><span className="floating-cart-count">{cartCount}</span><span>View your order</span><strong>{formatMoney(subtotal, currency)}</strong><ArrowRight size={19} /></button></div>}
    <nav className="mobile-nav" aria-label="Main navigation"><button className={activeTab === 'menu' ? 'active' : ''} onClick={() => setActiveTab('menu')}><UtensilsCrossed size={19} /><span>Menu</span></button><button className={activeTab === 'orders' ? 'active' : ''} onClick={() => setActiveTab('orders')}><Clock3 size={19} /><span>Orders</span></button><button onClick={() => setCartOpen(true)}><ShoppingBag size={19} /><span>Basket{cartCount ? ` (${cartCount})` : ''}</span></button></nav>
    {selectedItem && <ItemSheet key={selectedItem.id} item={selectedItem} currency={currency} onClose={() => setSelectedItem(null)} onAdd={addItem} />}
    {cartOpen && <CartSheet cart={cart} currency={currency} orderingEnabled={menu.ordering_enabled} onClose={() => setCartOpen(false)} onQuantity={changeQuantity} onSubmit={submitOrder} busy={submitBusy} error={submitError} hasAccess={hasAccess} demoMode={demo} />}
  </div>
}
