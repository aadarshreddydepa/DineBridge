import { requestId } from './requestId'
import ThemeToggle from '@dinebridge/ui/ThemeToggle'
import { useEffect, useRef, useState, type CSSProperties } from 'react'
import { ArrowLeft, ArrowRight, Clock3, Coffee, Gamepad2, MapPin, ReceiptText, ShoppingBag, Sparkles, UtensilsCrossed } from 'lucide-react'
import { api, ApiError, bindAccess } from '@dinebridge/api-client'
import { useEventStream, type StreamEvent } from '@dinebridge/api-client/useEventStream'
import { demoConfig, demoMenu } from './demo'
import type { CartLine, Config, Menu, MenuItem, TableView, Variant } from '@dinebridge/types'
import type { GuestBill } from '@dinebridge/types/billing'
import { confirmAction } from '@dinebridge/ui/confirmAction'
import { BasketTotal, useBasketQuote } from './BasketTotal'
import RequestEditor from './RequestEditor'
import CallWaiter from './CallWaiter'
import GuestBillSection from './GuestBillSection'
import TableOrders from './TableOrders'
import GamesEntry from './GamesEntry'
import { CartSheet, ItemSheet, MenuList, formatMoney, addToCart, cartLineKey, orderPayload } from '@dinebridge/ui/MenuBrowser'

const params = new URLSearchParams(window.location.search)
const outletId = params.get('outlet') || ''
const demo = window.location.pathname === '/demo' || params.get('demo') === '1'
const initialKey = demo ? 'dinebridge:cart:demo' : ''

