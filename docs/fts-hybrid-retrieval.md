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
- A Russian or Ukrainian word also finds its other case forms, short words
  too: `kliucha` finds `kliuch`. The search takes the ending off, puts every
  ending of a small list in its place and looks for these forms as whole words,
  so `kliucha` does not find `kliuchytsia`. The Ukrainian change of the last
  vowel is covered (`dim`, `domu`). These pages come after the pages that match
  without this rule. The index does not change for this rule.
  Not found: words that lose a vowel (`den`, `dnia`), words with fewer than
  three letters before the ending (`diia`, `dii`), and other forms of a short
  word after a hyphen. A different word that looks like a form can be found too.
- A search for several words fills the list up to its limit: first the pages
  that have all the words, then the pages that have all of them in any case form,
  then the pages that have some of them: as written first, then in any case form.
- A query of more than 40 words is cut down to the 40 words that are on the
  fewest pages; a word with a hyphen counts as several there. A word that is on
  no page as written is counted with its other case forms. Every hit then has
  the number of the other words in `words_left_out` (else it is 0), and the text
  for the agent and for `openkb fts search` says it too. Only the first 3000
  different words are looked at.
- Chinese characters are found next to Latin letters and Japanese kana.
- Thai is written without spaces, so it is indexed like Chinese: overlapping
  pairs, here of letters with their marks. A word inside a sentence is found. A
  longer run of Thai in a query, such as a whole question, is one phrase: it
  finds only pages that have the same text.
- Vowel signs and other marks of Devanagari, Bengali, Tamil, the other scripts
  of India, Sinhala and Thai are parts of a word, so a Hindi word does not match
  its letters without the signs. A zero-width joiner inside such a word is
  ignored. Lao, Khmer, Burmese and Japanese kana are not handled this way.
- An index made before this is built again on the next search, once.

## Measured: short words in another case (#702)

Two sets. **Labelled**: 461 Ukrainian questions over 41 documents (UNLP 2026),
the full question as the query; the numbers are right document first, right page
first, right page in the first five. **Short words**: 107 searches for one word
of up to five letters (52 Russian, 55 Ukrainian); the wiki holds the word only
in another form, next to 12 to 14 other words of the set and about 20 words with
the same beginning. "Exact first" counts the searches where a page with the exact
form comes before a page that has another form twice.

| Way | Labelled | Short: found in five | Short: first | Exact first |
| --- | --- | --- | --- | --- |
| Before | 400 / 211 / 320 | 16 | 5 | 91 |
| One letter off words of five letters | 400 / 211 / 318 | 60 | 23 | 47 |
| One letter off, whole word, same rank | 396 / 207 / 317 | 28 | 16 | 79 |
| One letter off, whole word, ranked below | 400 / 211 / 320 | 28 | 16 | 91 |
| List of endings, same rank | 311 / 173 / 281 | 85 | 76 | 22 |
| List of endings, ranked below, no partial matches after them | 400 / 211 / 318 | 85 | 66 | 91 |
| List of endings, ranked below | 400 / 211 / 320 | 85 | 66 | 91 |
| The same with the Ukrainian vowel change | 400 / 211 / 320 | 99 | 78 | 91 |
| **In the code: the same, endings taken off the whole word** | 400 / 212 / 320 | 99 | 78 | 91 |

The last row differs from the one above for long words only. There the endings
were taken off the word after its last two letters were cut. The new rule adds
about 1 to 5 ms to a search of the 41 documents.

Long forms of short words (`kliuchamy` for a page with `kliuch`), 22 searches:
the right page is first for 7 before and for 19 after.

The labelled questions cut down to keywords, before and after (the same three
numbers): words of five letters or more 400 / 212 / 306 and 400 / 212 / 308; the
three longest words 366 / 165 / 236 and 366 / 165 / 237; the two longest words
319 / 120 / 188 and 318 / 120 / 189.

## Measured: filling the list with partial matches (#722)

Before, one page with all the words hid every page with only some of them. The
same 461 labelled questions, the same three numbers, before and after:

| Query | Before | After | Pages shown of 5 |
| --- | --- | --- | --- |
| Full question | 400 / 212 / 320 | 400 / 212 / 325 | 4.78, then 5.00 |
| Words of five letters or more | 400 / 212 / 308 | 400 / 212 / 321 | 4.17, then 4.98 |
| Three longest words | 366 / 165 / 237 | 366 / 165 / 260 | 3.66, then 5.00 |
| Two longest words | 318 / 120 / 189 | 318 / 120 / 202 | 3.67, then 4.94 |

