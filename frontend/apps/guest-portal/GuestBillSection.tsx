import { lazy, Suspense, useState } from 'react'
import { ChevronDown, Download } from 'lucide-react'
import { apiUrl } from '@dinebridge/api-client'
import GuestEmailReceipt from './billing/GuestEmailReceipt'
import WhatsAppReceipt from '@dinebridge/ui/billing/WhatsAppReceipt'
import BillView from '@dinebridge/ui/billing/BillView'
import type { GuestBill } from '@dinebridge/types/billing'
import { rupees } from '@dinebridge/ui/money'
const GuestCheckout = lazy(() => import('./billing/GuestCheckout'))
const GuestUpi = lazy(() => import('./billing/GuestUpi'))

// "View bill" on the guest Bill tab: the estimate for the whole table while the visit
// runs, the issued bill with its number and PDF afterwards.
export default function GuestBillSection({ data, onPaymentChange }: { data: GuestBill | null; onPaymentChange: () => void }) {
  const [opened, setOpened] = useState(false)
  if (!data || data.mode !== 'DINEBRIDGE') return null
  const figures = data.bill || data.estimate
  if (!figures) return null
  // An issued bill is what the guest came to see: it is open without a tap.
  const open = opened || !!data.bill
  return <section className="guest-bill" id="guest-bill" data-testid="guest-bill">
    <button type="button" className="guest-bill-toggle" aria-expanded={open} onClick={() => setOpened(!opened)} disabled={!!data.bill} data-testid="view-bill">
      <span>{data.bill ? 'Your bill' : 'View bill'}</span><strong>{rupees(figures.total_paise)}</strong>{!data.bill && <ChevronDown size={18} />}
    </button>
    {open && <>
      {data.bill ? <BillView figures={data.bill} bill={data.bill} /> : <BillView figures={figures} estimate />}
      {!data.bill && <p className="bill-note" data-testid="estimate-note">Final bill is issued by the restaurant.</p>}
      {data.bill && <a className="secondary-button guest-bill-download" href={apiUrl('/api/v1/bill/pdf?template=THERMAL_80')} target="_blank" rel="noreferrer" data-testid="guest-download-bill"><Download size={17} /> Download PDF</a>}
      {data.bill && data.upi && <Suspense fallback={null}><GuestUpi upi={data.upi} onChanged={onPaymentChange} /></Suspense>}
      {data.bill && data.online_payment && <Suspense fallback={null}>
        <GuestCheckout key={data.bill.id} restaurant={data.bill.seller.trade_name} onChanged={onPaymentChange} />
      </Suspense>}
      {data.bill && data.receipt_email && <GuestEmailReceipt key={`email-${data.bill.id}`}
        consentVersion={data.receipt_email.consent_version} restaurant={data.bill.seller.trade_name} />}
      {data.bill && data.receipt_whatsapp && <WhatsAppReceipt key={`whatsapp-${data.bill.id}`}
        consentVersion={data.receipt_whatsapp.consent_version} restaurant={data.bill.seller.trade_name} />}
    </>}
  </section>
}
