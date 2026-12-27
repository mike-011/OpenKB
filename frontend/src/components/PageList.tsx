import { useMemo, useState } from "react"
import { useTranslation } from "react-i18next"
import { FileText } from "lucide-react"
import type { KbInventory } from "@/api/wiki"
import Pager from "@/components/Pager"
import { pageOf } from "@/lib/pages"
import { cn } from "@/lib/utils"

export type TypeKey = "concepts" | "entities" | "summaries" | "reports"

/** Build the wiki path for a page name given its type. summaries/concepts/
 * entities are stems (endpoint appends .md); reports are full names. */
function pathFor(type: TypeKey, name: string): string {
  return `${type}/${name}`
}

/**
 * Paginated page list for ONE wiki type. The type is fixed by the active
 * Overview card (Sub-project G removed the internal segmented control); only
 * pagination is local state. Callers remount this via `key={type}` so page
 * resets on a type switch — mirroring the old selectType reset.
 */
export default function PageList({
  inv,
  type,
  activePath,
  onOpen,
}: {
  inv: KbInventory | null
  type: TypeKey
  activePath: string | null
  onOpen: (path: string) => void
}) {
  const { t } = useTranslation("kb")
  const [page, setPage] = useState(0)

  const names = useMemo<string[]>(() => (inv ? (inv[type] ?? []) : []), [inv, type])

  const { slice, page: clampedPage, count: pageCount } = pageOf(names, page)

  return (
    <div className="flex flex-col flex-1 min-h-0">
      <div className="flex-1 min-h-0 overflow-y-auto scroll-edge-top px-2 pt-2 pb-2">
        {slice.length === 0 ? (
          <div className="text-[12px] text-muted-foreground px-2 py-6 text-center">
            {t("pageList.empty")}
          </div>
        ) : (
          slice.map((name) => {
            const path = pathFor(type, name)
            return (
              <button
                key={path}
                onClick={() => onOpen(path)}
                className={cn(
                  "w-full flex items-center gap-2 px-2.5 h-8 rounded-apple-sm text-left text-[12.5px] transition-colors duration-fast ease-out-apple",
                  path === activePath
                    ? "bg-accent-brand/10 text-accent-brand font-medium"
                    : "text-muted-foreground hover:bg-accent/50 hover:text-foreground",
                )}
              >
                <FileText className="w-3.5 h-3.5 shrink-0 opacity-50" />
                <span className="truncate font-mono2 text-[12px]">{name}</span>
              </button>
            )
          })
        )}
      </div>

      <Pager
        page={clampedPage}
        count={pageCount}
        onPage={setPage}
        className="shrink-0 px-3 py-1.5 border-t border-[hsl(var(--glass-border))]"
      />
    </div>
  )
}
