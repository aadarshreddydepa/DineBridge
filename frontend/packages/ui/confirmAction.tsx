import { flushSync } from 'react-dom'
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { CircleHelp, TriangleAlert, X } from 'lucide-react'
import './confirmAction.css'

type Options = { danger?: boolean; reason?: boolean }

function ActionContent({ label, message, danger, reason, finish }: Options & {
  label: string; message: string; finish: (value: string | null) => void
}) {
  const [text, setText] = useState('')
  const Icon = danger ? TriangleAlert : CircleHelp
  return <form className="action-content" data-danger={danger}
    onSubmit={event => {
      event.preventDefault()
      if (!reason || text.trim()) finish(reason ? text.trim() : label)
    }}>
    <header>
      <Icon size={21} aria-hidden />
      <h2 id="action-title">{label}?</h2>
      <button type="button" aria-label="Close confirmation" onClick={() => finish(null)}><X size={19} /></button>
    </header>
    <p id="action-message">{message}</p>
    {reason && <label>Reason for return
      <textarea rows={3} value={text} onChange={event => setText(event.target.value)} required />
    </label>}
    <footer>
      <button type="button" onClick={() => finish(null)}>Cancel</button>
      <button type="submit" disabled={reason && !text.trim()}>{label}</button>
    </footer>
  </form>
}

// A separate modal can appear above an existing table sheet without closing it.
export function confirmAction(label: string, message: string, options: Options = {}): Promise<string | null> {
  if (document.querySelector('dialog.action-dialog')) return Promise.resolve(null)
  return new Promise(resolve => {
    const dialog = document.createElement('dialog')
    dialog.className = 'action-dialog'
    dialog.setAttribute('role', 'alertdialog')
    dialog.setAttribute('aria-labelledby', 'action-title')
    dialog.setAttribute('aria-describedby', 'action-message')
    document.body.append(dialog)
    const root = createRoot(dialog)
    const cancel = () => finish(null)
    function finish(value: string | null) {
      window.removeEventListener('popstate', cancel)
      dialog.close()
      root.unmount()
      dialog.remove()
      resolve(value)
    }
    dialog.oncancel = event => { event.preventDefault(); cancel() }
    window.addEventListener('popstate', cancel)
    flushSync(() => root.render(<ActionContent label={label} message={message} {...options} finish={finish} />))
    dialog.showModal()
    dialog.querySelector<HTMLElement>(options.reason ? 'textarea' : 'footer button')?.focus()
  })
}
