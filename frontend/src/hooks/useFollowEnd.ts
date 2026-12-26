import { useEffect, useRef, type UIEvent } from "react"

/** Keep a scroll box at its end while `content` grows, unless the reader has
 *  scrolled up. `follow()` turns it on again, for a new message. */
export function useFollowEnd(content: unknown) {
  const scrollRef = useRef<HTMLDivElement>(null)
  const following = useRef(true)
  const lastTop = useRef(0)

  useEffect(() => {
    if (!following.current) return
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" })
  }, [content])

  // Our own scrolling only goes down, so a move up is the reader's.
  const onScroll = (e: UIEvent<HTMLDivElement>) => {
    const el = e.currentTarget
    const toEnd = el.scrollHeight - el.scrollTop - el.clientHeight
    if (el.scrollTop < lastTop.current && toEnd > 1) following.current = false
    else if (toEnd < 40) following.current = true
    lastTop.current = el.scrollTop
  }

  const follow = () => {
    following.current = true
  }

  return { scrollRef, onScroll, follow }
}
