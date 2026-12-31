import type { Page } from "@playwright/test";

/**
 * Shared e2e fixtures + API mocks for the UI-map suites (#96 functional,
 * #97 responsive).
 *
 * Why mocked APIs: a fresh app has no data, so a layout/flow spring over the
 * real (empty) backend measures NOTHING — no cards render, no sessions, no
 * pages. Every fixture below carries LONG fake identifiers so the widgets
 * render in production shapes (truncation, wrapping, flex pressure).
 *
 * Data hygiene (hard rule — the repo is public): every value here comes from
 * the approved fake pools — long synthetic KB ids under a fictional root,
 * person names as footballer + Harry Potter mixes, no real IPs/DNS/hostnames/
 * logins/tokens/infra identifiers anywhere.
 */

// ---------------------------------------------------------------------------
// Fixtures (fake value pools only)
// ---------------------------------------------------------------------------

/** Fictional KB root — a made-up path, not any real deployment directory. */
export const KB_ROOT = "/data/openkb-kbs";

export const KB_ALPHA = "alpha_kb_00000000000000000001";
export const KB_BRAVO = "bravo_kb_00000000000000000002";
export const KB_CHARLIE = "charlie_kb_00000000000000000003";
export const KB_DELTA = "delta_kb_00000000000000000004";
/** Created through the CreateKbDialog flow (not in the list fixtures). */
export const KB_NEW = "echo_kb_00000000000000000005";

export const FIXTURE_KBS = [
  {
    name: KB_ALPHA,
    path: `${KB_ROOT}/${KB_ALPHA}`,
    document_count: 11,
    last_compile: "2026-07-29T23:34:52",
    has_raw: true,
  },
  {
    name: KB_BRAVO,
    path: `${KB_ROOT}/${KB_BRAVO}`,
    document_count: 134,
    last_compile: "2026-07-30T06:46:43",
    has_raw: true,
  },
  {
    name: KB_CHARLIE,
    path: `${KB_ROOT}/${KB_CHARLIE}`,
    document_count: 21,
    last_compile: "2026-08-17T21:34:15",
    has_raw: false,
  },
  {
    name: KB_DELTA,
    path: `${KB_ROOT}/${KB_DELTA}`,
    document_count: 0,
    last_compile: null,
    has_raw: false,
  },
];

export const RESTORE_SESSION_ID = "s00000000000000000000000001";
/** Adopted from the chat stream's `final.session_id` (live-send flow). */
export const ADOPTED_SESSION_ID = "s00000000000000000000000009";

interface SessionItem {
  id: string;
  title: string;
  turn_count: number;
  updated_at: string;
  model: string;
}

/** Per-KB sessions (POST /api/v1/chat/sessions) — person names are fake mixes. */
export const FIXTURE_SESSIONS: Record<string, SessionItem[]> = {
  [KB_ALPHA]: [
    {
      id: "s00000000000000000000000002",
      title: "Harry Kane on quidditch scheduling",
      turn_count: 2,
      updated_at: "2026-12-01T09:12:00",
      model: "mimo-v2.6-flash",
    },
    {
      id: RESTORE_SESSION_ID,
      title: "How does vectorless retrieval work for Hermione Granger?",
      turn_count: 1,
      updated_at: "2026-11-17T21:45:00",
      model: "mimo-v2.6-flash",
    },
  ],
  [KB_BRAVO]: [
    {
      id: "s00000000000000000000000003",
      title:
        "Lionel Messi indexing notes for Albus Dumbledore — a session title long enough to wrap gracefully",
      turn_count: 7,
      updated_at: "2026-11-30T18:03:00",
      model: "mimo-v2.6-flash",
    },
  ],
  [KB_CHARLIE]: [
    {
      id: "s00000000000000000000000004",
      title: "Ronald Weasley entity extraction",
      turn_count: 3,
      updated_at: "2026-10-05T11:27:00",
      model: "mimo-v2.6-flash",
    },
  ],
  [KB_DELTA]: [],
};

/** POST /api/v1/chat/sessions/load for {@link RESTORE_SESSION_ID}. The trace
 *  interleaves narration text and a whitelisted tool read, so restore must
 *  rebuild the step-by-step view (not just flat answer text). */
export const FIXTURE_SESSION_LOAD = {
  session_id: RESTORE_SESSION_ID,
  title: "How does vectorless retrieval work for Hermione Granger?",
  turn_count: 1,
  user_turns: ["How does vectorless retrieval work for Hermione Granger?"],
  assistant_texts: ["It runs on structure, not embeddings."],
  assistant_traces: [
    [
      { kind: "text", text: "Let me check the wiki first." },
      {
        kind: "tool",
        name: "read_file",
        arguments: '{"path":"concepts/vectorless-retrieval-algorithm-notes"}',
      },
      { kind: "text", text: "It runs on structure, not embeddings." },
    ],
  ],
};

