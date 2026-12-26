import { useEffect, useState } from "react"

/**
 * Frequency gate for section-switch enter animations (Apple §3 interruptibility):
 * returns false for a `key` that came < `minGapMs` after the one before it, so a
 * fast run through the nav renders instantly instead of replaying a spring the
 * user is already clicking past. A settled selection (gap >= minGapMs) returns
 * true, and so does every later render with this `key`. The first `key` returns
 * false (nothing to animate).
 */
export function useAnimatedSwitch(key: string, minGapMs = 260): boolean {
  const [shown, setShown] = useState({ key, animate: false, settled: true })
  if (key !== shown.key) setShown({ key, animate: shown.settled, settled: false })

  useEffect(() => {
    const timer = setTimeout(
      () => setShown((s) => (s.settled ? s : { ...s, settled: true })),
      minGapMs,
    )
    return () => clearTimeout(timer)
  }, [key, minGapMs])

  return shown.animate
}
