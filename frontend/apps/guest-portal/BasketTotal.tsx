import { useEffect, useState } from 'react'
import { api, ApiError } from '@dinebridge/api-client'
import type { CartLine } from '@dinebridge/types'
import { formatMoney, orderPayload } from '@dinebridge/ui/MenuBrowser'

type Quote = {
  revision: string
  subtotal_paise: number
  cgst_paise: number
  sgst_paise: number
  utgst_paise: number
  uses_utgst: boolean
  prices_include_tax: boolean
  rates_bp: number[]
  round_off_paise: number
  total_paise: number
}

export function useBasketQuote(cart: CartLine[], enabled: boolean, version: number) {
  // Notes don't affect prices. Never send them to the quote endpoint.
  const body = JSON.stringify({ lines: orderPayload(cart).lines.map(({ notes: _, ...line }) => line) })
  const [retry, setRetry] = useState(0)
  const key = enabled && cart.length ? JSON.stringify([body, version, retry]) : ''
  const [result, setResult] = useState<{ key: string; quote?: Quote; error?: ApiError }>()
  useEffect(() => {
    if (!key) { setResult(undefined); return }
    let live = true
    const timer = window.setTimeout(() => {
      api.post<Quote>('/api/v1/basket/quote', JSON.parse(body)).then(quote => {
        if (live) setResult({ key, quote })
      }).catch(error => { if (live) setResult({ key, error }) })
    }, 250)
    return () => { live = false; window.clearTimeout(timer) }
  }, [key, body])
  const current = result?.key === key ? result : undefined
  return { quote: current?.quote, error: current?.error, refresh: () => setRetry(value => value + 1) }
}

export function BasketTotal({ quote, error, refresh, currency }: ReturnType<typeof useBasketQuote> & { currency: string }) {
  if (error) return <div className="quote-error" role="alert">
    {error.code === 'BILLING_SETUP_REQUIRED' ? 'Ordering is paused until the restaurant finishes billing setup.' : error.message}
    <button type="button" onClick={refresh}>Retry</button>
  </div>
  if (!quote) return <p role="status" className="bill-note">Calculating total…</p>
  const rate = quote.rates_bp.length === 1 ? ` (${quote.rates_bp[0] / 200}%)` : ''
  const row = (label: string, amount: number) => <div className="basket-amount">
    <span>{label}</span><span>{formatMoney(amount, currency)}</span>
  </div>
  return <div className="basket-total" aria-live="polite">
    {row('Item subtotal', quote.subtotal_paise)}
    {quote.rates_bp.some(value => value > 0) && <>
      {row('CGST' + rate, quote.cgst_paise)}
      {row((quote.uses_utgst ? 'UTGST' : 'SGST') + rate, quote.sgst_paise + quote.utgst_paise)}
    </>}
    {quote.round_off_paise !== 0 && row('Rounding', quote.round_off_paise)}
    {row('Grand total', quote.total_paise)}
    <small data-testid="cart-tax-note">{quote.prices_include_tax ? 'GST included in item prices. ' : ''}For this order. The final bill combines all table orders and adjustments.</small>
  </div>
}
