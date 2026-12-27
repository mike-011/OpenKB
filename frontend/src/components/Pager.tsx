import { useTranslation } from "react-i18next"
import { cn } from "@/lib/utils"

/** Previous / next below a list with more than one page. */
export default function Pager({
  page,
  count,
  onPage,
  className,
}: {
  page: number
  count: number
  onPage: (page: number) => void
  className?: string
}) {
  const { t } = useTranslation("kb")
  if (count < 2) return null
  return (
    <div className={cn("flex items-center justify-between text-[11px] text-muted-foreground", className)}>
      <button
        disabled={page === 0}
        onClick={() => onPage(page - 1)}
        className="disabled:opacity-40 hover:text-foreground"
      >
        {t("pageList.prev")}
      </button>
      <span className="tabular-nums">
        {page + 1} / {count}
      </span>
      <button
        disabled={page >= count - 1}
        onClick={() => onPage(page + 1)}
        className="disabled:opacity-40 hover:text-foreground"
      >
        {t("pageList.next")}
      </button>
    </div>
  )
}
