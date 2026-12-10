import { useEffect, useRef, useState, type FormEvent } from 'react'
import { api } from '../api'
import { paiseFrom, percent, rupees } from '../money'
import './guest-checkout.css'

type Checkout = { enabled: boolean; due_paise: number; available_paise: number; allow_part_payment: boolean;
  tip_enabled: boolean; tip_presets_bp: number[]; tip_max_paise: number; attempt: Attempt | null }
type Attempt = { id: string; status: string; amount_paise: number; tip_paise: number; key_id: string | null;
  provider_order_id: string | null; currency: string; expires_at: string; failure_code: string | null }
type Callback = { razorpay_order_id: string; razorpay_payment_id: string; razorpay_signature: string }
type CheckoutOptions = { key: string; order_id: string; amount: number; currency: string; name: string
  handler: (result: Callback) => void; modal: { ondismiss: () => void } }
type Gateway = new (options: CheckoutOptions) => { open: () => void; on: (event: string, callback: () => void) => void }
type ProviderWindow = Window & { Razorpay?: Gateway }

let script: Promise<Gateway> | undefined
function loadGateway(): Promise<Gateway> {
  const provider = (window as ProviderWindow).Razorpay
  if (provider) return Promise.resolve(provider)
  if (script) return script
  script = new Promise<Gateway>((resolve, reject) => {
    const element = document.createElement('script')
    const fail = () => {
      window.clearTimeout(timeout)
      element.remove()
      reject(new Error('Checkout could not load. Try again or ask the restaurant to help.'))
    }
    const timeout = window.setTimeout(fail, 15000)
    element.src = 'https://checkout.razorpay.com/v1/checkout.js'
    element.async = true
    element.onload = () => {
      window.clearTimeout(timeout)
      const loaded = (window as ProviderWindow).Razorpay
      if (loaded) resolve(loaded)
      else fail()
    }
    element.onerror = fail
    document.head.appendChild(element)
  }).catch(error => { script = undefined; throw error })
  return script
}

const PATH = '/api/v1/bill/pay'
const active = (attempt: Attempt | null) => attempt?.status === 'CREATED' || attempt?.status === 'PENDING'

