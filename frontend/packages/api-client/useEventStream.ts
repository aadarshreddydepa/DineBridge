import { useEffect, useRef, useState } from 'react'
import { apiUrl } from './index'

// Events are signals: on any of them the screen refetches its snapshot. `stream.open` is sent by
// this hook on every (re)connect, so whatever was missed while disconnected is picked up too.
// `stream.refused` is sent when the server refuses a stream that had been working: the refetch it
// causes is how a screen signed out elsewhere finds out now, not at its next poll.
export type StreamEvent = { id: number; type: string; visit_id?: string | null; payload?: Record<string, unknown> }
export type StreamStatus = 'connecting' | 'live' | 'down'

// VITE_EVENT_STREAMS=0 keeps a deployment on polling (the Vercel proxy cannot hold a stream open).
const supported = import.meta.env.VITE_EVENT_STREAMS !== '0' && typeof EventSource !== 'undefined'
// The server sends an `hb` event every 15 seconds. A stream that is open but has delivered nothing
// for this long is stuck (a buffering proxy, a half-open connection) and is not "live".
const SILENCE_MS = 45000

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
    const url = apiUrl(path)
    let source: EventSource | null = null
    let timer = 0
    let watchdog = 0
    let failures = 0
    let errors = 0 // consecutive stream errors since the last delivered frame, across reconnects
    let lastId = 0
    let lastActivity = 0
    let wasLive = false
    let stopped = false

    const close = () => { window.clearTimeout(timer); window.clearInterval(watchdog); source?.close(); source = null }
    // Once down, it stays down until something is delivered: a notice that vanished on every retry
    // would make the whole screen hop.
    const connecting = () => { if (!failures) setStatus('connecting') }
    // Give up on this connection and open a new one ourselves, a little later each time.
    const retryLater = () => {
      close(); failures += 1; setStatus('down')
      timer = window.setTimeout(connect, Math.min(60000, 2000 * 2 ** Math.min(failures - 1, 5)))
    }
    function connect() {
      if (stopped || source || (pauseWhenHidden && document.hidden)) return
      connecting()
      const stream = new EventSource(url, { withCredentials: true })
      source = stream
      lastActivity = Date.now()
      // Only something actually delivered proves the connection works (the server sends an `hb`
      // at once): a stream that opens and then stays silent, as behind a buffering proxy, is never
      // called live and keeps backing off.
      const delivered = () => { lastActivity = Date.now(); failures = 0; errors = 0; wasLive = true; setStatus('live') }
      watchdog = window.setInterval(() => { if (Date.now() - lastActivity > SILENCE_MS) retryLater() }, 5000)
      stream.onopen = () => { lastActivity = Date.now(); handler.current({ id: lastId, type: 'stream.open' }) }
      // A named event: it reaches this listener only, never onmessage below.
      stream.addEventListener('hb', delivered)
      stream.onmessage = message => {
        delivered()
        let event: StreamEvent
        try { event = JSON.parse(message.data) as StreamEvent } catch { return }
        // Delivery is at-least-once: ignore anything not newer than the last event handled.
        if (typeof event.id !== 'number' || event.id <= lastId) return
        lastId = event.id
        handler.current(event)
      }
      stream.onerror = () => {
        errors += 1
        // Still CONNECTING after one error (the server ends a healthy stream every 5 minutes): the
        // browser reconnects by itself and sends Last-Event-ID.
        if (stream.readyState !== EventSource.CLOSED && errors < 2) { connecting(); return }
        // CLOSED: the server refused (signed out, too many tabs, unavailable). Or nothing has been
        // delivered between two errors: the network or a proxy is failing, and the browser would
        // retry every 3 seconds for ever. Retry ourselves, a little later each time.
        const refused = stream.readyState === EventSource.CLOSED && wasLive
        wasLive = false
        retryLater()
        // The server ends a stream whose viewer lost access; the reconnect is then refused.
        if (refused) handler.current({ id: lastId, type: 'stream.refused' })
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