export const CONCEPT_1 = "vectorless-retrieval-algorithm-notes";
/** Long unbreakable identifier — stresses card-rect containment everywhere. */
export const CONCEPT_2 = "albus_dumbledore_quidditch_index_000000042";
export const ENTITY_1 = "harry_kane_dumbledore";

/** POST /api/v1/list (KbInventory) for KB_ALPHA. */
export const FIXTURE_INVENTORY = {
  documents: [
    {
      hash: "0a1b2c3d4e5f60718293a4b5",
      name: "harry-kane-retrieval-notes.pdf",
      type: "pdf",
      display_type: "PDF",
      pages: 12,
    },
    {
      hash: "1b2c3d4e5f60718293a4b5c6",
      name: "hermione-granger-indexing.docx",
      type: "docx",
      display_type: "Word",
      pages: null,
    },
    {
      hash: "2c3d4e5f60718293a4b5c6d7",
      name: "albus-dumbledore-quidditch-schedule.md",
      type: "md",
      display_type: "Markdown",
      pages: null,
    },
  ],
  document_count: 3,
  summaries: ["harry-kane-retrieval-notes", "hermione-granger-indexing"],
  concepts: [CONCEPT_1, CONCEPT_2],
  entities: [ENTITY_1],
  reports: ["2026-11-02-lint-report.md"],
};

/** POST /api/v1/page bodies, keyed by wiki-relative path. */
export const FIXTURE_PAGES: Record<string, string> = {
  "index.md": `# ${KB_ALPHA} wiki\n\nEverything here is plain Markdown. Start with [[concepts/${CONCEPT_1}]].`,
  [`concepts/${CONCEPT_1}`]:
    "# Vectorless retrieval algorithm notes\n\nRetrieval runs on structure and reasoning, not embeddings.\n\nSee also [[concepts/" +
    CONCEPT_2 +
    "]].",
  [`concepts/${CONCEPT_2}`]: `# ${CONCEPT_2}\n\nA long unbreakable identifier must never escape its card at any width.`,
  [`entities/${ENTITY_1}`]:
    "# Harry Kane Dumbledore\n\nA footballer-wizard mix used only as a fake fixture name.",
  "summaries/harry-kane-retrieval-notes":
    "# harry-kane-retrieval-notes\n\nSummary of the uploaded PDF.",
  "summaries/hermione-granger-indexing":
    "# hermione-granger-indexing\n\nSummary of the uploaded DOCX.",
  "reports/2026-11-02-lint-report.md": "# Lint report\n\nStructure check output.",
};

/** POST /api/v1/page/links for CONCEPT_1 (the edit panel). */
export const FIXTURE_PAGE_LINKS = {
  status: "ok",
  target: `concepts/${CONCEPT_1}`,
  outlinks: [`concepts/${CONCEPT_2}`],
  backlinks: ["index"],
};

/** GET /api/v1/config (GlobalConfig) — global defaults fixture. */
export const FIXTURE_GLOBAL_CONFIG = {
  model: "mimo-v2.6-flash",
  language: "en",
  pageindex_threshold: 20,
  entity_types: ["person", "organization", "other"],
  openai_api_base: null,
  has_api_key: false,
  kb_root: KB_ROOT,
  kb_root_env_pinned: false,
};

/** GET /api/v1/kb/config (KbConfig) — everything inherited from global. */
export const FIXTURE_KB_CONFIG = {
  model: "mimo-v2.6-flash",
  language: "en",
  languages: ["en"],
  pageindex_threshold: 20,
  entity_types: ["person", "other"],
  openai_api_base: null,
  has_api_key: true,
  sources: {
    model: "global",
    language: "global",
    pageindex_threshold: "global",
    entity_types: "global",
  },
  global_values: {
    model: "mimo-v2.6-flash",
    language: "en",
    pageindex_threshold: 20,
    entity_types: ["person", "other"],
  },
};

/** GET /api/v1/meta — fake build stamp (display format: own line under version). */
export const FIXTURE_META = {
  version: "0.6.0",
  build: "20261211-1030-007",
  channel: "dev",
};

function watchStatus(kb: string, active: boolean) {
  return {
    kb,
    active,
    started_at: active ? 1768000000 : null,
    raw_dir: active ? `${KB_ROOT}/${kb}/raw` : null,
    debounce: active ? 2 : null,
    counters: {},
    recent_events: [],
  };
}

// ---------------------------------------------------------------------------
// Mock harness
// ---------------------------------------------------------------------------

