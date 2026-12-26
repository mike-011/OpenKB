import { createContext, useContext, useEffect, useState, type ReactNode } from "react"
import { Languages } from "lucide-react"
import { useTranslation } from "react-i18next"
import i18n, { SUPPORTED_LANGUAGES, type Language } from "@/lib/i18n"

const KEY = "openkb_lang"

const LanguageCtx = createContext<{
  language: Language
  setLanguage: (l: Language) => void
} | null>(null)

/** Initial language: a stored choice wins — but only when it is one of
 * SUPPORTED_LANGUAGES; an unsupported stored value (e.g. left behind by a
 * removed locale) falls through to browser/OS detection (anything starting
 * "ru" → ru, else en — `en` is the fallback language of the app).
 * Detection only picks the INITIAL value. */
function detectInitial(): Language {
  const stored = localStorage.getItem(KEY)
  if (stored && (SUPPORTED_LANGUAGES as readonly string[]).includes(stored)) {
    return stored as Language
  }
  const nav = (navigator.languages?.[0] ?? navigator.language ?? "").toLowerCase()
  if (nav.startsWith("ru")) return "ru"
  return "en"
}

export function LanguageProvider({ children }: { children: ReactNode }) {
  const [language, setLanguageState] = useState<Language>(() => {
    const initial = detectInitial()
    if (i18n.language !== initial) void i18n.changeLanguage(initial)
    return initial
  })

  // Screen readers choose the voice by it, browsers offer a translation.
  useEffect(() => {
    document.documentElement.lang = language
  }, [language])

  const setLanguage = (l: Language) => {
    localStorage.setItem(KEY, l)
    setLanguageState(l)
    void i18n.changeLanguage(l) // re-renders every mounted useTranslation() consumer
  }

  return <LanguageCtx.Provider value={{ language, setLanguage }}>{children}</LanguageCtx.Provider>
}

export function useLanguage() {
  const ctx = useContext(LanguageCtx)
  if (!ctx) throw new Error("useLanguage must be used within LanguageProvider")
  return ctx
}

/** Language toggle icon button (cycles en → ru — the order the locales
 * are listed in SUPPORTED_LANGUAGES). Same `h-8 w-8` shape as ThemeToggle;
 * slots into App.tsx's top-right chrome pill next to it. */
export function LanguageToggle({ className }: { className?: string }) {
  const { language, setLanguage } = useLanguage()
  const { t } = useTranslation("common")
  const i = SUPPORTED_LANGUAGES.indexOf(language)
  const next = SUPPORTED_LANGUAGES[(i + 1) % SUPPORTED_LANGUAGES.length]
  const label = t(`language.${language}`)
  return (
    <button
      onClick={() => setLanguage(next)}
      title={t("language.toggleTitle", { label })}
      aria-label={t("language.toggleAria", { label })}
      className={`grid h-8 w-8 place-items-center rounded-lg ${className ?? ""}`}
    >
      <Languages className="w-4 h-4" />
    </button>
  )
}
