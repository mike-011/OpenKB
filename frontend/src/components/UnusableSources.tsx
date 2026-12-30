import { useCallback, useEffect, useState } from "react"
import { useTranslation } from "react-i18next"
import { apiFetch } from "@/api/client"
import { removeSource } from "@/lib/removeSource"

interface Entry {
  name: string
  provider: string
  description: string
  entry_id?: string
}

/** Entries of `config.yaml` without a known provider, which no card shows. */
export default function UnusableSources({ kb, providers }: { kb: string; providers: Set<string> }) {
  const { t } = useTranslation("common")
  const [entries, setEntries] = useState<Entry[]>([])
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    const body = await apiFetch<{ connectors: Entry[] }>(
      `/api/v1/connectors?kb=${encodeURIComponent(kb)}`,
    )
    return body.connectors.filter((entry) => entry.entry_id && !providers.has(entry.provider))
  }, [kb, providers])

  useEffect(() => {
    let cancelled = false
    load().then(
      (found) => {
        if (!cancelled) setEntries(found)
      },
      () => {
        if (!cancelled) setEntries([]) // the cards show why the list did not load
      },
    )
    return () => {
      cancelled = true
    }
  }, [load])

  const remove = async (entry: Entry) => {
    setPending(true)
    setError(null)
    try {
      await removeSource(kb, entry)
      setEntries(await load())
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setPending(false)
    }
  }

  if (entries.length === 0) return null
  return (
    <section
      aria-label={t("connector.unusable")}
      className="mb-2.5 rounded-2xl border border-[hsl(var(--glass-border))] glass px-4 py-3.5 text-[12px]"
    >
      <h3 className="text-[13px] font-medium text-foreground">{t("connector.unusable")}</h3>
      <ul className="mt-2 space-y-2">
        {entries.map((entry, index) => (
          <li key={`${index} ${entry.entry_id}`}>
            <div className="font-medium text-foreground break-words">{entry.name}</div>
            <div className="text-red-600 break-words">{entry.description}</div>
            <button
              type="button"
              disabled={pending}
              onClick={() => void remove(entry)}
              className="mt-1 h-7 px-2 rounded-lg font-medium text-red-600 hover:bg-red-50 dark:hover:bg-red-500/10"
            >
              {t("connector.remove")}
            </button>
          </li>
        ))}
      </ul>
      {error && <p className="mt-2 text-red-600">{error}</p>}
    </section>
  )
}
