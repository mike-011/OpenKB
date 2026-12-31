<div align="center">

# OpenKB CE by sysadmins | Fork: <a href="https://trendshift.io/repositories/26145" target="_blank" alt="VectifyAI%2FOpenKB | Trendshift"> OpenKB: Open LLM Knowledge Base </a>

<p align="center"><i>Scale to long documents  •  Reasoning-based retrieval  •  Native multi-modality  •  No Vector DB</i></p>

</div>

<details open>
<summary><h2>📢 Recent Updates</h2></summary>

- *Google Open Knowledge Format (OKF)*: Wiki pages follow the [Google OKF](https://cloud.google.com/blog/products/data-analytics/how-the-open-knowledge-format-can-improve-data-sharing) specification for knowledge sharing.
- *Entity Pages*: People, orgs, places, and products as dedicated wiki pages, auto-extracted and kept in sync.

</details>

---

# 📑 What is OpenKB

**OpenKB (Open Knowledge Base)** is an open-source system (in CLI) that compiles raw documents into a structured, interlinked wiki-style knowledge base using LLMs, powered by [**PageIndex**](https://github.com/VectifyAI/PageIndex)'s vectorless, reasoning-based retrieval for long documents.

The idea is based on a [concept](https://x.com/karpathy/status/2039805659525644595) described by Andrej Karpathy: LLMs generate summaries, concept pages, and cross-references, all maintained automatically. Knowledge compounds over time instead of being re-derived on every query.

This repository is **OpenKB CE** — the edition built by systems administrators, continued here after [upstream](https://github.com/VectifyAI/OpenKB) stopped moving on 22 July 2026 — thank you to its authors for the origin of this project; everything added since lives here, and the package is not on PyPI. How the fork is organized — branch model, hard rules, change discipline — is in [CONTRIBUTING.md](CONTRIBUTING.md); vulnerability reports go per [SECURITY.md](SECURITY.md).

### Why not traditional RAG?

Traditional RAG rediscovers knowledge from scratch on every query. Nothing accumulates. OpenKB compiles knowledge once into a persistent wiki, then keeps it current. Cross-references already exist, contradictions are flagged, and synthesis reflects everything consumed.

OpenKB has two layers: a **wiki foundation** that compiles and maintains your knowledge, and **generators** (query / chat / Skill Factory) that turn it into useful output. See [Usage](#usage) for the full command list.

### Features

- **Broad format support:** PDF, Word, Markdown, PowerPoint, HTML, Excel, CSV, text, URLs, and more.
- **Scales to long documents:** Long and complex documents are handled via [PageIndex](https://github.com/VectifyAI/PageIndex) tree indexing, enabling accurate, vectorless, context-aware retrieval.
- **Native multi-modality:** Retrieves and understands figures, tables, and images, not just text.
- **Compiled wiki:** The LLM compiles your documents into summaries, concept pages, entity pages, and cross-links, all kept in sync.
- **Query & chat:** One-off questions or multi-turn conversations over your wiki, with persisted sessions to resume.
- **Skill Factory:** Distills redistributable agent skills from your wiki.
- **OKF-ready:** Wiki pages follow the [Google OKF](https://cloud.google.com/blog/products/data-analytics/how-the-open-knowledge-format-can-improve-data-sharing) specification for knowledge sharing.
- **Obsidian-compatible:** The wiki is plain `.md` files with cross-links. Opens in Obsidian for graph view.
- **Knowledge Workbench (Web UI):** A bundled web UI served at `/` to browse the KB, upload and compile documents, and stream queries and chats — all in the browser.

# 🚀 Getting Started

<a id="install"></a>

### Install

This fork is not published to PyPI — the `openkb` name there belongs to the [upstream project](https://github.com/VectifyAI/OpenKB). It needs Python 3.11–3.13. Pick a way by whether you want the [Knowledge Workbench](#knowledge-workbench-web-ui), the web interface:

**1. The release file — with the web interface.** The `.whl` file on the [release page](https://github.com/mike-011/OpenKB/releases) has it built in:

```bash
pip install "openkb[web] @ https://github.com/mike-011/OpenKB/releases/download/v0.7.0/openkb-0.7.0-py3-none-any.whl"
openkb-web                       # http://127.0.0.1:7566/
```

**2. In a container — with the web interface.** No Python and no Node.js needed, only Docker: see [Run OpenKB CE in a container](docs/container.md).

**3. By the repository address — NO web interface.** You get the command line (and the REST API with `openkb[web]`), but no Workbench:

```bash
pip install "openkb @ git+https://github.com/mike-011/OpenKB.git"
```

**4. From a checkout — with the web interface, built by you.** Follow [the build steps](#knowledge-workbench-web-ui).

<details>
<summary><b><i>Other install options:</i></b></summary>

- **Pin a release tag** (by the repository address, so **no web interface**):

  ```bash
  pip install "openkb @ git+https://github.com/mike-011/OpenKB.git@v0.7.0"
  ```

- **Install from source** (editable, for development; no web interface until you [build it](#knowledge-workbench-web-ui)):

  ```bash
  git clone https://github.com/mike-011/OpenKB.git
  cd OpenKB
  pip install -e .
  ```

</details>

### Quick Start

```bash
# 1. Create a directory for your knowledge base
mkdir my-kb && cd my-kb

# 2. Initialize the knowledge base
openkb init

# 3. Add documents
openkb add paper.pdf
openkb add ~/papers/                            # Add a whole directory
openkb add https://arxiv.org/pdf/2509.11420     # Or fetch from a URL

# 4. Ask a question
openkb query "What are the main findings?"

# 5. Or chat interactively
openkb chat

# (Optional) Turn the wiki into other outputs
openkb skill new my-expert "Reason like an expert on <your-topic>"   # a portable agent skill
openkb visualize                                                     # an interactive knowledge graph
openkb deck new my-deck "An intro deck on <your-topic>"              # slides — a single-file HTML deck
```

### Set up your LLM

OpenKB supports [multiple LLM providers](https://docs.litellm.ai/docs/providers) (OpenAI, Claude, Gemini, etc.) via [LiteLLM](https://github.com/BerriAI/litellm) (pinned to a [safe version](https://docs.litellm.ai/blog/security-update-march-2026)).

Set your model during `openkb init` or in [`.openkb/config.yaml`](#configuration) using the `provider/model` LiteLLM format (e.g. `anthropic/claude-sonnet-4-6`). OpenAI models can omit the prefix (e.g. `gpt-5.4`).

Create a `.env` file with your LLM API key in the knowledge base folder, or in `~/.config/openkb/` for all knowledge bases:

```bash
LLM_API_KEY=your_llm_api_key
```

Subscription-based providers that authenticate via OAuth device flow (e.g. `chatgpt/*`, `github_copilot/*`) need no API key; OpenKB skips the missing-key warning for them.

**Where your data goes.** The settings of a knowledge base decide which host gets your documents, your questions and your key: `gateway_api_base` and the `litellm:` block in `.openkb/config.yaml`, and the addresses in its `.env`. This is by design, because a gateway such as LiteLLM or OmniRoute is a proxy for model requests. So **open only knowledge bases you trust**, and read these two files first when you got the folder from someone else. When the requests go to a host that the knowledge base itself names, OpenKB CE says so once per run, on the command line and in the server log. On the command line it also names a proxy and a switched-off certificate check from these files (together they let the proxy read everything), and a logger of LiteLLM, such as `success_callback: [langsmith]`, that gets copies of requests and answers even when a gateway is set. It does not ask and does not stop. More in [SECURITY.md](SECURITY.md#a-knowledge-base-decides-where-your-data-goes).

<a id="knowledge-workbench-web-ui"></a>

### Knowledge Workbench (Web UI)

OpenKB CE ships a web UI, served by the REST API at `/`. The [release file](#install) has it built in. The built UI is not stored in git, so with a checkout build it once (needs Node.js 22.22+), then start the server — no configuration needed:

```bash
git clone https://github.com/mike-011/OpenKB.git && cd OpenKB
(cd frontend && npm install && npm run build)
pip install ".[web]"
openkb-web                       # serves the API + Workbench at http://127.0.0.1:7566/
```

Open `http://127.0.0.1:7566/` for the Workbench. Auth is off by default (local-first); set `OPENKB_API_TOKEN` to require a bearer token before exposing the server. Requests are checked against a Host allow-list (loopback names by default — `OPENKB_ALLOWED_HOSTS` widens it), and `openkb-api` refuses to bind a non-loopback host without a token. See the [full Web UI guide](examples/rest-api/README.md#knowledge-workbench-web-ui).

If the interface is missing from your install, the server still starts and the REST API answers, but `http://127.0.0.1:7566/` shows only `{"detail":"Not Found"}`. To add the interface to an existing install, force the reinstall — without it pip keeps the files of an install of the same version:

```bash
pip install --force-reinstall "openkb[web] @ https://github.com/mike-011/OpenKB/releases/download/v0.7.0/openkb-0.7.0-py3-none-any.whl"
```

The Workbench UI speaks English and Russian — switch languages with the globe button in the top-right chrome (the cycle order is en → ru). A label missing from a translation falls back to English. UI strings live in `frontend/src/locales/{en,ru}/`, and `npm run i18n:check` (part of `npm run build`) keeps the bundles in sync: base keys are identical across the two locales, and every plural group carries exactly the forms its language needs (en `one/other`, ru `one/few/many/other`), so a count never falls back to English.

> Working on the UI itself? Run the Vite dev server with `cd frontend && npm install && npm run dev` (it proxies `/api` to a running `openkb-web`), or `npm run build` to regenerate the bundled `openkb/web/`.

### S3 and S3-compatible storage

Bind a bucket prefix and compile those objects into the local wiki. Amazon S3 needs no extra setting; any S3-compatible service — Cloudflare R2, MinIO, Hetzner Object Storage, Backblaze B2, Wasabi and others — is reached through its endpoint with `--endpoint-url`. The SDK, `boto3`, is installed anyway with `litellm`; the `s3` extra pins the tested version. Credentials use the CLI order: process environment, then `<kb>/.env`, then `~/.config/openkb/.env`. Keys are read only from those variables and never written to the binding or the sync status.

**Status:** tested live against Cloudflare R2 (read-only); not run against Amazon S3 itself (#1014). Reports are welcome.

```bash
# release file: use the address of the version you have installed
pip install "openkb[web,s3] @ https://github.com/mike-011/OpenKB/releases/download/v0.7.0/openkb-0.7.0-py3-none-any.whl"
# NO web interface: this git+https line can replace the package and remove it
# pip install "openkb[s3] @ git+https://github.com/mike-011/OpenKB.git"
# <kb>/.env
# OPENKB_S3_ACCESS_KEY_ID=...
# OPENKB_S3_SECRET_ACCESS_KEY=...
```

**Amazon S3** — no endpoint, the region is required:

```bash
openkb source add s3 --name papers --region us-east-1 --bucket my-bucket --prefix papers/
openkb source sync papers
```

**Cloudflare R2** — the endpoint carries your account id, and the region is `auto` (the default whenever `--endpoint-url` is given without `--region`):

```bash
openkb source add s3 --name r2docs \
  --endpoint-url https://<ACCOUNT_ID>.r2.cloudflarestorage.com \
  --bucket my-bucket --prefix docs/
openkb source sync r2docs
openkb source list    # r2docs  s3  s3://my-bucket/docs/ at https://<ACCOUNT_ID>.r2.cloudflarestorage.com  synced
```

A bucket created with a jurisdiction uses its own endpoint, for example `https://<ACCOUNT_ID>.eu.r2.cloudflarestorage.com` ([R2 authentication](https://developers.cloudflare.com/r2/api/tokens/)). Other providers take their documented endpoint and, where they name one, their region: `--endpoint-url http://127.0.0.1:9000` for a local MinIO, `--endpoint-url https://<provider-endpoint> --region <provider-region>` elsewhere.

A read-only R2 key pair for one bucket ([R2 authentication](https://developers.cloudflare.com/r2/api/tokens/)):

1. In the Cloudflare dashboard open **R2 Object Storage** → **Overview** and create the bucket (**Create bucket**; lowercase letters, digits and hyphens, 3–63 characters — [Create new buckets](https://developers.cloudflare.com/r2/buckets/create-buckets/)). Buckets are private by default; leave them so.
2. Upload the files into a folder of the bucket, for example `docs/` (bucket → **Upload**, [Upload objects](https://developers.cloudflare.com/r2/objects/upload-objects/)).
3. Back on **Overview**, under **Account Details** select **Manage** next to **API Tokens**, then **Create Account API token** (or **Create User API token**).
4. Under **Permissions** choose **Object Read only** — read and list objects, nothing else — and scope the token to specific buckets, selecting only this bucket.
5. Create the token and copy **Access Key ID** and **Secret Access Key** at once — the secret is shown only this one time. They go into `OPENKB_S3_ACCESS_KEY_ID` / `OPENKB_S3_SECRET_ACCESS_KEY`; the API token value itself is not needed.
6. Your account id is shown on the same **Overview** page (**Account Details**); the endpoint is `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`.

The endpoint must be `http(s)://host[:port]` — no bucket path, query, embedded credentials or link-local address; anything else is refused when the binding is saved. Link-local means `169.254.0.0/16` and `fe80::/10`, where cloud metadata answers, in every spelling (`http://2852039166` is `169.254.169.254`). The metadata addresses of AWS, Google Cloud and Alibaba Cloud outside these ranges (`fd00:ec2::254`, `fd20:ce::254`, `100.100.100.200`) are refused like them. A host name is looked up at sync: its link-local addresses are never connected to, and the sync fails when it has no other. Behind an HTTP proxy from the environment the proxy looks the name up, so this check does not apply. Loopback and private addresses are allowed, for example for a local MinIO. `http://` to any other host is saved with a warning, on the command line and in the REST answer: the documents are then not encrypted on the way. It is stored in the binding (`.openkb/config.yaml`) together with the bucket and prefix, and is deliberately not read from an environment variable: it says *where* a binding points, so a global setting would silently re-point every S3 binding of the knowledge base. For the same reason `AWS_ENDPOINT_URL`, `AWS_ENDPOINT_URL_S3` and an `endpoint_url` in the AWS config file have no effect: a binding without an endpoint always reads Amazon S3. If you used one of them to reach another server, add the binding again with `--endpoint-url`. With an endpoint, OpenKB signs with SigV4, uses path-style addressing (`https://host/bucket/key`) and sends checksums only where an operation requires them, so self-hosted servers without per-bucket DNS names work too. Bindings saved before endpoints existed keep pointing at Amazon S3 unchanged.

An empty `--prefix` is the bucket root. `openkb source remove` deletes the binding and leaves compiled pages in place. Pages are identified as `s3://<bucket>/<key>` whatever the endpoint. A second binding with the same bucket name, another endpoint and an overlapping prefix is therefore refused, and two such bindings from an older version are not synced until one is removed ([details](docs/connectors-sync.md#two-buckets-of-the-same-name)).

### Google Drive

Bind a folder in the user's own Drive and compile those files into the local wiki. The client library is an optional extra. Create an OAuth client of type **Desktop app** in Google Cloud. Google's installed-app flow accepts the loopback redirect `http://127.0.0.1:7567/callback` (the [desktop-app guide](https://developers.google.com/identity/protocols/oauth2/native-app) documents `http://127.0.0.1:<port>`, and a Desktop client has no redirect-URI field to fill in). OpenKB listens on `127.0.0.1` only.

**Status:** not verified against a real Google account (#976, set-up guide #1015); tested with stand-ins only. Shared drives are not supported, and Google Docs are not exported. Reports are welcome.

```bash
# release file: use the address of the version you have installed
pip install "openkb[web,gdrive] @ https://github.com/mike-011/OpenKB/releases/download/v0.7.0/openkb-0.7.0-py3-none-any.whl"
# NO web interface: this git+https line can replace the package and remove it
# pip install "openkb[gdrive] @ git+https://github.com/mike-011/OpenKB.git"
# <kb>/.env — the refresh token is written by source add, not by hand
# OPENKB_GDRIVE_CLIENT_ID=...
# OPENKB_GDRIVE_CLIENT_SECRET=...

openkb source add gdrive --name notes --folder "https://drive.google.com/drive/folders/FOLDER_ID"
openkb source sync notes
```

Scope is read-only access to that user's Drive. `openkb source add gdrive --non-interactive` saves the binding only when a refresh token is already stored. Downloads share the 512 MiB per-file cap described under OneDrive below.

### OneDrive

Bind a path in the user's own OneDrive (personal or work/school) and compile those files into the local wiki. Register an app on the Microsoft identity platform with the **Web** platform — a confidential client, because OpenKB refreshes tokens through `msal.ConfidentialClientApplication` and sends a **client secret** (create one under *Certificates & secrets*). Under *Web* → *Redirect URIs*, register the exact reply URL OpenKB sends: `http://localhost:7567/callback`. The portal's Redirect URIs box cannot add `http://127.0.0.1`; `http://localhost` is the accepted loopback form, and Microsoft's reply-URL rules ignore the port for that host while the path must match. OpenKB listens on `127.0.0.1` only. Scope is `Files.Read` plus `offline_access`. The common endpoint covers personal and work or school accounts.

**Status:** not verified against a real Microsoft account (#370, #174, set-up guide #1016); tested with stand-ins only. SharePoint is not supported. Reports are welcome.

```bash
# release file: use the address of the version you have installed
pip install "openkb[web,onedrive] @ https://github.com/mike-011/OpenKB/releases/download/v0.7.0/openkb-0.7.0-py3-none-any.whl"
# NO web interface: this git+https line can replace the package and remove it
# pip install "openkb[onedrive] @ git+https://github.com/mike-011/OpenKB.git"
# <kb>/.env — the refresh token is written by source add, not by hand
# OPENKB_ONEDRIVE_CLIENT_ID=...
# OPENKB_ONEDRIVE_CLIENT_SECRET=...

openkb source add onedrive --name papers --path "Documents/Papers"
openkb source sync papers
```

`openkb source add onedrive --non-interactive` saves the binding only when a refresh token is already stored. SharePoint sites are not available. Downloads are streamed to disk in 64 KiB chunks and capped at 512 MiB per file (`MAX_DOWNLOAD_BYTES` in `openkb/connectors/backend.py`, shared with Google Drive); a file over the cap fails that object's sync with an error and leaves no partial file behind.

### Sync semantics

`openkb source sync` compiles what changed since the last sync (ETag / modifiedTime / eTag change tokens), propagates remote deletions through the regular remove pipeline, keeps each provider's failures to its own report row, and renews an expired access token mid-run. Google Drive files are identified by file id, so same-named files never overwrite each other. The full contract — counters, identity rules, busy-KB behavior — is in [docs/connectors-sync.md](docs/connectors-sync.md).

What the cloud connectors read, where tokens and copies are kept, what is sent to the model provider and how to revoke access: [Privacy Policy](PRIVACY.md).

# 🧩 How OpenKB Works

### Architecture

<div align="center">
  <img src="assets/openkb-architecture.webp" alt="OpenKB Architecture: from raw documents (markitdown / PageIndex) through LLM wiki compilation to the wiki/ foundation, powering query/chat, the Skill Factory, and future generators" width="900" />
</div>

### Short vs Long Document Handling

|               | Short documents            | Long documents (PDF ≥ 20 pages)    |
| ------------- | -------------------------- | ---------------------------------- |
| **Convert**   | markitdown → Markdown      | PageIndex → tree index + summaries |
| **Images**    | Extracted inline (pymupdf) | Extracted by PageIndex; some on the summary page |
| **LLM reads** | Full text                  | Document trees                     |
| **Result**    | summary + concepts         | summary + concepts                 |

Short documents are read in full by the LLM. Long PDFs are processed by [PageIndex](https://github.com/VectifyAI/PageIndex) into a hierarchical tree index. The LLM reads the tree instead of the full text, enabling accurate and scalable retrieval for long documents.

The summary page of a long PDF that is indexed on this computer shows pictures of the document under the heading of their chapter: at most three for a chapter and 40 in all. Icons and pictures that repeat, such as a logo, are left out. When a document is added, the pictures are not sent to the model. A question can make the model open one, as with every other picture of the wiki. For a PDF that is in the knowledge base already, remove it and add it again.

**Scripts.** `.sh`, `.bat`, `.cmd`, `.ps1` and `.py` files are documents too. OpenKB only reads them and never runs them. Whole-line comments, PowerShell help blocks and Python docstrings are listed first as text, with the function they belong to, so that the wiki can use what the author explained, and the code follows unchanged. A function written inside a comment, a string or a here-document is not counted as one. A `#` line inside a string or a here-document is not listed as a comment. If the quotes of a shell script cannot be read for certain, nothing in it is left out. Russian and Ukrainian comments are read in UTF-8, cp1251, cp866, KOI8-R and KOI8-U; the encoding is guessed from the text, so a file with only one or two such words can be read wrongly. Remove passwords from scripts before adding them: like any document, they are sent to the model you configured.

A script of more than 60,000 characters is split into pages at its functions. The LLM reads an outline of functions and comments and opens the pages it needs, as with a long PDF; PageIndex is not used for this.

**Old encodings.** Russian and Ukrainian `.txt` and `.md` files in cp1251, cp866, KOI8-R and KOI8-U are recognised as well. Save other `.md` files as UTF-8.

### Knowledge Compilation

When you add a document, the LLM:

1. Generates a **summary** page
2. Reads existing **concept** and **entity** pages
3. Creates or updates concepts with cross-document synthesis
4. Creates or updates **entity** pages (people, orgs, places, products)
5. Updates the **index** and **log**

A single source might touch 10--15 wiki pages. Knowledge accumulates: each document enriches the existing wiki rather than sitting in isolation.

<a id="usage"></a>

# ⚙️ Usage

OpenKB commands fall into two layers: the **wiki foundation** (compile + manage your knowledge) and **generators** (turn that wiki into useful output). Each links to a concrete walkthrough — a real artifact OpenKB generated from one sample paper (browse them all in [`examples/`](examples/)).

## Layer 1: 🧱 Wiki Foundation — compile and maintain

| Command                                                      | Description                                                                             |
| ------------------------------------------------------------ | --------------------------------------------------------------------------------------- |
| `openkb init`                                                | Initialize a new knowledge base (interactive) here, or in `--kb-dir`                    |
| <code>openkb&nbsp;add&nbsp;[file_or_dir_or_URL]</code>       | Add files, directories, or URLs and compile to wiki (URL content type is auto-detected); omit the argument to process `raw/` recursively with a summary |
| `openkb list`                                                | List indexed documents and concepts                                                     |
| `openkb status`                                              | Show knowledge base stats                                                               |
| `openkb watch`                                               | Watch `raw/` and auto-compile new files; at the start, and when the system lost file events, also the files in `raw/` that were never added; hidden files and folders are skipped |
| `openkb lint`                                                | Run structural and knowledge health checks                                              |

<details>
<summary><i>More wiki commands:</i></summary>
<br>

| Command                                                            | Description                                                                                                                                                                                                                          |
| ------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| <code>openkb&nbsp;remove&nbsp;&lt;doc&gt;</code>                   | Remove a document and clean up its wiki pages, images, registry, files in `raw/`, and PageIndex state (`--dry-run` to preview, `--keep-raw` / `--keep-empty` to retain artifacts)                                                                     |
| <code>openkb&nbsp;recompile&nbsp;[&lt;doc&gt;]&nbsp;[--all]</code> | Re-run the compile pipeline on already-indexed docs without re-indexing. Regenerates summaries and rewrites concept pages; manual edits are overwritten (`--dry-run` to preview, `--refresh-schema` to also update `wiki/AGENTS.md`) |
| <code>openkb&nbsp;feedback&nbsp;["msg"]</code>                     | File feedback by opening a prefilled GitHub issue (`--type bug/feature/question` to mark it)                                                                                                                                          |

</details>

**Partial compiles.** A compile can finish with some planned concept/entity
updates still missing (after the built-in retries). The document is then
registered with the `partial` state: `openkb list` shows `partial (N missing)`
in its Status column, `openkb remove` and `openkb recompile` treat it like any
other document, and a targeted retry — re-adding the file, re-running the
import, or `openkb recompile <doc>` — re-runs just the document's compile (no
re-conversion, no re-indexing) until a pass completes. The registry entry
records which concept/entity updates are still missing along the way.

**Exit codes.** A command ends with 0 when it did what you asked for, when there
was nothing to do, or when you answered "no" to its question. Otherwise it ends
with another code (1, or 2 for a wrong option), so a script or a scheduled job
can notice the failure. Problems that `openkb lint` finds in the wiki are its
result, not a failure: the code stays 0.

→ **Example:** the everyday loop walked through end to end — [`examples/commands/`](examples/commands/).

## Layer 2: 💡 Generators — turn the wiki into output

A "generator" reads from the compiled wiki and produces something usable: an answer, a conversation, a skill folder. The wiki is the substrate; generators are the surfaces.

| Command                                                                               | Output                                                                                                         | Example                            |
| ------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- | ---------------------------------- |
| <code>openkb&nbsp;query&nbsp;"question"</code>                                        | A grounded answer with citations (`--save` to persist to `wiki/explorations/`)                                 | [query & save](examples/commands/) |
| <code>openkb&nbsp;chat</code>                                                         | Interactive multi-turn session over the wiki (`--resume`, `--list`, `--delete` to manage sessions)             | [chat](examples/chat/)             |
| <code>openkb&nbsp;visualize</code>                                                    | A self-contained interactive knowledge graph at `output/visualize/graph.html` — 3D, mind-map, and radial views | [visualize](examples/visualize/)   |
| <code>openkb&nbsp;skill&nbsp;new&nbsp;&lt;skill-name&gt;&nbsp;"&lt;intent&gt;"</code> | Distill a redistributable agent skill from your wiki (see [Skill Factory](#skill-factory) below)               | [skills](examples/skills/)         |
| <code>openkb&nbsp;deck&nbsp;new&nbsp;&lt;name&gt;&nbsp;"&lt;intent&gt;"</code>        | Generate a single-file HTML slide deck (`--skill` picks a theme, `--critique` runs a quality pass)             | [slides](examples/slides/)         |

### (i) 💬 Query & Chat — *ask the wiki*

`openkb query "..."` answers a single question with a grounded, cited answer from your wiki. `openkb chat` is interactive, an ongoing multi-turn session over the same wiki (`--resume`, `--list`, `--delete` to manage sessions). → Walked through with real saved output in **[`examples/commands/`](examples/commands/)** (query) and **[`examples/chat/`](examples/chat/)** (chat).

To answer, the agent reads the wiki through tools: full-text `search`, `list_directory`, `read_file`, `read_files` (several pages in one call, so fewer round trips), `get_page_content` for pages of long documents and `get_image`.

Inside a chat, type `/` to access slash commands (Tab to complete).

<details>
<summary><i>More slash commands:</i></summary>
<br>

- `/help`: list available commands
- `/status`: show knowledge base status
- `/list`: list all documents
- `/add <path>`: add a document or directory without leaving the chat (the agent's catalog is refreshed immediately). A directory is added as with `openkb add`: the knowledge base's own `wiki/` and `output/`, hidden files and hidden folders are left out, and a summary is printed at the end
- `/skill new <skill-name> "<intent>"`: compile a skill from this chat (see below)
- `/deck new <name> "<intent>"`: generate an HTML slide deck from the wiki
- `/critique <path>`: run the HTML critic over an existing deck
- `/save [name]`: export the transcript to `wiki/explorations/`
- `/clear`: start a fresh session (the current one stays on disk)
- `/lint`: run knowledge base lint
- `/exit`: exit (Ctrl-D also works)

Ctrl-C stops an answer. The chat keeps the question and the part of the answer you have seen, and marks it as stopped.

</details>

<a id="skill-factory"></a>

### (ii) 🛠 Skill Factory — *drop in a book; out comes a digital expert.*

`openkb skill new` distills a portable [agent skill](https://docs.claude.com/en/docs/build-with-claude/skills) from your wiki that Claude Code, Codex, and Gemini can install and load natively. Drop in a book's worth of papers; out comes a specialist other agents can call on. → A real generated skill, plus install / share / `eval` / rollback, is walked through in **[`examples/skills/`](examples/skills/)**.

<details>
<summary><i>More skill commands:</i></summary>
<br>

| Command                                                                                                                        | Output                                                 |
| ------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------ |
| <code>openkb&nbsp;skill&nbsp;validate&nbsp;[name]</code>                                                                       | Validate compiled skills (auto-runs after `skill new`) |
| <code>openkb&nbsp;skill&nbsp;eval&nbsp;&lt;name&gt;</code>                                                                     | Check the skill triggers on the right prompts          |
| <code>openkb&nbsp;skill&nbsp;history&nbsp;&lt;name&gt;</code> / <code>openkb&nbsp;skill&nbsp;rollback&nbsp;&lt;name&gt;</code> | Version history + rollback for skills                  |

</details>

<a id="configuration"></a>

# 🔧 Configuration

### Settings

OpenKB settings are stored in `.openkb/config.yaml`. `openkb init` writes only the values you choose; for the rest the global defaults in `~/.config/openkb/global.yaml` apply, then the built-in ones shown here:

```yaml
model: gpt-5.4                   # LLM model (any LiteLLM-supported provider)
language: en                     # Wiki output language (ISO 639-1 code)
pageindex_threshold: 20          # PDF pages threshold for PageIndex
auto_delete_added_files: false   # Raw/ inbox hygiene: delete consumed files under raw/ after a fully successful add (real YAML bool only)
```

**Several languages:** `languages: [en, ru]` lets readers choose the language of each page. The wiki itself stays in one language; a page is translated when somebody opens it in another one. More in [Reading in several languages](examples/configuration/README.md#reading-in-several-languages).

**Local models:** set `context_length` (for example `65536`) to the length your model server was started with. A document that does not fit is refused when you add it, with a message that says why, instead of being cut by the server. OpenKB CE does not pass the number to the server, so keep the two in step yourself: [how to set it on Ollama, llama.cpp and LM Studio](examples/configuration/README.md#context-length-of-a-local-model).

The full settings reference — `entity_types`, OAuth providers (`chatgpt/*`, `github_copilot/*`), and LiteLLM tuning (timeouts for slow local runtimes like Ollama / LM Studio, `drop_params`, GitHub Copilot headers, install notes) — is in **[`examples/configuration/`](examples/configuration/)**.

### PageIndex Setup

Long-document retrieval is a [known challenge](https://x.com/karpathy/status/2039823314982744522) for LLMs. [PageIndex](https://github.com/VectifyAI/PageIndex) solves this with vectorless, reasoning-based retrieval, by building a hierarchical tree index that lets LLMs reason over the index for context-aware retrieval.

PageIndex runs locally by default using the [open-source version](https://github.com/VectifyAI/PageIndex), with no external dependencies required.

***Cloud Support*** *(Optional)*:

For large or complex PDFs, [PageIndex Cloud](https://docs.pageindex.ai/) can be used to access additional capabilities, including:

- OCR support for scanned PDFs (via hosted VLM models)
- Faster structure generation
- Scalable indexing for large documents

Set `PAGEINDEX_API_KEY` to enable cloud features. For the command line, put it into the `.env` of the knowledge base, into `~/.config/openkb/.env` or into the environment:

```
PAGEINDEX_API_KEY=your_pageindex_api_key
```

`openkb-api` and the web interface do not index with a key from the `.env` of a knowledge base: long PDFs are then indexed locally. They use such a key only to delete copies in the cloud. Set it in the environment of the server, or in the `.env` of the folder the server starts in. It then holds for every knowledge base of that server.

→ **Example:** local vs. cloud indexing, and importing a cloud-indexed doc — [`examples/pageindex-cloud/`](examples/pageindex-cloud/).

### AGENTS.md

The `wiki/AGENTS.md` file defines wiki structure and conventions. It's the LLM's instruction manual for maintaining the wiki. Customize it to change how your wiki is organized.

The LLM reads `AGENTS.md` from disk at runtime, so your edits take effect immediately.

# 🔌 Integrations

### Using with Obsidian

The wiki is a directory of Markdown files with `[[wikilinks]]`. Obsidian renders it natively.

1. Open `wiki/` as an Obsidian vault
2. Browse summaries, concepts, and explorations
3. Use graph view to see knowledge connections
4. Use Obsidian Web Clipper to add web articles to `raw/`

### Read the wiki from Claude Desktop, Cursor and others (MCP)

`openkb mcp` lets another AI program search and read a knowledge base while you talk to it. It only reads, opens no network port and calls no model itself.

```bash
openkb --kb-dir ~/my-kb mcp --show-config   # prints the entry for the settings of your program
claude mcp add my-kb -- openkb --kb-dir ~/my-kb mcp   # Claude Code
```

The pages it reads go to the model of that program. More in [`examples/commands/`](examples/commands/README.md#mcp--let-another-ai-program-read-the-wiki).

### Using with Claude Code / Codex / Gemini CLI

OpenKB ships a `SKILL.md` so any agent can read your compiled wiki. No extra runtime, no MCP setup, just install the skill once.

<details>
<summary><i>Claude Code:</i></summary>
<br>

```
/plugin marketplace add mike-011/OpenKB
/plugin install openkb@vectify
```

</details>

<details>
<summary><i>OpenAI Codex CLI:</i></summary>
<br>

*(no marketplace command yet; manual symlink)*

```bash
git clone https://github.com/mike-011/OpenKB.git ~/openkb-src
mkdir -p ~/.agents/skills
ln -s ~/openkb-src/skills/openkb ~/.agents/skills/openkb
```

</details>

<details>
<summary><i>Gemini CLI:</i></summary>
<br>

```bash
gemini skills install https://github.com/mike-011/OpenKB.git --path skills/openkb --consent
```

</details>

The skill is read-only. It won't run `openkb add`, `remove`, or `lint --fix` without you asking. See [`skills/openkb/SKILL.md`](skills/openkb/SKILL.md) for the full instruction set.

# REST API

OpenKB ships a FastAPI service for HTTP clients. Install with `pip install -e ".[web]"`, then start with `python -m openkb.api`. The interactive API reference is at [`/docs`](http://127.0.0.1:7566/docs) (importable into Postman).

See the [full REST API reference](examples/rest-api/README.md#rest-api) for endpoints, auth, and SSE streaming.

# 🧭 Learn More

### Compared to Karpathy's Approach

|                   | Karpathy's workflow         | OpenKB                                            |
| ----------------- | --------------------------- | ------------------------------------------------- |
| Short documents   | LLM reads directly          | markitdown → LLM reads                            |
| Long documents    | Context limits, context rot | PageIndex tree index                              |
| Input sources     | Web clipper → .md           | PDF, Word, PPT, Excel, HTML, text, CSV, .md, URLs |
| Wiki compilation  | LLM agent                   | LLM agent (same)                                  |
| Entity extraction | Manual                      | Automatic (people, orgs, places, products)        |
| Q&A               | Query over wiki             | Wiki + PageIndex retrieval                        |
| Output            | Wiki only                   | Wiki + Skill Factory + agent CLI integration      |

### The Stack

- [PageIndex](https://github.com/VectifyAI/PageIndex) — Vectorless, reasoning-based document indexing and retrieval
- [markitdown](https://github.com/microsoft/markitdown) — Universal file-to-markdown conversion
- [OpenAI Agents SDK](https://github.com/openai/openai-agents-python) — Agent framework (supports non-OpenAI models via LiteLLM)
- [LiteLLM](https://github.com/BerriAI/litellm) — Multi-provider LLM gateway
- [Click](https://click.palletsprojects.com/) — CLI framework
- [watchdog](https://github.com/gorakhargosh/watchdog) — Filesystem monitoring

### Roadmap

- [ ] Extend long document handling to non-PDF formats
- [ ] Scale to large document collections with nested folder support
- [ ] Hierarchical concept (topic) indexing for massive knowledge bases
- [ ] Database-backed storage engine
- [x] Web UI for browsing and managing wikis (Knowledge Workbench, served at `/`)

### Contributing

Contributions are welcome! Start with [CONTRIBUTING.md](CONTRIBUTING.md) — branch model, hard rules and change discipline. Open a [ticket](https://github.com/mike-011/OpenKB/issues) for bugs and feature requests; for larger changes, open an issue first to discuss the approach. Vulnerability reports go per [SECURITY.md](SECURITY.md).

### License

Apache 2.0. See [LICENSE](LICENSE).

### 🌐 Open-Source Ecosystem

Other [open-source projects](https://docs.pageindex.ai/open-source) from the PageIndex ecosystem:

- [PageIndex](https://github.com/VectifyAI/PageIndex): Vectorless, reasoning-based RAG framework for long documents
- [ChatIndex](https://github.com/VectifyAI/ChatIndex): Tree indexing and retrieval for long conversational histories and memory
- [ConDB](https://github.com/VectifyAI/ConDB): A KV-cache native context database for tree-based retrieval at scale
- [PageIndex MCP](https://github.com/VectifyAI/pageindex-mcp): MCP server for PageIndex

### Support Us

If you find OpenKB useful, please give us a star 🌟 — and check out [**PageIndex**](https://github.com/VectifyAI/PageIndex) too!  

<div>

[![Twitter](https://img.shields.io/badge/Twitter-000000?style=for-the-badge&logo=x&logoColor=white)](https://x.com/PageIndexAI)&ensp;
[![LinkedIn](https://img.shields.io/badge/LinkedIn-0077B5?style=for-the-badge&logo=linkedin&logoColor=white)](https://www.linkedin.com/company/vectify-ai/)&ensp;
[![Contact Us](https://img.shields.io/badge/Contact_Us-3B82F6?style=for-the-badge&logo=envelope&logoColor=white)](https://ii2abc2jejf.typeform.com/to/tK3AXl8T)

</div>

## Build versioning (#81)

Three fields, surfaced on every interface:

- **version** — the upstream SemVer release (`MAJOR.MINOR.PATCH`, hatch-vcs
  from git tags; upstream mechanism, untouched).
- **build** — the build number stamp `YYYYMMDD-HHMM-NNN` — UTC build date-time
  + per-day build counter on the build host (`000` = first build of the day).
- **channel** — the `stable` | `dev` marker. `dev` by default (all local
  builds are dev builds); a release build stamps `stable` explicitly
  (`--channel stable` / `OPENKB_BUILD_CHANNEL`).
- **train** — the composite display line: `v1.0.0 · 20261123-1745-000 · stable`.

Surfaces:

- **REST API**: `GET /api/v1/version` returns `{version, build, channel, train}`;
  `GET /api/v1/meta` carries `version`, `build`, `channel`.
- **GUI** (Settings → About): `v1.0.0 · 20261123-1745-000 · stable`.
- **TUI** (chat REPL header, `openkb` diagnostics): same train line.

Build stamp resolution: `OPENKB_BUILD_STAMP` env → baked `openkb/_build_stamp`
file → `dev` fallback. CI and release builds stamp automatically — the
workflows run `scripts/stamp_build.py` before every distribution build
(release builds with `--channel stable`) and hatch `artifacts` ships the
baked files inside the sdist/wheel, so an installed wheel reports its real
build identity. To stamp a local build by hand:

```bash
python scripts/stamp_build.py   # writes openkb/_build_stamp, prints the stamp
```
