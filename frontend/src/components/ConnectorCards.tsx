import { useCallback, useEffect, useState } from "react"
import { REPO_URL } from "@/lib/repo"
import { Link } from "react-router"
import { Cloud, HardDrive, ThumbsUp, type LucideIcon } from "lucide-react"
import { useTranslation } from "react-i18next"
import { toastCloudFailed } from "@/lib/cloudFailed"
import { uploadReason, type ReasonDetails } from "@/lib/uploadReason"
import { ApiError, apiFetch } from "@/api/client"
import UnusableSources from "@/components/UnusableSources"
import { removeSource } from "@/lib/removeSource"
import { uploadWarning } from "@/lib/uploadReason"

/**
 * Remote document-source connectors.
 *
 * A provider with no backend keeps the GitHub vote link (`label:connector:<id>`).
 * Amazon S3, Google Drive, and OneDrive are shipped: with a knowledge base
 * selected, zero bindings show a connect form and one or more bindings show
 * Sync / Remove / Add another.
 */
export interface Connector {
  id: string
  label: string
  icon: LucideIcon
  voteUrl: string
}

const REPO = REPO_URL
const voteSearch = (label: string) =>
  `${REPO}/issues?q=${encodeURIComponent(`is:issue label:connector:${label}`)}`

const SHIPPED = new Set(["s3", "gdrive", "onedrive"])

interface FieldSpec {
  key: string
  label: string
  hint?: string
}

const FORMS: Record<string, { needKb: string; hint?: string; fields: FieldSpec[] }> = {
  s3: {
    needKb: "connector.needKb",
    fields: [
      { key: "name", label: "connector.name" },
      { key: "region", label: "connector.region", hint: "connector.regionHint" },
      { key: "bucket", label: "connector.bucket" },
      { key: "prefix", label: "connector.prefix", hint: "connector.prefixHint" },
      { key: "endpoint_url", label: "connector.endpointUrl", hint: "connector.endpointUrlHint" },
    ],
  },
  gdrive: {
    needKb: "connector.needKbDrive",
    hint: "connector.gdriveTokenHint",
    fields: [
      { key: "name", label: "connector.name" },
      { key: "folder", label: "connector.folder", hint: "connector.folderHint" },
    ],
  },
  onedrive: {
    needKb: "connector.needKbOneDrive",
    hint: "connector.onedriveTokenHint",
    fields: [
      { key: "name", label: "connector.name" },
      { key: "path", label: "connector.path", hint: "connector.pathHint" },
    ],
  },
}

/** A remote file that is empty or has no text (#680). */
interface NotProcessed {
  name: string
  reason_code: string
  reason_details?: ReasonDetails | null
  message: string
}

/** A remote file that was added, but whose result should be checked (#964). */
interface FileWarning {
  name: string
  warning_code: string
  warning_details?: Record<string, string> | null
  message: string
}