export interface MockState {
  /** PATCH bodies recorded against /api/v1/config (global defaults). */
  globalPatches: Array<Record<string, unknown>>;
  /** PATCH bodies recorded against /api/v1/kb/config. */
  kbPatches: Array<Record<string, unknown>>;
  /** POST bodies recorded against /api/v1/init (create KB). */
  initCalls: Array<Record<string, unknown>>;
  /** watch/start + watch/stop calls in order. */
  watchCalls: string[];
  /** KB names posted to /api/v1/chat/sessions/load. */
  sessionLoads: Array<{ kb: string; sessionId: string }>;
  /** Live chat-stream bodies captured by {@link installChatStream}. */
  chatPosts: Array<Record<string, unknown>>;
}

export interface MockOptions {
  /** HTTP status for POST /api/v1/init (default 200). */
  initStatus?: number;
  /** JSON `detail` for a failed POST /api/v1/init. */
  initDetail?: string;
}

/**
 * Pin the UI language to English (navigator.language would otherwise decide).
 * Stored-language key mirrors src/lib/language.tsx (`openkb_lang`).
 */
export async function forceEnglish(page: Page): Promise<void> {
  await page.addInitScript(() => {
    window.localStorage.setItem("openkb_lang", "en");
  });
}

/**
 * Route every /api/v1/* call at the fixtures. Unknown API paths get a JSON 404
 * (never the SPA fallback) so a typo in a route pattern surfaces as a failed
 * request instead of silently parsing HTML.
 */
export async function mockApi(
  page: Page,
  opts: MockOptions = {},
): Promise<MockState> {
  const state: MockState = {
    globalPatches: [],
    kbPatches: [],
    initCalls: [],
    watchCalls: [],
    sessionLoads: [],
    chatPosts: [],
  };
  const globalConfig = { ...FIXTURE_GLOBAL_CONFIG };

  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const method = req.method();
    const path = new URL(req.url()).pathname;
    const body = (method === "GET" ? {} : (req.postDataJSON() ?? {})) as Record<
      string,
      unknown
    >;
    const json = (payload: unknown, status = 200) =>
      route.fulfill({ status, json: payload as Record<string, unknown> });

    if (path === "/api/v1/kbs" && method === "GET") {
      return json({ root: KB_ROOT, knowledge_bases: FIXTURE_KBS });
    }
    if (path === "/api/v1/chat/sessions" && method === "POST") {
      const kb = String(body.kb ?? "");
      return json({ kb, sessions: FIXTURE_SESSIONS[kb] ?? [] });
    }
    if (path === "/api/v1/chat/sessions/load" && method === "POST") {
      state.sessionLoads.push({
        kb: String(body.kb ?? ""),
        sessionId: String(body.session_id ?? ""),
      });
      return json(FIXTURE_SESSION_LOAD);
    }
    if (path === "/api/v1/list" && method === "POST") {
      return json(FIXTURE_INVENTORY);
    }
    if (path === "/api/v1/page" && method === "POST") {
      const pagePath = String(body.path ?? "");
      const content = FIXTURE_PAGES[pagePath];
      if (content === undefined) {
        return json({ detail: "Document not found." }, 404);
      }
      return json({ path: pagePath, content, version: "v1" });
    }
    if (path === "/api/v1/page/links" && method === "POST") {
      return json(FIXTURE_PAGE_LINKS);
    }
    if (path === "/api/v1/page" && method === "PUT") {
      return json({
        status: "ok",
        target: String(body.path ?? ""),
        ghosts_stripped: [],
        content: String(body.content ?? ""),
      });
    }
    if (path === "/api/v1/page/delete" && method === "POST") {
      return json({
        status: "ok",
        target: String(body.path ?? ""),
        backlinks: ["index"],
        files_changed: 1,
        ghosts_stripped: 0,
      });
    }
    if (path === "/api/v1/config" && method === "GET") {
      return json(globalConfig);
    }
    if (path === "/api/v1/config" && method === "PATCH") {
      state.globalPatches.push(body);
      const cfgPatch = (body.config ?? {}) as Record<string, unknown>;
      Object.assign(globalConfig, cfgPatch);
      if (body.kb_root !== undefined) {
        globalConfig.kb_root = (body.kb_root ?? KB_ROOT) as string;
      }
      return json(globalConfig);
    }
    if (path === "/api/v1/kb/config" && method === "GET") {
      return json(FIXTURE_KB_CONFIG);
    }
    if (path === "/api/v1/kb/config" && method === "PATCH") {
      state.kbPatches.push(body);
      return json(FIXTURE_KB_CONFIG);
    }
    if (path === "/api/v1/watch/status" && method === "POST") {
      return json(watchStatus(String(body.kb ?? ""), false));
    }
    if (path === "/api/v1/watch/start" && method === "POST") {
      state.watchCalls.push("start");
      return json(watchStatus(String(body.kb ?? ""), true));
    }
    if (path === "/api/v1/watch/stop" && method === "POST") {
      state.watchCalls.push("stop");
      return json(watchStatus(String(body.kb ?? ""), false));
    }
    if (path === "/api/v1/lint" && method === "POST") {
      return json({ status: "ok", message: "No issues found.", skipped: false });
    }
    if (path === "/api/v1/init" && method === "POST") {
      state.initCalls.push(body);
      if (opts.initStatus && opts.initStatus !== 200) {
        return json({ detail: opts.initDetail ?? "Request failed." }, opts.initStatus);
      }
      return json({
        kb: String(body.kb ?? ""),
        created: true,
        env_written: { api_key: false, openai_api_base: false },
        message: "Knowledge base created.",
      });
    }
    if (path === "/api/v1/meta" && method === "GET") {
      return json(FIXTURE_META);
    }
    if (path === "/api/v1/remove" && method === "POST") {
      return json({ status: "removed", name: String(body.identifier ?? "") });
    }
    if (path === "/api/v1/document/source" && method === "POST") {
      return json({
        hash: String(body.hash ?? ""),
        name: "harry-kane-retrieval-notes.pdf",
        doc_name: "harry-kane-retrieval-notes",
        type: "pdf",
        format: "markdown",
        content: "# Converted source text\n\nFake fixture body.",
        pages: null,
      });
    }
    return json({ detail: `Not found: ${path}` }, 404);
  });

  return state;
}

