import { StrictMode, Suspense, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import './fonts.css'
import './styles.css'

export function mount(portal: ReactNode) {
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <Suspense fallback={<div className="loading-screen" role="status">Loading DineBridge…</div>}>
        {portal}
      </Suspense>
    </StrictMode>,
  )
}
