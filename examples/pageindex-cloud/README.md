# PageIndex Cloud workflows

OpenKB scales to long documents with [PageIndex](https://github.com/VectifyAI/PageIndex)'s
tree-based, vectorless retrieval. This guide covers the three ways long documents
flow through OpenKB: **local** indexing, **cloud** OCR/indexing, and **importing**
a document already indexed in PageIndex Cloud.

> **Try it with** [`../docs/deepseek-r1.pdf`](../docs/deepseek-r1.pdf) (~22 pages,
> just over the threshold → long-doc path) or
> [`../docs/Bishop-Pattern-Recognition-and-Machine-Learning-2006.pdf`](../docs/Bishop-Pattern-Recognition-and-Machine-Learning-2006.pdf)
> (700+ pages → exercises cloud OCR + page windowing).

---

## Short vs. long: the threshold

When you `openkb add` a PDF, its page count decides the path:

| Page count | Path | Engine |
| --- | --- | --- |
| `< pageindex_threshold` (default 20) | short-doc | markitdown → LLM reads full text |
| `≥ pageindex_threshold` | long-doc | PageIndex tree index |

For the long-doc path, whether it runs **locally** or in the **cloud** depends only
on one environment variable:

| `PAGEINDEX_API_KEY` | Long-doc engine |
| --- | --- |
| unset | local (pymupdf text + image extraction) |
| set | PageIndex Cloud OCR (markdown + figures) |

With the key set there is no switch to local indexing. If the upload or the
indexing in the cloud fails, `openkb add` does not add this file. It gives the
reason, deletes the upload from PageIndex Cloud and ends with exit code 1. When
you add a folder, only the failed file is left out: the other files are still
added, and the exit code is 1 too. Only the page text has a fallback: when the cloud
returns no pages, they are read from the PDF on this machine.

```bash
# Local long-doc indexing — no PageIndex key; it calls the model of the knowledge
# base, so it needs the key and the network of that model, unless the model is local
openkb add ../docs/Bishop-Pattern-Recognition-and-Machine-Learning-2006.pdf

# Cloud OCR for the same long PDF — just set the key first
export PAGEINDEX_API_KEY="pi-..."
openkb add ../docs/Bishop-Pattern-Recognition-and-Machine-Learning-2006.pdf
```

The command line also reads the key from `<kb>/.env` and `~/.config/openkb/.env`.
The API server and the web interface do not: there the key must be in the
environment of the server, or in the `.env` of the folder it starts in, and it
holds for every knowledge base of that server. Without it, long PDFs are
indexed locally.

Either way the result is the same wiki artifacts (`wiki/sources/<doc>.json` +
`wiki/summaries/<doc>.md` + concept/entity pages) and the document shows up as
type `pageindex` in `openkb list`.

### Updating a document that was indexed in the cloud

When you add a changed version of the file, OpenKB CE uploads it as a new cloud
document. After the update has succeeded, the cloud document of the old version
is deleted, also when the new version is short and needs no index. When the add
fails, the new upload is deleted and the old document stays.

If a cloud document cannot be deleted (no connection, or `PAGEINDEX_API_KEY` is
no longer set), the add still succeeds. One warning names its id, so that you can
delete it by hand. Documents you imported by id are never deleted.

### Removing it

`openkb remove` also deletes the cloud document that `openkb add` uploaded; the
preview (`--dry-run`) shows it as `CLOUD`. `openkb delete-kb` lists the uploaded
documents before it asks, and deletes them after the knowledge base is gone.
The web interface does the same: the delete dialog names the documents (count
and ids) before it asks.

A cloud document that cannot be deleted is named with its id, in the output of
the command or in a message of the web interface that stays until you close it.
The REST API returns these ids as `cloud_failed` (`/api/v1/kb/delete`,
`/api/v1/remove` and each file of `/api/v1/add`).
`GET /api/v1/kb/cloud-documents?kb=<name>` lists the documents that deleting a
knowledge base would delete.

Use a separate PageIndex account or key for documents that you also manage by
hand: if the cloud answers an upload with a document it already has, OpenKB CE
treats that document as its own upload.

---

## Importing an already-indexed cloud document

If a document is **already indexed in PageIndex Cloud**, you don't need the local
PDF at all — import it by `doc_id`:

```bash
export PAGEINDEX_API_KEY="pi-..."
openkb add --from-pageindex-cloud <DOC_ID>
```

This fetches the document tree (structure + description) and OCR'd page content
from the cloud, then compiles concepts and entities locally — exactly like a local
long PDF, but with no file on disk. It is registered with type `pageindex_cloud`.

What it does **not** do:

- It never modifies the cloud corpus — import is read-only.
- It's **idempotent** — re-importing the same `doc_id` is skipped.
- `openkb remove` on an imported doc cleans only your **local** wiki artifacts;
  the document in PageIndex Cloud is left untouched.

> **Long documents:** the PageIndex client refuses a request for more than 10,000
> pages at once. OpenKB CE asks for 10,000 pages at a time until it has the last one,
> for an import and for `openkb add` with a key, so the length of a document does not
> matter. If the cloud has no text for some pages, the other pages are used and a
> warning names the missing ones.

### Finding a `doc_id`

List what's in your cloud library with the PageIndex client:

```python
import os
from pageindex import PageIndexClient

client = PageIndexClient(api_key=os.environ["PAGEINDEX_API_KEY"])

# The newest documents first; `limit` can be up to 10000.
for doc in client.list_documents(limit=1000)["documents"]:
    print(doc["id"], "—", doc["name"])
```

```text
pi-cmn3k8...  — attention-is-all-you-need.pdf
pi-x7f0aa...  — deepseek-r1.pdf
```

Then:

```bash
openkb add --from-pageindex-cloud pi-cmn3k8...
```

---

## An import, end to end

```bash
$ export PAGEINDEX_API_KEY="pi-..."
$ openkb add --from-pageindex-cloud pi-cmn3k8...
Importing from PageIndex Cloud: pi-cmn3k8...
  Fetching structure + OCR pages...
  Compiling concepts and entities...
  [OK] attention-is-all-you-need imported from PageIndex Cloud.

$ openkb add --from-pageindex-cloud pi-cmn3k8...
  [SKIP] Already imported from PageIndex Cloud: pi-cmn3k8...
```

The registry entry it writes (`.openkb/hashes.json`) — note there's no `raw_path`,
because there's no local file:

```json
{
  "name": "attention-is-all-you-need.pdf",
  "doc_name": "attention-is-all-you-need-abc12345",
  "type": "pageindex_cloud",
  "path": "pageindex-cloud:pi-cmn3k8...",
  "source_path": "wiki/sources/attention-is-all-you-need-abc12345.json",
  "doc_id": "pi-cmn3k8..."
}
```

After import, the imported doc behaves like any other document — `query`, `chat`,
`recompile`, `visualize`, and `skill new` all see it.
