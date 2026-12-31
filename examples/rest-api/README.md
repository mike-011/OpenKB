# REST API & Knowledge Workbench

This guide covers the OpenKB REST API (FastAPI) and the bundled Knowledge Workbench web UI.

> The interactive API reference is served live at [`/docs`](http://127.0.0.1:7566/docs) (OpenAPI/Swagger) once the server is running — you can import `/openapi.json` directly into Postman.

## Knowledge Workbench (Web UI)


OpenKB ships a bundled web single-page app — the **Knowledge Workbench** — served directly by the REST server at `/`, so you get a full browser interface with no separate frontend process. The built UI (`openkb/web/`) is not stored in git, so build it once from a checkout (needs Node.js 22.22+):

```bash
# 1. Build the UI and install with the API extra
git clone https://github.com/mike-011/OpenKB.git && cd OpenKB
(cd frontend && npm install && npm run build)
pip install ".[web]"

# 2. Start the server — no config needed for local use
openkb-web --host 127.0.0.1 --port 7566   # serves the API + Workbench at http://127.0.0.1:7566/
```

Optional environment variables:

- `OPENKB_KB_ROOT` — where REST-created knowledge bases are stored (default `~/.config/openkb/kbs`).
- `OPENKB_API_TOKEN` — set it to require bearer auth (see [Authentication](#authentication-and-common-behavior)); leave unset for open local use.
- `OPENKB_ALLOWED_HOSTS` — comma-separated Host-header allow-list (default `localhost,127.0.0.1,::1`; `*` disables the check); see [Host-header validation](#host-header-validation).
- `OPENKB_API_TELEMETRY` — set it to `1` to let the server report its requests over OpenTelemetry to an address you choose. Off by default, whatever other libraries do; see [Telemetry in `fastapi`](../../docs/dependency-pins.md#telemetry-in-fastapi). A server started inside a folder reads the `.env` there: in the folder of someone else's knowledge base, that file could turn this on and name the address (reports also need the OpenTelemetry exporter, which OpenKB CE does not install).

> **REST API only?** `pip install "openkb[web] @ git+https://github.com/mike-011/OpenKB.git"` needs no Node.js, but has no UI: `openkb-web` serves the API under `/api/v1` and `/` returns a 404. While working on the UI, run the Vite dev server with `npm run dev` in `frontend/` (it proxies `/api` to a running `openkb-web`).

Open `http://127.0.0.1:7566/` in your browser. With no `OPENKB_API_TOKEN` set it connects to the local API immediately — no prompt. (If a token is configured, a **Connection** dialog asks for it once and caches it in the browser; you can also open it under Settings → General → Change connection to point the UI at a remote API base. The dialog tries the connection before it saves it.) The Workbench then provides:

- **Overview** — index/concept/summary/report stat cards, clickable concept chips, recent documents, and last-compile/lint activity.
- **Documents** — drag-and-drop multi-file upload with per-file SSE progress, hash table, and delete with confirmation.
- **Query** — streamed answers with `tool_call` reasoning shown live in the right-pane timeline; GFM Markdown rendering (bold, tables, code, etc.).
- **Chat** — multi-turn streaming with a persisted session list: load history, resume a session, delete it.
- **Maintenance** — lint (with optional auto-fix), recompile (all or single doc, SSE log), and a file-watcher toggle.

A right-pane **Inspector** timeline shows the vectorless retrieval & reasoning steps for every streamed operation. A KB created from the Workbench gets a copy of the `config.yaml` in the server's folder, if there is one. Its credentials are not copied: the server uses its own, so the KB runs queries out of the box. The UI is responsive — on narrow screens the three panes collapse to a single column with a hamburger nav.

SPA routing: an unknown path without a file extension (deep link, browser
refresh) serves the app shell so client-side routes survive a reload, while a
missing asset URL (a final path segment with a file extension) returns `404`
and `/api` paths never resolve to the shell — a broken build or a missing
endpoint surfaces as an error, not an HTML 200.

In OpenKB CE, **Recompile all** asks first and names the number of documents. A recompile and an upload go on when you close the settings panel or open another page, and their progress is there when you come back. A reload or a closed tab loses the progress and stops the recompile, so the browser asks first.


## REST API


OpenKB also ships a FastAPI service for using a knowledge base from Postman,
frontends, or other HTTP clients.

Install the API dependencies if needed:

```bash
pip install -e ".[web]"
```

Start the API server:

```powershell
$env:OPENKB_API_TOKEN="test-token"
$env:OPENKB_KB_ROOT="D:\project\OpenKB\kbs"
.\.venv\Scripts\python.exe -m openkb.api --host 127.0.0.1 --port 7566
```

### Authentication and common behavior

Auth is **opt-in**, controlled by the `OPENKB_API_TOKEN` server environment
variable:

- **Unset (default)** — the API is unauthenticated. This is the local-first
  default, so `openkb-web` and the Workbench work with no configuration.
- **Set** — every request must carry the token, and the Workbench prompts for
  it once (cached in the browser):

  ```text
  Authorization: Bearer <OPENKB_API_TOKEN>
  ```

  A missing or wrong token is rejected with `401`.

The server takes the token from two places: its environment, and the `.env` of the
folder it is started in. It does not read `OPENKB_API_TOKEN` from any other `.env`: not
from one in a folder above, from the one of a checkout when you start the server from
another folder, from `~/.config/openkb/.env`, or from the `.env` of a knowledge base.
If it starts without a token and finds one in a folder above, near the installed
package or in `~/.config/openkb/.env`, the start message names that file and says
where to put the token. In the same way it names the other `OPENKB_*` settings and
`LLM_API_KEY` in such a file, when the environment does not have them.

Start the server in a folder of its own, not in the folder of a knowledge base. The whole
`.env` of the start folder becomes the environment of the server. The key and the model
address in it count for all knowledge bases that do not set their own, and a proxy in it
counts for all. If the start folder is a knowledge base, one line in the server log says
so at the start.
See [SECURITY.md](../../SECURITY.md#a-knowledge-base-decides-where-your-data-goes).

HTML written by the model (`GET /api/v1/deck/{name}`, `/api/v1/output`,
`/api/v1/graph/html`) is answered with a `Content-Security-Policy`: a sandbox, so
its scripts cannot reach the API, and no network, so it uses only what is inside
the file. The same policy is the first element of the page, because a copy of
the page (the web interface shows one, and a download is one) has no headers. A
browser that opens the address itself gets the page inside a frame, so that a
script cannot send the tab to another address.

A downloaded page opened from the disk keeps the policy, but not the sandbox and
the frame: a script in it can still send the reader to another address.

What is left:

- Two things have no rule in a `Content-Security-Policy`: WebRTC in a frame that
  the page makes from its own text, and the hints `preconnect` and `dns-prefetch`,
  which reach another server without a request (a host name can carry text). The
  answer has the header `Connection-Allowlist: ()`, which stops both when the
  address itself is opened. Chrome knows it since version 152; other browsers may
  ignore it. A copy, in the web interface or on the disk, has no headers, so both
  are still possible there.
- Print of a page opened at its address gives only what is visible in the window,
  so a long page comes out as one sheet. To print all of it, open the file
  itself in `output/`, or the one that the download button of the web interface
  gives. "Save as" of the browser keeps the frame, so it does not help.

> **Exposing the server?** A non-loopback bind (e.g. `--host 0.0.0.0`)
> requires `OPENKB_API_TOKEN`: without one, `openkb-api` refuses to start
> (exit code 2). This keeps the unauthenticated (local-first) API off
> reachable interfaces.

### Host-header validation

Requests are checked against a Host allow-list (Starlette
`TrustedHostMiddleware`) to block DNS-rebinding: a request whose `Host`
header is not on the list is rejected with `400 Invalid host header`. The
default list is `localhost,127.0.0.1,::1`; `OPENKB_ALLOWED_HOSTS`
(comma-separated, `*` disables the check) overrides it when the API is
reached through a real DNS name or a reverse proxy (same contract as
Django's `ALLOWED_HOSTS`).

> **Known limitation:** the underlying middleware strips the Host port with
> a naive split, so a bracketed IPv6-literal host (`Host: [::1]:7566`) can
> never match an allow-list entry — explicit `http://[::1]` URLs get `400`.
> Use `localhost`/`127.0.0.1` URLs, or set `OPENKB_ALLOWED_HOSTS=*`.

`OPENKB_KB_ROOT` is optional. It controls where REST-created knowledge bases
are stored. If unset, OpenKB uses `~/.config/openkb/kbs`.

REST clients identify a knowledge base with `kb`, not a filesystem path. For
example, `postman-kb` resolves to `$OPENKB_KB_ROOT/postman-kb`.

Common status codes across all endpoints:

- `200` — success.
- `400` — invalid request body, unknown `kb`, a too long file name, a zero byte
  in a name, a setting that cannot be used (empty model or language, line
  breaks, a negative `pageindex_threshold`), a KB that isn't an OpenKB dir
  (missing `.openkb/` or `wiki/`), or a `Host` header outside
  `OPENKB_ALLOWED_HOSTS` (see [Host-header validation](#host-header-validation)).
- `401` — missing or wrong bearer token (only when `OPENKB_API_TOKEN` is set).
- `403` — state-changing request carrying a foreign `Origin` header (see
  [Cross-site request forgery](#cross-site-request-forgery-origin-check)).
- `404` — referenced document/watcher not found (remove/recompile/watch-stop).
- `409` — ambiguous identifier (remove/recompile) with `candidates` in `detail`;
  a removal that stops because of a link to another place, with the reason in `detail`;
  for `POST /api/v1/deck` and `POST /api/v1/skill`: the name exists already, or another
  run is writing it. Send `"overwrite": true` to replace an existing deck or skill; its
  current version is saved in `output/<decks|skills>/<name>-workspace/iteration-N/` first.
  A run that fails changes nothing. The `error` event of these two has a `reason_code`
  when the text is one for the user: `exists`, `in_use` (another run is writing the name),
  `link` (the folder is a link or leads out of the knowledge base; nothing is written)
  or `check_failed` (`500`: the new deck did not pass the check; the text has the reasons
  and the folder of the deck).
- `413` — upload over a size limit (add only; see [Add Documents](#add-documents)).
- `500` — server error.

All JSON endpoints use `Content-Type: application/json`. `/api/v1/add` is the
only `multipart/form-data` endpoint.

### Cross-site request forgery (Origin check)

A `multipart/form-data` POST is a browser *simple* request: a foreign web
page can send one with no CORS preflight, so the request executes even
though the response is unreadable — any website could plant a document and
trigger a compile. To close that hole, every state-changing request
(`POST`/`PUT`/`PATCH`/`DELETE`) whose `Origin` header is foreign is refused
with `403` before any handler runs:

- requests with **no** `Origin` header (curl, scripts, server-to-server) pass
  — there is nothing ambient for a browser to forge;
- **same-origin** requests pass (the `Origin` host and port match the
  request `Host`; the default port of the `Origin` scheme is implied, so
  `Host: kb.noname099.xyz:443` matches `https://kb.noname099.xyz`), so the
  bundled Workbench keeps working;
- origins listed **explicitly** in `OPENKB_CORS_ORIGINS` pass — a remote
  front end must be listed there by its exact origin (letter case, a
  trailing slash and an explicit default port are normalised away);
- a `*` wildcard does **not** count: CORS `*` widens response reading only
  and grants no state-changing trust. A deployment that really does serve a
  cross-origin front end lists its exact origin(s) instead.

`GET`/`HEAD`/`OPTIONS` and WebSocket traffic are not affected.

The guards' own error responses (this `403`, and the upload `413`) carry the
same CORS headers as any other response, so a front end listed in
`OPENKB_CORS_ORIGINS` can read them; an unlisted origin gets none.

Setting `OPENKB_CORS_ORIGINS` **replaces** the built-in development origins
(`http://localhost:5173`, `http://127.0.0.1:5173`, `http://localhost:7566`,
`http://127.0.0.1:7566`) — it does not extend them. Keep the ones you still
need in the list.

#### Behind a reverse proxy

The same-origin rule compares the browser's `Origin` with the `Host` header
the API receives, so the proxy decides whether the Workbench keeps working.
`X-Forwarded-Host` is not consulted. Pick one of:

1. **Forward the original `Host`** (recommended) and allow-list the public
   host name:

   ```nginx
   location / {
       proxy_pass http://127.0.0.1:7566;
       proxy_set_header Host $host;
   }
   ```

   ```bash
   OPENKB_ALLOWED_HOSTS=kb.noname099.xyz openkb-web
   ```

2. **Leave `Host` rewritten to the upstream** (the nginx default) and list
   the exact public origin — scheme, host and any non-default port:

   ```bash
   OPENKB_CORS_ORIGINS=https://kb.noname099.xyz openkb-web
   ```

Without either, reads work but every `POST`/`PUT`/`PATCH`/`DELETE` from the
browser answers `403`.

#### Frontend dev server

`npm run dev` (Vite) proxies `/api` to the API and forwards the browser's own
`Host` header (`changeOrigin: false` in `frontend/vite.config.ts`), so the
dev server is same-origin on any port — including the next free port Vite
picks when 5173 is taken. Do not switch the proxy to `changeOrigin: true`:
the API would then see `Host: 127.0.0.1:7566`, and only the default
`localhost:5173` origin would still be accepted.

When the dev server is opened from another machine (`vite --host`), the
forwarded `Host` is that machine's view of the address, which Host
validation refuses (`400 Invalid host header`) until it is allow-listed. The
variable replaces the default list, so keep the loopback names:

```bash
OPENKB_ALLOWED_HOSTS=localhost,127.0.0.1,192.168.0.17 openkb-web
```

### Streaming (SSE)

Endpoints that accept `"stream": true` (`query`, `chat`, `remove`, `recompile`),
plus `add` (via a `stream` form field) and `watch/events` (always), return
Server-Sent Events (`Content-Type: text/event-stream`). Each frame is:

```text
event: <name>
data: <json-object>
```

While the server is working and has nothing to report, it sends the comment line
`: ping` every 15 seconds, so that a proxy does not close the connection. Clients
skip it, as the SSE standard asks.

SSE event names:

- `start` — stream opened; `data` includes the `endpoint`.
- `delta` — incremental answer text (query/chat), `{"text": "..."}`.
- `tool_call` — agent tool invocation (query/chat), with the call details.
- `reset` — a streamed attempt failed and is being retried (query/chat, local
  Ollama models that call a non-existent tool), `{"attempt": 2, "reason":
  "retry"}`. Every `delta` and `tool_call` received before it belongs to the
  failed attempt: discard them. The `final` answer (and what `save: true` or
  the chat session stores) never contains that text.
- `uploaded` / `file_start` / `file_done` — per-file progress (add).
- `plan` — execution plan (remove: full plan; recompile: target list).
- `progress` — stage progress (remove: `wiki_cleanup`).
- `doc` — one document recompiled (recompile stream).
- `final` — terminal success payload (matches the non-streaming JSON body).
- `error` — failure, `{"message": "..."}` (may carry `code` for remove).
- `done` — stream closed; always emitted last.

### Endpoints

All endpoints are under `/api/v1`.

| Method | Path                    | Body         | Streams  | Purpose                                |
| ------ | ----------------------- | ------------ | -------- | -------------------------------------- |
| GET    | `/kbs`                  | —            | no       | List knowledge bases under the KB root |
| POST   | `/init`                 | JSON         | no       | Create a knowledge base                |
| POST   | `/add`                  | multipart    | optional | Upload + compile documents             |
| POST   | `/query`                | JSON         | yes      | Ask a one-shot question                |
| POST   | `/chat`                 | JSON         | yes      | Multi-turn chat session                |
| POST   | `/chat/sessions`        | JSON         | no       | List persisted chat sessions           |
| POST   | `/chat/sessions/load`   | JSON         | no       | Load a session's history               |
| POST   | `/chat/sessions/delete` | JSON         | no       | Delete a session                       |
| POST   | `/list`                 | JSON         | no       | List documents, summaries, concepts    |
| POST   | `/status`               | JSON         | no       | KB directory/index stats               |
| POST   | `/lint`                 | JSON         | no       | Structural + semantic lint report      |
| POST   | `/remove`               | JSON         | yes      | Remove a document + cleanup            |
| POST   | `/recompile`            | JSON         | yes      | Recompile one or all docs              |
| POST   | `/watch/start`          | JSON         | no       | Start a filesystem watcher             |
| POST   | `/watch/stop`           | JSON         | no       | Stop a watcher                         |
| POST   | `/watch/status`         | JSON         | no       | Watcher status + recent events         |
| GET    | `/watch/events`         | query params | always   | SSE feed of watcher events             |

#### Initialize a KB

```http
POST /api/v1/init
Content-Type: application/json
Authorization: Bearer test-token
```

Request (`InitRequest`):

| Field             | Type   | Required | Default | Notes                         |
| ----------------- | ------ | -------- | ------- | ----------------------------- |
| `kb`              | string | yes      | —       | new KB name                   |
| `model`           | string | no       | `null`  | LLM model override            |
| `api_key`         | string | no       | `null`  | written to KB-local `.env`    |
| `openai_api_base` | string | no       | `null`  | OpenAI-compatible gateway URL |

A name that already leads to a knowledge base in another folder of the same name, for
example one made with `openkb init`, is refused with `400`.

`api_key` and `openai_api_base` are written to the KB-local `.env` when the KB
is created; secret values are not echoed back in the response. The KB gets a
`.gitignore` keeping `.env` out of version control.

When `model` is omitted (the Workbench's default), the new KB gets a copy of the
`config.yaml` in the server's working directory, if there is one. Without that
file it starts with default settings.

The server's `.env` is not copied into the KB. The KB's own `.env` gets only the
`api_key` and `openai_api_base` of the request. For a value that is not there,
the server uses its environment (which includes the `.env` of its working
directory) and then `~/.config/openkb/.env`, so a KB created from the UI runs
queries out of the box. To use such a KB from the `openkb` command line too, put
the key in `~/.config/openkb/.env`.

Response (`InitResponse`, `200`): `kb` (string), `created` (bool, `false` if the
KB already existed), `env_written` (`{api_key: bool, openai_api_base: bool}`),
`message` (string). Errors: `400` invalid/existing KB, `500` other.

#### Add Documents

```http
POST /api/v1/add
Authorization: Bearer test-token
```

`multipart/form-data`:

| Field    | Type | Value                 |
| -------- | ---- | --------------------- |
| `kb`     | Text | `postman-kb`          |
| `stream` | Text | `true` or `false`     |
| `files`  | File | one or more documents |
| `on_conflict` | Text | `keep_both` (default) or `replace` |
| `overwrite_raw` | Text | `true` or `false` (default) |

Supported types match the CLI: `.pdf`, `.md`, `.markdown`, `.docx`, `.pptx`,
`.xlsx`, `.xls`, `.html`, `.htm`, `.txt`, `.csv`, `.sh`, `.bat`, `.cmd`. `stream: true` emits per-file
SSE events (`uploaded`, `file_start`, `file_done`, `final`); `stream: false`
returns one JSON body. `400` if no files are uploaded.

`on_conflict` says what happens to a changed file that has the name of a
document. `keep_both` adds it as another document (`paper-1.md`). `replace`
makes it the new version of that document; if adding it fails, the old version
stays. `replace` answers `failed` for that file and changes nothing when several
documents have the name, or when the document comes from a connected source.
A file sent again after a failed upload uses its original name.

`replace` also answers `failed`, with the `reason_code` `raw_edited`, when the
copy of the document in `raw/` was edited by hand since the last add. Nothing is
changed then. Move that file out of `raw/` to keep the edit, or send
`overwrite_raw` = `true` to replace it.

Upload size limits answer `413`: `OPENKB_MAX_UPLOAD_FILE_BYTES` (default 100
MiB) caps a single file, `OPENKB_MAX_UPLOAD_REQUEST_BYTES` (default 500 MiB)
caps the whole request. A request whose declared `Content-Length` already
exceeds the request limit is rejected before its body is read; requests
without a `Content-Length` (chunked) are enforced while streaming: the body
is counted as it arrives and the server stops reading and answers `413` at
the chunk that crosses the request limit, so an oversized upload is never
spooled in full. The request limit applies to every form body
(`multipart/form-data` and `application/x-www-form-urlencoded`), on any
route. The per-file cap is checked once the upload has been received.

Response (`AddResponse`, `200`): `kb`, `files` (each
`{original_name, saved_path, status, message}`), `added_count`, `skipped_count`
(already indexed, or not processed), `failed_count`.

A file with status `failed` says why in `message`, and names the reason in
`reason_code`: `password` (a PDF that needs a password to open), `unreadable`,
`link_outside` (a page of the wiki or the folder `raw/` is a link to a place outside),
`xls_unreadable` (save the file as `.xlsx` and add that one),
`model_key`, `model_not_found`, `model_rate_limit`, `model_unreachable`,
`model_refused` (nothing listens at the address of the model server or of the proxy),
`not_tried` (the model server refused the connection for an earlier file of the request,
so this one was not tried and not kept; send it again),
`document_too_long`, `answer_cut_off`, `no_summaries` (the model gave no summary for
half of the sections of a long PDF or more; choose another model), `model_error`,
`storage`, `partial`,
`raw_edited` or `internal`. The texts are fixed: they
hold no server path, key or answer of a provider. The details are in the server
log.

A file with status `skipped` and a `reason_code` was not processed: `empty` (the
file is empty), `no_text` (probably a scan) or `document_too_long` (it does not fit
the `context_length` of the knowledge base). For `document_too_long` the file also
has `reason_details` with three numbers of tokens: `size` (what the document needs in
one request), `limit` (what fits) and `context_length`. It is not a failure. Without a
`reason_code`, `skipped` means that the document is already in the knowledge
base. The status `added` has no `reason_code`.

A file that was added can have a `warning_code`, with the text in `message`:
`xls_other_reader` means that the usual reader for `.xls` files could not be used and
another one read the file, so the result should be checked. `cloud_pages_missing` means
that PageIndex Cloud gave no text for some pages; `warning_details` names them in `pages`,
for example `"7, 20-25"`. `summaries_missing` means that the model gave no summary
for some sections of a long PDF, so their summary is the start of their text;
`warning_details` has `missing` and `sections`, the two numbers. `POST /api/v1/connectors/sync` returns such files in the
`warnings` of each source.

A file of a type that cannot be added is `skipped` with the reason `unsupported`;
the other files of the request are added. A request with only such files answers
`400`.

Paths in answers and events (`saved_path`, `report_path`, the `path` of a deck or
skill, `raw_dir` and the `path` of a watch event) are relative to the knowledge
base. A refused request (`400`) says which value is wrong, or gives the same
fixed text; it names no server path. The exceptions are the list of knowledge
bases (`path`), the settings (`kb_root`) and the answer to a delete of a
knowledge base (`path`): they hold full paths. An error of the server answers with a
fixed text such as `Query failed: see server logs`, or one of the reasons above;
a request over `context_length` is answered with the numbers and the option;
the full error is in the server log only.

#### Query

```http
POST /api/v1/query
Content-Type: application/json
Authorization: Bearer test-token
```

Request (`QueryRequest`):

| Field      | Type   | Required | Default | Notes                                |
| ---------- | ------ | -------- | ------- | ------------------------------------ |
| `kb`       | string | yes      | —       |                                      |
| `question` | string | yes      | —       |                                      |
| `stream`   | bool   | no       | `true`  | SSE vs single JSON                   |
| `save`     | bool   | no       | `false` | write answer to `wiki/explorations/` |

Non-streaming response (`QueryResponse`, `200`): `answer` (string), `saved_path`
(string\|null, set when `save: true`). Stream events: `start`, `delta`,
`tool_call`, `reset`, `final` (`{answer, saved_path}`), `error`, `done`. `500` on failure.

#### Chat

```http
POST /api/v1/chat
Content-Type: application/json
Authorization: Bearer test-token
```

Request (`ChatRequest`):

| Field        | Type   | Required | Default | Notes                      |
| ------------ | ------ | -------- | ------- | -------------------------- |
| `kb`         | string | yes      | —       |                            |
| `message`    | string | yes      | —       |                            |
| `session_id` | string | no       | `null`  | resume an existing session |
| `stream`     | bool   | no       | `true`  | SSE vs single JSON         |

Non-streaming response (`ChatResponse`, `200`): `session_id` (pass back to
continue), `answer`, `turn_count` (total turns in the session). Stream events:
`start` (includes `session_id`), `delta`, `tool_call`, `reset`, `final`, `error`,
`done`.

A turn is saved also when the client closes the stream or the turn fails (with
`stream: false` too), with the question and the part of the answer that was there. The last
step of its `assistant_traces` entry is then `{"kind": "stopped"}` or
`{"kind": "failed"}`. So the `session_id` of `start` can be used for the next
message at once.

#### Chat Sessions

List, load, or delete persisted multi-turn sessions for a KB. These power the
session sidebar in the Workbench.

```http
POST /api/v1/chat/sessions
Authorization: Bearer test-token
```

Request (`KbRequest`): `{ "kb": "postman-kb" }`.
Response (`ChatSessionListResponse`): `{ "kb", "sessions": [{ id, title, turn_count, updated_at, model }] }`,
ordered by `updated_at` descending.

```http
POST /api/v1/chat/sessions/load
Authorization: Bearer test-token
```

Request (`ChatSessionLoadRequest`): `{ "kb", "session_id" }`.
Response (`ChatSessionLoadResponse`): `{ session_id, title, turn_count, user_turns: [...], assistant_texts: [...] }`.
Clients interleave `user_turns` and `assistant_texts` to render the history.
`404` if the session does not exist.

```http
POST /api/v1/chat/sessions/delete
Authorization: Bearer test-token
```

Request (`ChatSessionDeleteRequest`): `{ "kb", "session_id" }`.
Response (`ChatSessionDeleteResponse`): `{ deleted: true }`. Returns `404` if not found.

#### List

```http
POST /api/v1/list
Content-Type: application/json
Authorization: Bearer test-token
```

Request (`KbRequest`): `kb`.

Response (`ListResponse`, `200`): `documents`
(`[{hash, name, names, type, display_type, pages, status, missing_concepts,
missing_entities}]` — `names` are all file names of the document, more than one
for exact copies; `status` is `complete` or `partial`, the registered
compile state of the document; a `partial` document carries the slugs of the
concept/entity updates it still owes), `document_count`, `summaries`,
`concepts`, `reports` (lists of page names).

#### Document picture

```http
GET /api/v1/document/image?kb=my-kb&path=sources/images/my-doc/p1_img1.png
Authorization: Bearer test-token
```

Returns one picture that OpenKB CE took out of a document. `path` is relative to
`wiki/`. Only PNG, JPEG, GIF, WebP and BMP files below `wiki/sources/images/` are
given out: any other path or file type is `400`, a missing picture is `404`.

#### Status

```http
POST /api/v1/status
Content-Type: application/json
Authorization: Bearer test-token
```

Request (`KbRequest`): `kb`.

Response (`StatusResponse`, `200`): `directories` (per-folder file counts),
`raw_count`, `total_indexed`, `last_compile` and `last_lint` (ISO timestamps or
`null`).

#### Lint

```http
POST /api/v1/lint
Content-Type: application/json
Authorization: Bearer test-token
```

Request (`LintRequest`):

| Field | Type   | Required | Default | Notes                                      |
| ----- | ------ | -------- | ------- | ------------------------------------------ |
| `kb`  | string | yes      | —       |                                            |
| `fix` | bool   | no       | `false` | rewrite/strip broken `[[wikilinks]]` first |

When `fix: true`, broken wikilinks are rewritten/stripped under the KB ingest
lock (mirroring `openkb lint --fix`) before the report runs, so the report
reflects the post-fix state. The semantic lint is a multi-turn LLM agent run, so
the response can take tens of seconds to minutes regardless of `fix`; the `fix`
pass itself is a local, millisecond file rewrite.

Response (`LintResponse`, `200`):

| Field                 | Type         | Notes                                       |
| --------------------- | ------------ | ------------------------------------------- |
| `skipped`             | bool         | `true` when no documents are indexed        |
| `reason`              | string\|null | e.g. `no_documents_indexed`                 |
| `message`             | string       | status + fix summary when `fix: true`       |
| `structural_report`   | string\|null | local structural lint markdown              |
| `knowledge_report`    | string\|null | LLM semantic lint markdown                  |
| `report_path`         | string\|null | report under `wiki/reports/`                |
| `lint_files_changed`  | int\|null    | files rewritten by `fix` (else `null`)      |
| `lint_ghosts_removed` | int\|null    | ghost links stripped by `fix` (else `null`) |

#### Remove Documents

Remove a document and clean up its wiki pages, images, registry, and PageIndex
state, the same pipeline as `openkb remove`.

```http
POST /api/v1/remove
Content-Type: application/json
Authorization: Bearer test-token
```

Request (`RemoveRequest`):

| Field        | Type   | Required | Default | Notes                                   |
| ------------ | ------ | -------- | ------- | --------------------------------------- |
| `kb`         | string | yes      | —       |                                         |
| `identifier` | string | yes      | —       | filename (only this name goes while the document has another one), `doc_name` slug or hash (the document with all names), or substring |
| `keep_raw`   | bool   | no       | `false` | keep the source file                    |
| `keep_empty` | bool   | no       | `false` | keep now-empty concept/entity pages     |
| `dry_run`    | bool   | no       | `false` | preview only                            |
| `stream`     | bool   | no       | `false` | SSE vs single JSON                      |

Response (`RemoveResponse`, `200`): `status` (`removed`, `partial`, `dry_run`),
`name`, `doc_name`, `actions` (each `{tag, target}`), `concepts_deleted`,
`entities_deleted`, `lint_files_changed` and `lint_ghosts_removed` (scoped
`lint --fix` counts after removal), `pageindex_message`/`pageindex_error`,
`message`, `candidates`. Errors: `404` no match, `409` multiple matches (with
`candidates`), `500` when a step failed: then the files are as they were before,
and the reason is in the server log. Stream events: `start`, `plan`, `progress`,
`final`, `error`, `done`.

#### Recompile

Re-compile one or all documents, mirroring `openkb recompile`.

```http
POST /api/v1/recompile
Content-Type: application/json
Authorization: Bearer test-token
```

Request (`RecompileRequest`):

| Field            | Type   | Required | Default | Notes                             |
| ---------------- | ------ | -------- | ------- | --------------------------------- |
| `kb`             | string | yes      | —       |                                   |
| `doc_name`       | string | no       | `null`  | one doc; omit with `all_docs`     |
| `all_docs`       | bool   | no       | `false` | recompile every document          |
| `dry_run`        | bool   | no       | `false` | preview only                      |
| `refresh_schema` | bool   | no       | `false` | re-extract PageIndex schema first |
| `stream`         | bool   | no       | `false` | SSE vs single JSON                |

Response (`RecompileResponse`, `200`): `status` (`done`), `total`, `recompiled`,
`partial` (documents left with concept/entity updates still missing),
`skipped`, `not_tried` (documents left out, because the model server refuses
connections), `docs` (each `{name, doc_name, type, status, elapsed, message}`;
`status` is `ok`, `partial`, `error` or `skipped`),
`targets`/`candidates` (present for plans/ambiguity). Errors: `404` no match,
`409` ambiguous (with `candidates`), `500` otherwise. Stream events: `start`,
`plan` (`{targets}`), `doc` (per-document result), `final`, `error`, `done`.

#### Watch (auto-compile on file change)

Start/stop/inspect a filesystem watcher that auto-compiles files dropped into
`raw/` (same as `openkb watch`), plus an SSE feed of watcher events.

A start also looks through `raw/` and adds the files that are new, for example
files copied while watching was off. A file whose content was already added is
left alone, also under another name. A changed file updates its document.
`my paper.md` and its renamed copy `my-paper.md` are one document: a change of
either updates it, and a removal deletes both and lists them. If `my-paper.md` is
another file, also one that appears during the add, it stays as it is: the copy
gets a longer name, and the message of the add names both. If an add fails, a
file that you put in place of the copy meanwhile stays, and the message names it.
A removal also deletes other files in `raw/` with the same
content and lists them. Of a link in `raw/` it deletes the link, never the file
the link points to. A file
kept with `remove --keep-raw` is no longer in the list of documents, so the next
start adds it again.

While watching runs, a file is added when it is new or its content changed. A
file whose content was already added gives no event, so a document that ended as
partial is not compiled again by itself: run `openkb recompile` or add the file
again. A failed file is tried again when it is copied again or at the next start.

```http
POST /api/v1/watch/start
POST /api/v1/watch/stop
POST /api/v1/watch/status
GET  /api/v1/watch/events
Content-Type: application/json
Authorization: Bearer test-token
```

`watch/start` (`WatchStartRequest`): `kb`, `debounce` (seconds, default `2.0`,
must be `> 0`). `watch/stop` and `watch/status` take only `kb`.

```json
{ "kb": "postman-kb", "debounce": 2.0 }
```

All three return `WatchStatusResponse`: `kb`, `active` (bool), `started_at`
(epoch or `null`), `raw_dir`, `debounce`, `counters` (`{added, updated, failed,
...}`), `recent_events` (`[{ts, event, data}]`). `watch/stop` returns `404` if
no watcher is active for that KB. A document that is still being added when
watching stops is finished in the background; `active` is already `false`.
`watch/start` works at once: new files are added after that document.
The key and the address of the model are read again for every file. If the
knowledge base folder is deleted, `active` becomes `false`; after a new one with
the same name is created, call `watch/start` again.

`GET /api/v1/watch/events` is always SSE. Query params: `kb` (required),
`max_events` (int, `>=1`, stop after N events), `timeout_seconds` (float, `>=0`,
stop after this many seconds). Stream events: `start`, the watcher's own events
(e.g. `added`, `updated`, `failed`, `final`), `error`, `done`.

While watching runs, a file that is renamed inside `raw/` is added under its new
name, so a tool that writes a temporary name first works. The files of a folder
that is moved into `raw/` or renamed there are added too. A move out of `raw/`
adds nothing and removes nothing from the wiki. Hidden files and files in hidden
folders are skipped, at the start and while watching; they are added once they
get a visible name or place.

The full OpenAPI schema is at [`/openapi.json`](http://127.0.0.1:7566/openapi.json) — importable into Postman or any OpenAPI-compatible client.
