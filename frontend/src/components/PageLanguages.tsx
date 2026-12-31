import { useTranslation } from 'react-i18next'
import { LANGUAGES, languageCode, languageName } from '@/lib/languages'
import { cn } from '@/lib/utils'

/** The language switch over an open page. Hidden while there is nothing to choose. */
export function PageLanguageSwitch({ languages, current, onChange }: {
  /** The first is the language the page is written in. */
  languages: string[]
  current: string
  /** `null` is the page as it is written. */
  onChange: (lang: string | null) => void
}) {
  const { t } = useTranslation('kb')
  if (languages.length < 2) return null
  return (
    <div role="group" aria-label={t('reader.language')} className="flex flex-wrap rounded-lg border border-[hsl(var(--glass-border))] p-0.5">
      {languages.map((lang, i) => (
        <button
          key={lang}
          aria-pressed={lang === current}
          onClick={() => onChange(i === 0 ? null : lang)}
          className={cn(
            'h-6 rounded-md px-2 text-[12px] font-medium transition-colors',
            lang === current ? 'bg-accent text-foreground' : 'text-muted-foreground hover:text-foreground',
          )}
        >
          {languageName(lang)}
        </button>
      ))}
    </div>
  )
}

/** The settings row: in which other languages a page can be read. */
export function PageLanguagesRow({ languages, busy, onSet }: {
  languages: string[]
  busy: boolean
  onSet: (languages: string[] | null) => void
}) {
  const { t } = useTranslation('kbSettings')
  const [main, ...others] = languages
  // A language that is set in the file and not in the catalog stays in the list.
  const offered = [...new Set([...LANGUAGES.map((l) => l.code), ...others])].filter(
    (lang) => lang === main || languageCode(lang) !== languageCode(main),
  )
  const toggle = (lang: string, on: boolean) => {
    const next = on ? [...others, lang] : others.filter((l) => l !== lang)
    onSet(next.length ? [main, ...next] : null)
  }
  return (
    <fieldset disabled={busy}>
      <legend className="text-[12px] font-medium text-muted-foreground">{t('readLanguages.label')}</legend>
      <div className="mt-1.5 flex flex-wrap gap-x-4 gap-y-1">
        {offered.filter((lang) => lang !== main).map((lang) => (
          <label key={lang} className="inline-flex items-center gap-1.5 text-[13px]">
            <input type="checkbox" checked={others.includes(lang)} onChange={(e) => toggle(lang, e.target.checked)} />
            {languageName(lang)}
          </label>
        ))}
      </div>
      <p className="mt-1 text-[11.5px] text-muted-foreground">{t('readLanguages.note')}</p>
    </fieldset>
  )
}
