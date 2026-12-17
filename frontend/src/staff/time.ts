import { useEffect, useRef, useState } from 'react'

// A clock that ticks every second and agrees with the server: `serverNow` is the `now` of the
// latest tasks snapshot, so ages and colours do not depend on the device's own clock.
export function useServerClock(serverNow?: string) {
  const offset = useRef(0)
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (serverNow) { offset.current = Date.parse(serverNow) - Date.now(); setNow(Date.now() + offset.current) }
  }, [serverNow])
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now() + offset.current), 1000)
    return () => window.clearInterval(timer)
  }, [])
  return now
}

export function ageSeconds(since: string | null | undefined, now: number) {
  return since ? Math.max(0, Math.floor((now - Date.parse(since)) / 1000)) : 0
}

export function ageLabel(seconds: number) {
  if (seconds >= 86400) return `${Math.floor(seconds / 86400)}d ${Math.floor(seconds / 3600) % 24}h`
  if (seconds >= 3600) return `${Math.floor(seconds / 3600)}h ${Math.floor(seconds / 60) % 60}m`
  if (seconds < 60) return `${seconds}s`
  return `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, '0')}s`
}

export type Urgency = 'calm' | 'warn' | 'late'
export function urgency(seconds: number, warn: number, late: number): Urgency {
  return seconds >= late ? 'late' : seconds >= warn ? 'warn' : 'calm'
}

export const firstName = (fullName: string | null | undefined) => (fullName || '').trim().split(/\s+/)[0] || 'Someone'
