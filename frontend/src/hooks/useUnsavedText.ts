import { useCallback, useEffect, useRef } from 'react'
import { useBlocker } from 'react-router'

/** Ask `question` before typed text is lost. The browser asks when the tab is
 *  closed or reloaded, the router when the route changes. Everything else that
 *  closes the editor has to call `mayLeave` first and stay when it is false. */
export function useUnsavedText(question: string) {
  const unsaved = useRef(false)
  const setUnsaved = useCallback((value: boolean) => {
    unsaved.current = value
  }, [])
  const mayLeave = useCallback(() => !unsaved.current || window.confirm(question), [question])

  useEffect(() => {
    const ask = (e: BeforeUnloadEvent) => {
      if (unsaved.current) e.preventDefault()
    }
    window.addEventListener('beforeunload', ask)
    return () => window.removeEventListener('beforeunload', ask)
  }, [])

  const blocker = useBlocker(useCallback(() => unsaved.current, []))
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    if (mayLeave()) blocker.proceed()
    else blocker.reset()
  }, [blocker, mayLeave])

  return { setUnsaved, mayLeave }
}
