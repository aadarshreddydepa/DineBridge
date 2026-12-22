import { confirmAction } from '@dinebridge/ui/confirmAction'
import { useEffect, useRef, useState } from 'react'
import { api } from '@dinebridge/api-client'
import { loadGateway, type Callback } from '@dinebridge/api-client/razorpay'

type Mode = 'TEST' | 'LIVE'
type Payment = {
  id: string
  status: 'CREATED' | 'PENDING' | 'CAPTURED' | 'UNAPPLIED' | 'FAILED' | 'EXPIRED'
  mode: Mode
  amount_paise: number
  currency: string
  expires_at: string
  key_id: string | null
  provider_order_id: string | null
  order_reference: string | null
  browser_verified: boolean
  webhook_received: boolean
  refund_status: 'REQUESTED' | 'ACCEPTED' | 'PROCESSED' | 'FAILED' | 'REJECTED' | null
  failure_code: string | null
}
type Response = { payment: Payment | null }

const active = (payment: Payment | null) => payment?.status === 'CREATED' || payment?.status === 'PENDING'

function Checklist({ payment }: { payment: Payment }) {
  const captured = {
    CREATED: 'Preparing checkout', PENDING: 'Waiting for payment', CAPTURED: 'Verified',
    UNAPPLIED: 'Capture differed from the test order', EXPIRED: 'Checkout expired', FAILED: 'Payment failed',
  }[payment.status]
  const refund = {
    REQUESTED: 'Queued', ACCEPTED: 'Processing', PROCESSED: 'Returned',
    FAILED: 'Needs attention', REJECTED: 'Needs attention',
  }
  return <ul className="merchant-test-checks">
    <li>Payment capture · {captured}</li>
    <li>Browser confirmation · {payment.browser_verified ? 'Verified' : 'Waiting'}</li>
    <li>Signed payment webhook · {payment.webhook_received ? 'Received' : 'Waiting'}</li>
    {payment.mode === 'LIVE' && <li>Automatic refund · {payment.refund_status ? refund[payment.refund_status] : 'Waiting'}</li>}
  </ul>
}

export default function MerchantTestPayment({ path, mode }: { path: string; mode: Mode }) {
  const [payment, setPayment] = useState<Payment | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const key = useRef<string | null>(null)
  const modalOpen = useRef(false)
  const pending = active(payment)
  const recentlyOpened = payment && Date.now() < new Date(payment.expires_at).valueOf() + 60_000
  const refundPending = payment?.mode === 'LIVE' && ['REQUESTED', 'ACCEPTED'].includes(payment.refund_status || '')
  const keepWatching = !!recentlyOpened && (pending || refundPending || !payment?.webhook_received)

  useEffect(() => {
    let watching = true
    const load = () => {
      if (document.hidden) return
      void api.get<Response>(path).then(result => { if (watching) setPayment(result.payment) })
        .catch(failure => { if (watching) setError((failure as Error).message) })
    }
    load()
    document.addEventListener('visibilitychange', load)
    const timer = keepWatching ? window.setInterval(load, 5000) : undefined
    return () => {
      watching = false
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', load)
    }
  }, [path, keepWatching])

  async function confirm(attempt: Payment, result: Callback) {
    setBusy(true); setError(''); setNotice('')
    try {
      const confirmation = await api.post<Response>(`${path}/${attempt.id}/confirm`, {
        provider_order_id: result.razorpay_order_id,
        provider_payment_id: result.razorpay_payment_id,
        signature: result.razorpay_signature,
      })
      setPayment(confirmation.payment)
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  async function checkout() {
    if (busy || modalOpen.current) return
    const confirmLive = mode === 'LIVE' && !pending
    if (confirmLive && !(await confirmAction('Charge ₹1.00', 'This is a live payment. Once captured, it will be queued for a full refund.'))) return
    setBusy(true); setError(''); setNotice('')
    try {
      let attempt = payment
      if (!pending) {
        key.current ??= crypto.randomUUID()
        const result = await api.post<Response>(path, { confirm_live_charge: confirmLive }, key.current)
        attempt = result.payment
        setPayment(attempt)
        key.current = null
      }
      if (!attempt?.key_id || !attempt.provider_order_id) {
        setNotice('Check the test status to continue with the same payment.')
        return
      }
      const Gateway = await loadGateway()
      const checkout = new Gateway({
        key: attempt.key_id, order_id: attempt.provider_order_id, amount: attempt.amount_paise, currency: attempt.currency,
        name: 'DineBridge merchant test',
        handler: result => {
          modalOpen.current = false
          void confirm(attempt, result)
        },
        modal: { ondismiss: () => { modalOpen.current = false } },
      })
      checkout.on('payment.failed', () => setNotice('Checkout reported a declined payment. You can try again inside Checkout.'))
      modalOpen.current = true
      checkout.open()
    } catch (failure) {
      modalOpen.current = false
      setError((failure as Error).message)
    } finally { setBusy(false) }
  }

  async function refresh() {
    setBusy(true); setError(''); setNotice('')
    try {
      const result = pending && payment ? await api.post<Response>(`${path}/${payment.id}/recheck`, {}) : await api.get<Response>(path)
      setPayment(result.payment)
    } catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  return <section className="merchant-test-panel" aria-label="Merchant test payment">
    <h3>Merchant test payment</h3>
    <p>{mode === 'LIVE'
      ? 'This makes a real ₹1.00 payment and automatically queues its return. It has no effect on restaurant bills.'
      : 'Use Razorpay’s sandbox payment details to check a ₹1.00 payment. No real money moves.'}</p>
    {payment && <Checklist payment={payment} />}
    {payment?.order_reference && <p className="merchant-test-order">Razorpay order <code>{payment.order_reference}</code></p>}
    {payment?.failure_code === 'GATEWAY_UNAVAILABLE' && <p>Razorpay is taking longer to confirm this checkout.</p>}
    <div className="merchant-test-actions">
      <button type="button" className="staff-secondary" onClick={() => void checkout()}
        disabled={busy || (pending && !payment?.key_id)}>{pending ? 'Continue test checkout' : 'Start ₹1 test payment'}</button>
      {payment && <button type="button" className="staff-secondary" disabled={busy}
        onClick={() => void refresh()}>Refresh test status</button>}
    </div>
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert" className="staff-alert error">{error}</p>}
  </section>
}
