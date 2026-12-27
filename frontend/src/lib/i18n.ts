import i18n, { type ResourceKey } from "i18next"
import { initReactI18next } from "react-i18next"

export const SUPPORTED_LANGUAGES = ["en", "ru"] as const
export type Language = (typeof SUPPORTED_LANGUAGES)[number]

/** All namespaces, one `locales/<lng>/<ns>.json` each. */
export const NAMESPACES = [
  "common",
  "home",
  "kbList",
  "kb",
  "kbSettings",
  "settings",
  "chat",
  "artifacts",
] as const

// Part of the bundle (about 50 kB for both languages): texts loaded later show
// their keys until they arrive, and for good when that fails (#772).
const files = import.meta.glob<ResourceKey>("../locales/*/*.json", { eager: true, import: "default" })
const resources = Object.fromEntries(
  SUPPORTED_LANGUAGES.map((lng) => [
    lng,
    Object.fromEntries(NAMESPACES.map((ns) => [ns, files[`../locales/${lng}/${ns}.json`]])),
  ]),
)

void i18n
  .use(initReactI18next)
  .init({
    resources,
    fallbackLng: "en", // a skipped key shows English (the fallback contract)
    supportedLngs: [...SUPPORTED_LANGUAGES],
    ns: NAMESPACES,
    defaultNS: "common",
    load: "languageOnly", // "en-US" → "en"
    interpolation: { escapeValue: false }, // React already escapes
    react: { useSuspense: false }, // no Suspense boundaries in the tree; avoid a hard suspend
  })

export default i18n
