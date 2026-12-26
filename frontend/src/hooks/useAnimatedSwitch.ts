import { useRef } from "react"

/**
 * Frequency gate for section-switch enter animations (Apple §3 interruptibility):
 * returns false when the previous change to `key` was < `minGapMs` ago, so a
 * fast run through the nav renders instantly instead of replaying a spring the
 * user is already clicking past. A settled selection (gap >= minGapMs) returns
 * true. No change to `key` returns false (nothing to animate).
 */
export function useAnimatedSwitch(key: string, minGapMs = 260): boolean {
  const last = useRef<{ key: string; at: number }>({ key, at: 0 })
  // #751: the answer is kept in a ref written during render, so the second
  // render of StrictMode loses it. To be fixed there, not by the lint change.
  /* eslint-disable react-hooks/refs, react-hooks/purity */
  if (key !== last.current.key) {
    const now = performance.now()
    const animate = now - last.current.at >= minGapMs
    last.current = { key, at: now }
    return animate
  }
  return false
  /* eslint-enable react-hooks/refs, react-hooks/purity */
}
