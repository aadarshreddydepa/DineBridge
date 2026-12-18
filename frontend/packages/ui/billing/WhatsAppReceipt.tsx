import { useId, useRef, useState, type FormEvent } from 'react'
import { api } from '@dinebridge/api-client'

const INDIAN_MOBILE = /^(?:\+91)?[6-9][0-9]{9}$/

export default function WhatsAppReceipt({ consentVersion, restaurant, staffBillId }: {
  consentVersion: string; restaurant: string; staffBillId?: string
}) {
  const headingId = useId()
  const helpId = useId()
  const [phone, setPhone] = useState('')
  const [consent, setConsent] = useState(false)
  const [busy, setBusy] = useState(false)
  const [accepted, setAccepted] = useState(false)
  const [error, setError] = useState('')
  const inFlight = useRef(false)
  const normalized = phone.replace(/[\s-]/g, '')
  const valid = INDIAN_MOBILE.test(normalized)

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!consent || !valid || inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setError('')
    try {
      const route = staffBillId ? `/api/v1/staff/bills/${staffBillId}/receipt/whatsapp` : '/api/v1/bill/receipt/whatsapp'
      await api.post(route, { phone: normalized, consent, consent_version: consentVersion })
      setPhone('')
      setAccepted(true)
    } catch (failure) {
      setError((failure as Error).message)
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  return <section className="bill-receipt" aria-labelledby={headingId}>
    <h3 id={headingId}>Send a WhatsApp copy</h3>
    {accepted ? <p role="status">{staffBillId ? 'Request received. Ask the guest to check WhatsApp.' : 'Request received. Check WhatsApp or download the PDF above.'}</p> :
      <form onSubmit={event => void submit(event)}>
        <fieldset disabled={busy}>
          <label>WhatsApp number<input type="tel" inputMode="tel" autoComplete="tel-national" maxLength={24} required
            aria-describedby={helpId} value={phone} onChange={event => setPhone(event.target.value)} /></label>
          <small id={helpId}>Use a 10-digit Indian mobile number, with or without +91.</small>
          <label className="bill-receipt-consent">
            <input type="checkbox" required checked={consent} onChange={event => setConsent(event.target.checked)} />
            <span>{staffBillId
              ? 'The guest asked DineBridge to send this bill to this number on WhatsApp.'
              : `I agree that ${restaurant} and DineBridge may use this number to send this bill from DineBridge’s WhatsApp account.`}</span>
          </label>
          <button type="submit" className={staffBillId ? 'staff-secondary' : 'secondary-button'} disabled={!valid || !consent}>
            {busy ? 'Sending…' : staffBillId ? 'Send bill on WhatsApp' : 'Send my bill on WhatsApp'}
          </button>
        </fieldset>
        {error && <p role="alert">{error}</p>}
      </form>}
  </section>
}