The numbers for short words above stay the same, because one word has no partial
match.

## Measured: very long queries (#722)

The time of one search over the 41 documents, before and after the limit:

| Query | Before | After |
| --- | --- | --- |
| 100 words | 0.35 s | 0.10 s |
| 1000 words | 7.1 s | 0.14 s |
| 3000 words | 27 s | 0.13 s |
| 3000 words joined with hyphens | 17 s | 0.09 s |
| 200,000 words (1.4 MB) | not run | 0.26 s |

Which words to keep was measured with three sets of long queries:

- **A**: all questions about one document in one text, 28 queries of 67 to 210
  words; the number is right document first.
- **B**: half of the words of the right page, 130 queries of 81 to 245 words.
- **C**: a labelled question inside 90 words of a general letter, 461 queries.

For B and C the numbers are right document first, right page first, right page in
the first five.

| Words kept | A | B | C |
| --- | --- | --- | --- |
| All, no limit | 28 | 130 / 130 / 130 | 101 / 38 / 94 |
| First 40 | 27 | 129 / 129 / 130 | 114 / 54 / 113 |
| Longest 40 | 25 | 130 / 130 / 130 | 116 / 38 / 100 |
| Rarest 24 | 27 | 130 / 130 / 130 | 159 / 53 / 119 |
| Rarest 32 | 27 | 130 / 130 / 130 | 164 / 59 / 136 |
| **Rarest 40, in the code** | 28 | 130 / 130 / 130 | 175 / 65 / 138 |
| Rarest 48 | 28 | 130 / 130 / 130 | 157 / 66 / 130 |
| Rarest 64 | 28 | 130 / 130 / 130 | 144 / 58 / 122 |

The longest labelled question has 21 words, so the limit does not touch the
tables above. The letter for C was written for this measurement.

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

## Pages that change or go

A sync that deletes or replaces rows ends with the FTS5 `optimize` command, so
the old words leave the bytes of `fts.db`: after a document is added again, after
a recompile, after a page is deleted. These also sync the index at once (#794),
so it does not hold the old page as a row until the next search. So does the
edit of a page. A sync that fails never fails the operation: a warning is logged
and the next search syncs again. Without `fts.db` nothing is built.

Added to one operation (a page delete or edit, one compile), on a loaded 4-core
machine: 0.02 to 0.05 s at 300 pages, 0.15 to 0.6 s at 3,000, 0.5 to 0.7 s at
10,000.

Cost of one sync with one changed page, without / with `optimize`: 0.01 / 0.02 s
at 300 pages (3 MB), 0.08 / 0.16 s at 3,000 pages (25 MB), 0.33 / 0.55 s at
10,000 pages (79 MB). A sync with nothing changed costs as before. FTS5's own
`secure-delete` option is cheaper, but needs SQLite 3.42 to write the index and
to read it.

## Removed documents

`openkb remove` takes the pages out of the index at once and leaves none of their
text in the bytes of `fts.db`: it syncs the index, runs the FTS5 `optimize`
command (a delete alone only marks the words) and `VACUUM`, which also clears
what earlier versions left in free space. Every writing
connection has `secure_delete` on. The index has no write-ahead log. For a long
PDF, `pageindex.db` is vacuumed the same way and its write-ahead log is emptied.
Cost of the index part, with pages of 400 words: about 0.5 s for 3,000 pages
(24 MB) and 2 s for 10,000 pages (78 MB).

A knowledge base that had documents removed by an earlier version may still hold
their text. The next `remove` clears it; deleting `.openkb/fts.db` does too, the
index is built again on the next search.

## Leftovers of a killed add

The next command that takes the KB lock for writing rolls a killed `openkb add`
back and removes what it left: folders in `.openkb/staging` (#607, also the ones
of PageIndex 0.8), and the copies in `.openkb/files` that belong to no document.
It also removes the upload folders (`staging/upload-*`, and `staging/unsupported-*`
for files of a type that cannot be added) that no running request owns (#794,
#836): a request holds a lock on `<folder>.lock` while it uses one, and the
operating system frees it when the server is killed. A lock file without a folder,
left by a server killed just before it made the folder, is removed as well. So are the
files `.openkb-write-*.tmp` of a killed write in the knowledge base, `wiki/`, `raw/`,
`output/`, `.openkb/`, `.openkb/journal/` and `~/.config/openkb/`, once they are older
than a minute (#1085, #1163).

## Rollback

Revert the squash commit for this change; the `fts.db` file is inert
without the code and can be deleted at any time.