function ProviderCard({ kb, connector }: { kb?: string; connector: Connector }) {
  const { t } = useTranslation(["common", "kb"])
  const spec = FORMS[connector.id]
  const Icon = connector.icon
  const [bindings, setBindings] = useState<BindingView[]>([])
  const [adding, setAdding] = useState(false)
  const [pending, setPending] = useState<"save" | "sync" | "remove" | null>(null)
  // The answer to a save. It can carry a warning, so it stays until closed (#793).
  const [saved, setSaved] = useState<{ kb: string; message: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [values, setValues] = useState<Record<string, string>>({})
  const [notProcessed, setNotProcessed] = useState<NotProcessed[]>([])
  const [warnings, setWarnings] = useState<FileWarning[]>([])

  const load = useCallback(async () => {
    if (!kb) return []
    const body = await apiFetch<{ connectors: BindingView[] }>(
      `/api/v1/connectors?kb=${encodeURIComponent(kb)}`,
    )
    return body.connectors.filter((item) => item.provider === connector.id)
  }, [kb, connector.id])

  const reload = useCallback(async () => {
    if (kb) setBindings(await load())
  }, [kb, load])

  useEffect(() => {
    if (!kb) return
    let cancelled = false
    load()
      .then(setBindings)
      .catch((exc: unknown) => {
        if (!cancelled) setError(exc instanceof Error ? exc.message : String(exc))
      })
    return () => {
      cancelled = true
    }
  }, [kb, load])

  const save = async () => {
    if (!kb) return
    setPending("save")
    setError(null)
    try {
      const { message } = await apiFetch<{ message: string }>("/api/v1/connectors", {
        method: "POST",
        body: { kb, provider: connector.id, ...values },
      })
      setSaved({ kb, message })
      setValues({})
      setAdding(false)
      await reload()
    } catch (exc) {
      const message = exc instanceof ApiError ? exc.message : String(exc)
      setError(t("connector.formError", { error: message }))
    } finally {
      setPending(null)
    }
  }

  const syncOne = async (bindingName: string) => {
    if (!kb) return
    setPending("sync")
    setError(null)
    setNotProcessed([])
    setWarnings([])
    try {
      const body = await apiFetch<{
        results: { not_processed: NotProcessed[]; cloud_failed?: string[] }[]
      }>("/api/v1/connectors/sync", {
        method: "POST",
        body: { kb, name: bindingName, non_interactive: true },
      })
      const results: { not_processed: NotProcessed[]; warnings?: FileWarning[] }[] = body.results
      setWarnings(results.flatMap((result) => result.warnings ?? []))
      setNotProcessed(body.results.flatMap((result) => result.not_processed))
      toastCloudFailed(t, body.results.flatMap((result) => result.cloud_failed ?? []))
      await reload()
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setPending(null)
    }
  }

  const removeOne = async (binding: BindingView) => {
    if (!kb) return
    setPending("remove")
    setError(null)
    try {
      await removeSource(kb, binding)
      await reload()
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc))
    } finally {
      setPending(null)
    }
  }

  const showForm = Boolean(kb) && (bindings.length === 0 || adding)

  const inner = (
    <>
      <div className="flex items-center gap-3">
        <span className="w-9 h-9 rounded-xl glass-2 border border-[hsl(var(--glass-border))] grid place-items-center shrink-0">
          <Icon className="w-4 h-4 text-muted-foreground" />
        </span>
        <div className="text-[13px] font-medium text-foreground">{connector.label}</div>
      </div>
      {!kb && <p className="mt-2 text-[12px] text-muted-foreground">{t(spec.needKb)}</p>}
      {kb && spec.hint && bindings.length === 0 && (
        <p className="mt-2 text-[12px] text-muted-foreground">{t(spec.hint)}</p>
      )}
      {kb && bindings.length > 0 && (
        <ul className="mt-3 space-y-2">
          {bindings.map((binding, index) => (
            <li key={`${index} ${binding.entry_id ?? binding.name}`} className="text-[12px]">
              <div className="font-medium text-foreground">{binding.name}</div>
              <div className="text-muted-foreground truncate">{binding.description}</div>
              <div className="text-muted-foreground">
                {binding.stale ? t("connector.notSynced") : t("connector.synced")}
              </div>
              {binding.error && <div className="text-red-600">{binding.error}</div>}
              <div className="mt-1 flex gap-2">
                <button
                  type="button"
                  disabled={pending !== null}
                  onClick={() => syncOne(binding.name)}
                  className="h-7 px-2 rounded-lg text-[12px] font-medium hover:bg-accent"
                >
                  {t("connector.sync")}
                </button>
                <button
                  type="button"
                  disabled={pending !== null}
                  onClick={() => removeOne(binding)}
                  className="h-7 px-2 rounded-lg text-[12px] font-medium text-red-600 hover:bg-red-50 dark:hover:bg-red-500/10"
                >
                  {t("connector.remove")}
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {saved && saved.kb === kb && (
        <div role="status" className="mt-2 rounded-lg bg-muted px-2.5 py-2 text-[12px]">
          <div className="font-medium text-foreground">{t("connector.serverAnswer")}</div>
          <p className="whitespace-pre-line break-words text-muted-foreground">{saved.message}</p>
          <button
            type="button"
            className="mt-1 font-medium text-accent-brand"
            onClick={() => setSaved(null)}
          >
            {t("actions.close")}
          </button>
        </div>
      )}
      {notProcessed.length > 0 && (
        <ul className="mt-2 space-y-1 text-[12px] text-muted-foreground">
          {notProcessed.map((file, index) => (
            <li key={index} className="break-words">
              <span className="text-foreground">{file.name}</span>: {uploadReason(t, file)}
            </li>
          ))}
        </ul>
      )}
      {warnings.length > 0 && (
        <ul className="mt-2 space-y-1 text-[12px] text-amber-700 dark:text-amber-400">
          {warnings.map((file, index) => (
            <li key={index} className="break-words">
              <span className="text-foreground">{file.name}</span>: {uploadWarning(t, file)}
            </li>
          ))}
        </ul>
      )}
      {kb && bindings.length > 0 && !adding && (
        <button
          type="button"
          className="mt-3 text-[12px] font-medium text-accent-brand"
          onClick={() => setAdding(true)}
        >
          {t("connector.addAnother")}
        </button>
      )}
      {showForm && (
        <form
          className="mt-3 space-y-2"
          onSubmit={(event) => {
            event.preventDefault()
            void save()
          }}
        >
          {spec.fields.map((field) => (
            <label key={field.key} className="block text-[11.5px] text-muted-foreground">
              {t(field.label)}
              <input
                className={inputCls}
                value={values[field.key] ?? ""}
                onChange={(event) =>
                  setValues((current) => ({ ...current, [field.key]: event.target.value }))
                }
              />
              {field.hint && <span className="mt-0.5 block">{t(field.hint)}</span>}
            </label>
          ))}
          <button
            type="submit"
            disabled={pending !== null}
            className="h-8 px-3 rounded-lg text-[12px] font-medium bg-accent-brand text-white disabled:opacity-60"
          >
            {pending === "save" ? t("connector.saving") : t("connector.save")}
          </button>
        </form>
      )}
      {error && <p className="mt-2 text-[12px] text-red-600">{error}</p>}
    </>
  )
  const outerCls = "rounded-2xl border border-[hsl(var(--glass-border))] glass px-4 py-3.5"
  if (!kb) {
    // No knowledge base selected (Settings / Data sources): the card is a
    // working link to the KB list — design contract: looks clickable -> IS
    // clickable (#94).
    return (
      <Link
        to="/kb"
        title={t(spec.needKb)}
        className={
          outerCls +
          " group block hover:shadow-glass hover:-translate-y-0.5 transition duration-fast ease-out-apple active:scale-[0.99]"
        }
      >
        {inner}
      </Link>
    )
  }
  return <div className={outerCls}>{inner}</div>
}

/** Grid of connector cards. Pass `kb` on a knowledge-base page so a shipped provider can bind. */
export default function ConnectorCards({ kb }: { kb?: string }) {
  return (
    <>
      {kb && <UnusableSources kb={kb} providers={SHIPPED} />}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
        {CONNECTORS.map((connector) =>
          SHIPPED.has(connector.id) ? (
            <ProviderCard key={connector.id} kb={kb} connector={connector} />
          ) : (
            <VoteCard key={connector.id} connector={connector} />
          ),
        )}
      </div>
    </>
  )
}

const CONNECTORS: Connector[] = [
  { id: "gdrive", label: "Google Drive", icon: Cloud, voteUrl: voteSearch("gdrive") },
  { id: "s3", label: "Amazon S3", icon: HardDrive, voteUrl: voteSearch("s3") },
  { id: "onedrive", label: "OneDrive", icon: Cloud, voteUrl: voteSearch("onedrive") },
]

interface BindingView {
  name: string
  provider: string
  description: string
  stale: boolean
  error: string | null
  entry_id?: string
}

const inputCls =
  "mt-1 w-full h-8 rounded-md border border-input bg-transparent px-2 text-[12px] font-mono2 outline-none focus-visible:ring-2 focus-visible:ring-ring"

function VoteCard({ connector }: { connector: Connector }) {
  const { t } = useTranslation("common")
  const Icon = connector.icon
  return (
    <a
      href={connector.voteUrl}
      target="_blank"
      rel="noopener noreferrer"
      title={t("connector.tooltip")}
      className="group rounded-2xl border border-[hsl(var(--glass-border))] glass px-4 py-3.5 flex items-center gap-3 hover:shadow-glass hover:-translate-y-0.5 transition duration-fast ease-out-apple active:scale-[0.99]"
    >
      <span className="w-9 h-9 rounded-xl glass-2 border border-[hsl(var(--glass-border))] grid place-items-center shrink-0">
        <Icon className="w-4 h-4 text-muted-foreground group-hover:text-accent-brand transition-colors" />
      </span>
      <div className="min-w-0 flex-1">
        <div className="text-[13px] font-medium text-foreground truncate">{connector.label}</div>
        <div className="text-[11.5px] text-muted-foreground mt-0.5 inline-flex items-center gap-1">
          <ThumbsUp className="w-3 h-3" />
          {t("connector.vote")}
        </div>
      </div>
    </a>
  )
}