// ---------------------------------------------------------------------------
// Live chat stream (SSE over a real fetch reader)
// ---------------------------------------------------------------------------

/**
 * Intercept ONLY `POST /api/v1/chat` (the multi-turn stream) at the fetch level
 * and hand the test a per-request controller. Playwright's `route.fulfill`
 * cannot deliver a response progressively; the app reads the stream through
 * `res.body.getReader()` exactly as on the wire, so feeding events one at a
 * time exercises the REAL incremental SSE parsing (`apiStream`), the fold into
 * turn state (`foldSseEvent`) and the live reveal — and lets the test assert
 * intermediate states mid-stream. Every other API call keeps its network path
 * (and the `mockApi` routes above).
 */
export async function installChatStream(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const state = {
      count: 0,
      current: null as null | {
        send: (event: string, data: unknown) => void;
        close: () => void;
      },
    };
    (window as unknown as { __openkbChatStream: typeof state }).__openkbChatStream =
      state;
    const orig = window.fetch.bind(window);
    window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
      const url =
        typeof input === "string" ? input : (input as Request).url ?? String(input);
      const method = (
        init?.method ?? (input as Request).method ?? "GET"
      ).toUpperCase();
      const path = url.split("?")[0];
      if (method === "POST" && /\/api\/v1\/chat$/.test(path)) {
        state.count += 1;
        const enc = new TextEncoder();
        let ctl: ReadableStreamDefaultController<Uint8Array>;
        const stream = new ReadableStream<Uint8Array>({
          start(c) {
            ctl = c;
          },
        });
        state.current = {
          send: (event: string, data: unknown) =>
            ctl.enqueue(
              enc.encode(`event: ${event}\ndata: ${JSON.stringify(data ?? {})}\n\n`),
            ),
          close: () => {
            try {
              ctl.close();
            } catch {
              /* already closed */
            }
          },
        };
        return Promise.resolve(
          new Response(stream, {
            status: 200,
            headers: { "Content-Type": "text/event-stream" },
          }),
        );
      }
      return orig(input as RequestInfo, init);
    }) as typeof window.fetch;
  });
}

/** Wait until the app has issued a chat-stream request (a controller exists). */
export async function waitForChatRequest(page: Page): Promise<void> {
  await page.waitForFunction(
    () =>
      (window as unknown as { __openkbChatStream?: { count: number } })
        .__openkbChatStream?.count === 1,
  );
}

/** Feed one SSE frame (`event: …` / `data: …`) into the live chat stream. */
export async function feedSse(
  page: Page,
  event: string,
  data: Record<string, unknown>,
): Promise<void> {
  await page.evaluate(
    ([e, d]) =>
      (
        window as unknown as {
          __openkbChatStream: {
            current: { send: (event: string, data: unknown) => void };
          };
        }
      ).__openkbChatStream.current.send(e, d),
    [event, data] as [string, Record<string, unknown>],
  );
}

/** Close the live chat stream (the terminal `done` frame is fed separately). */
export async function closeSse(page: Page): Promise<void> {
  await page.evaluate(
    () =>
      (
        window as unknown as {
          __openkbChatStream: { current: { close: () => void } };
        }
      ).__openkbChatStream.current.close(),
  );
}
