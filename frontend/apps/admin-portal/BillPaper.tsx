import { useEffect, useState } from 'react'
import { ExternalLink } from 'lucide-react'
import { api } from '@dinebridge/api-client'
import type { BillTemplate, LegalProfileInput } from '@dinebridge/types/billing'
import StaffModal from '@dinebridge/workspace/StaffModal'

// The roll is shown whole, the A4 page as wide as the window.
const SIZES: { template: BillTemplate; label: string; view: string }[] = [
  { template: 'THERMAL_80', label: 'Receipt roll', view: 'Fit' }, { template: 'A4', label: 'A4 page', view: 'FitH' },
]

// A sample bill made by the code that prints real ones, from what the form says now.
export default function BillPaper({ outletId, profile, onClose }: { outletId: string; profile: LegalProfileInput; onClose: () => void }) {
  const [size, setSize] = useState(SIZES[0])
  const [url, setUrl] = useState('')
  const [error, setError] = useState('')
  useEffect(() => {
    let current = true
    let made = ''
    setUrl(''); setError('')
    api.postForFile(`/api/v1/staff/outlets/${outletId}/legal-profile/preview?template=${size.template}`, profile)
      .then(file => { if (current) setUrl(made = URL.createObjectURL(file)) })
      .catch(failure => { if (current) setError((failure as Error).message) })
    return () => { current = false; if (made) URL.revokeObjectURL(made) }
  }, [outletId, profile, size])

  return <StaffModal title="Your bill on paper" wide onClose={onClose}><div className="bill-paper" data-testid="bill-paper">
    <p>A sample with made-up dishes. It is not saved and uses no bill number.</p>
    <div className="paper-sizes" role="group" aria-label="Paper size">{SIZES.map(option => <button type="button" key={option.template}
      aria-pressed={option === size} onClick={() => setSize(option)}>{option.label}</button>)}</div>
    {error ? <div className="staff-alert error" role="alert">{error}</div> : <div className="paper-page">
      {!url ? <span role="status">Preparing the page…</span>
        // Phones open a PDF in its own page, not inside another one.
        : navigator.pdfViewerEnabled === false ? <span>Open the page below to see it.</span>
          : <iframe key={url} title={`Sample bill, ${size.label}`} src={`${url}#toolbar=0&navpanes=0&view=${size.view}`} />}
    </div>}
    {url && <div className="staff-modal-actions"><a className="staff-primary" href={url} target="_blank" rel="noreferrer"><ExternalLink size={17} /> Open to print</a></div>}
  </div></StaffModal>
}
