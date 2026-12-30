import { useState } from "react"
import type { OverwriteQuestion } from "@/components/OverwriteDialog"

/** The open question of `OverwriteDialog`, and `ask` to open it. A stopped turn is a no. */
export function useOverwriteQuestion() {
  const [question, setQuestion] = useState<OverwriteQuestion | null>(null)
  const ask = (kind: OverwriteQuestion["kind"], name: string, signal: AbortSignal) =>
    new Promise<boolean>((resolve) => {
      const answer = (yes: boolean) => { setQuestion(null); resolve(yes) }
      if (signal.aborted) return resolve(false)
      signal.addEventListener("abort", () => answer(false), { once: true })
      setQuestion({ kind, name, answer })
    })
  return { question, ask }
}
