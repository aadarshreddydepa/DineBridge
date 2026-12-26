import { useAutoAnimate } from '@formkit/auto-animate/react'

// Put the ref on a list, and its items glide to their new place when others join or leave.
// An item that leaves goes at once: while AutoAnimate fades one out it ignores every other change,
// and an order that arrived in that moment would blink later. Reduced motion turns all of it off.
export function useGlide<T extends HTMLElement>() {
  const [list] = useAutoAnimate<T>({ duration: 220, easing: 'cubic-bezier(.22, .8, .24, 1)', animations: { remove: false } })
  return list
}
