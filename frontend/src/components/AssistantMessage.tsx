import { useTranslation, Trans } from "react-i18next"
import { BookText, CheckCircle2, CircleSlash2, FileText, FolderInput, Loader2, Sparkles } from "lucide-react"
import MarkdownView from "@/components/MarkdownView"
import ArtifactCard, { type Artifact } from "@/components/ArtifactCard"
import type { ChatTurnState, Source } from "@/api/chat"

/**
 * One tool-read step in the interleaved turn trace: a compact status line that
 * shows a spinner while the read is in flight and a green ✅ once it resolves.
 * A `page` read is clickable (opens the real wiki page via {@link openSource},
 * exactly like the old source chip); a `doc` read is a non-clickable label
 * (its PageIndex-internal content has no standalone page to open).
 */
function ToolStep({ source, done, onOpen }: { source: Source; done: boolean; onOpen: (s: Source) => void }) {
  const { t } = useTranslation("chat")
  const TypeIcon = source.kind === "page" ? FileText : BookText
  const base =
    "inline-flex items-center gap-2 max-w-full rounded-xl border border-[hsl(var(--glass-border))] glass-2 px-3 py-1.5 text-[12.5px] text-muted-foreground"
  const inner = (
    <>
      {done ? (
        <CheckCircle2 className="w-3.5 h-3.5 shrink-0 text-emerald-500" />
      ) : (
        <Loader2 className="w-3.5 h-3.5 shrink-0 animate-spin text-accent-brand" />
      )}
      <TypeIcon className="w-3 h-3 shrink-0 opacity-70" />
      <span className="min-w-0 break-all">
        <Trans
          t={t}
          i18nKey="chat:step.read"
          values={{ path: source.label }}
          components={[<span className="font-mono2 text-foreground" />]}
        />
      </span>
    </>
  )
  if (source.kind === "page") {
    return (
      <button
        type="button"
        onClick={() => onOpen(source)}
        title={t("sources.pageTip")}
        className={`${base} text-left hover:text-accent-brand hover:border-accent-brand/40 transition duration-fast ease-out-apple active:scale-[0.97]`}
      >
        {inner}
      </button>
    )
  }
  return (
    <div className={base} title={t("sources.internalTip")}>
      {inner}
    </div>
  )
}

export default function AssistantMessage({
  kb,
  turn,
  onOpen,
  onOpenArtifact,
}: {
  kb: string
  turn: ChatTurnState
  onOpen: (s: Source) => void
  onOpenArtifact: (a: Artifact) => void
}) {
  const { t } = useTranslation("chat")
  const streaming = !turn.done
  // "Thinking…" only before any trace exists; once steps arrive, the trailing
  // not-done tool step (or streaming text) carries the in-flight affordance.
  const showThinking = streaming && turn.steps.length === 0 && !turn.error
  return (
    <div className="flex gap-3 anim-fade-up">
      <span className="w-7 h-7 rounded-lg bg-accent-brand text-white grid place-items-center shrink-0 mt-0.5">
        <Sparkles className="w-3.5 h-3.5" />
      </span>
      <div className="min-w-0 flex-1 max-w-[720px]">
        {/* 思考中：尚无任何步骤时的等待态 */}
        {showThinking && (
          <div className="inline-flex items-center gap-2 rounded-xl border border-[hsl(var(--glass-border))] glass-2 px-3 py-1.5 text-[12.5px] text-muted-foreground">
            <Loader2 className="w-3.5 h-3.5 animate-spin text-accent-brand" />
            {t("chat:reading.thinking")}
          </div>
        )}

        {/* 有序步骤轨迹：叙述文本与工具读取按 SSE 到达顺序交错渲染 */}
        <div className="space-y-3">
          {turn.steps.map((step, i) =>
            step.kind === "text" ? (
              step.text.trim() ? (
                <div key={`step-${i}`} className="text-[14px]">
                  <MarkdownView
                    kb={kb}
                    source={step.text}
                    onWikiLink={(target) => onOpen({ kind: "page", label: target, path: target })}
                  />
                </div>
              ) : null
            ) : (
              <div key={`step-${i}`}>
                <ToolStep source={step.source} done={step.done} onOpen={onOpen} />
              </div>
            ),
          )}
        </div>

        {turn.unfinished && (
          <div className="mt-3 flex items-center gap-1.5 text-[12.5px] text-amber-700 dark:text-amber-400">
            <CircleSlash2 className="w-3.5 h-3.5 shrink-0" />
            {t(`chat:unfinished.${turn.unfinished}`)}
          </div>
        )}

        {/* 错误 */}
        {turn.error && (
          <div className="mt-3 rounded-lg bg-red-50 dark:bg-red-500/10 border border-red-200/70 dark:border-red-500/25 px-3 py-2 text-[13px] text-red-600 dark:text-red-400">
            {t("chat:requestError", { error: turn.error })}
          </div>
        )}

        {/* 会话中生成的可查看 HTML 文件（来自 write_file 的 artifact 事件） */}
        {turn.artifacts.length > 0 && (
          <div className="mt-3 space-y-2">
            {turn.artifacts.map((f) => (
              <ArtifactCard
                key={f.path}
                artifact={{ type: "file", kb: f.kb, name: f.name, path: f.path }}
                onOpen={onOpenArtifact}
              />
            ))}
          </div>
        )}

        {/* 沉淀提示（query 的 saved_path） */}
        {turn.savedPath && (
          <div className="mt-3 inline-flex items-center gap-1.5 text-[12px] text-emerald-700 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-500/10 border border-emerald-200/70 dark:border-emerald-500/25 rounded-lg px-2.5 py-1.5">
            <FolderInput className="w-3.5 h-3.5" />{t("chat:savedTo", { path: turn.savedPath })}
          </div>
        )}
      </div>
    </div>
  )
}
