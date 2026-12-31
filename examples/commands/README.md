# Command reference

The everyday loop. Every command resolves the active KB the same way (see
[`configuration/`](../configuration/#4-where-is-the-kb)), so you can run them from
anywhere once a KB is initialized.

> **Real artifact in this folder:** [`sample-wiki/`](sample-wiki/) is a complete
> wiki compiled by `openkb add` from one paper —
> [1 summary](sample-wiki/summaries/attention-is-all-you-need.md),
> [3 concepts](sample-wiki/concepts/), [9 entities](sample-wiki/entities/), and a
> saved [`query --save`](sample-wiki/explorations/) answer. Notice how every page
> is stitched together with `[[wikilinks]]` — that cross-linking *is* the
> knowledge graph you see in [`visualize/`](../visualize/).

| Command | Purpose | Key flags |
| --- | --- | --- |
| `add <path\|dir\|URL>` | Ingest documents | `--from-pageindex-cloud`, `--overwrite-raw` |
| `query <question>` | One-off question | `--save` |
| `remove <id>` | Delete a document | `--keep-raw`, `--keep-empty`, `--dry-run`, `--yes` |
| `recompile [doc]` | Re-run the compile pipeline | `--all`, `--dry-run`, `--yes`, `--refresh-schema` |
| `lint` | Check wiki integrity | `--fix` |
| `list` | Show indexed docs & pages | – |
| `status` | KB stats + root path | – |
| `watch` | Auto-ingest files dropped in `raw/` | – |
| `feedback [msg]` | File a prefilled GitHub issue | `--type` |

---

## `add` — ingest documents

```bash
openkb add ../docs/attention-is-all-you-need.pdf   # a single file
openkb add ~/papers/                               # a directory (recursive)
openkb add https://arxiv.org/pdf/2509.11420        # a URL
openkb add --from-pageindex-cloud <DOC_ID>         # an already-indexed cloud doc
```

- **Hidden files** and files in hidden folders (the name starts with a dot) are
  skipped when you add a folder, as in `openkb watch`; `openkb -v add <folder>`
  lists them. A hidden file that you name directly is added.
- **Supported formats:** `.pdf .md .markdown .docx .pptx .xlsx .xls .html .htm
  .txt .csv .sh .bat .cmd` (plus URLs). When an `.xls` file cannot be read as an old
  Excel file, a warning gives the reason and MarkItDown tries to read it instead. If
  that fails too, save the file as `.xlsx` in Excel or LibreOffice and add that one.
  In both `.xls` and `.xlsx`, OpenKB CE keeps error cells such as `#DIV/0!` and writes
  durations as hours, minutes and seconds, for example `30:00:00`.
- **Links with a login** (`https://user:password@host/…`) are refused. Download
  the file yourself and add it by its path. In the message for a path that does
  not exist, a login is shown as `***`.
- **URLs** are sniffed by content type: PDFs are downloaded and indexed; HTML is
  run through a main-content extractor (trafilatura) and ingested as Markdown.
- **Only public addresses:** a link to this computer or to the local network is
  refused, also when a public server redirects there. To add such a link on
  purpose, set `OPENKB_ALLOW_PRIVATE_URLS=1`, for example
  `OPENKB_ALLOW_PRIVATE_URLS=1 openkb add http://192.168.0.17/paper.pdf`.
  Behind a proxy, the name is checked on this computer; the proxy makes the
  connection. A host in an unusual spelling (`0x7f.1`, `2130706433`) is refused
  there. A name that only the proxy can resolve cannot be checked: it is refused
  when it has no dot or a local ending such as `.local` or `.internal`, and any
  other name goes to the proxy. Block private addresses in the proxy itself if
  its network has such names.
- **Long vs. short PDFs** are split by `pageindex_threshold` — see
  [`pageindex-cloud/`](../pageindex-cloud/).
- **Files without text** are skipped, and this is not a failure: an empty file, or
  a PDF that is only pictures of pages (a scan). After a folder add, the empty
  files are listed under the summary. Run text recognition (OCR) on a scan first.
- **A password in a link typed in `openkb chat` or `openkb query`** is cut out
  before the line is written to the chat history, the saved session, `/save`
  transcripts, answers saved with `--save`, and `wiki/log.md`.
- **Idempotent:** a document is registered by content hash only after it compiles
  successfully, so re-adding the same file is skipped and a failed add can be
  retried.
- **Exact copies:** a file with the content of a known document becomes a further
  name of it, like a hard link. Nothing is converted or compiled again, and
  `raw/` gets a copy of its own. `openkb list` shows the further names under the
  document. When you change one of the files and add it again, it becomes a
  document of its own; the others keep the old content.
- **Edited by hand:** `raw/` holds a copy of every document. When you add a
  changed document again and its copy was edited since the last add, the update
  stops, names the file and changes nothing. Move the file out of `raw/` to keep
  your edit, or replace it with `openkb add --overwrite-raw <file>`. `watch`, the
  chat, uploads and cloud sources stop in the same way.
- **Too long for the model:** with `context_length` set, a document that does not
  fit is skipped before any model call. The message names its size and the limit;
  after a folder, all such files are listed under the summary. See
  [`configuration/`](../configuration/README.md#context-length-of-a-local-model).
- **Exit code:** `0` when every file was added or skipped; `1` when any file
  failed or was left partial (`Failed:` in the batch summary) — and when a URL
  could not be fetched.

Compiling [`../docs/attention-is-all-you-need.pdf`](../docs/attention-is-all-you-need.pdf)
is what produced [`sample-wiki/`](sample-wiki/) in this folder.

---

## `query` — ask a one-off question

```bash
openkb query "What are the main contributions of this paper?"
openkb query "Compare the two training objectives" --save
openkb query "How does this KB work?" | less
```

- `--save` writes the answer to `wiki/explorations/<slug>.md` with a `query:`
  frontmatter field, so good answers become part of the wiki.
- Output streams in a terminal and switches to a plain final answer when piped or
  redirected, so it's safe in scripts. The answer is plain Markdown either way.

> **See it:** a real `--save` result is in
> [`sample-wiki/explorations/`](sample-wiki/explorations/).

---

## `remove` — delete a document

Identify a doc by filename, its slug, or a unique substring:

```bash
openkb remove attention-is-all-you-need.pdf     # exact filename
openkb remove attention                         # unique substring
openkb remove attention --dry-run               # preview, change nothing
openkb remove attention --keep-empty            # keep concept & entity pages it solely sourced
openkb remove attention --keep-raw --yes        # leave raw/ file, no prompt
```

A document can have several names (exact copies, see `add`). A file name removes
only that name and its file in `raw/`; the document goes with its last name. The
slug or the hash of the document removes it with all names.

`remove` deletes the summary, sources, and extracted images; drops the doc from
every concept/entity page's `sources:` (deleting pages whose **only** source was
this doc, unless `--keep-empty`); prunes `index.md` and the hash registry; and
runs a scoped `lint --fix` to clean any dangling `[[wikilinks]]`. For long local
PDFs it also clears the PageIndex state, and deletes the document that `add`
uploaded to PageIndex Cloud. A file in `raw/` that you edited since the last `add`
stays, and the plan says so: delete it yourself, or `add` it as a new document
(`openkb watch` does that at its next start). Use `--dry-run` first when unsure.

A removal is all or nothing: when a step fails, the files are put back, and the
message says why. If `remove` was killed, the next command puts them back. The
backup needs about 1 MB of free space. On a full disk `remove` says so and works
without a backup; if it fails then, run it again to finish. A file in `raw/` that
is a link, or is in a linked folder, is deleted last, after everything else worked.

`remove` stops, as `add` does, when `index.md` or a folder of `wiki/` is a link to
a place outside of the knowledge base. `log.md` may be such a link. When
`raw/` is one, `add` takes only files that are in that folder already: it puts no
copy there, and `remove` leaves these files where they are and names them in its plan.
Move or delete them yourself, or the next `add raw/` or `openkb watch` adds them again.

---

## `recompile` — regenerate wiki pages

Re-runs the compile step against already-ingested content (no re-conversion, no
re-indexing):

```bash
openkb recompile attention                      # one document
openkb recompile --all --dry-run                # preview the full set
openkb recompile --all --yes                    # rebuild everything
openkb recompile --all --refresh-schema         # also refresh wiki/AGENTS.md
```

> ⚠️ Recompiling **overwrites** generated summaries and concept pages — any manual
> edits to those are lost. `--refresh-schema` backs up the old `AGENTS.md` to
> `AGENTS.md.bak` before replacing it.

---

## `lint` — check (and fix) wiki integrity

```bash
openkb lint            # report only
openkb lint --fix      # repair broken wikilinks first, then report
```

Checks broken `[[wikilinks]]`, orphaned pages, raw files with no wiki entry,
`index.md` drift, and invalid frontmatter, plus an LLM-driven knowledge pass.
Reports are written to `wiki/reports/lint_<timestamp>.md`. `--fix` fuzzy-matches
broken links or strips them to plain text when there's no match. A short link such
as `[[attention]]` becomes `[[concepts/attention]]` when one page has this name; when
several pages have it, the link stays as it is. Files in `sources/` and `reports/`
count only when no wiki page has the name, so the name of a document means its page in
`summaries/`. The same rule applies when a page is saved in the editor, by
`query --save`, by `/save` in a chat and by the compiler.

---

## `list` & `status`

```bash
openkb status
```

```text
Knowledge base: /Users/you/my-kb

Knowledge Base Status:
  Directory            Files
  -------------------- ----------
  sources              1
  summaries            1
  concepts             3
  entities             9
  reports              0
  raw                  1

  Total indexed: 1 document(s)
  Last compile:  2026-06-25 14:30:22
```

`openkb list` prints the document table (name · type · pages — long PDFs and cloud
imports both show as `pageindex`) followed by the compiled summaries, concepts,
entities, and reports. (The counts above match [`sample-wiki/`](sample-wiki/).)

---

## `watch` — drop-in ingestion

```bash
openkb watch
# in another terminal:  cp new-paper.pdf raw/   → auto-compiles
```

Watches `raw/` and runs `add` on each new supported file until you press Ctrl-C.

When very many files change at once, the system can drop file events. `openkb watch`
then says so and looks through `raw/` again for files that were not added. A file whose
add failed before is tried again then, as at the next start.

---

## `mcp` — let another AI program read the wiki

```bash
openkb --kb-dir ~/my-kb mcp --show-config
```

prints an entry like this one. Put it into the settings of your program, for example
`claude_desktop_config.json` of Claude Desktop or `~/.cursor/mcp.json` of Cursor, and start the
program again. If the file has a block `mcpServers` already, add only the inner entry to it.
Claude Desktop opens the file with **Settings → Developer → Edit Config**.

```json
{
  "mcpServers": {
    "openkb-my-kb": {
      "command": "/home/me/.local/bin/openkb",
      "args": ["--kb-dir", "/home/me/my-kb", "mcp"]
    }
  }
}
```

The program starts `openkb mcp` itself when it needs it; you do not run it by hand. It gets five
tools: `search`, `list_pages`, `read_page`, `read_document_pages` (long PDFs) and `view_picture`.
All of them only read the folder `wiki/`. Nothing listens on the network.

**Where your data goes:** the pages that are read become a part of the talk with that program,
so they go to its model provider, not to the one in `config.yaml`. Use one entry for each
knowledge base you want to share, and leave out the others.

## `feedback` — report an issue

```bash
openkb feedback "add support for EPUB" --type feature
openkb feedback                      # interactive
```

Opens a **prefilled** issue in the [OpenKB CE tracker](https://github.com/mike-011/OpenKB/issues)
(title, body, non-sensitive diagnostics like OpenKB CE/Python version and
platform) in your browser — you file it with your own account. OpenKB CE started
from [VectifyAI/OpenKB](https://github.com/VectifyAI/OpenKB), with thanks to its
authors; send reports about OpenKB CE here, not there. `--type` is one of `bug`, `feature`, `question`, `other`, and is written in front
of the title. Safe in
non-interactive shells (it won't hang on the type prompt).
