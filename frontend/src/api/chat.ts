import { apiFetch, apiStream, type SseEvent } from "./client"
import i18n from "@/lib/i18n"

/**
 * A provenance "source" derived from a `tool_call` the agent made during a
 * turn.
 *
 * This is NOT a model-authored citation — the real backend emits no citations.
 * It is the set of wiki artifacts the agent actually *read*, reconstructed from
 * the live SSE `tool_call` stream via an explicit WHITELIST of tool names
 * (never a blacklist): only tools whose provenance we can name are surfaced;
 * every other tool name is ignored (see {@link toolCallSources}).
 *
 *  - kind `"page"`: a page of a `read_file` or `read_files` call. Clickable — the path resolves to
 *    a real wiki page via `/api/v1/page {kb, path}`.
 *  - kind `"doc"`: a `get_page_content(doc_name, pages)` call against a long
 *    (PageIndex) document's internal JSON metadata. No endpoint serves that, so
 *    it renders as a non-clickable label — still shown, so the answer's
 *    provenance is honest about having drawn on a long document, not only wiki
 *    pages.
 */
export interface Source {
  kind: "page" | "doc"
  /** Display label: the page path (kind `"page"`) or doc name (kind `"doc"`). */
  label: string
  /** Wiki-relative page path — present only for kind `"page"`. */
  path?: string
  /** Long-document name — present only for kind `"doc"`. */
  docName?: string
}

/**
 * One item in a turn's ORDERED, interleaved trace, preserving SSE arrival
 * order: a chunk of the model's narration/answer text, or one tool read.
 *
 *  - `text`: a contiguous run of `delta` text (one block of narration, or the
 *    final answer). Consecutive deltas coalesce into the same trailing step.
 *  - `tool`: one whitelisted read (`toolCallSources`). `done` flips true once a
 *    LATER tool call arrives (the previous read must have completed) or the
 *    turn settles (`final`/`done`), driving the ✅-when-resolved affordance.
 */
export type TurnStep =
  | { kind: "text"; text: string }
  | { kind: "tool"; source: Source; done: boolean }

/**
 * Accumulated state for ONE assistant turn, folded from the SSE event stream.
 *
 * Sources are per-turn: dedupe happens within this object only, never across a
 * whole session. The same page read again in a later turn is a distinct, valid
 * source and must not be suppressed by an earlier turn.
 */
export interface ChatTurnState {
  /** Answer text: accumulated from `delta` events (progressive) and confirmed
   *  by the `final` event. Kept flat alongside `steps` for session restore and
   *  any other consumer that wants the whole answer as one string. */
  answer: string
  /** Ordered, interleaved trace of narration text and tool reads, in SSE
   *  arrival order — the source of truth for step-by-step rendering. */
  steps: TurnStep[]
  /** Whitelisted, per-turn-deduped provenance, in first-seen order. */
  sources: Source[]
  /** Most recent in-progress read, for a live "reading X…" indicator; null once
   *  the turn is idle or finished. */
  reading: Source | null
  /** Chat session id — only chat's `final` carries it; query turns stay null. */
  sessionId: string | null
  /** Where a saved query answer landed (query's `final.saved_path`). */
  savedPath: string | null
  /** Turn count from chat's `final`. */
  turnCount: number | null
  /** True once the terminal `done` event arrives. */
  done: boolean
  /** Error message from an `error` event, else null. */
  error: string | null
  /** Set when the answer is not complete: stopped, or failed (#719). */
  unfinished: Unfinished | null
  /** Viewable HTML files this turn produced via the chat agent's write_file
   *  tool (from `artifact` SSE events). `kb` is captured at fold time (the
   *  active KB when the artifact event arrived), NOT re-attached at render
   *  time — the top-level `kb` state can change mid-session (KB dropdown
   *  switch), and a historical turn's file must keep pointing at the KB it
   *  was actually produced under. */
  artifacts: { path: string; name: string; kb: string }[]
}

export type Unfinished = "stopped" | "failed"

/** How a saved turn ended, when it did not finish. */
export function unfinishedOf(trace: PersistedTraceStep[] | undefined): Unfinished | null {
  const last = trace?.[trace.length - 1]?.kind
  return last === "stopped" || last === "failed" ? last : null
}

