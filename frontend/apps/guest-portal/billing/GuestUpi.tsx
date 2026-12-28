import { useState } from 'react'
import { QRCodeSVG } from 'qrcode.react'
import { api } from '@dinebridge/api-client'
import type { GuestBill } from '@dinebridge/types/billing'
import { rupees } from '@dinebridge/ui/money'

// Pay the bill from any UPI app, straight into the restaurant's bank account. No news of the money
// reaches this page, so the guest says when they have paid and someone at the till looks for it.
export default function GuestUpi({ upi, onChanged }: { upi: NonNullable<GuestBill['upi']>; onChanged: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  // A computer has no UPI app to open: it shows the code to scan instead of the button.
  const [phone] = useState(() => window.matchMedia('(pointer: coarse)').matches)
  const amount = rupees(upi.amount_paise)

  async function paid() {
    setBusy(true); setError('')
    try { await api.post('/api/v1/bill/upi-paid', {}); onChanged() }
    catch (failure) { setError((failure as Error).message) }
    finally { setBusy(false) }
  }

  if (upi.claim === 'CHECKING') return <section className="guest-checkout" aria-label="Pay by UPI" data-testid="guest-upi">
    <div role="status"><h3>Checking your payment</h3>
      <p>The team is looking for {amount} in the restaurant's account. Keep this page open: it changes as soon as they confirm.</p></div>
  </section>
  return <section className="guest-checkout guest-upi" aria-label="Pay by UPI" data-testid="guest-upi">
    {upi.claim === 'NOT_FOUND' && <p role="alert" className="inline-error" data-testid="upi-not-found">The restaurant has not found your payment. If you have paid, show a team member the payment in your UPI app. You do not need to pay twice.</p>}
    <h3>Pay {amount} by UPI</h3>
    {phone && <a className="primary-button" href={upi.link} data-testid="upi-pay">Open my UPI app</a>}
    <details open={!phone}>
      <summary>{phone ? 'Pay from another phone, or copy the UPI ID' : 'Scan with any UPI app'}</summary>
      <QRCodeSVG value={upi.link} size={184} level="M" marginSize={4} title={`Pay ${amount} by UPI`} data-testid="upi-qr" />
      <p className="guest-upi-id"><span>{upi.upi_id}</span>
        {navigator.clipboard && <button type="button" className="secondary-button" onClick={() => void navigator.clipboard.writeText(upi.upi_id).then(() => setCopied(true)).catch(() => {})}>{copied ? 'Copied' : 'Copy'}</button>}</p>
    </details>
    <p className="bill-note">Before you enter your PIN, check the name in your UPI app: it should be {upi.payee} or the business named on the bill. Then come back here.</p>
    <button type="button" className="secondary-button" disabled={busy} onClick={() => void paid()} data-testid="upi-paid">{busy ? 'Telling the team…' : 'I have paid'}</button>
    {error && <p role="alert" className="inline-error">{error}</p>}
  </section>
}
