import { useEffect, useRef } from 'react'

// A short sound and a vibration when a task appears among `ids` (the tasks waiting for this
// person). Only while the portal is open in a tab: there are no push notifications.
export function useTaskAlert(ids: string[], play: () => void) {
  const known = useRef<Set<string> | null>(null)
  const key = ids.join(',')
  useEffect(() => {
    // Not for the first snapshot: those tasks were already there when the screen opened.
    if (known.current && ids.some(id => !known.current!.has(id))) {
      play()
      if ('vibrate' in navigator) navigator.vibrate([200, 100, 200])
    }
    known.current = new Set(ids)
  }, [key])
}
