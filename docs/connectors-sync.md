# Connector sync semantics

What one `openkb source sync [name]` run — or `POST /api/v1/connectors/sync` —
does to a bound location (an S3 prefix, a Google Drive folder or a OneDrive
path). This is the contract behind the `added / skipped / updated / failed /
removed` counters.

## Per binding, in order

1. **List the remote**, recursively, through the provider backend. A listing
   that still fails after the transient-retry budget fails only this
   binding's report row: nothing is downloaded, compiled or removed, and the
   previously recorded state is preserved. A server that does not answer is
   given up after 10 seconds for a connection and 30 seconds for an answer,
   nine times in all. A redirect is not followed and fails the row.
   An S3 answer that is not a complete listing fails the row the same way:
   a page without `IsTruncated` (an HTML maintenance page or an empty body
   from a proxy) or with `IsTruncated` true and no continuation token (a
   server without ListObjectsV2), or one that contradicts itself (a token
   although `IsTruncated` is not true, or a `KeyCount` that differs from the
   number of keys). Such an answer never counts as an empty or short bucket,
   so it cannot remove documents. Not covered: a wrong answer that looks
   complete, for example `IsTruncated` written as `True` with neither a token
   nor a `KeyCount`, or another S3 document type with `IsTruncated` false.
   Google Drive and OneDrive follow the same rule: an answer that is no list of
   files, or a link to a next page that cannot be used, fails the row. For every
   provider a listing that comes back to a page it had, or goes on for more than
   10,000 pages, fails too. When a server says how long to wait (`Retry-After`),
   sync waits up to 60 seconds and tries again; a longer wait fails the row and
   names the time. All waits of one source together take 5 minutes at most.
