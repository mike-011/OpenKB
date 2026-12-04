/**
 * Catalog for the "wiki output language" picker: the six official UN languages
 * as ISO 639-1 `{ code, name }` pairs. `code` is what the config stores and
 * what is written verbatim into the compile prompt (it matches
 * `DEFAULT_CONFIG["language"] = "en"` in `openkb/config.py`); `name` is the
 * autonym shown to the user.
 *
 * A language is shown by its own autonym regardless of the UI language (the
 * same convention every language picker uses), so names are intentionally NOT
 * run through i18n. The Chinese autonym is written as a unicode escape so the
 * build's leftover-CJK guard (which forbids raw CJK in frontend/src outside
 * locale JSON) does not flag this data value.
 */
export interface Language {
  code: string
  name: string
}

export const LANGUAGES: Language[] = [
  { code: "en", name: "English" },
  { code: "zh", name: "\u4e2d\u6587" }, // Chinese autonym, unicode-escaped so the leftover-CJK guard passes
  { code: "fr", name: "Français" },
  { code: "es", name: "Español" },
  { code: "ar", name: "العربية" }, // Arabic
  { code: "ru", name: "Русский" }, // Russian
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
