import { apiFetch } from "./client"

/** A concept-graph node. Shape mirrors `openkb.visualize.build_graph`. */
export interface GraphData {
  nodes: Array<{
    id: string
    label: string
    type: string
    description: string
    sources: string[]
    in: number
    out: number
  }>
  edges: Array<{ source: string; target: string }>
  types: string[]
}

/** One ingested source document, as reported by `/api/v1/list`. */
export interface WikiDocument {
  hash: string
  name: string
  type: string
  display_type: string
  pages: number | null
  /** `partial`: some concept or entity pages of the document are missing. */
  status?: string
  missing_concepts?: string[]
  missing_entities?: string[]
}

/**
 * The `/api/v1/list` response (`openkb.cli.get_kb_list` → `ListResponse`).
 *
 * `summaries`, `concepts`, and `entities` are page *stems* (no `.md`);
 * `reports` are full file *names* (with `.md`). The endpoint now surfaces
 * `entities/` pages alongside the other wiki types.
 */
export interface KbInventory {
  documents: WikiDocument[]
  document_count: number
  summaries: string[]
  concepts: string[]
  entities: string[]
  reports: string[]
}

export function getGraph(kb: string): Promise<GraphData> {
  return apiFetch<GraphData>("/api/v1/graph", { body: { kb } })
}

/** One wiki page. `version` goes back with an edit, see `editPage`. */
export interface WikiPage {
  path: string
  content: string
  version: string
  /** The language of `content`. */
  language: string
  /** To choose from; the first is the one the page is written in. */
  languages: string[]
}

/** Fetch one wiki page's Markdown. `path` is relative to `wiki/` (`.md` optional).
 *  With `lang` a translation: the first request for it asks the model and is slow. */
export function getPage(kb: string, path: string, lang?: string | null): Promise<WikiPage> {
  return apiFetch<WikiPage>("/api/v1/page", { body: { kb, path, ...(lang ? { lang } : {}) } })
}

export function getKbInventory(kb: string): Promise<KbInventory> {
  return apiFetch<KbInventory>("/api/v1/list", { body: { kb } })
}

/** A document's ingested source text (`/api/v1/document/source`). This is the
 *  READ-ONLY conversion output stored under `wiki/sources/` — short docs are a
 *  single Markdown string; long docs are per-page text concatenated into one.
 *  `pages` is the page count for long docs and null for short. */
export interface DocumentSource {
  hash: string
  name: string
  doc_name: string
  type: string
  format: string
  content: string
  pages: number | null
}

/** Fetch a document's converted full text by its `hash` (the /list identifier). */
export function getDocumentSource(kb: string, hash: string): Promise<DocumentSource> {
  return apiFetch<DocumentSource>("/api/v1/document/source", { body: { kb, hash } })
}

/** Result of `/api/v1/page/delete`. `backlinks` are 'section/stem' refs whose
 *  inbound [[links]] will be / were demoted to plain text. */
export interface PageDeleteResult {
  status: string
  target: string
  backlinks: string[]
  files_changed?: number | null
  ghosts_stripped?: number | null
}

/** Delete a concept/entity page. With `dryRun`, only reports the impact
 *  (backlinks) without changing anything — used for the confirm preview. */
export function deletePage(kb: string, path: string, dryRun = false): Promise<PageDeleteResult> {
  return apiFetch<PageDeleteResult>("/api/v1/page/delete", { body: { kb, path, dry_run: dryRun } })
}

/** Outbound + inbound links for a page (`/api/v1/page/links`) — the edit panel. */
export interface PageLinks {
  status: string
  target: string
  outlinks: string[]
  backlinks: string[]
}

export function getPageLinks(kb: string, path: string): Promise<PageLinks> {
  return apiFetch<PageLinks>("/api/v1/page/links", { body: { kb, path } })
}

/** Result of editing a page (`PUT /api/v1/page`). `ghosts_stripped` are the
 *  dead [[links]] demoted to plain text on save. */
export interface PageEditResult {
  status: string
  target: string
  ghosts_stripped: string[]
  content: string | null
}

/** Save new BODY for a concept/entity page (frontmatter preserved server-side).
 *  A 409 means the page is no longer the `version` the edit started from. */
export function editPage(kb: string, path: string, content: string, version: string): Promise<PageEditResult> {
  return apiFetch<PageEditResult>("/api/v1/page", { method: "PUT", body: { kb, path, content, version } })
}
