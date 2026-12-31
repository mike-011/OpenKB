import { apiStream, fetchAsBlobUrl, type SseEvent } from "./client"

/**
 * Deck/skill generator streams. Both post `{ kb, name, intent, stream: true }`
 * and emit SSE events `start` / `error` / `final` / `done`, where the `final`
 * event's data is `{ name, status, path }` (see `_iter_deck`/`_iter_skill` in
 * `openkb/api_helpers.py`). NOTE: this `final` shape differs from chat/query's
 * `final` — do not fold these through `mapSseEvent`/`foldSseEvent`.
 *
 * Pass an optional `signal` (threaded to the underlying `apiStream` fetch) to
 * make the stream cancellable: aborting it disconnects the client, which the
 * backend `_stream_deck`/`_stream_skill` handlers now honor. Backward-compatible
 * — callers that omit it get an uncancellable stream exactly as before.
 */
export function runDeckCommand(kb: string, name: string, intent: string, signal?: AbortSignal, overwrite = false) {
  return apiStream("/api/v1/deck", { kb, name, intent, stream: true, overwrite }, signal)
}

export function runSkillCommand(kb: string, name: string, intent: string, signal?: AbortSignal, overwrite = false) {
  return apiStream("/api/v1/skill", { kb, name, intent, stream: true, overwrite }, signal)
}

/**
 * Run a generator; when the name is taken, ask, and run it again with
 * `overwrite`. The server saves the version from before. Without a yes the
 * `error` event of the server passes on, with `declined` as its message.
 */
export async function* runOrOverwrite(
  run: (overwrite: boolean) => AsyncGenerator<SseEvent>,
  ask: () => Promise<boolean>,
  declined: string,
): AsyncGenerator<SseEvent> {
  let refusal: SseEvent | null = null
  // To its end: the server frees the knowledge base only then.
  for await (const event of run(false)) {
    if (event.event === "error" && event.data?.reason_code === "exists") refusal = event
    else if (!refusal) yield event
  }
  if (!refusal) return
  const notReplaced = (event: SseEvent) => ({ ...event, data: { ...event.data, message: declined } })
  if (!(await ask())) return yield notReplaced(refusal)
  // An older server may say it again; its text is not for the web interface.
  for await (const event of run(true)) {
    yield event.event === "error" && event.data?.reason_code === "exists" ? notReplaced(event) : event
  }
}

/**
 * Fetch the rendered deck HTML with the bearer token attached CLIENT-SIDE and
 * return a `blob:` URL. The returned URL is what a sandboxed `<iframe src>` must
 * point at — NEVER point an iframe/`<a download>` directly at this authenticated
 * `/api/...` endpoint, and never put the token in a query string. Caller owns
 * the returned URL and MUST `URL.revokeObjectURL` it when done.
 */
export function getDeckBlobUrl(kb: string, name: string): Promise<string> {
  return fetchAsBlobUrl(
    `/api/v1/deck/${encodeURIComponent(name)}?kb=${encodeURIComponent(kb)}`,
  )
}

/**
 * Fetch the rendered knowledge-graph HTML (self-contained) with the bearer token
 * attached CLIENT-SIDE and return a `blob:` URL for a sandboxed `<iframe src>`.
 * Same rules as {@link getDeckBlobUrl}: never a raw href to the API path, never a
 * token in a query string; caller MUST `URL.revokeObjectURL` when done.
 */
export function getGraphBlobUrl(kb: string): Promise<string> {
  return fetchAsBlobUrl(`/api/v1/graph/html?kb=${encodeURIComponent(kb)}`)
}

/**
 * Fetch the skill's `.zip` archive with the bearer token attached CLIENT-SIDE
 * and return a `blob:` URL suitable for a temporary `<a download>`. Same rules
 * as {@link getDeckBlobUrl}: never a raw href to the API path; caller must
 * revoke the URL.
 */
export function getSkillArchiveBlobUrl(kb: string, name: string): Promise<string> {
  return fetchAsBlobUrl(
    `/api/v1/skill/${encodeURIComponent(name)}/archive?kb=${encodeURIComponent(kb)}`,
  )
}

/**
 * Fetch a conversationally-written viewable HTML artifact (output/**.html) with
 * the bearer token attached CLIENT-SIDE and return a `blob:` URL for a sandboxed
 * `<iframe src>`. Same rules as {@link getDeckBlobUrl}: never a raw href to the
 * API path, never a token in a query string; caller MUST `URL.revokeObjectURL`.
 */
export function getOutputBlobUrl(kb: string, path: string): Promise<string> {
  return fetchAsBlobUrl(
    `/api/v1/output?kb=${encodeURIComponent(kb)}&path=${encodeURIComponent(path)}`,
  )
}

/**
 * Fetch a picture of a document with the bearer token attached CLIENT-SIDE and
 * return a `blob:` URL for `<img src>`. `path` is relative to `wiki/`. Caller
 * MUST `URL.revokeObjectURL`.
 */
export function getPictureBlobUrl(kb: string, path: string): Promise<string> {
  return fetchAsBlobUrl(
    `/api/v1/document/image?kb=${encodeURIComponent(kb)}&path=${encodeURIComponent(path)}`,
  )
}

// Trial for #1018, not to be merged.
