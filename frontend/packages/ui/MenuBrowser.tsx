import Picker from './Picker'
import { type ReactNode, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, Check, ListFilter, Clock3, Flame, Leaf, Minus, Pencil, Plus, Search, ShoppingBag, UtensilsCrossed, X } from 'lucide-react'
import type { CartLine, Menu, MenuItem, ModifierGroup, Variant } from '@dinebridge/types'
import ImageLightbox, { type LightboxImage } from './ImageLightbox'
import './menu-browser.css'

// The menu as guests browse it, shared by the guest app (App.tsx) and by staff entering an order
// for a table (staff/StaffOrder.tsx). The basket itself belongs to whoever uses these pieces.

export function formatMoney(paise: number, currency: string) {
  return new Intl.NumberFormat('en-IN', { style: 'currency', currency, maximumFractionDigits: paise % 100 ? 2 : 0 }).format(paise / 100)
}

function dietaryLabel(type: MenuItem['dietary_type']) {
  if (type === 'VEGAN') return 'Vegan'
  if (type === 'VEGETARIAN') return 'Vegetarian'
  if (type === 'NON_VEGETARIAN') return 'Non-veg'
  return ''
}

function itemPrice(item: MenuItem) {
  return Math.min(...item.variants.map(variant => variant.price_paise))
}

function optionGroupValid(group: ModifierGroup, selected: string[]) {
  const count = group.options.filter(option => selected.includes(option.id)).length
  return count >= group.min_choices && count <= group.max_choices
}

function FoodImage({ item, className = '', url }: { item: MenuItem; className?: string; url?: string | null }) {
  const [failed, setFailed] = useState(false)
  const source = url === undefined ? item.image_url : url
  return source && !failed
    ? <img className={className} src={source} alt={item.name} loading="lazy" onError={() => setFailed(true)} />
    : <div className={`image-fallback ${className}`} aria-label={item.name}><UtensilsCrossed size={33} strokeWidth={1.2} /></div>
}

function RequestButton({ line, onEdit, disabled }: {
  line: CartLine; onEdit: (line: CartLine) => void; disabled?: boolean
}) {
  return <button type="button" className="basket-request" disabled={disabled} onClick={() => onEdit(line)}
    aria-label={`${line.notes ? 'Edit' : 'Add'} special request for ${line.itemName}`}>
    {line.notes && <span>“{line.notes}”</span>}
    <strong><Pencil size={14} aria-hidden />{line.notes ? 'Edit' : 'Add special request'}</strong>
  </button>
}

