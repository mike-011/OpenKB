# Indexing of long PDFs: cost and result

How much it costs to index a long PDF with PageIndex, and what tree of
sections comes out. This is not the model suite of `benchmarks/`: it measures
one step of `openkb add`, the one in `openkb/indexer.py`, and compares
versions of PageIndex and its modes on the same documents. Use it as the
baseline when PageIndex is upgraded again or when the choice of the mode
changes.

Raw data: [`results.json`](results.json). Ticket: #590 (decision), #627
(upgrade).

## Run of 26 December 2026: PageIndex 0.3.0.dev3 against 0.8.13

- What ran: `index_long_document` of OpenKB CE, once per row. 0.3.0.dev3 on
  `dev` at `013756e`, 0.8.13 on the branch of pull request #630.
- Model: `ollama_chat/gemma4:31b` on Ollama cloud, `concurrency: 8`.
- Counted at LiteLLM: every call, the refused ones too, and the tokens of the
  answered ones.
- Documents: the PDFs of the test bucket. Two are long enough for PageIndex in
  real use; the four short ones are extra data points.

### Long documents

| Document | PageIndex, mode | Time | Model calls | Tokens in / out | Sections (top level) |
| --- | --- | --- | --- | --- | --- |
| Book, 758 pages, English, embedded table of contents (285 entries) | 0.3.0.dev3 | 300 s | 888 | 1,345 k / 117 k | 286 (39) |
| | 0.8.13, flash | 203 s | 449 | 778 k / 63 k | 427 (25) |
| Rules of a sport, 27 pages, Ukrainian, no table of contents | 0.3.0.dev3 | 67 s | 159 | 189 k / 18 k | 45 (16) |
| | 0.8.13, flash | 15 s | 31 | 41 k / 5 k | 29 (9) |
| | 0.8.13, standard | 93 s | 250 (92 refused and repeated) | 195 k / 17 k | 45 (16) |

The trees, read by hand:

- **Book.** 0.8.13 flash takes the embedded table of contents: 25 chapters
  named as in the book, four levels deep. 0.3.0.dev3 gives "Preface" twice and
  lifts every "Exercises" to the top level.
- **27 pages.** Flash loses chapter III, puts chapter IX and six appendices
  under chapter VIII, and gives groups of sections invented English titles in
  a Ukrainian document. No page text is lost; the navigation is wrong. The
  standard mode gives the same tree as 0.3.0.dev3.

### Short documents

| Pages | 0.3.0.dev3 | 0.8.13, standard | 0.8.13, flash |
| --- | --- | --- | --- |
| 5 | 23 sections, 76 calls, 28 s | 17 sections, 103 calls, 79 s | 3 sections, 5 calls, 4 s |
| 4 | 27 sections, 87 calls, 27 s | 16 sections, 104 calls, 53 s | 4 sections, 5 calls, 4 s |
| 2 | 17 sections, 55 calls, 22 s | 1 section, 42 calls, 42 s | 1 section, 3 calls, 4 s |
| 4 | 26 sections, 84 calls, 28 s | 1 section, 88 calls, 50 s | 4 sections, 6 calls, 4 s |

### What was decided from it

- A PDF with an embedded table of contents (three entries or more) starts
  with flash, any other with standard. The other mode is the fallback.
- The standard mode of 0.8.13 has no limit on parallel calls; `concurrency`
  reaches only flash. Ollama cloud refused up to a third of the calls
  ("too many concurrent requests"). PageIndex repeats them, so the document is
  indexed, but slower than with 0.3.0.dev3, which kept to the limit. Part of
  the refusals came from running several rows at once on one key.

### Limits

- One model, one run per row. The standard mode is not stable: the same
  4-page PDF gave 9 sections in one run and 16 in another.
- Two long documents. No scanned PDF, no two-column paper, no PDF with a wrong
  embedded table of contents.
- The summaries were not rated, only counted.
- No Russian document: the bucket has none. Add one before the next run.
- Money was not measured: the model runs on a subscription.

## How to repeat

1. Take a cheap and fast model (see "Runs with a real model" in
   `CONTRIBUTING.md`).
2. Make a throwaway knowledge base: a folder with `.openkb/config.yaml`
   (`model`, `concurrency`), `wiki/` and `raw/`.
3. Wrap `litellm.completion` and `litellm.acompletion` to count calls,
   failures and `usage`, call `openkb.indexer.index_long_document(pdf, kb)`,
   and time it.
4. From the returned tree take: number of sections, top-level sections, depth,
   sections with a summary, first and last page. Read the top-level titles by
   hand against the document.
5. Run the variants one after the other, not at once: they share the limit of
   parallel calls of the key.
6. Add a section "Run of <date>" above this one and the rows to
   `results.json`.
