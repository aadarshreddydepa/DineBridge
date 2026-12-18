import { useEffect, useRef } from 'react'

// A short sound and a vibration when a task appears among `ids` (the tasks waiting for this
// person). Only while the portal is open in a tab: there are no push notifications.
// `ids` is null while the outlet's tasks have not loaded (after sign-in or an outlet switch).
export function useTaskAlert(ids: string[] | null, play: () => void) {
  const known = useRef<Set<string> | null>(null)
  const key = ids ? ids.join(',') : null
  useEffect(() => {
    // Nothing loaded: whatever loads next is the starting point, not news.
    if (!ids) { known.current = null; return }
    // Not for the first snapshot: those tasks were already there when the screen opened.
    if (known.current && ids.some(id => !known.current!.has(id))) {
      play()
      if ('vibrate' in navigator) navigator.vibrate([200, 100, 200])
    }
    known.current = new Set(ids)
  }, [key])
}
