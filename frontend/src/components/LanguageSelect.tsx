import { LANGUAGES, languageCode } from "@/lib/languages"
import { cn } from "@/lib/utils"

/**
 * Closed picker for the wiki output language: a native `<select>` (exposed as
 * a combobox) listing the catalog's autonyms as labels and ISO 639-1 codes as
 * values. Free-text entry is intentionally gone (design contract: pickers over
 * free text for fixed lists) and `autoComplete="off"` keeps browser autofill
 * away from the code-carrying control.
 *
 * A value outside the catalog (a legacy or foreign config value) renders as an
 * extra option, so it is never swapped for the first list element and
 * round-trips unchanged until the user picks another language.
 */
export default function LanguageSelect({
  value,
  onChange,
  disabled,
  id,
  describedBy,
  className,
}: {
  /** Stored language value: an ISO 639-1 code or a legacy name (see languages.ts). */
  value: string
  /** Receives the picked language as its ISO 639-1 code. */
  onChange: (code: string) => void
  disabled?: boolean
  /** Id for the owning `<label htmlFor=…>` association. */
  id?: string
  /** Id of the helper text, linked via `aria-describedby`. */
  describedBy?: string
  className?: string
}) {
  const code = languageCode(value)
  const inCatalog = LANGUAGES.some((l) => l.code === code)
  return (
    <select
      id={id}
      aria-describedby={describedBy}
      value={code}
      disabled={disabled}
      autoComplete="off"
      onChange={(e) => onChange(e.target.value)}
      className={cn(
        'mt-1.5 w-full h-9 rounded-md border border-input bg-transparent px-3 text-[13px] font-mono2 outline-none focus-visible:ring-2 focus-visible:ring-ring focus:border-accent-brand',
        className,
      )}
    >
      {!inCatalog && <option value={code}>{value}</option>}
      {LANGUAGES.map((l) => (
        <option key={l.code} value={l.code}>
          {l.name}
        </option>
      ))}
    </select>
  )
}
