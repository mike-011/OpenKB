import { useEffect, useRef, type UIEvent } from "react"

/** Keys that scroll a box up. */
const UP_KEYS = ["ArrowUp", "PageUp", "Home"]

/** Keep a scroll box at its end while `content` grows, unless the reader has
 *  scrolled up. `follow()` turns it on again, for a new message. */
export function useFollowEnd(content: unknown) {
  const scrollRef = useRef<HTMLDivElement>(null)
  const following = useRef(true)
  const lastTop = useRef(0)

  // The reader's input is here before the box has moved. Stop at once, or text
  // that arrives in between pulls the view back to the end (#810).
  useEffect(() => {
    const el = scrollRef.current
    if (!el) return
    let touchY = 0
    const stop = () => {
      // Once is enough: again would end the reader's own smooth scroll. And
      // with nothing above, the box will not move.
      if (!following.current || el.scrollTop <= 0) return
      following.current = false
      lastTop.current = el.scrollTop
      // Ends a scroll of ours that is still under way.
      el.scrollTo({ top: el.scrollTop, behavior: "instant" })
    }
    const onWheel = (e: WheelEvent) => {
      if (e.deltaY < 0 && !e.ctrlKey) stop()
    }
    const onTouchStart = (e: TouchEvent) => {
      touchY = e.touches[0].clientY
    }
    const onTouchMove = (e: TouchEvent) => {
      const y = e.touches[0].clientY
      if (y > touchY) stop()
      touchY = y
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (UP_KEYS.includes(e.key)) stop()
    }
    el.addEventListener("wheel", onWheel, { passive: true })
    el.addEventListener("touchstart", onTouchStart, { passive: true })
    el.addEventListener("touchmove", onTouchMove, { passive: true })
    el.addEventListener("keydown", onKeyDown)
    return () => {
      el.removeEventListener("wheel", onWheel)
      el.removeEventListener("touchstart", onTouchStart)
      el.removeEventListener("touchmove", onTouchMove)
      el.removeEventListener("keydown", onKeyDown)
    }
  }, [])

  useEffect(() => {
    const el = scrollRef.current
    if (!el || !following.current) return
    // Moved up, and the scroll event is still on its way (a dragged scrollbar).
    const toEnd = el.scrollHeight - el.scrollTop - el.clientHeight
    if (el.scrollTop < lastTop.current && toEnd > 1) {
      following.current = false
      return
    }
    lastTop.current = el.scrollTop
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" })
  }, [content])

  // Our own scrolling only goes down, so a move up is the reader's. Following
  // starts again only when the view moves down to the end.
  const onScroll = (e: UIEvent<HTMLDivElement>) => {
    const el = e.currentTarget
    const toEnd = el.scrollHeight - el.scrollTop - el.clientHeight
    if (el.scrollTop < lastTop.current && toEnd > 1) following.current = false
    else if (el.scrollTop > lastTop.current && toEnd < 40) following.current = true
    lastTop.current = el.scrollTop
  }

  const follow = () => {
    following.current = true
    lastTop.current = 0
  }

  return { scrollRef, onScroll, follow }
}
