import { useLayoutEffect, useRef, useState } from 'react'
import type { CartLine } from '@dinebridge/types'

export default function RequestEditor({ line, onSave, onClose }: {
  line: CartLine
  onSave: (notes: string) => string | undefined
  onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [draft, setDraft] = useState(line.notes)
  const [error, setError] = useState('')
  useLayoutEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])

  return <dialog ref={dialog} className="action-dialog" aria-labelledby="request-title" onCancel={onClose}>
    <form className="action-content" onSubmit={event => {
      event.preventDefault()
      const problem = onSave(draft.trim())
      if (problem) setError(problem)
      else onClose()
    }}>
      <h2 id="request-title">Special request</h2>
      <p>{line.itemName} · {line.variantName}</p>
      <label>Note for the kitchen
        <textarea autoFocus rows={3} maxLength={300} value={draft}
          onChange={event => { setDraft(event.target.value); setError('') }} />
      </label>
      {error && <p role="alert">{error}</p>}
      <footer>
        <button type="button" onClick={onClose}>Cancel</button>
        <button type="submit" disabled={draft.trim() === line.notes}>
          {line.notes && !draft.trim() ? 'Remove request' : 'Save request'}
        </button>
      </footer>
    </form>
  </dialog>
}