export function ItemSheet({ item, currency, onClose, onAdd, page }: {
  page?: { menu: Menu; onSelect: (item: MenuItem) => void; line?: CartLine; fromBasket?: boolean; onEdit: (line: CartLine) => void; onQuantity: (key: string, delta: number) => void }
  item: MenuItem; currency: string; onClose: () => void; onAdd: (item: MenuItem, variant: Variant, options: string[], notes: string, quantity: number) => void }) {
  const line = page?.line
  const [variant, setVariant] = useState(item.variants[0])
  const [photoIndex, setPhotoIndex] = useState(0)
  const [options, setOptions] = useState<string[]>([])
  const [notes, setNotes] = useState('')
  const minimum = page ? 0 : 1
  const [quantity, setQuantity] = useState(minimum)
  const valid = variant.modifier_groups.every(group => optionGroupValid(group, options))
  const optionCost = variant.modifier_groups.flatMap(group => group.options).filter(option => options.includes(option.id)).reduce((sum, option) => sum + option.price_delta_paise, 0)

  function toggleOption(group: ModifierGroup, id: string) {
    if (options.includes(id)) { setOptions(options.filter(option => option !== id)); return }
    const groupIds = group.options.map(option => option.id)
    const selectedGroup = options.filter(option => groupIds.includes(option))
    if (group.max_choices === 1) setOptions([...options.filter(option => !groupIds.includes(option)), id])
    else if (selectedGroup.length < group.max_choices) setOptions([...options, id])
  }

  const dialog = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])

  const category = page?.menu.categories.find(group => group.items.some(dish => dish.id === item.id))
  const related = page ? [category, ...page.menu.categories.filter(group => group !== category)]
    .flatMap(group => group?.items ?? [])
    .filter(dish => dish.id !== item.id && (dish.dietary_type === item.dietary_type ||
      (item.dietary_type === 'VEGETARIAN' && dish.dietary_type === 'VEGAN'))).slice(0, 4) : []

  const content = <section className="sheet item-sheet" role={page ? undefined : 'dialog'} aria-modal={page ? undefined : true} aria-label={item.name}>
      {page ? <header className="dish-page-header">
        <button className="sheet-close" onClick={onClose} aria-label={page.fromBasket ? 'Back to basket' : 'Back to menu'}><ArrowLeft size={21} /></button>
        <strong>{category?.name || 'Menu'}</strong>
      </header> : <>
        <div className="sheet-handle" />
        <button className="sheet-close" onClick={onClose} aria-label="Close item"><X size={20} /></button>
      </>}
      <div className="detail-image-wrap"><FoodImage key={(item.image_urls || [item.image_url])[photoIndex] || 'fallback'} item={item} url={(item.image_urls || [item.image_url])[photoIndex]} className="detail-image" /></div>
      {(item.image_urls?.length || 0) > 1 && <div className="detail-photo-strip" aria-label="Dish photos">{item.image_urls!.map((url, index) => <button key={url} className={photoIndex === index ? 'selected' : ''} onClick={() => setPhotoIndex(index)} aria-label={`Show photo ${index + 1}`}><img src={url} alt="" /></button>)}</div>}
      <div className="sheet-body">
        <div className="detail-topline"><strong>{formatMoney(line?.unitPrice ?? (variant.price_paise + optionCost), currency)}</strong><span className="dietary-detail"><span className={`diet-dot ${item.dietary_type.toLowerCase()}`} />{dietaryLabel(item.dietary_type)}</span></div>
        <h2>{item.name}</h2>
        <p className="detail-description">{item.description}</p>
        {!!item.allergens.length && <p className="allergen-note">Contains: {item.allergens.join(', ')}</p>}
        {line ? <section className="basket-selection">
          <h3>In your basket</h3>
          <p>{line.quantity} × {line.variantName} <strong>{formatMoney(line.unitPrice * line.quantity, currency)}</strong></p>
          {line.optionNames.length > 0 && <p>{line.optionNames.join(', ')}</p>}
          {page && <RequestButton line={line} onEdit={page.onEdit} />}
        </section> : <>
          {item.variants.length > 1 && <div className="choice-section"><div className="choice-heading"><h3>Choose your size</h3><span>Pick one</span></div><div className="variant-list">{item.variants.map(option => <button key={option.id} className={`variant-choice ${variant.id === option.id ? 'selected' : ''}`} onClick={() => { setVariant(option); setOptions([]) }}><span>{option.name}</span><span>{formatMoney(option.price_paise, currency)} {variant.id === option.id && <Check size={17} />}</span></button>)}</div></div>}
          {variant.modifier_groups.map(group => <div className="choice-section" key={group.id}><div className="choice-heading"><h3>{group.name}</h3><span>{group.min_choices ? `Choose ${group.min_choices}${group.max_choices > group.min_choices ? `–${group.max_choices}` : ''}` : 'Optional'}</span></div><div className="variant-list">{group.options.map(option => <button key={option.id} className={`variant-choice ${options.includes(option.id) ? 'selected' : ''}`} onClick={() => toggleOption(group, option.id)}><span>{option.name}</span><span>{option.price_delta_paise ? `+${formatMoney(option.price_delta_paise, currency)}` : 'Included'} {options.includes(option.id) && <Check size={17} />}</span></button>)}</div></div>)}
          <label className="notes-label" htmlFor="item-notes">Any special requests?</label>
          <textarea id="item-notes" maxLength={300} placeholder="Visible to your table and the kitchen" value={notes} onChange={event => setNotes(event.target.value)} />
        </>}
        {page && related.length > 0 && <section className="dish-related">
          <h3>More to explore</h3>
          <div>{related.map(dish => <button type="button" key={dish.id} onClick={() => page.onSelect(dish)}>
            <FoodImage item={dish} />
            <strong>{dish.name}</strong>
            <span>{dish.variants.length > 1 && 'From '}{formatMoney(itemPrice(dish), currency)}</span>
          </button>)}</div>
        </section>}
      </div>
      {line && page ? <div className="sheet-action">
        <div className="quantity" role="group" aria-label="Basket quantity">
          <button aria-label="Decrease quantity" onClick={() => page.onQuantity(line.key, -1)}><Minus size={18} /></button>
          <span aria-live="polite">{line.quantity}</span>
          <button aria-label="Increase quantity" disabled={line.quantity >= 20}
            onClick={() => page.onQuantity(line.key, 1)}><Plus size={18} /></button>
        </div>
        <button className="primary-button flex-button" onClick={onClose}>Return to basket <ShoppingBag size={18} /></button>
      </div> : <div className="sheet-action">
        <div className="quantity" role="group" aria-label="Quantity to add">
          <button disabled={quantity <= minimum} onClick={() => setQuantity(quantity - 1)} aria-label="Decrease quantity"><Minus size={18} /></button>
          <span aria-live="polite">{quantity}</span>
          <button disabled={quantity >= 20} onClick={() => setQuantity(quantity + 1)} aria-label="Increase quantity"><Plus size={18} /></button>
        </div>
        <button className="primary-button flex-button" disabled={!valid}
          onClick={() => { onAdd(item, variant, options, notes.trim(), quantity || 1); onClose() }}>
          {quantity === 0 ? 'Add item' : <>Add to order <span>{formatMoney((variant.price_paise + optionCost) * quantity, currency)}</span></>}
        </button>
      </div>}
    </section>

  if (page) return <dialog ref={dialog} className="dish-page" aria-label={item.name}
    onCancel={event => { event.preventDefault(); onClose() }}>{content}</dialog>
  return <div className="sheet-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onClose() }}>
    {content}
  </div>
}