2. **Compile what changed.** For every object with a supported extension:
   - *unchanged* — the provider version matches the one recorded by the last
     completed sync **and** the document is still in the registry — is
     counted `skipped` and is **not downloaded**;
   - otherwise the object is downloaded to a temp dir and compiled through
     the regular `add` pipeline: `added` for a new document, `updated` when
     the registry already had that identity, `skipped` when `add` dedups
     (identical content already in the KB). When that content belongs to another
     object or file, this one is downloaded again at the next sync, because the
     other one can lose it;
   - an object that is empty, or has no text (a scan), is counted `skipped`
     and listed as not processed. It gets no registry entry. It is listed at
     every sync, but downloaded again only when its version changes;
   - a failed or *partial* compile is counted `failed` and is retried on the
     next sync — it is recorded without a version, so a remote deletion before
     that still removes its document;
   - when the model server refuses the connection, the sync of this source stops: the
     row says how many objects were not tried and names the server. They are fetched again
     with the next sync, and deletions wait for it too, because an object that was not tried can
     be a deleted one under a new name (#1091);
   - objects with unsupported extensions are counted `skipped`. A file that
     exists only in Google Drive (a Google Doc, Sheet or Form) is also listed as
     not processed, with the reason `online_only`;
   - a document that does not fit `context_length` is counted `skipped` and
     listed as not processed, with its size and the limit. Its version is not
     pinned, so the next sync tries it again; an older version that is
     already in the knowledge base stays;
   - a file over 512 MiB is counted `failed`, for every provider.
3. **Propagate deletions.** An identity that the last completed sync
   recorded and the listing no longer shows is removed through the regular
   remove pipeline (summary and source files, concept/entity page pruning,
   index entry, registry row, PageIndex cleanup, lint sweep) and counted
   `removed`. A failed removal is counted `failed` and retried next sync.
   Only identities that a sync has recorded are removed. Each one is recorded
   before its document is added, so the document of a sync that was stopped
   halfway goes too when its object is deleted before the next one.

## Change detection (version tokens)

Each listing carries a provider change token per object: the S3 `ETag`
(quotes stripped; a multipart object's `<hash>-<parts>` form, which AWS and
Cloudflare R2 both report, is just as stable), the Google Drive `modifiedTime`, the OneDrive `eTag`.
Sync records them in `<kb>/.openkb/connector-state.json` under the binding's
`versions` map (identity → token). A completed sync writes the tokens. Before a new or
changed object is compiled, it is recorded with an empty token, so a sync that is stopped
halfway leaves the object to the next one. An
object whose token is empty/unknown is always downloaded and compiled.

The recorded state counts for one place. After the prefix, region or endpoint was changed by
hand in `config.yaml`, the next sync loads all files once and removes nothing: the documents
of the old place stay, and what was deleted there meanwhile is not noticed.

## Identity rules

| Provider | Identity | Consequence |
|---|---|---|
| S3 | `s3://<bucket>/<key>` | A rename is a different key: delete + add. The endpoint (Cloudflare R2, MinIO, ...) is not part of the identity, so existing pages keep matching; two same-named buckets on different endpoints would collide, see below. |
| Google Drive | `gdrive://<folder_id>/<file_id>` | The provider file id: same-named files in one folder stay distinct, and a rename keeps its identity. |
| OneDrive | `onedrive://<path>` | Microsoft Graph addresses files by path and a folder cannot hold two items with one name. |

### Objects with the same content

Two objects with the same content are one document with two names; the second is
not compiled. When one of them is deleted, only its name goes. So a rename in an
S3 bucket costs no model call: the new key becomes a name, then the old one goes. A
file that moves to another folder and keeps its name keeps its document and its pages
too; only the place in the registry changes.

Objects can exchange their texts, for example `a.md` and `b.md`, or more of them in a
circle. The sync then downloads them a second time and compiles each one again, so every
document gets the text that its object has now. When the sync is stopped or the model
does not answer, the old documents stay, and the next sync goes on. This does not work
between two sources, nor when a further object has one of these texts: then both
documents keep their old text. To solve that, remove both with `openkb remove`; the next
sync adds them again.

### Two buckets of the same name

Two S3 bindings of one knowledge base collide when they have the same bucket
name, different endpoints and overlapping prefixes (one prefix is the start of
the other): one page name would stand for two objects.

- `openkb source add s3` and `POST /api/v1/connectors` refuse the second
  binding, and nothing is saved. Use a knowledge base for each.
- Where two such bindings are saved already, neither is synced. Both rows
  fail with the names of the two; nothing is downloaded or removed, and the
  recorded versions stay. Remove one with `openkb source remove`; its
  documents stay in the wiki, and the other binding syncs again without a
  new download of unchanged files.
- A page that both had written keeps the text of the one that synced last. To
  get the text of the remaining binding, run its `openkb source add` command
  again: this clears its recorded versions, so the next sync downloads and
  compiles all of its files. It removes nothing.

## Failure isolation

Every binding produces its own report row and never takes another one down:
provider errors — including a `TransientError` from a token or sign-in
endpoint — fail that provider's row while the other providers still run.
`--non-interactive` turns any need for browser sign-in into a provider
failure instead of opening a browser.

An entry under `connectors` in `.openkb/config.yaml` that cannot be used (an
invalid endpoint, an unknown provider) gets a failed row with the reason, so
the exit code is 1, and `openkb source list` shows it. Correct it by hand, add
it again under the same name, or remove it. The Workbench can remove every such entry, also
one whose name is damaged or missing: `GET /api/v1/connectors` gives it an `entry_id`, and
`POST /api/v1/connectors/remove` takes that instead of `name`.

A provider error keeps its own fixed text in the report. Any other error
(a failed compile, a file the server could not read) is logged in full, and
the report row, the saved status and the REST answer get a fixed reason
such as `Sync of notes.pdf failed: see server logs` — never a server path
or a raw library message.

## Access tokens

An access token is not assumed to last a whole run. On HTTP 401 the backend
renews it from the stored refresh token (a rotated refresh token is saved),
rebuilds its client and retries the request once. Without a refresh path the
401 fails just the object it interrupted. S3 uses static key pairs and does
not apply this.

## Busy knowledge base

When the ingest lock is held (a concurrent `openkb add` or sync), the sync
**finishes its work and keeps the report**; only the status-row write is
lost, and the report `error` says so. Because the status row also carries the
version map, the next sync re-checks those objects instead of skipping them.

Over the REST API, syncs of one knowledge base run one after another, beside
its other changes: a download holds up neither them nor other requests. Adding
and removing a source wait in line with the other changes of the knowledge
base and answer 409 when it stays busy.

## Model settings

Over the REST API, a sync uses the key, address, headers, timeout and
`context_length` of its own knowledge base for this sync only, as an upload
does. Other knowledge bases of the server are not affected. The `litellm:`
settings that LiteLLM keeps for the whole process are not applied there. The
command `openkb source sync` serves one knowledge base and applies all of them.

## Counters

| Counter | Meaning |
|---|---|
| `added` | New documents compiled. |
| `updated` | Existing identities recompiled after a change. |
| `skipped` | Not recompiled: unchanged remote version, `add` dedup, unsupported extension, nothing to compile (empty, no text), or over `context_length`. |
| `failed` | Download/compile/remove failures; retried next sync. |
| `removed` | Documents deleted because the remote object is gone. |

The counters are exposed by `openkb source sync`, `GET /api/v1/connectors`
and `POST /api/v1/connectors/sync`. The files that were not processed are
printed by `openkb source sync` and returned by `POST /api/v1/connectors/sync`
as `not_processed`: `{name, reason_code, message}`, where `reason_code` is
`empty`, `no_text`, `online_only` or `document_too_long` (then with the numbers in
`reason_details`). Files that were added but should be checked are returned as
`warnings`: `{name, warning_code, message}`, with the codes of `POST /api/v1/add`
and, for `cloud_pages_missing`, the pages in `warning_details`. Covered by `tests/test_connectors.py`,
`tests/test_gdrive.py`, `tests/test_onedrive.py`, `tests/test_empty_files.py` and
`tests/test_add_warnings.py`.