function readCart(storageKey: string): CartLine[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(storageKey) || '[]')
    return Array.isArray(parsed) ? parsed as CartLine[] : []
  } catch { return [] }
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
  const [selectedLineKey, setSelectedLineKey] = useState<string>()
  const [editingLine, setEditingLine] = useState<CartLine | null>(null)
  const [cartOpen, setCartOpen] = useState(window.location.hash === '#basket')
  function openBasket() {
    window.history.pushState({ basket: true }, '', '#basket')
    setCartOpen(true)
  }
  function closeBasket() {
    if (window.history.state?.basket) window.history.back()
    else {
      window.history.replaceState(null, '', window.location.pathname + window.location.search)
      setCartOpen(false)
    }
  }
  function openDish(item: MenuItem, line?: CartLine) {
    setSelectedLineKey(line?.key)
    if (!selectedItem) window.history.pushState({ dishOpen: true }, '')
    setSelectedItem(item)
  }
  function closeDish() {
    setSelectedItem(null)
    if (window.history.state?.dishOpen) window.history.back()
  }
  useEffect(() => {
    const leaveDish = () => {
      setEditingLine(null)
      setSelectedItem(null)
      setCartOpen(window.location.hash === '#basket')
    }
    window.addEventListener('popstate', leaveDish)
    return () => window.removeEventListener('popstate', leaveDish)
  }, [])

  const [storageKey, setStorageKey] = useState(initialKey)
  const [cart, setCart] = useState<CartLine[]>(() => initialKey ? readCart(initialKey) : [])
  const [accessChecked, setAccessChecked] = useState(demo)
  const [staleMenu, setStaleMenu] = useState(false)
  const [staleBill, setStaleBill] = useState(false)
  const [activeTab, setActiveTab] = useState<'menu' | 'orders' | 'games' | 'bill'>('menu')
  // The one snapshot of this table: its visit, every order of it, and its calls.
  const initialVisit = useRef('')
  const [tableView, setTableView] = useState<TableView | null>(null)
  // The table's estimate or bill, where DineBridge issues the outlet's bills (GET /api/v1/bill).
  const [guestBill, setGuestBill] = useState<GuestBill | null>(null)
  const billsHere = config?.billing?.mode === 'DINEBRIDGE'
  // A ref as well: polls and stream events run from older renders.
  const billsHereNow = useRef(false)
  billsHereNow.current = billsHere
  // Whether this page load found no table access (never scanned, or a visit that has ended).
  const [accessRefused, setAccessRefused] = useState(false)
  const [calling, setCalling] = useState(false)
  const [accessEnded, setAccessEnded] = useState('')
  const lastVisitStatus = useRef('')
  const lastVisitLive = useRef(false)  // whether the last snapshot had anything not cancelled
  // The table label the guest was last shown; a ref, because polls run from older renders.
  const knownLabel = useRef('')
  // Counts the snapshot requests: an answer that a later request has overtaken is not shown.
  const tableRequest = useRef(0)
  const [orderLoading, setOrderLoading] = useState(false)
  const [orderError, setOrderError] = useState('')
  const [submitBusy, setSubmitBusy] = useState(false)
  const [submitError, setSubmitError] = useState('')
  const [serviceMessage, setServiceMessage] = useState('')
  const [introOpen, setIntroOpen] = useState(() =>
    !window.matchMedia('(prefers-reduced-motion: reduce)').matches &&
    (params.get('intro') === '1' || !sessionStorage.getItem(`dinebridge:intro:${demo ? 'demo' : outletId}`)))

  useEffect(() => {
    if (demo || !outletId) return
    let live = true
    api.access().then(access => { if (live && access.outlet_id === outletId) { bindAccess(access.access_id)
      const key = `dinebridge:cart:${outletId}:${access.access_id}`
      setStorageKey(key); setCart(readCart(key))
      initialVisit.current = access.visit_id ?? ''
      knownLabel.current = access.table_label; setHasAccess(true); setTableLabel(access.table_label) } }).catch((error: ApiError) => {
      if (!live) return
      if (error.status === 401) setAccessRefused(true)
      else setLoadError(error.message)
    }).finally(() => { if (live) setAccessChecked(true) })
    return () => { live = false }
  }, [])

  // No access any more, perhaps because the bill was paid: the paid bill can still be read.
  // Asked once per page load, and only where DineBridge issues the outlet's bills.
  useEffect(() => {
    if (demo || !billsHere || !accessRefused) return
    let live = true
    api.bill().then(found => { if (live && found.bill) setGuestBill(found) }).catch(() => {})
    return () => { live = false }
  }, [billsHere, accessRefused])

  useEffect(() => {
    if (!introOpen || !config) return
    const timer = window.setTimeout(() => closeIntro(), 2400)
    return () => window.clearTimeout(timer)
  }, [introOpen, config])

  useEffect(() => {
    if (!storageKey) return
    try {
      if (cart.length) localStorage.setItem(storageKey, JSON.stringify(cart))
      else localStorage.removeItem(storageKey)
    } catch { setSubmitError('Browser storage is unavailable. Allow site data to order.') }
  }, [cart, storageKey])
  useEffect(() => {
    if (!selectedItem) return
    const oldOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => { document.body.style.overflow = oldOverflow }
  }, [selectedItem])

  // restartKey: the server reads the table's visit once, when the stream opens. While the table has
  // no visit the stream carries only menu changes, so it is reopened as soon as a visit appears.
  const visitId = tableView ? tableView.visit?.id ?? '' : initialVisit.current
  const streamStatus = useEventStream(hasAccess && !demo ? '/api/v1/events/stream' : null, onStreamEvent, { restartKey: visitId, pauseWhenHidden: true })
  // Subscribe before reading the first snapshot so there is no gap for missed
  // updates and no second bootstrap on stream.open. Never block on a slow stream.
  const menuRequest = useRef(0)
  const [snapshotReady, setSnapshotReady] = useState(false)
  const subscribed = useRef(false)
  useEffect(() => {
    if (demo || !accessChecked || snapshotReady) return
    if (!hasAccess || document.hidden || typeof EventSource === 'undefined' || import.meta.env.VITE_EVENT_STREAMS === '0') {
      setSnapshotReady(true)
      return
    }
    const timer = window.setTimeout(() => setSnapshotReady(true), 800)
    return () => window.clearTimeout(timer)
  }, [accessChecked, hasAccess, snapshotReady])

  useEffect(() => {
    if (!snapshotReady || !outletId) return
    let live = true
    const request = ++menuRequest.current
    Promise.all([api.config(outletId), api.menu(outletId)]).then(([cfg, catalog]) => {
      if (!live) return
      if (request === menuRequest.current) { setConfig(cfg); setMenu(catalog) }
      setLoading(false)
      document.title = `${cfg.display_name} · Menu`
    }).catch((error: Error) => { if (live) { setLoadError(error.message); setLoading(false) } })
    return () => { live = false }
  }, [snapshotReady])

  // Only this boolean drives the poll below, so connecting/down flips of a failing stream do not restart it.
  const streamLive = streamStatus === 'live'
  function refreshMenu() {
    const request = ++menuRequest.current
    api.menu(outletId).then(next => {
      if (request === menuRequest.current) { setMenu(next); setStaleMenu(false) }
    }).catch(() => { if (request === menuRequest.current) setStaleMenu(true) })
  }
  useEffect(() => {
    if (!snapshotReady || !outletId || (streamLive && !staleMenu)) return
    const pollMenu = () => {
      if (!document.hidden && !streamWork.current.menu) refreshMenu()
    }
    const timer = window.setInterval(pollMenu, 30000)
    // A subscribed guest resyncs on reconnect. Public menus have no stream.
    const onVisible = () => { if (!hasAccess) pollMenu() }
    document.addEventListener('visibilitychange', onVisible)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisible) }
  }, [snapshotReady, streamLive, staleMenu, hasAccess])

  const streamWork = useRef({ timer: 0, menu: false, orders: false })
  useEffect(() => () => window.clearTimeout(streamWork.current.timer), [])
  useEffect(() => {
    if (snapshotReady && hasAccess) void refreshTable()
  }, [snapshotReady, hasAccess])

  // A table response can beat the initial config. Fetch just the bill in
  // that case instead of reading the entire table a second time.
  useEffect(() => {
    if (!hasAccess || demo || !billsHere || !tableView) return
    const request = tableRequest.current
    api.bill().then(found => {
      if (request === tableRequest.current) { setGuestBill(found); setStaleBill(false) }
    }).catch(() => { if (request === tableRequest.current) setStaleBill(true) })
  }, [hasAccess, billsHere, tableView])

  // Stream opens already trigger a resync. Changing the polling interval must
  // not also fetch the table on each heartbeat transition or visit change.
  useEffect(() => {
    if (!snapshotReady || !hasAccess) return
    // Every 15 seconds until the table has a visit (another phone, or the team, may start it) and
    // whenever the stream is down; once a minute as a safety net while it is live.
    const timer = window.setInterval(() => {
      if (!document.hidden && !streamWork.current.orders && !orderLoading) void refreshTable()
    }, streamLive && visitId ? 60000 : 15000)
    return () => window.clearInterval(timer)
  }, [snapshotReady, hasAccess, streamLive, visitId, orderLoading])

  function closeIntro() { setIntroOpen(false); sessionStorage.setItem(`dinebridge:intro:${demo ? 'demo' : outletId}`, '1') }
  async function refreshTable() {
    // This read also covers changes queued before it started.
    streamWork.current.orders = false
    const request = ++tableRequest.current
    setOrderLoading(true)
    try {
      const view = await api.table()
      // A poll that started before a later refresh must not put an older picture back.
      if (request !== tableRequest.current) return
      // The party was moved: the table in the header changes without a new scan.
      if (knownLabel.current && view.table_label !== knownLabel.current) setServiceMessage(`You are now at ${view.table_label}.`)
      knownLabel.current = view.table_label
      setTableLabel(view.table_label); setTableView(view); setOrderError('')
      lastVisitStatus.current = view.visit?.status || ''
      lastVisitLive.current = view.orders.some(order => order.lines.some(line => line.cancelled_qty < line.quantity))
    } catch (error) {
      if (request !== tableRequest.current) return
      if ((error as ApiError).code === 'ACCESS_CHANGED') {
        setHasAccess(false); setTableView(null); setGuestBill(null); setAccessEnded((error as Error).message)
      } else if ((error as ApiError).status === 401) {
        // The access ended. The API says no more than 401, so the wording follows what this phone
        // last saw: a table still waiting to be confirmed was rejected; a confirmed one with
        // nothing live on it was released by the team (a bill needs something to bill); anything
        // else was settled.
        setAccessEnded(lastVisitStatus.current === 'PENDING'
          ? 'The team could not confirm this table. Please ask a team member, then scan the code again.'
          : lastVisitStatus.current === 'OPEN' && !lastVisitLive.current
            ? 'This table was cleared. Scan the table code again to start a new order.'
            : 'This visit has ended. Scan the table code again to order.')
        setHasAccess(false); setTableView(null)
        // Reading the bill is still allowed with an access that has ended: asked once, here. Only
        // when there is one does the message point to it (a table that was released has none).
        if (billsHereNow.current) api.bill().then(found => {
          setGuestBill(found)
          if (found.bill) setAccessEnded('This visit has ended. Your bill is under “Bill”. Scan the table code again to order.')
        }).catch(() => setGuestBill(null))
      } else setOrderError((error as Error).message)
    } finally { if (request === tableRequest.current) setOrderLoading(false) }
  }
  function onStreamEvent(event: StreamEvent) {
    // A burst of events (a reconnect can replay several) becomes one refetch of each kind.
    if (event.type === 'stream.open' && !subscribed.current) {
      subscribed.current = true
      if (!snapshotReady) { setSnapshotReady(true); return }
    }
    const work = streamWork.current
    // A stream that opens or resumes may have missed anything: menu changes too, since the
    // stream is closed while the tab is hidden.
    const reconnected = event.type === 'stream.open' || event.type === 'stream.resync'
    if (event.type === 'menu.changed' || reconnected) work.menu = true
    // A visit this phone never saw (the snapshot had not arrived yet) can only have been a
    // pending one: what it knows about a confirmed table must not be overwritten.
    if (event.type === 'visit.voided' && !lastVisitStatus.current) lastVisitStatus.current = 'PENDING'
    if (event.type !== 'menu.changed') work.orders = true
    window.clearTimeout(work.timer)
    work.timer = window.setTimeout(() => {
      if (work.menu) refreshMenu()
      // The config too: a manager switching games on or off reaches guests as menu.changed.
      if (work.menu) api.config(outletId).then(setConfig).catch(() => {})
      if (work.orders) void refreshTable()
      work.menu = work.orders = false
    }, 250)
  }
  function addItem(item: MenuItem, variant: Variant, optionIds: string[], notes: string, quantity: number) {
    if (submitBusy) return
    setCart(current => {
      const next = addToCart(current, item, variant, optionIds, notes, quantity)
      if (next === current) setSubmitError('Your order can contain up to 20 different items.')
      return next
    })
    setSubmitError('')
  }
  function saveRequest(notes: string) {
    const line = cart.find(entry => entry.key === editingLine?.key)
    if (!line || submitBusy) return 'Your basket changed. Please reopen the item.'
    const key = cartLineKey(line.offeringId, line.optionIds, notes)
    if (key === line.key) return
    const match = cart.find(entry => entry.key === key)
    if (match && match.quantity + line.quantity > 20) return 'Matching requests can have at most 20 portions. Reduce the quantity first.'
    setCart(match
      ? cart.filter(entry => entry !== line).map(entry => entry === match ? { ...entry, quantity: entry.quantity + line.quantity } : entry)
      : cart.map(entry => entry === line ? { ...entry, key, notes } : entry))
    if (selectedLineKey === line.key) setSelectedLineKey(key)
    setSubmitError('')
  }
  async function changeQuantity(key: string, change: number) {
    const target = cart.find(line => line.key === key)
    if (submitBusy || !target) return
    if (target.quantity + change <= 0) {
      if (cart.length === 1 && !await confirmAction('Remove last item', `Removing ${target.itemName} will empty your basket.`, { danger: true })) return
      if (selectedItem && selectedLineKey === key) closeDish()
    }
    setCart(current => current.map(line => line.key === key ? { ...line, quantity: Math.min(20, line.quantity + change) } : line).filter(line => line.quantity > 0))
    setSubmitError('')
  }
  function refreshBasketPrices() {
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
  }
  const quoteEnabled = cartOpen && !demo && hasAccess && !!menu?.ordering_enabled
  const pricing = useBasketQuote(cart, quoteEnabled, menu?.menu_version ?? 0)
  async function submitOrder() {
    if (!cart.length || demo || !storageKey || submitBusy || !pricing.quote) return
    setSubmitBusy(true); setSubmitError('')
    const payload = { ...orderPayload(cart), quote_revision: pricing.quote.revision }
    const signature = JSON.stringify({ lines: payload.lines })
    const pendingKey = storageKey + ':pending'
    let pending: { signature: string; id: string; revision?: string } | null = null
    try { pending = JSON.parse(localStorage.getItem(pendingKey) || 'null') } catch { /* ignore stale state */ }
    // A response may have been lost after the order was accepted. Replay the
    // original quote and id together so a later tax change cannot duplicate it.
    const retry = pending?.signature === signature ? pending : null
    const id = retry?.id ?? requestId()
    if (retry?.revision) payload.quote_revision = retry.revision
    try {
      localStorage.setItem(pendingKey, JSON.stringify({ signature, id, revision: payload.quote_revision }))
      await api.post('/api/v1/orders', payload, id)
      localStorage.removeItem(pendingKey)
      setCart([]); closeBasket(); setActiveTab('orders')
      await refreshTable()
    } catch (error) {
      const failure = error as ApiError
      if (failure.status && failure.status < 500) localStorage.removeItem(pendingKey)
      if (failure.code === 'QUOTE_CHANGED') {
        pricing.refresh()
        setSubmitError(failure.message)
      } else if (failure.code === 'PRICE_CHANGED') {
        refreshBasketPrices()
      } else if (failure.code === 'ITEM_UNAVAILABLE') {
        setSubmitError('An item is no longer available. Please remove it from your basket.')
        refreshMenu()
      } else setSubmitError(failure.message)
    } finally { setSubmitBusy(false) }
  }
  // One tap calls the team. Nothing here says that someone is coming: the pill in the header says
  // so once a waiter has answered, from the table snapshot.
  async function callTeam(kind: 'WAITER' | 'BILL', reasons: string[] = [], note = '') {
    setCalling(true); setServiceMessage('')
    try {
      await api.post('/api/v1/service-requests', { kind, reasons, note })
      if (kind === 'BILL') setServiceMessage(billsHereNow.current ? 'We have let the team know you are ready for the bill. You can view your bill here.' : 'We have let the team know you are ready for the bill.')
      if (kind === 'BILL') setActiveTab('bill')
      await refreshTable()
      return true
    } catch (error) { setServiceMessage((error as Error).message); return false }
    finally { setCalling(false) }
  }
  // Under STAFF_OPENS the basket waits on the phone until the team has opened the table.
  async function askToOpen() {
    if (await callTeam('WAITER')) { closeBasket(); setServiceMessage('We have asked the team to open your table. Your basket is kept; order as soon as they have.') }
  }

  const canPlay = !!config?.games?.enabled && hasAccess && !demo
  const canRequestBill = hasAccess && !!tableView?.orders.length && tableView.visit?.status !== 'PENDING'
  const canSeeBill = canRequestBill || !!guestBill?.bill || !!guestBill?.estimate
  const tab = (activeTab === 'games' && !canPlay) || (activeTab === 'bill' && !canSeeBill) ? 'menu' : activeTab
  const cartCount = cart.reduce((sum, line) => sum + line.quantity, 0)
  const waiterCall = tableView?.requests.find(request => request.kind === 'WAITER') || null
  const mustAskFirst = tableView?.visit_gate === 'STAFF_OPENS' && tableView.visit?.status !== 'OPEN' && tableView.visit?.status !== 'CHECKOUT'
  const theme = { '--brand': config?.primary_color || '#263b32', '--accent': config?.accent_color || '#d97a55' } as CSSProperties
  const currency = config?.currency || 'INR'
  const brandTagline = typeof config?.presentation?.tagline === 'string' ? config.presentation.tagline : 'EAT WELL. FEEL GOOD.'
  const heroKicker = typeof config?.presentation?.hero_kicker === 'string' ? config.presentation.hero_kicker : 'THE GOOD FOOD CLUB'
  const heroHeadline = typeof config?.presentation?.hero_headline === 'string' ? config.presentation.hero_headline : 'Stay a while.'
  const heroEmphasis = typeof config?.presentation?.hero_emphasis === 'string' ? config.presentation.hero_emphasis : 'Eat beautifully.'
  const heroCaption = typeof config?.presentation?.hero_caption === 'string' ? config.presentation.hero_caption : 'Fresh ingredients, thoughtful plates, and something lovely for every appetite.'

  if (!demo && !outletId) return <div className="setup-screen"><div className="setup-card"><div className="setup-icon"><UtensilsCrossed size={30} /></div><span className="eyebrow">WELCOME TO DINEBRIDGE</span><h1>Your table awaits.</h1><p>Scan the QR code on your table to open the restaurant's menu.</p><a className="primary-button" href="/demo">Preview the customer experience <ArrowRight size={18} /></a></div></div>
  if (loading || !accessChecked) return <div className="loading-screen"><div className="loading-logo"><UtensilsCrossed size={27} /></div><p>Preparing your menu…</p><div className="loading-line" /></div>
  if (loadError || !config || !menu) return <div className="setup-screen"><div className="setup-card"><span className="eyebrow">COULD NOT LOAD MENU</span><h1>Let's try that again.</h1><p>{loadError || 'This menu is unavailable right now.'}</p><button className="primary-button" onClick={() => window.location.reload()}>Retry <ArrowRight size={18} /></button></div></div>

  return <div className="app" style={theme}>
    <div className="guest-content" hidden={cartOpen}>
    {introOpen && <Intro name={config.display_name} onClose={closeIntro} />}
    <header className="site-header"><div className="header-inner"><div className="brand-lockup">{config.logo_url ? <img src={config.logo_url} alt={config.display_name} className="brand-logo" /> : <div className="brand-symbol"><UtensilsCrossed size={19} strokeWidth={1.7} /></div>}<div><span className="brand-name">{config.display_name}</span><span className="brand-subtitle">{brandTagline}</span></div></div><div className="header-actions"><ThemeToggle />
      <div className="guest-table-actions">
        {tableLabel && <span className="table-pill"><MapPin size={14} />{tableLabel}</span>}
        {hasAccess && !demo && <CallWaiter request={waiterCall} sending={calling} disabled={!hasAccess} onCall={(reasons, note) => callTeam('WAITER', reasons, note)} onBill={() => void callTeam('BILL')} />}
      </div>
      {hasAccess && <button type="button" className="header-play" onClick={() => setActiveTab('orders')}>Our table</button>}
      {canSeeBill && <button type="button" className="header-play" onClick={() => setActiveTab('bill')}>Bill</button>}
      {canPlay && <button type="button" className="header-play" onClick={() => setActiveTab('games')}>Play</button>}<button className="header-cart" onClick={openBasket} aria-label={`Open basket with ${cartCount} items`}><ShoppingBag size={20} strokeWidth={1.8} />{cartCount > 0 && <span className="cart-badge">{cartCount}</span>}</button></div></div></header>

    <main className="main-shell">
      {(staleMenu || (tab === 'bill' && staleBill)) && <div className="notice" role="status">Unable to refresh {staleMenu ? 'the menu' : 'your bill'}. Last known values shown. <button onClick={() => location.reload()}>Retry</button></div>}
      {accessEnded && <div className="notice" role="alert" data-testid="access-ended"><Clock3 size={18} /><span>{accessEnded}</span></div>}
      {tab === 'games' ? <GamesEntry tableView={tableView} onOpenTable={() => setActiveTab('orders')} /> : tab === 'menu' ? <>
        <section className="hero">
          <div className="hero-copy">
            <span className="hero-kicker"><span className="kicker-line" /> {heroKicker}</span>
            <h1>{heroHeadline}<br /><em>{heroEmphasis}</em></h1>
            <p>{heroCaption}</p>
            <button aria-label="Explore the menu" onClick={() => document.getElementById('menu-section')?.scrollIntoView({
              behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'
            })}><span>Explore the menu</span> <ArrowRight size={16} /></button>
          </div>
          <div className="hero-photo" aria-hidden="true">
            <img src={config.hero_url || '/images/hero.jpg'} alt="" onError={event => {
              if (event.currentTarget.getAttribute('src') !== '/images/hero.jpg') event.currentTarget.src = '/images/hero.jpg'
            }} />
            <div className="hero-stamp"><Sparkles size={17} /> {menu.categories.length}<br />{menu.categories.length === 1 ? 'category' : 'categories'}</div>
          </div>
        </section>
        <section id="menu-section" className="menu-section"><div className="section-heading"><div><span className="eyebrow">THE MENU</span><h2>What sounds good?</h2></div><span className="section-squiggle">✦</span></div>{(!menu.ordering_enabled || config.delay_message) && <div className="notice"><Clock3 size={18} /><span>{config.delay_message || menu.delay_message || 'Ordering is paused for now. You can still explore the menu.'}</span></div>}
          {menu.categories.some(group => group.items.length)
            ? <MenuList guestMenu menu={menu} currency={currency} cart={cart} onSelect={openDish}
                basket={{ change: changeQuantity, open: openBasket, busy: submitBusy }}
                onQuickAdd={(item, variant) => addItem(item, variant, [], '', 1)} />
            : <div className="guest-menu-empty" role="status">
                <UtensilsCrossed size={22} aria-hidden />
                <div><strong>No dishes available yet</strong><p>Ask the team about today’s menu.</p></div>
              </div>}
        </section>
        <section className="help-banner"><div className="help-art"><Coffee size={34} strokeWidth={1.1} /></div><div><span className="eyebrow">HERE FOR YOU</span><h3>Need a hand?</h3><p>Our team is always happy to help at your table.</p></div><button onClick={() => void callTeam('WAITER')} disabled={!hasAccess || demo || calling || !!waiterCall}>{waiterCall ? 'The team knows' : 'Call a waiter'} <ArrowRight size={17} /></button></section>{serviceMessage && <p className="service-message" role="status">{serviceMessage}</p>}
      </> : tab === 'bill' ? <section className="orders-page" data-testid="bill-page">
        <button type="button" className="back-link" onClick={() => setActiveTab('menu')}><ArrowLeft size={18} /> Back to menu</button>
        <h1>Table bill</h1>
        {!billsHere && tableView && <>
          <div className="order-total table-total" data-testid="table-subtotal"><span>Table subtotal</span><strong>{formatMoney(tableView.table_subtotal_paise, currency)}</strong></div>
          <p className="bill-note">Taxes and any service charges are handled by the restaurant at billing.</p>
        </>}
        <GuestBillSection data={guestBill} onPaymentChange={() => void api.bill().then(setGuestBill).catch(() => {})} />
        {canRequestBill && !guestBill?.bill && <div className="order-actions"><button type="button" disabled={calling} onClick={() => void callTeam('BILL')}><ReceiptText size={17} /> Ask for the bill</button></div>}
        {serviceMessage && <p className="service-message" role="status">{serviceMessage}</p>}
      </section> : <TableOrders view={tableView} loading={orderLoading} error={orderError} onBack={() => setActiveTab('menu')} />}
    </main>
    <footer className="site-footer"><div><span className="footer-symbol"><UtensilsCrossed size={17} /></span><strong>{config.display_name}</strong><span>Good food, good company.</span></div><small>Powered by DineBridge{config.billing?.legal && <span className="footer-legal" data-testid="legal-footer">{config.billing.legal.legal_name}{config.billing.legal.gstin ? ` · GSTIN ${config.billing.legal.gstin}` : ''} · FSSAI Lic. No. {config.billing.legal.fssai_number}</span>}</small></footer>
    <nav className="mobile-nav" aria-label="Main navigation">
      <button className={tab === 'menu' ? 'active' : ''} onClick={() => setActiveTab('menu')}><UtensilsCrossed size={19} /><span>Menu</span></button>
      <button className={tab === 'orders' ? 'active' : ''} onClick={() => setActiveTab('orders')}><Clock3 size={19} /><span>Our table</span></button>
      {canPlay && <button type="button" data-testid="play-tab" className={tab === 'games' ? 'active' : ''} onClick={() => setActiveTab('games')}><Gamepad2 size={19} /><span>Play</span></button>}
      {canSeeBill && <button data-testid="bill-tab" className={tab === 'bill' ? 'active' : ''} onClick={() => setActiveTab('bill')}><ReceiptText size={19} /><span>Bill</span></button>}
      <button onClick={openBasket}><ShoppingBag size={19} /><span>Basket{cartCount ? ` (${cartCount})` : ''}</span></button>
    </nav>
    </div>
    {selectedItem && <ItemSheet key={selectedItem.id} item={selectedItem} currency={currency} page={{
      menu, onSelect: openDish, onEdit: setEditingLine, fromBasket: cartOpen,
      line: cart.find(entry => entry.key === selectedLineKey), onQuantity: changeQuantity,
    }} onClose={closeDish} onAdd={addItem} />}
    {editingLine && <RequestEditor line={editingLine} onSave={saveRequest} onClose={() => setEditingLine(null)} />}
    {cartOpen && <CartSheet cart={cart}
      totals={quoteEnabled ? <BasketTotal {...pricing} currency={currency}
        refresh={pricing.error?.code === 'PRICE_CHANGED' ? refreshBasketPrices : pricing.refresh} /> : undefined}
      awaitingTotal={quoteEnabled && !pricing.quote}
      onEdit={setEditingLine} onBrowse={() => { setActiveTab('menu'); closeBasket() }} onInspect={line => {
      const dish = menu.categories.flatMap(group => group.items).find(item => item.id === line.itemId)
      if (dish) openDish(dish, line)
      else setSubmitError('This dish is no longer on the menu. Please remove it from your basket.')
    }} currency={currency} orderingEnabled={menu.ordering_enabled} onClose={closeBasket} onQuantity={changeQuantity} onSubmit={mustAskFirst ? () => void askToOpen() : submitOrder} submitLabel={mustAskFirst ? 'Ask the team to open your table' : pricing.quote ? `Place order · ${formatMoney(pricing.quote.total_paise, currency)}` : undefined} busy={submitBusy || calling} error={submitError} hasAccess={hasAccess} demoMode={demo} taxNote={billsHere ? (config.billing?.prices_include_tax ? 'Prices include GST' : 'GST extra as applicable') : undefined} />}
  </div>
}
