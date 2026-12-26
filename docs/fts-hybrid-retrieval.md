# FTS5 hybrid retrieval (keyword pre-filter)

Ported from runmanfm-bit/OpenKB (`feat/fts-hybrid-retrieval`, upstream PR #273).
Behavior is pinned down by `tests/test_fts.py`.

## What it does

A SQLite FTS5 index over the wiki (`.openkb/fts.db`) acts as a retrieval
pre-filter for `query`/`chat`: instead of walking the whole table of
contents with LLM reads, a `search` tool call cuts irrelevant files at the
DB level in milliseconds (BM25 ranking, CJK-aware bigram query building in
`openkb/fts.py`), which lowers latency and token spend — notably for
flash-tier cloud models. The agent's tool set is now
`search, read_file, read_files, list_directory, get_page_content, get_image`.

## Query semantics

- Query terms are split on punctuation and quoted into FTS5 phrases before
  `MATCH`: `AND`/`OR`/`NOT` are literal words (never operators — pasted text
  cannot break the expression), and punctuated terms (`gpt-4`, `v0.5.1`,
  `foo.py`) match as adjacency phrases.
- A word of six letters or more is searched without its last two letters, so
  other endings are found too (`serwerów` finds `serwera`). Names with digits or underscores stay whole.
  Measured on 461 labelled Ukrainian questions over 41 documents: the right
  document is first for 86 % instead of 75 %, the right page is among the first
  five for 69 % instead of 61 %.
- Every page is indexed in full — no truncation — so matching and snippets
  work at any depth into a page.
- One word written in two ways is one word for the search. This holds for the
  Russian letters IO (U+0451) and IE (U+0435), for every kind of apostrophe
  inside a Cyrillic word (and for none), for stress marks, for soft hyphens and
  for letters that a PDF stores apart from their marks. The special Ukrainian
  letters (U+0454, U+0456, U+0457, U+0491) stay letters of their own.
- A punctuated term that ends in a word of four letters or more also finds
  longer forms of that word, and from six letters on other endings:
  `VPN-servers` finds `VPN-server`.
- Measured for these two rules on 461 labelled Ukrainian questions over 41
  documents, before and after: the right document is first for 344 and 347
  questions, the right page is first for 178 and 179, the right page is among
  the first five for 280 and 284.
- Chinese characters are found next to Latin letters and Japanese kana.
  Thai and Hindi words are not found reliably yet.

## CLI

- `openkb fts rebuild` — rebuild the index from scratch (reports files,
  rows, elapsed time).
- `openkb fts search <query> [--limit 8]` — BM25 keyword lookup with
  snippets; meant for debugging and quick manual lookup.

The index is created/refreshed automatically on demand (`ensure_index`);
`rebuild_index` forces a full resync.
An index that another version of the code has built is thrown away and built
again on the next search; the number `_INDEX_VERSION` in `openkb/fts.py` is
stored in the database for that.

## Rollback

Revert the squash commit for this change; the `fts.db` file is inert
without the code and can be deleted at any time.
