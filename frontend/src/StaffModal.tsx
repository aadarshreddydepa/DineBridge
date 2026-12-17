import { createContext, useContext, useId, useLayoutEffect, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'

export const StaffToastContext = createContext<{
  error: string
  notice: string
  dismissError: () => void
  dismissNotice: () => void
} | null>(null)

export function StaffToasts() {
  const feedback = useContext(StaffToastContext)
  if (!feedback) return null
  return <>
    {feedback.error && <div className="staff-toast error" role="alert">{feedback.error}
      <button type="button" onClick={feedback.dismissError} aria-label="Dismiss"><X size={16} /></button></div>}
    {feedback.notice && <div className="staff-toast success" role="status">{feedback.notice}
      <button type="button" onClick={feedback.dismissNotice} aria-label="Dismiss"><X size={16} /></button></div>}
  </>
}

export default function StaffModal({ title, onClose, children, wide = false }: {
  title: string; onClose: () => void; children: ReactNode; wide?: boolean
}) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  useLayoutEffect(() => {
    const dialog = dialogRef.current
    dialog?.showModal()
    dialog?.querySelector<HTMLElement>('[data-dialog-autofocus]')?.focus({ preventScroll: true })
    return () => dialog?.close()
  }, [])

  return <dialog ref={dialogRef} className="staff-modal-backdrop" aria-labelledby={titleId}
    onCancel={event => { event.preventDefault(); event.stopPropagation(); onClose() }}
    onMouseDown={event => { if (event.target === event.currentTarget) onClose() }}>
    <section className={`staff-modal ${wide ? 'wide' : ''}`}>
      <header className="staff-modal-head"><h2 id={titleId}>{title}</h2><button type="button" onClick={onClose} aria-label="Close dialog"><X size={20} /></button></header>
      {children}
    </section>
    <StaffToasts />
  </dialog>
}
