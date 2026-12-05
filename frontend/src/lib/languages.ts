/**
 * Catalog for the "wiki output language" picker: the supported languages as
 * ISO 639-1 `{ code, name }` pairs — currently exactly English and Russian
 * (owner decision 2026-12-04). `code` is what the config stores and what is
 * written verbatim into the compile prompt (it matches
 * `DEFAULT_CONFIG["language"] = "en"` in `openkb/config.py`); `name` is the
 * autonym — every language is shown in its own language (each name appears
 * exactly as written here) regardless of the UI language, the same convention
 * every language picker uses, so names are intentionally NOT run through i18n.
 *
 * To support one more language: add a single `{ code, name }` entry below and
 * add the same pair to SUPPORTED in `frontend/e2e/language-select.spec.ts` —
 * the list expectations there derive from it. Nothing else is wired to the set.
 */
export interface Language {
  code: string
  name: string
}

export const LANGUAGES: Language[] = [
  { code: "en", name: "English" },
  { code: "ru", name: "Русский" },
]

/**
 * Display name for a stored language value («code/name → name») — used by the
 * inheritance badges so helpers show names, never raw codes. Accepts a catalog
 * code or a catalog autonym (legacy free-text values); any other value passes
 * through unchanged (never invent a substitute).
 */
export function languageName(value: string): string {
  const lang = LANGUAGES.find((l) => l.code === value || l.name === value)
  return lang ? lang.name : value
}

/**
 * Normalise a stored language value to its ISO 639-1 code («name/code → code»).
 * A legacy value that matches a catalog autonym is recognised and normalised
 * (e.g. "English" → "en"); any other value passes through unchanged and is
 * preserved until the user picks another language from the list.
 */
export function languageCode(value: string): string {
  const lang = LANGUAGES.find((l) => l.code === value || l.name === value)
  return lang ? lang.code : value
}
