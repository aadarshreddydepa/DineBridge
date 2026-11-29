import { useEffect, useRef, useState } from 'react'

// Events are signals: on any of them the screen refetches its snapshot. `stream.open` is sent by
// this hook on every (re)connect, so whatever was missed while disconnected is picked up too.
export type StreamEvent = { id: number; type: string; visit_id?: string | null; payload?: Record<string, unknown> }
export type StreamStatus = 'connecting' | 'live' | 'down'

const base = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')
// VITE_EVENT_STREAMS=0 keeps a deployment on polling (the Vercel proxy cannot hold a stream open).
const supported = import.meta.env.VITE_EVENT_STREAMS !== '0' && typeof EventSource !== 'undefined'

export function useEventStream(
  path: string | null,
  onEvent: (event: StreamEvent) => void,
  options: { restartKey?: string | number; pauseWhenHidden?: boolean } = {},
): StreamStatus {
  const { restartKey = 0, pauseWhenHidden = false } = options
  const [status, setStatus] = useState<StreamStatus>('down')
  const handler = useRef(onEvent)
  handler.current = onEvent

  useEffect(() => {
    if (!path || !supported) { setStatus('down'); return }
    let source: EventSource | null = null
    let timer = 0
    let failures = 0
    let lastId = 0
    let stopped = false

    const close = () => { window.clearTimeout(timer); source?.close(); source = null }
    const connect = () => {
      if (stopped || source || (pauseWhenHidden && document.hidden)) return
      setStatus('connecting')
      const stream = new EventSource(`${base}${path}`, { withCredentials: true })
      source = stream
      stream.onopen = () => { failures = 0; setStatus('live'); handler.current({ id: lastId, type: 'stream.open' }) }
      stream.onmessage = message => {
        let event: StreamEvent
        try { event = JSON.parse(message.data) as StreamEvent } catch { return }
        // Delivery is at-least-once: ignore anything not newer than the last event handled.
        if (typeof event.id !== 'number' || event.id <= lastId) return
        lastId = event.id
        handler.current(event)
      }
      stream.onerror = () => {
        // Still CONNECTING: the browser is retrying by itself and will send Last-Event-ID.
        if (stream.readyState !== EventSource.CLOSED) { setStatus('connecting'); return }
        // CLOSED: the server refused (signed out, too many tabs, unavailable). Retry slowly ourselves.
        close(); failures += 1; setStatus('down')
        timer = window.setTimeout(connect, Math.min(60000, 2000 * 2 ** Math.min(failures - 1, 5)))
      }
    }
    const onVisibility = () => {
      if (!pauseWhenHidden) {
        // A device that slept can hold a dead connection that still looks open: resync on return.
        if (!document.hidden) handler.current({ id: lastId, type: 'stream.resync' })
        return
      }
      if (document.hidden) { close(); setStatus('down') } else connect()
    }
    document.addEventListener('visibilitychange', onVisibility)
    connect()
    return () => { stopped = true; close(); document.removeEventListener('visibilitychange', onVisibility) }
  }, [path, restartKey, pauseWhenHidden])

  return status
}
