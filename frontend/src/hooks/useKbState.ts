import { useCallback, useEffect, useRef, useSyncExternalStore, type SetStateAction } from 'react'

/**
 * State of long work on a knowledge base ("Recompile all", an upload). It lives
 * outside the components, so closing a panel or opening another page neither
 * stops the work nor loses its progress (#585). A reload still loses both.
 */
const store = new Map<string, Map<string, unknown>>()
const listeners = new Set<() => void>()

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** `useState`, kept per KB under `name`. A name ending in `:running` marks work
 *  in progress. `initial` must be the same object on every render. */
export function useKbState<T>(kb: string, name: string, initial: T) {
  const read = () => (store.get(kb)?.get(name) as T | undefined) ?? initial
  const value = useSyncExternalStore(subscribe, read)
  const set = useCallback(
    (next: SetStateAction<T>) => {
      const values = store.get(kb) ?? new Map<string, unknown>()
      store.set(kb, values)
      const old = (values.get(name) as T | undefined) ?? initial
      values.set(name, typeof next === 'function' ? (next as (v: T) => T)(old) : next)
      listeners.forEach((listener) => listener())
    },
    [kb, name, initial],
  )
  return [value, set] as const
}

/** Call `onDone` when `running` turns false, also for a run that was started
 *  before this component was mounted. */
export function useWhenDone(running: boolean, onDone: () => void): void {
  const was = useRef(running)
  useEffect(() => {
    if (was.current && !running) onDone()
    was.current = running
  }, [running, onDone])
}

/** Drop what is kept for a deleted KB, so a new one with its name starts clean. */
export function forgetKbState(kb: string): void {
  store.delete(kb)
}

// A reload or a closed tab does cancel the requests: ask the user first.
window.addEventListener('beforeunload', (event) => {
  const busy = [...store.values()].some((values) =>
    [...values].some(([name, value]) => name.endsWith(':running') && value === true),
  )
  if (busy) event.preventDefault()
})