export function CartSheet({ cart, totals, awaitingTotal, onEdit, onBrowse, onInspect, currency, orderingEnabled, onClose, onQuantity, onSubmit, busy, error, hasAccess, demoMode, submitLabel, taxNote, docked = false }: { totals?: ReactNode; awaitingTotal?: boolean; onEdit?: (line: CartLine) => void; onBrowse?: () => void; onInspect?: (line: CartLine) => void; cart: CartLine[]; currency: string; orderingEnabled: boolean; onClose: () => void; onQuantity: (key: string, change: number) => void; onSubmit: () => void; busy: boolean; error: string; hasAccess: boolean; demoMode: boolean; submitLabel?: string; taxNote?: string; docked?: boolean }) {
  const subtotal = cart.reduce((sum, line) => sum + line.unitPrice * line.quantity, 0)
  const itemCount = cart.reduce((total, line) => total + line.quantity, 0)
  const standalone = !!onBrowse
  const panel = <section className="sheet cart-sheet" role={standalone ? 'main' : docked ? 'region' : 'dialog'} aria-modal={standalone || docked ? undefined : true} aria-label="Your order">
      {standalone ? <header className="cart-header">
        <button type="button" className="icon-button" aria-label="Go back" onClick={onClose}><ArrowLeft size={21} /></button>
        <h1>Your basket</h1>
        {itemCount > 0 && <span>{itemCount} {itemCount === 1 ? 'item' : 'items'}</span>}
      </header> : docked ? <div className="cart-header"><h2>Order summary</h2><span>{itemCount} {itemCount === 1 ? 'item' : 'items'}</span></div> : <>
        <div className="sheet-handle" />
        <div className="cart-header"><h2>Your order</h2><button className="icon-button" onClick={onClose} aria-label="Close cart"><X size={21} /></button></div>
      </>}
      <div className="cart-body">{cart.length ? cart.map(line => <div className="cart-line" key={line.key}><div className="cart-line-image">{line.itemImage ? <img src={line.itemImage} alt="" /> : <UtensilsCrossed size={24} />}</div><div className="cart-line-main"><h3>{onInspect
          ? <button type="button" className="basket-details" disabled={busy} onClick={() => onInspect(line)}
              aria-label={`View details for ${line.itemName}`}>{line.itemName}</button>
          : line.itemName}</h3><p>{line.variantName}{line.optionNames.length ? ` · ${line.optionNames.join(', ')}` : ''}</p>
          {onEdit ? <RequestButton line={line} onEdit={onEdit} disabled={busy} /> : line.notes && <small>“{line.notes}”</small>}
          <div className="cart-line-bottom"><strong>{formatMoney(line.unitPrice * line.quantity, currency)}</strong><div className="quantity small"><button disabled={busy} onClick={() => onQuantity(line.key, -1)} aria-label={`Remove one ${line.itemName}`}><Minus size={15} /></button><span>{line.quantity}</span><button disabled={busy} onClick={() => onQuantity(line.key, 1)} aria-label={`Add one ${line.itemName}`}><Plus size={15} /></button></div></div></div></div>) : docked ? <div className="empty-cart">
        <ShoppingBag size={30} aria-hidden /><h3>No items yet</h3><p>Choose a dish to start this order.</p>
      </div> : <div className="empty-cart"><ShoppingBag size={38} strokeWidth={1.3} /><h3>Nothing in your basket yet</h3><p>Choose a dish from the menu to begin.</p><button className="secondary-button" onClick={onBrowse ?? onClose}>Browse the menu</button></div>}</div>
      {!!cart.length && <div className="cart-footer">{totals ?? <><div className="bill-row"><span>Subtotal</span><strong>{formatMoney(subtotal, currency)}</strong></div><p className="bill-note" data-testid="cart-tax-note">{taxNote || 'Taxes and any service charges are handled by the restaurant at billing.'}</p></>}{error && <p className="inline-error" role="alert">{error}</p>}{!hasAccess && !demoMode && <p className="inline-error">Scan your table's QR code to place this order.</p>}{demoMode && <p className="demo-note">Preview mode · orders are disabled.</p>}<button className="primary-button checkout-button" disabled={!orderingEnabled || !hasAccess || demoMode || busy || awaitingTotal} onClick={onSubmit}>{busy ? submitLabel && !standalone ? 'One moment…' : 'Placing your order…' : !orderingEnabled ? 'Ordering paused' : submitLabel || 'Place order'} <ArrowRight size={18} /></button></div>}
    </section>
  if (standalone) return panel
  if (docked) return <aside className="order-summary">{panel}</aside>
  return <div className="sheet-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onClose() }}>{panel}</div>
}

export function cartLineKey(offeringId: string, sortedOptions: string[], notes: string) {
  return JSON.stringify([offeringId, sortedOptions, notes])
}

// A basket with one more selection in it. The same dish with the same options and note is one
// line. Returns the basket it was given, unchanged, when a 21st different line would be needed.
export function addToCart(cart: CartLine[], item: MenuItem, variant: Variant, optionIds: string[], notes: string, quantity: number): CartLine[] {
  const sorted = [...optionIds].sort()
  const key = cartLineKey(variant.offering_id, sorted, notes)
  if (cart.some(line => line.key === key)) return cart.map(line => line.key === key ? { ...line, quantity: Math.min(20, line.quantity + quantity) } : line)
  if (cart.length >= 20) return cart
  const selected = variant.modifier_groups.flatMap(group => group.options).filter(option => sorted.includes(option.id))
  const unitPrice = variant.price_paise + selected.reduce((sum, option) => sum + option.price_delta_paise, 0)
  return [...cart, { key, itemId: item.id, itemName: item.name, itemImage: item.image_url, variantName: variant.name, offeringId: variant.offering_id, expectedVersion: variant.version, basePrice: variant.price_paise, unitPrice, optionIds: sorted, optionNames: selected.map(option => option.name), notes, quantity }]
}

// The body of POST /api/v1/orders and of POST /api/v1/staff/tables/{id}/orders.
export function orderPayload(cart: CartLine[]) {
  return { lines: cart.map(line => ({ offering_id: line.offeringId, quantity: line.quantity, expected_version: line.expectedVersion, expected_price_paise: line.basePrice, option_ids: line.optionIds, notes: line.notes })) }
}

// Search, the veg / non-veg switch, the category tabs and the dishes. It keeps its own filters.
export function MenuList({ menu, currency, onSelect, cart, onQuickAdd, basket, guestMenu = false }: {
  guestMenu?: boolean
  basket?: { change: (key: string, delta: number) => void; open: () => void; busy: boolean }
  onQuickAdd?: (item: MenuItem, variant: Variant) => void
  cart?: CartLine[]; menu: Menu; currency: string; onSelect: (item: MenuItem) => void }) {
  const [photo, setPhoto] = useState<LightboxImage | null>(null)
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState('all')
  const quantities = new Map<string, number>()
  for (const line of cart ?? []) quantities.set(line.itemId, (quantities.get(line.itemId) ?? 0) + line.quantity)
  const [diet, setDiet] = useState<'veg' | 'nonveg'>('veg')
  const filtered = useMemo(() => menu.categories.map(group => ({ ...group, items: group.items.filter(item => (category === 'all' || category === group.id) && (item.dietary_type === 'UNSPECIFIED' || (diet === 'veg' ? item.dietary_type === 'VEGETARIAN' || item.dietary_type === 'VEGAN' : item.dietary_type === 'NON_VEGETARIAN')) && `${item.name} ${item.description}`.toLowerCase().includes(search.toLowerCase().trim())) })).filter(group => group.items.length), [menu, category, diet, search])
  return <>
    <ImageLightbox image={photo} onClose={() => setPhoto(null)} />
    <div className="menu-filters">
      <div className="menu-controls"><label className="search-box"><Search size={20} /><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search menu" aria-label="Search the menu" />{search && <button onClick={() => setSearch('')} aria-label="Clear search"><X size={16} /></button>}</label>
        <div className="diet-options" role="group" aria-label="Menu preference">
          <button aria-pressed={diet === 'veg'} onClick={() => setDiet('veg')}><Leaf size={16} />Veg</button>
          <button aria-pressed={diet === 'nonveg'} onClick={() => setDiet('nonveg')}><Flame size={16} />Non-veg</button>
        </div>
      </div>
      {!guestMenu && <Picker className="menu-category-select" aria-label="Menu category" heading="Menu categories"
        icon={<ListFilter size={18} aria-hidden />} value={category} onChange={event => setCategory(event.target.value)}>
        <option value="all">All dishes</option>
        {menu.categories.map(entry => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
      </Picker>}
    </div>
    {!guestMenu && (search || category !== 'all') && filtered.length > 0 && <button type="button" className="reset-menu" onClick={() => {
      setSearch('')
      setCategory('all')
    }}>Clear search and category</button>}
    <div className="categories" role="group" aria-label="Menu categories" onClick={event => {
      const row = event.currentTarget
      const pill = event.target
      if (!guestMenu || !(pill instanceof HTMLButtonElement)) return
      // The row stays at the top while the dishes scroll. Choosing from it starts that list at its top.
      const above = row.previousElementSibling?.getBoundingClientRect().bottom ?? 0
      if (above < 0) window.scrollBy({ top: above, behavior: 'instant' })
      if (row.scrollWidth <= row.clientWidth) return
      row.scrollBy({ left: pill.getBoundingClientRect().left - row.getBoundingClientRect().left
        + (pill.offsetWidth - row.clientWidth) / 2 })
    }}>
      <button className={category === 'all' ? 'active' : ''} aria-pressed={category === 'all'} onClick={() => setCategory('all')}>All dishes</button>
      {menu.categories.map(group => <button key={group.id} className={category === group.id ? 'active' : ''}
        aria-pressed={category === group.id} onClick={() => setCategory(group.id)}>{group.name}</button>)}
    </div>
    {filtered.length ? filtered.map(group => <section className="category-block" key={group.id}>
      <div className="category-heading"><h3>{group.name}</h3>
        <span>{group.items.length} {group.items.length === 1 ? 'dish' : 'dishes'}</span>
      </div>
      <div className="dish-grid">{group.items.map(item => {
        const count = quantities.get(item.id)
        const lines = count && basket ? cart?.filter(line => line.itemId === item.id) : undefined
        const single = lines?.length === 1 ? lines[0] : undefined
        function adjust(delta: number) {
          if (single) basket?.change(single.key, delta)
          else basket?.open()
        }
        const variant = item.variants[0]
        const quick = onQuickAdd && item.variants.length === 1 && variant.modifier_groups.every(group => group.min_choices === 0)
        return <article className="dish-card" key={item.id} data-ordered={!!count}>
          {item.image_url && <button type="button" className="dish-image-button"
            onClick={() => guestMenu ? onSelect(item) : setPhoto({ url: item.image_url!, alt: item.name })}
            aria-label={guestMenu ? `View details for ${item.name}` : `View photo of ${item.name}`}>
            <FoodImage item={item} className="dish-image" />
          </button>}
          <div className="dish-content">
            <div className="dish-topline">
              <span className={`diet-badge ${item.dietary_type.toLowerCase()}`}><span className="diet-dot" />{dietaryLabel(item.dietary_type) || 'Unspecified'}</span>
              {item.variants[0]?.estimate_max_minutes != null && <span className="time-label"><Clock3 size={13} />{item.variants[0].estimate_max_minutes} min</span>}
            </div>
            <h4><button className="dish-name" onClick={() => onSelect(item)}>{item.name}</button></h4>
            <p>{item.description}</p>
            <div className="dish-bottom">
              <div>{item.variants.length > 1 && <span>from</span>}<strong>{formatMoney(itemPrice(item), currency)}</strong></div>
              {count && basket ? <span className="dish-stepper" role="group" aria-label={`Basket quantity for ${item.name}`}>
                <button type="button" aria-label={`Remove one ${item.name}`} disabled={basket.busy} onClick={() => adjust(-1)}><Minus size={18} /></button>
                <output>{count}</output>
                <button type="button" aria-label={`Add one ${item.name}`} disabled={basket.busy || single?.quantity === 20} onClick={() => adjust(1)}><Plus size={18} /></button>
              </span> : <>
                {count && <span className="ordered-quantity">{count} added</span>}
                <button type="button" disabled={basket?.busy} onClick={() => quick ? onQuickAdd(item, variant) : onSelect(item)}
                  aria-label={`Add ${item.name}`}>
                  <span className="dish-add-label">Add</span><Plus size={19} strokeWidth={2.1} />
                </button>
              </>}
            </div>
          </div>
        </article>
      })}</div>
    </section>) : <div className="empty-results"><Search size={27} /><h3>No dishes found</h3><p>Try another search or category.</p><button onClick={() => { setSearch(''); setCategory('all') }}>Clear search</button></div>}
  </>
}
