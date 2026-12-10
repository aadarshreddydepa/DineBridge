import { useState } from 'react'
import { ChevronDown, Download } from 'lucide-react'
import { apiUrl } from './api'
import GuestEmailReceipt from './billing/GuestEmailReceipt'
import BillView from './billing/BillView'
import type { GuestBill } from './billing/types'
import { rupees } from './money'

// "View bill" on the guest's "Our table" page: the estimate for the whole table while the visit
// runs, the issued bill with its number and PDF afterwards. There is no pay button: the guest
// pays the restaurant, and this page shows what was recorded. Only what GET /api/v1/bill
// answered is drawn; the PDF is the server's.
export default function GuestBillSection({ data }: { data: GuestBill | null }) {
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
      {data.bill && <a className="secondary-button guest-bill-download" href={apiUrl('/api/v1/bill/pdf')} target="_blank" rel="noreferrer" data-testid="guest-download-bill"><Download size={17} /> Download PDF</a>}
      {data.bill && data.receipt_email && <GuestEmailReceipt key={data.bill.id}
        consentVersion={data.receipt_email.consent_version} restaurant={data.bill.seller.trade_name} />}
    </>}
  </section>
}
