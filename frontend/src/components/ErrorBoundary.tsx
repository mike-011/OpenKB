import { Component, type ReactNode } from "react"
import { useTranslation } from "react-i18next"
import { Button } from "@/components/ui/button"
import { openConnectionDialog } from "@/api/client"

function Crash({ error }: { error: Error }) {
  const { t } = useTranslation("common")
  return (
    <div role="alert" className="flex-1 grid place-items-center overflow-y-auto p-6">
      <div className="max-w-md space-y-3 text-center">
        <h1 className="text-[17px] font-bold text-foreground">{t("crash.title")}</h1>
        <p className="text-[13px] text-muted-foreground break-words">{error.message}</p>
        <div className="flex flex-wrap justify-center gap-2">
          <Button onClick={() => window.location.reload()}>{t("crash.reload")}</Button>
          <Button
            variant="outline"
            onClick={() => {
              window.location.hash = "#/"
              window.location.reload()
            }}
          >
            {t("crash.home")}
          </Button>
          <Button variant="outline" onClick={openConnectionDialog}>
            {t("auth.connectionTitle")}
          </Button>
        </div>
      </div>
    </div>
  )
}

/** Shows a message instead of an empty page when drawing fails. */
export default class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null }

  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? error : new Error(String(error)) }
  }

  render() {
    return this.state.error ? <Crash error={this.state.error} /> : this.props.children
  }
}