export default function GuestCheckout({ restaurant, onChanged }: { restaurant: string; onChanged: () => void }) {
  const [config, setConfig] = useState<Checkout | null>(null)
  const [attempt, setAttempt] = useState<Attempt | null>(null)
  const [amount, setAmount] = useState('')
  const [tip, setTip] = useState(0)
  const [customTip, setCustomTip] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [note, setNote] = useState('')
  const key = useRef<{ value: string; amount: number; tip: number } | null>(null)
  const lastChanged = useRef('')
  const checkoutOpen = useRef(false)

  async function refresh() {
    const result = await api.get<Checkout>(PATH)
    setConfig(result)
    if (result.attempt) setAttempt(result.attempt)
  }

  useEffect(() => { void refresh().catch(failure => setError((failure as Error).message)) }, [])

  function apply(next: Attempt) {
    setAttempt(next)
    if (next.status === 'CAPTURED' && lastChanged.current !== next.id) {
      lastChanged.current = next.id
      setNote('Your payment was confirmed.')
      onChanged()
      void refresh().catch(() => {})
    } else if (next.status === 'UNAPPLIED') {
      setNote('This payment could not be applied. The restaurant will return it through the original payment method.')
    }
  }

  useEffect(() => {
    if (!attempt || !active(attempt)) return
    const timer = window.setInterval(() => {
      if (!document.hidden) void api.get<Attempt>(`${PATH}/attempts/${attempt.id}`).then(apply).catch(() => {})
    }, 4000)
    return () => window.clearInterval(timer)
  }, [attempt?.id, attempt?.status]) // eslint-disable-line react-hooks/exhaustive-deps

  async function action(name: 'recheck' | 'cancel', current: Attempt) {
    setBusy(true); setError('')
    try {
      apply(await api.post<Attempt>(`${PATH}/attempts/${current.id}/${name}`, {}))
      if (name === 'cancel') { key.current = null; await refresh() }
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  async function open(current: Attempt) {
    if (checkoutOpen.current || !current.key_id || !current.provider_order_id) return
    const Gateway = await loadGateway()
    let confirming = false
    const instance = new Gateway({
      key: current.key_id, order_id: current.provider_order_id, currency: current.currency,
      amount: current.amount_paise + current.tip_paise, name: restaurant,
      handler: result => {
        confirming = true
        checkoutOpen.current = false
        setBusy(true); setNote('Confirming your payment…')
        void api.post<Attempt>(`${PATH}/attempts/${current.id}/confirm`, {
          provider_order_id: result.razorpay_order_id, provider_payment_id: result.razorpay_payment_id, signature: result.razorpay_signature,
        }).then(next => {
          apply(next)
          if (next.status === 'PENDING') setNote('Your payment is awaiting confirmation.')
        }).catch(failure => setError((failure as Error).message)).finally(() => setBusy(false))
      },
      modal: { ondismiss: () => {
        checkoutOpen.current = false
        if (!confirming) { setBusy(false); setNote('Checkout closed. Check this payment before starting a new one.') }
      } },
    })
    instance.on('payment.failed', () => setNote('Payment was declined. You can retry in the same checkout.'))
    checkoutOpen.current = true
    try { instance.open() } catch (failure) { checkoutOpen.current = false; throw failure }
  }

  async function pay(event: FormEvent) {
    event.preventDefault()
    if (!config?.enabled || busy) return
    setBusy(true); setError(''); setNote('')
    try {
      let current = attempt
      if (!active(current)) {
        const value = amount ? paiseFrom(amount) : config.available_paise
        const chosenTip = customTip ? paiseFrom(customTip) : tip
        if (!value || value < 100 || value > config.available_paise) throw new Error('Choose an available amount of at least ₹1.00.')
        if (chosenTip == null || chosenTip > config.tip_max_paise) throw new Error(`Choose a tip up to ${rupees(config.tip_max_paise)}.`)
        if (!key.current || key.current.amount !== value || key.current.tip !== chosenTip) key.current = { value: crypto.randomUUID(), amount: value, tip: chosenTip }
        current = await api.post<Attempt>(`${PATH}/attempts`, { amount_paise: value, tip_paise: chosenTip }, key.current.value)
        apply(current)
      }
      if (current?.key_id && current.provider_order_id) { await open(current); return }
      setNote('The payment is being prepared. Check its status before trying again.')
    } catch (failure) { setError((failure as Error).message) }
    setBusy(false)
  }

  if (!config?.enabled && !error) return null
  const paying = active(attempt)
  const value = amount ? (paiseFrom(amount) || 0) : config?.available_paise || 0
  return <section className="guest-checkout" aria-label="Online payment">
    {config?.enabled && <form onSubmit={event => void pay(event)}>
      <p>Available to pay <strong>{rupees(config.available_paise)}</strong></p>
      {!paying && config.allow_part_payment && <label>Amount to pay in rupees<input inputMode="decimal" value={amount}
        placeholder={(config.available_paise / 100).toFixed(2)} onChange={event => { setAmount(event.target.value); setTip(0) }} /></label>}
      {!paying && config.tip_enabled && config.tip_max_paise > 0 && <fieldset>
        <legend>Optional tip</legend>
        <div className="guest-checkout-buttons">
          {[0, ...config.tip_presets_bp].map(bp => {
            const selected = Math.min(config.tip_max_paise, Math.round(value * bp / 10000))
            return <button className="secondary-button" type="button" key={bp} aria-pressed={!customTip && tip === selected} disabled={bp > 0 && selected === 0}
              onClick={() => { setTip(selected); setCustomTip('') }}>{bp ? `${percent(bp)} · ${rupees(selected)}` : 'No tip'}</button>
          })}
        </div>
        <label>Custom tip in rupees<input inputMode="decimal" value={customTip} onChange={event => { setTip(0); setCustomTip(event.target.value) }} /></label>
      </fieldset>}
      <div className="guest-checkout-buttons">
        <button type="submit" className="primary-button" disabled={busy || (paying ? !attempt?.key_id : value < 100)}>
          {paying ? 'Continue checkout' : `Pay ${rupees(value + (customTip ? paiseFrom(customTip) || 0 : tip))} online`}
        </button>
        {attempt && paying && <>
          <button type="button" className="secondary-button" disabled={busy} onClick={() => void action('recheck', attempt)}>Check payment</button>
          <button type="button" className="secondary-button" disabled={busy} onClick={() => void action('cancel', attempt)}>Cancel attempt</button>
        </>}
      </div>
    </form>}
    {note && <p role="status">{note}</p>}
    {error && <p role="alert" className="inline-error">{error}</p>}
  </section>
}