export function initialTurnState(): ChatTurnState {
  return {
    answer: "",
    steps: [],
    sources: [],
    reading: null,
    sessionId: null,
    savedPath: null,
    turnCount: null,
    done: false,
    error: null,
    unfinished: null,
    artifacts: [],
  }
}

/** Normalize a wiki path for dedupe: strip a leading `./`, surrounding slashes,
 *  and a trailing `.md` so `summaries/x` and `summaries/x.md` collapse to one. */
function normalizePath(path: string): string {
  return path
    .trim()
    .replace(/^\.\//, "")
    .replace(/^\/+|\/+$/g, "")
    .replace(/\.md$/i, "")
}

function sourceKey(s: Source): string {
  return s.kind === "page"
    ? `page:${normalizePath(s.path ?? "")}`
    : `doc:${(s.docName ?? "").trim()}`
}

const text = (value: unknown) => (typeof value === "string" ? value.trim() : "")
const pageSource = (path: string): Source => ({ kind: "page", label: path, path })

/**
 * The WHITELIST: the agent's tools that read a page or a document, and what each
 * call read. Any other tool (`search`, `get_image`, or one added later) is not a
 * source, so it never becomes a misleading chip. A new tool of the agent must be
 * sorted in `tests/test_web_read_tools.py`.
 */
const READ_TOOLS: Record<string, (args: Record<string, unknown>) => Source[]> = {
  read_file: (args) => [text(args.path)].filter(Boolean).map(pageSource),
  read_files: (args) =>
    (Array.isArray(args.paths) ? args.paths : []).map(text).filter(Boolean).map(pageSource),
  get_page_content: (args) =>
    [text(args.doc_name)].filter(Boolean).map((name) => ({ kind: "doc", label: name, docName: name })),
}

/**
 * The sources of one `tool_call` event, by {@link READ_TOOLS}; none for any other
 * tool. `arguments` is a JSON string — parsed defensively: a parse failure or a
 * missing field yields nothing rather than a half-formed source.
 */
export function toolCallSources(data: unknown): Source[] {
  const d = (data ?? {}) as { name?: unknown; arguments?: unknown }
  if (typeof d.name !== "string" || !Object.hasOwn(READ_TOOLS, d.name)) return []
  let args: unknown = d.arguments
  if (typeof args === "string") {
    try {
      args = JSON.parse(args)
    } catch {
      return []
    }
  }
  if (!args || typeof args !== "object") return []
  return READ_TOOLS[d.name](args as Record<string, unknown>).reduce<Source[]>(mergeSource, [])
}

/** Append a source to a per-turn list, deduped by normalized key. First-seen
 *  order is preserved. */
function mergeSource(list: Source[], s: Source): Source[] {
  const key = sourceKey(s)
  return list.some((x) => sourceKey(x) === key) ? list : [...list, s]
}

/** Append `delta` text to the CURRENT trailing text step, or start a new text
 *  step when the last step is a tool step (or the trace is empty). */
function appendDelta(steps: TurnStep[], text: string): TurnStep[] {
  const last = steps[steps.length - 1]
  if (last && last.kind === "text") {
    return [...steps.slice(0, -1), { kind: "text", text: last.text + text }]
  }
  return [...steps, { kind: "text", text }]
}

/** Flip every still-in-flight tool step to `done` (a fresh copy of any changed
 *  step; unchanged steps keep their identity). Exported so a stream that throws
 *  (see ChatSession's runTurn catch/finally) can settle any spinner still
 *  spinning on an unfinished tool read. */
export function markToolStepsDone(steps: TurnStep[]): TurnStep[] {
  return steps.map((s) => (s.kind === "tool" && !s.done ? { ...s, done: true } : s))
}

/** Rebuild a restored turn's TurnStep[] from its persisted trace. Text steps
 *  map directly; tool steps go through the same read-only whitelist used live
 *  (`toolCallSources`), so a non-read tool (e.g. write_file) yields nothing and is
 *  dropped — restore renders exactly what the live trace showed. Reads are
 *  already settled (done). */
export function stepsFromTrace(trace: PersistedTraceStep[]): TurnStep[] {
  const out: TurnStep[] = []
  for (const s of trace) {
    if (s.kind === "text") {
      if (typeof s.text === "string" && s.text) out.push({ kind: "text", text: s.text })
    } else if (s.kind === "tool") {
      for (const source of toolCallSources({ name: s.name, arguments: s.arguments })) {
        out.push({ kind: "tool", source, done: true })
      }
    }
  }
  return out
}

/**
 * Defensively derive sources from a `final.history` array (the Agents SDK
 * `to_input_list()` record), if one is ever present.
 *
 * The current backend does NOT forward `history` over SSE — `_stream_query` and
 * `iter_chat_turn_events` deliberately strip it from the `final` frame to avoid
 * shipping large file/page contents to the browser — so this returns `null`
 * today and the live-accumulated `sources` are kept. It is retained as a
 * forward-compatible *preference*: if a future backend includes `history`, it
 * becomes the authoritative list and a dropped mid-stream `tool_call` can no
 * longer lose a source.
 */
export function sourcesFromHistory(history: unknown): Source[] | null {
  if (!Array.isArray(history)) return null
  let out: Source[] = []
  for (const item of history) {
    if (!item || typeof item !== "object") continue
    const record = item as { type?: unknown; name?: unknown; arguments?: unknown }
    const isCall =
      record.type === "function_call" ||
      (typeof record.name === "string" && "arguments" in record)
    if (!isCall) continue
    out = toolCallSources({ name: record.name, arguments: record.arguments }).reduce(mergeSource, out)
  }
  return out
}

/**
 * Fold one SSE event into the running turn state. Callers apply this per event
 * as the stream arrives (calling `setState`), so the UI reveals the answer and
 * the "reading" indicator live — no artificial delay.
 *
 * `kb` is the KB active at fold time (captured once by the caller at turn
 * start, e.g. `runTurn`'s `activeKb`), baked into any `artifact` produced this
 * turn — never re-derived from render-time state, so a later KB switch can't
 * retroactively repoint a historical turn's file artifact at the wrong KB.
 *
 * Real backend event shapes (verified against `openkb/api_helpers.py`):
 *   - `delta`     → `{ text }`            (incremental answer text)
 *   - `tool_call` → `{ name, arguments }` (arguments is a JSON string)
 *   - `reset`     → `{ attempt, reason }` (the attempt is being retried)
 *   - `final`     → query: `{ answer, saved_path }`;
 *                   chat:  `{ answer, session_id, turn_count }`
 *   - `error`     → `{ message }`
 *   - `artifact`  → `{ kind: "file", path, name }` (chat only, from a confirmed
 *                   `write_file` of a viewable `output/**.html`)
 *   - `done`      → `{}`
 *   - `start`     → ignored
 */
export function foldSseEvent(state: ChatTurnState, event: SseEvent, kb: string): ChatTurnState {
  const data = (event?.data ?? {}) as Record<string, unknown>
  switch (event?.event) {
    case "delta": {
      const text = typeof data.text === "string" ? data.text : ""
      if (!text) return state
      return { ...state, answer: state.answer + text, steps: appendDelta(state.steps, text) }
    }
    case "tool_call": {
      const read = toolCallSources(data)
      if (read.length === 0) return state
      // A new tool call means the previous read completed: settle prior
      // in-flight tool steps, then push its reads as the new in-flight steps.
      const steps: TurnStep[] = [
        ...markToolStepsDone(state.steps),
        ...read.map((source) => ({ kind: "tool" as const, source, done: false })),
      ]
      return { ...state, reading: read[0], sources: read.reduce(mergeSource, state.sources), steps }
    }
    case "reset":
      // The attempt is being retried: its text and reads are not part of the
      // answer (#394). Files it wrote stay — they exist on disk.
      return { ...state, answer: "", steps: [], sources: [], reading: null }
    case "final": {
      const histSources = sourcesFromHistory(data.history)
      const authoritative = typeof data.answer === "string" && data.answer ? data.answer : ""
      const answer = authoritative || state.answer
      // All reads are done once the turn finalizes. If a definitive answer
      // arrived, make the trailing text step reflect it (over accumulated
      // narration); otherwise keep the streamed trace as-is.
      let steps = markToolStepsDone(state.steps)
      // `authoritative` (final.answer) is the FULL concatenation of every
      // streamed text delta (narration + answer); the streamed trace already
      // ends with the answer run, so do NOT overwrite the trailing step with it
      // (that would duplicate narration whenever tool reads split the text).
      // Only inject it when the model streamed no NON-WHITESPACE text: a
      // whitespace-only delta (" "/"\n") still creates a text step but renders
      // as null in AssistantMessage, so without this the user would see tool
      // chips and no answer at all.
      if (authoritative && !steps.some((s) => s.kind === "text" && s.text.trim())) {
        steps = [...steps, { kind: "text", text: authoritative }]
      }
      return {
        ...state,
        answer,
        steps,
        sources: histSources ?? state.sources,
        reading: null,
        sessionId:
          typeof data.session_id === "string" ? data.session_id : state.sessionId,
        savedPath: typeof data.saved_path === "string" ? data.saved_path : state.savedPath,
        turnCount: typeof data.turn_count === "number" ? data.turn_count : state.turnCount,
      }
    }
    case "error": {
      const message = typeof data.message === "string" ? data.message : i18n.t("common:errors.requestFailed")
      return { ...state, reading: null, error: message }
    }
    case "artifact": {
      // Forward-compat guard: only `kind: "file"` artifacts are folded here.
      // A future non-file `kind` must not be silently mis-tagged as a file.
      if (data.kind !== "file") return state
      const path = typeof data.path === "string" ? data.path.trim() : ""
      const name = typeof data.name === "string" ? data.name.trim() : ""
      if (!path || !name) return state
      if (state.artifacts.some((x) => x.path === path)) return state
      return { ...state, artifacts: [...state.artifacts, { path, name, kb }] }
    }
    case "done":
      return { ...state, reading: null, done: true, steps: markToolStepsDone(state.steps) }
    default:
      // "start" and any unknown event: ignore.
      return state
  }
}

// --- Stream wrappers over apiStream --------------------------------------

/**
 * One-off wiki Q&A (`/ask`): streams `delta`/`tool_call`/`final`. Stateless —
 * no chat session is created (`final` carries `saved_path`, never a session id).
 */
export async function* streamQuery(
  kb: string,
  question: string,
  opts: { save?: boolean } = {},
  signal?: AbortSignal,
): AsyncGenerator<SseEvent> {
  yield* apiStream(
    "/api/v1/query",
    {
      kb,
      question,
      stream: true,
      save: opts.save ?? false,
    },
    signal,
  )
}

/**
 * Multi-turn chat. A null `sessionId` starts a new session; the `final` event
 * carries the created `session_id`, which the caller should adopt for
 * subsequent turns.
 */
export async function* streamChat(
  kb: string,
  sessionId: string | null,
  message: string,
  signal?: AbortSignal,
): AsyncGenerator<SseEvent> {
  yield* apiStream(
    "/api/v1/chat",
    {
      kb,
      session_id: sessionId,
      message,
      stream: true,
    },
    signal,
  )
}

// --- Session listing / loading -------------------------------------------

export interface ChatSessionItem {
  id: string
  title: string
  turn_count: number
  updated_at: string
  model: string
}

export interface ChatSessionListResponse {
  kb: string
  sessions: ChatSessionItem[]
}

/** List a single KB's chat sessions (`/api/v1/chat/sessions`). There is no
 *  cross-KB aggregate endpoint; callers merge per-KB results client-side. */
export function listSessions(kb: string): Promise<ChatSessionListResponse> {
  return apiFetch<ChatSessionListResponse>("/api/v1/chat/sessions", { body: { kb } })
}

/** One persisted trace step from loadSession (parallel to the live TurnStep,
 *  but a tool step keeps the RAW name/arguments so the read-only whitelist is
 *  re-applied on restore, exactly as live). */
export interface PersistedTraceStep {
  /** `stopped` or `failed` is the last step of an unfinished turn. */
  kind: "text" | "tool" | Unfinished
  text?: string
  name?: string
  arguments?: string
}

export interface ChatSessionLoad {
  session_id: string
  title: string
  turn_count: number
  user_turns: string[]
  assistant_texts: string[]
  /** Parallel to assistant_texts by index; an empty inner array means "no trace
   *  for this turn — fall back to the flat assistant_texts entry". Absent from a
   *  backend too old to send it. */
  assistant_traces?: PersistedTraceStep[][]
}

/** Load one session's turns for restore-on-reload (`/api/v1/chat/sessions/load`).
 *  Returns answer text only — per-turn sources are live-derived and not
 *  persisted, so restored turns render without source chips. */
export function loadSession(kb: string, sessionId: string): Promise<ChatSessionLoad> {
  return apiFetch<ChatSessionLoad>("/api/v1/chat/sessions/load", {
    body: { kb, session_id: sessionId },
  })
}
