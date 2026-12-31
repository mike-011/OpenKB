import i18n from "@/lib/i18n"

const LS_BASE = "openkb_api_base"
const LS_TOKEN = "openkb_token"

export function getApiBase(): string {
  return localStorage.getItem(LS_BASE) || ""
}
export function getToken(): string {
  return localStorage.getItem(LS_TOKEN) || ""
}
export function setConnection(apiBase: string, token: string): void {
  localStorage.setItem(LS_BASE, apiBase)
  localStorage.setItem(LS_TOKEN, token)
}

/**
 * Warn ONCE if the configured API base is cross-origin AND served over plain
 * `http:` — the bearer token is attached to every request, so such a base would
 * send it in the clear. Advisory only (console; no UI) and never blocking:
 * same-origin or a relative base (the production mount at `/`) is always safe
 * and never warns; a LAN/dev `http://` endpoint still works, just with a
 * heads-up. The flag flips only once we actually warn, so a base later switched
 * from safe to unsafe can still surface the warning.
 */
let baseSafetyWarned = false
function checkBaseSafety(): void {
  if (baseSafetyWarned) return
  const base = getApiBase()
  if (!base) return // same-origin
  try {
    const url = new URL(base, window.location.origin)
    if (url.origin !== window.location.origin && url.protocol === "http:") {
      baseSafetyWarned = true
      console.warn(
        `[OpenKB] API base "${base}" is cross-origin and served over http:. ` +
          "Your API token is sent to this host in the clear on every request. " +
          "Use https for a remote API, or verify this URL is trusted.",
      )
    }
  } catch {
    // Not a parseable URL — it fails at fetch time; nothing to warn about here.
  }
}

function baseUrl(): string {
  // Called by every request helper below (JSON, blob, SSE), so this is the one
  // place the base/token is first used — the right spot for the advisory.
  checkBaseSafety()
  return getApiBase().replace(/\/$/, "")
}

let unauthorizedHandler: (() => void) | null = null
export function onUnauthorized(cb: () => void): void {
  unauthorizedHandler = cb
}

