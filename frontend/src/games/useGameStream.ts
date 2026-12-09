import { useEffect, useRef, useState } from 'react'
import type { Signal } from './types'

// The game stream. It behaves like useEventStream (reconnect with backoff, a watchdog for a stream
// that is open but silent, `open` sent on every connect so the screen refetches) and shares no
// code with it: the ordering stream must not change because of games. Differences: signals have no
// IDs (there is nothing to replay), and the stream is always closed while the page is hidden.
export type GameStreamStatus = 'connecting' | 'live' | 'down'

const base = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')
const supported = import.meta.env.VITE_EVENT_STREAMS !== '0' && typeof EventSource !== 'undefined'
const SILENCE_MS = 45000   // the server sends `hb` every 15 seconds
const HIDDEN_MS = 30000    // a hidden page keeps its stream this long, then lets it go

export function useGameStream(path: string | null, onSignal: (signal: Signal) => void): GameStreamStatus {
  const [status, setStatus] = useState<GameStreamStatus>('down')
  const handler = useRef(onSignal)
  handler.current = onSignal

  useEffect(() => {
    if (!path || !supported) { setStatus('down'); return }
    let source: EventSource | null = null
    let timer = 0
    let watchdog = 0
    let hiddenTimer = 0
    let failures = 0
    let errors = 0
    let lastActivity = 0
    let stopped = false

    const close = () => { window.clearTimeout(timer); window.clearInterval(watchdog); source?.close(); source = null }
    const retryLater = () => {
      close(); failures += 1; setStatus('down')
      timer = window.setTimeout(connect, Math.min(60000, 2000 * 2 ** Math.min(failures - 1, 5)))
    }
    function connect() {
      if (stopped || source || document.hidden) return
      setStatus('connecting')
      const stream = new EventSource(`${base}${path}`, { withCredentials: true })
      source = stream
      lastActivity = Date.now()
      const delivered = () => { lastActivity = Date.now(); failures = 0; errors = 0; setStatus('live') }
      watchdog = window.setInterval(() => { if (Date.now() - lastActivity > SILENCE_MS) retryLater() }, 5000)
      stream.onopen = () => { lastActivity = Date.now(); handler.current({ t: 'open' }) }
      stream.addEventListener('hb', delivered)
      stream.onmessage = message => {
        delivered()
        let signal: Signal
        try { signal = JSON.parse(message.data) as Signal } catch { return }
        if (signal && typeof signal.t === 'string') handler.current(signal)
      }
      stream.onerror = () => {
        errors += 1
        // The server ends a healthy stream every 5 minutes; the browser reconnects by itself.
        if (stream.readyState !== EventSource.CLOSED && errors < 2) { setStatus('connecting'); return }
        retryLater()
      }
    }
    const onVisibility = () => {
      window.clearTimeout(hiddenTimer)
      if (document.hidden) hiddenTimer = window.setTimeout(() => { close(); setStatus('down') }, HIDDEN_MS)
      else if (!source) connect()
      else handler.current({ t: 'open' })   // back within 30 seconds: the connection may be stale, so refetch
    }
    document.addEventListener('visibilitychange', onVisibility)
    connect()
    return () => { stopped = true; window.clearTimeout(hiddenTimer); close(); document.removeEventListener('visibilitychange', onVisibility) }
  }, [path])

  return status
}
