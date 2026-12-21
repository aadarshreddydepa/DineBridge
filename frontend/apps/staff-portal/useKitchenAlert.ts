import { useCallback, useEffect, useRef, useState } from 'react'

const KEY = 'dinebridge:kitchen-muted'

function readMuted() {
  try { return localStorage.getItem(KEY) === '1' } catch { return false }
}

// A two-tone beep made with Web Audio, so there is no sound file to host.
export function useKitchenAlert() {
  const [muted, setMuted] = useState(readMuted)
  const mutedNow = useRef(muted)
  mutedNow.current = muted
  const audio = useRef<AudioContext | null>(null)
  const quietUntil = useRef(0)

  useEffect(() => {
    // Browsers allow sound only after the person has tapped or typed on the page.
    const unlock = () => {
      if (!audio.current) {
        const Context = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
        if (!Context) return
        try { audio.current = new Context() } catch { return }
        quietUntil.current = 0
      }
      // Not only 'suspended': iOS reports 'interrupted' after the screen has been locked.
      if (audio.current.state !== 'running') audio.current.resume().catch(() => {})
    }
    window.addEventListener('pointerdown', unlock)
    window.addEventListener('keydown', unlock)
    return () => {
      window.removeEventListener('pointerdown', unlock); window.removeEventListener('keydown', unlock)
      audio.current?.close().catch(() => {}); audio.current = null
    }
  }, [])

  const play = useCallback(() => {
    const context = audio.current
    if (mutedNow.current || !context || context.state !== 'running') return
    const start = context.currentTime
    // Several orders arriving together make one beep, not a pile of them.
    if (start < quietUntil.current) return
    quietUntil.current = start + 1
    for (const [offset, frequency] of [[0, 880], [0.22, 1175]]) {
      const oscillator = context.createOscillator()
      const gain = context.createGain()
      oscillator.frequency.value = frequency
      gain.gain.setValueAtTime(0.0001, start + offset)
      gain.gain.exponentialRampToValueAtTime(0.35, start + offset + 0.02)
      gain.gain.exponentialRampToValueAtTime(0.0001, start + offset + 0.2)
      oscillator.connect(gain)
      gain.connect(context.destination)
      oscillator.start(start + offset)
      oscillator.stop(start + offset + 0.21)
    }
  }, [])

  const toggle = useCallback(() => {
    setMuted(current => {
      const next = !current
      try { localStorage.setItem(KEY, next ? '1' : '0') } catch { /* private browsing: not remembered */ }
      return next
    })
  }, [])

  return { muted, toggle, play }
}
