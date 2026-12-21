import { useRef, useState, type FormEvent } from 'react'
import { api } from '@dinebridge/api-client'

export default function GuestEmailReceipt({ consentVersion, restaurant }: { consentVersion: string; restaurant: string }) {
  const [email, setEmail] = useState('')
  const [consent, setConsent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [sent, setSent] = useState(false)
  const [error, setError] = useState('')
  const inFlight = useRef(false)

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!consent || !email.trim() || inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setError('')
    try {
      await api.post('/api/v1/bill/receipt', { email, consent, consent_version: consentVersion })
      setEmail('')
      setSent(true)
    } catch (failure) {
      setError((failure as Error).message)
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  return <div className="bill-receipt">
    <h3>Email a copy</h3>
    {sent ? <p role="status">Request received. Check your inbox or download the PDF above.</p> :
      <form onSubmit={event => void submit(event)}>
        <fieldset disabled={busy}>
          <label>Email address<input type="email" maxLength={254} autoComplete="email" required
            value={email} onChange={event => setEmail(event.target.value)} /></label>
          <label className="bill-receipt-consent">
            <input type="checkbox" required checked={consent} onChange={event => setConsent(event.target.checked)} />
            <span>I agree that {restaurant} and DineBridge may use this address to send this bill.</span>
          </label>
          <button type="submit" className="secondary-button" disabled={!email.trim() || !consent}>
            {busy ? 'Sending…' : 'Email my bill'}
          </button>
        </fieldset>
        {error && <p role="alert">{error}</p>}
      </form>}
  </div>
}