export class ApiError extends Error {
  status: number
  /** Structured `detail` payload when the backend returns an object rather than
   *  a plain string — e.g. the 409 multiple-match `{ message, candidates }` from
   *  `POST /api/v1/remove`. `message` is lifted onto `.message`; the whole object
   *  is kept here so callers can read the structured fields (candidates, etc.).
   *  `undefined` for string-detail errors (404) and network failures. */
  detail?: unknown
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

/** Every call to the API: adds the address and the token, and reports a refused
 *  token. */
export async function apiRequest(path: string, init: RequestInit = {}): Promise<Response> {
  const token = getToken()
  const headers = new Headers(init.headers)
  if (token) headers.set("Authorization", `Bearer ${token}`)
  const res = await fetch(baseUrl() + path, { ...init, headers })
  if (res.status === 401) unauthorizedHandler?.()
  return res
}

const CONNECTION_EVENT = "openkb:connection"
/** Open the dialog with the API address and the token. */
export function openConnectionDialog(): void {
  window.dispatchEvent(new CustomEvent(CONNECTION_EVENT))
}
export function onOpenConnectionDialog(cb: () => void): () => void {
  window.addEventListener(CONNECTION_EVENT, cb)
  return () => window.removeEventListener(CONNECTION_EVENT, cb)
}

/** Why a connection cannot be used; texts in `common:auth.problem`. */
export type ConnectionProblem = "address" | "tokenChars" | "needed" | "refused" | "notApi" | "unreachable"

/** Try an API address and a token without saving them. `null`: they work. */
export async function checkConnection(apiBase: string, token: string): Promise<ConnectionProblem | null> {
  // Without a scheme the browser takes the address for a path of this page.
  if (apiBase && !/^(https?:\/\/|\/(?![/\\]))/i.test(apiBase)) return "address"
  // `fetch` throws on a header with other letters, such as Cyrillic ones.
  if (/[^\x20-\x7e]/.test(token)) return "tokenChars"
  try {
    const res = await fetch(apiBase.replace(/\/$/, "") + "/api/v1/kbs", {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      signal: AbortSignal.timeout(15_000),
    })
    if (res.status === 401) return token ? "refused" : "needed"
    const body = (await res.json().catch(() => null)) as { knowledge_bases?: unknown } | null
    return res.ok && Array.isArray(body?.knowledge_bases) ? null : "notApi"
  } catch {
    return "unreachable"
  }
}

/** The error of a refused request, with the server's reason as its message. */
export async function errorOf(res: Response): Promise<ApiError> {
  const body = (await res.json().catch(() => null)) as { detail?: unknown } | null
  const detail = body?.detail
  let message = `${res.status} ${res.statusText}`
  let structured: unknown
  if (typeof detail === "string") {
    message = detail
  } else if (Array.isArray(detail) && detail.every((d) => typeof d?.msg === "string")) {
    // 422: one entry for every wrong field.
    message = detail.map((d) => d.msg).join("; ")
  } else if (typeof (detail as { message?: unknown } | undefined)?.message === "string") {
    // Structured detail (e.g. 409 multiple-match `{ message, candidates }`):
    // surface the human message, and keep the object for the callers.
    message = (detail as { message: string }).message
    structured = detail
  } else if (body) {
    message = JSON.stringify(detail ?? body)
  }
  const error = new ApiError(res.status, message)
  error.detail = structured
  return error
}

interface FetchOpts {
  method?: string
  body?: unknown
}

/** JSON request/response helper. Attaches the bearer token when present. */
export async function apiFetch<T>(path: string, opts: FetchOpts = {}): Promise<T> {
  const res = await apiRequest(path, {
    method: opts.method ?? (opts.body !== undefined ? "POST" : "GET"),
    headers: opts.body !== undefined ? { "Content-Type": "application/json" } : {},
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  })

  if (!res.ok) {
    throw await errorOf(res)
  }

  const ct = res.headers.get("content-type") || ""
  if (ct.includes("application/json")) return res.json() as Promise<T>
  // A page of the web server or of a proxy, not an answer of the API.
  throw new ApiError(res.status, i18n.t("common:errors.notApi"))
}

/**
 * Fetch raw bytes with the bearer header attached, returning a blob: URL.
 * Use this for anything an <iframe>/<a download> needs to point at — those
 * elements cannot carry an Authorization header, and the token must never
 * appear in a query string.
 */
export async function fetchAsBlobUrl(path: string): Promise<string> {
  // no-store: a deck or graph is written again under the same address.
  const res = await apiRequest(path, { cache: "no-store" })
  if (!res.ok) throw new ApiError(res.status, `${res.status} ${res.statusText}`)
  const blob = await res.blob()
  return URL.createObjectURL(blob)
}

/** Payload of an event: the server's JSON, not checked here. The listed fields
 *  are the ones a reader takes without a check of its own. */
export interface SseData {
  [field: string]: unknown
  doc_name?: string
  name?: string
  type?: string
  status?: string
  elapsed?: number
  message?: string
  total?: number
  recompiled?: number
  partial?: number
  skipped?: number
  not_tried?: number
  session_id?: string
}

export interface SseEvent {
  event: string
  data: SseData
}

/**
 * SSE stream over fetch (EventSource can't set Authorization headers).
 *
 * Pass an optional `signal` to make the stream cancellable: aborting it rejects
 * the in-flight `fetch`/`reader.read()` with an `AbortError`, which propagates
 * out of this generator so the consumer's `for await` throws. The consumer can
 * then distinguish a user-abort (`e.name === "AbortError"` / `signal.aborted`)
 * from a real error and settle silently — see `ChatSession.runTurn`.
 *
 * Every stream of the server ends with `final`, `error` or `done`; one that ends
 * without them throws too.
 */
export async function* apiStream(
  path: string,
  body: unknown,
  signal?: AbortSignal,
): AsyncGenerator<SseEvent> {
  const res = await apiRequest(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  })
  if (!res.ok || !res.body) throw await errorOf(res)

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ""
  let ended = false
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    const blocks = buf.split("\n\n")
    buf = blocks.pop() ?? ""
    for (const block of blocks) {
      const lines = block.split("\n")
      const eventLine = lines.find((l) => l.startsWith("event: "))
      const dataLine = lines.find((l) => l.startsWith("data: "))
      if (!eventLine || !dataLine) continue
      const event = eventLine.slice("event: ".length)
      if (event === "final" || event === "error" || event === "done") ended = true
      yield { event, data: JSON.parse(dataLine.slice("data: ".length)) }
    }
  }
  // The server stopped or a proxy closed the connection: not a complete result.
  if (!ended) throw new Error(i18n.t("common:errors.streamBroken"))
}
