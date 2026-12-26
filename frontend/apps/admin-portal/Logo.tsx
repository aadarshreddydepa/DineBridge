import { ImagePlus } from 'lucide-react'
import { useState } from 'react'

const MAX_BYTES = 12 * 1024 * 1024

// One picture for the guest menu and the top of every bill issued from now on.
export default function Logo({ url, busy, onUpload, onRemove }: {
  url: string | null; busy: boolean; onUpload: (file: File) => void; onRemove: () => void
}) {
  const [error, setError] = useState('')
  function choose(file?: File) {
    if (!file) return
    const tooLarge = file.size > MAX_BYTES
    setError(tooLarge ? 'Choose a picture of 12 MB or less.' : '')
    if (!tooLarge) onUpload(file)
  }
  return <div className="logo-setting">
    <h3>Logo</h3>
    <p>It also prints at the top of your bills. A see-through PNG prints best.</p>
    <div>
      {url && <img src={url} alt="Your logo" />}
      <label className="staff-secondary"><ImagePlus size={17} aria-hidden /> {url ? 'Replace logo' : 'Choose a logo'}
        <input type="file" accept="image/jpeg,image/png,image/webp" disabled={busy} onChange={event => { choose(event.target.files?.[0]); event.target.value = '' }} /></label>
      {url && <button type="button" className="staff-secondary" disabled={busy} onClick={onRemove}>Remove logo</button>}
    </div>
    {error && <p className="staff-field-error" role="alert">{error}</p>}
  </div>
}
