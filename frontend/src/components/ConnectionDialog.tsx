import { useEffect, useState } from "react"
import { useTranslation } from "react-i18next"
import { KeyRound, Loader2 } from "lucide-react"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import {
  checkConnection,
  getApiBase,
  getToken,
  onOpenConnectionDialog,
  onUnauthorized,
  setConnection,
  type ConnectionProblem,
} from "@/api/client"

const inputCls =
  "mt-1.5 w-full h-9 rounded-md border border-input bg-transparent px-3 text-[13px] font-mono2 outline-none focus-visible:ring-2 focus-visible:ring-ring focus:border-accent-brand"

/** The fields start from the stored connection; mounted anew on every opening. */
function ConnectionForm({ initialProblem }: { initialProblem: ConnectionProblem | null }) {
  const { t } = useTranslation("common")
  const [base, setBase] = useState(getApiBase)
  const [token, setToken] = useState(getToken)
  const [problem, setProblem] = useState(initialProblem)
  const [submitting, setSubmitting] = useState(false)

  const submit = async () => {
    setSubmitting(true)
    // Saved only when it works: a wrong address or token must not lock the page.
    const found = await checkConnection(base.trim(), token.trim())
    if (found) {
      setProblem(found)
      setSubmitting(false)
      return
    }
    setConnection(base.trim(), token.trim())
    // Full reload re-runs every page's fetches with the new credentials. The
    // HashRouter route lives in the URL fragment, so the current view is kept.
    window.location.reload()
  }

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault()
        void submit()
      }}
      className="space-y-3"
    >
      <div>
        <label htmlFor="connection-token" className="text-[12px] font-medium text-muted-foreground">
          {t("auth.tokenLabel")}
        </label>
        <input
          id="connection-token"
          autoFocus
          type="password"
          value={token}
          onChange={(e) => setToken(e.target.value)}
          className={inputCls}
        />
      </div>
      <div>
        <label htmlFor="connection-base" className="text-[12px] font-medium text-muted-foreground">
          {t("auth.baseLabel")}
        </label>
        <input
          id="connection-base"
          value={base}
          onChange={(e) => setBase(e.target.value)}
          placeholder="http://127.0.0.1:7566"
          className={inputCls}
        />
      </div>
      {problem && (
        <p role="alert" className="text-[12.5px] text-red-600 dark:text-red-400">
          {t(`auth.problem.${problem}`)}
        </p>
      )}

      <DialogFooter>
        <Button type="submit" disabled={submitting}>
          {submitting ? <Loader2 className="w-4 h-4 animate-spin" /> : null}
          {t("auth.connect")}
        </Button>
      </DialogFooter>
    </form>
  )
}

/**
 * The API address and the token of this browser. Local-first use needs neither,
 * so it opens only when a request gets 401, when a stored connection does not
 * work, or from the settings.
 */
export default function ConnectionDialog() {
  const { t } = useTranslation("common")
  const [open, setOpen] = useState(false)
  const [problem, setProblem] = useState<ConnectionProblem | null>(null)
  // The server asks for a token this browser does not have.
  const tokenAsked = problem === "needed"

  useEffect(() => {
    const show = (found: ConnectionProblem | null) => {
      setProblem(found)
      setOpen(true)
    }
    onUnauthorized(() => show(getToken() ? "refused" : "needed"))
    // A stored address or token that stopped working is asked for again.
    if (getApiBase() || getToken()) {
      void checkConnection(getApiBase(), getToken()).then((found) => {
        if (found) show(found)
      })
    }
    return onOpenConnectionDialog(() => show(null))
  }, [])

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <KeyRound className="w-4 h-4 text-accent-brand" />
            {tokenAsked ? t("auth.title") : t("auth.connectionTitle")}
          </DialogTitle>
          <DialogDescription>
            {tokenAsked ? t("auth.description") : t("auth.connectionDescription")}
          </DialogDescription>
        </DialogHeader>
        <ConnectionForm initialProblem={tokenAsked ? null : problem} />
      </DialogContent>
    </Dialog>
  )
}
