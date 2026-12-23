import './image-lightbox.css'
import { useLayoutEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'

export type LightboxImage = { url: string; alt: string }

export default function ImageLightbox({ image, onClose }: { image: LightboxImage | null; onClose: () => void }) {
  const lightbox = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = lightbox.current
    if (!dialog) return
    const trigger = document.activeElement
    dialog.showModal()
    return () => {
      dialog.close()
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true })
    }
  }, [image])
  if (!image) return null
  return createPortal(<dialog ref={lightbox} className="menu-image-lightbox" aria-label={image.alt}
    onCancel={event => { event.preventDefault(); event.stopPropagation(); onClose() }}
    onMouseDown={event => { if (event.target === event.currentTarget) onClose() }}>
    <button className="menu-image-lightbox-close" type="button" onClick={onClose} aria-label="Close image"><X size={22} /></button>
    <img src={image.url} alt={image.alt} />
    <span>{image.alt}</span>
  </dialog>, document.body)
}
