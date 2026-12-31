"""FTS5 hybrid retrieval for OpenKB: a fast BM25-ranked keyword pre-filter
over the whole wiki, complementing the query agent's navigation loop.

The query agent's default strategy (read index.md -> summaries -> concepts ->
sources) is thorough but costs several LLM turns before any content is seen.
This module gives it a millisecond keyword index to jump straight to
candidate pages; the agent still verifies by reading the actual pages.

Design notes:

- Storage: ``{kb_dir}/.openkb/fts.db`` (SQLite FTS5, ``bm25()`` ranking).
- CJK: FTS5's unicode61 tokenizer treats a run of CJK ideographs as ONE
  token, so "川普政府" would only match as a whole. We transform CJK runs
  into overlapping bigrams ("川普 普政 政府") before indexing and apply the
  same transform to query terms (classic CJK bigram trick, no external
  segmenter dependency).
- Thai has no spaces either: the same bigrams, made of letters with their marks.
- Vowel signs of the scripts of India, Sinhala and Thai are parts of a word.
- Spelling: the index and the query go through the same ``_normalize``, so one
  word written in two ways (е/ё, the kinds of apostrophe) is one term. The page
  text for the snippet is stored as it was written.
- Case endings: pages that have a Russian or Ukrainian word in another form
  come after the pages that match the query as before. The forms are put into
  the query, so the index does not change.
- Long queries: of more than ``_MAX_WORDS`` words only the rarest are searched,
  and every hit says how many were left out (``words_left_out``).
- Query terms are split on punctuation and quoted into FTS5 phrases, so
  AND/OR/NOT stay literal words and pasted punctuation can never break the
  MATCH expression ("gpt-4" matches as the phrase "gpt 4").
- Long docs (``sources/*.json`` page arrays) are indexed one row per page,
  so a hit tells the agent exactly which ``pages=`` to pass to
  ``get_page_content``.
- Full text: each row carries the whole page — no truncation — so matching
  and snippets work at any depth into a page.
- Freshness: incremental update keyed on (mtime, size) per file, checked on
  every search; a missing db triggers a full build. ``openkb fts rebuild``
  forces a rebuild.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from pathlib import Path

from openkb.schema import pages_inside

# CJK Unified Ideographs (+ ext A, compat). Runs of these get bigram-ised.
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff〇]+")

# Thai is written without spaces too. Its unit is a letter with its marks.
_THAI = "\u0e01-\u0e3a\u0e40-\u0e4e"
_NGRAM_RE = re.compile(f"{_CJK_RE.pattern}|[{_THAI}]+")
_UNIT_RE = re.compile(r".[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e]*", re.DOTALL)
_THAI_RE = re.compile(f"[{_THAI}]")

# The vowel signs and other marks of the scripts of India, of Sinhala and of Thai.
# FTS5 and ``\w`` cut a word at them, so both are told that they are letters (#701).
_MARKS = "".join(
    c for c in map(chr, range(0x0900, 0x0E80)) if unicodedata.category(c) in ("Mn", "Mc")
)
# A joiner inside a word of these scripts only changes how it looks.
_JOINER_RE = re.compile("[\u200c\u200d](?<=[\u0900-\u0dff].)")

# Punctuation runs split query tokens (FTS5 syntax chars, quotes, parens...).
_PUNCT_RE = re.compile(rf"[^\w一-鿿豈-﫿{_MARKS}]+")

# The characters used as an apostrophe inside Ukrainian words. FTS5 takes the
# letter-like one as a part of the word and cuts the word at the others.
_APOSTROPHES = "'\u2019\u2018\u02bc`\u00b4"
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_APOSTROPHE_RE = re.compile(
    rf"(?<={_CYRILLIC_RE.pattern})[{_APOSTROPHES}](?={_CYRILLIC_RE.pattern})"
)
_SOFT_HYPHEN = "\u00ad"
_STRESS_MARKS = "\u0300\u0301"
_STRESS_RE = re.compile(rf"(?<={_CYRILLIC_RE.pattern})[{_STRESS_MARKS}]")

# Case endings of Russian and Ukrainian words, the longest first.
_ENDINGS = (
    *("ами", "ями", "ові", "еві", "єві"),
    *("ой", "ей", "ою", "ею", "єю", "ом", "ем", "єм", "ам", "ям", "ах", "ях"),
    *("ов", "ев", "ів", "їв", "ью"),
    *("а", "я", "у", "ю", "е", "є", "и", "ы", "і", "ї", "о", "ь", "й"),
)
# The last vowel of a stem that ends in a consonant: Ukrainian "дім", "дому".
_LAST_VOWEL_RE = re.compile(r"([оеі])(?=[^аеиоуыэюяєії]$)")

# Increase it when the text that goes into the index changes: an index with
# another number is thrown away and built again on the next search.
_INDEX_VERSION = 2

# A longer query is cut down to its rarest words, measured in #722.
_MAX_WORDS = 40
# So many different words of it are looked up to find the rarest ones.
_MAX_WORDS_LOOKED_UP = 3000

_INDEX_DIRS = ("summaries", "concepts", "entities", "sources", "explorations")
_KIND = {
    "summaries": "summary",
    "concepts": "concept",
    "entities": "entity",
    "sources": "source",
    "explorations": "exploration",
}
_FRONTMATTER_RE = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)


def fts_db_path(kb_dir: Path) -> Path:
    return kb_dir / ".openkb" / "fts.db"


def _runs(text: str) -> re.Pattern:
    """The pattern for the runs to cut into bigrams, the quick one without Thai."""
    return _NGRAM_RE if _THAI_RE.search(text) else _CJK_RE


def _bigramize(text: str, *, to_end: bool = False) -> str:
    """Replace each CJK and Thai run with space-joined overlapping bigrams.

    With *to_end* a Thai run also gets its last letter alone, so that a search
    for one letter with its marks finds it at the end of a run too.
    """

    def repl(m: re.Match) -> str:
        units = _UNIT_RE.findall(m.group(0))
        if len(units) == 1:
            return units[0]
        grams = [units[i] + units[i + 1] for i in range(len(units) - 1)]
        if to_end and _THAI_RE.match(units[-1]):
            grams.append(units[-1])
        return " ".join(grams)

    return _runs(text).sub(repl, text)


def _clean(text: str) -> str:
    """Join letters with their marks (PDF text often has them apart), drop soft hyphens."""
    return unicodedata.normalize("NFC", text).replace(_SOFT_HYPHEN, "")


def _normalize(text: str) -> str:
    """Write a word in one way, for the index and for the query alike."""
    text = _STRESS_RE.sub("", _clean(text)).replace("ё", "е").replace("Ё", "Е")
    text = _JOINER_RE.sub("", text)
    return _APOSTROPHE_RE.sub("", text)


def _without_ending(word: str) -> str:
    """Cut two letters off a long word, so that other forms of it match."""
    return word[:-2] if len(word) >= 6 and word.isalpha() else word


def _other_forms(word: str) -> list[str]:
    """Return the forms that a Russian or Ukrainian word may have in other cases."""
    if not all(_CYRILLIC_RE.match(c) for c in word):
        return []
    word = word.lower()
    # Three letters have to stay, less is not enough to tell words apart.
    stem = next((word[: -len(e)] for e in _ENDINGS if word[3:].endswith(e)), word)
    stems = [stem]
    if vowel := _LAST_VOWEL_RE.search(stem):
        others = "і" if vowel[1] in "ое" else "ое"
        stems += [_LAST_VOWEL_RE.sub(other, stem) for other in others]
    return [s + ending for s in stems for ending in ("", *_ENDINGS)]


def _find_spelling(word: str, raw: str) -> str | None:
    """Return how *raw* spells a normalized Cyrillic *word*, None if it is not there."""
    letters = ("[её]" if c in "еЕ" else re.escape(c) for c in word)
    found = re.search(f"[{_APOSTROPHES}{_STRESS_MARKS}]?".join(letters), raw, re.IGNORECASE)
    return found.group(0) if found else None


def _as_written(term: str, raw: str) -> str:
    """Return how *raw* spells the normalized *term*, for the snippet."""
    # No real word has 100 letters, and the patterns below get slow with them.
    if not _CYRILLIC_RE.search(term) or len(term) > 100:
        return term
    found = _find_spelling(term, raw) or _find_spelling(_without_ending(term), raw)
    if not found and (forms := "|".join(_other_forms(term))):
        form = re.search(rf"\b(?:{forms})\b", _normalize(raw), re.IGNORECASE)
        found = _find_spelling(form.group(0), raw) if form else None
    return found or term


def _drop_old_index(con: sqlite3.Connection) -> None:
    """Drop the tables of an index that another version of the code has built."""
    if con.execute("PRAGMA user_version").fetchone()[0] == _INDEX_VERSION:
        return
    con.execute("BEGIN IMMEDIATE")
    # Asked again under the lock: another search may have done it by now.
    if con.execute("PRAGMA user_version").fetchone()[0] != _INDEX_VERSION:
        con.execute("DROP TABLE IF EXISTS fts")
        con.execute("DROP TABLE IF EXISTS files")
        con.execute(f"PRAGMA user_version = {_INDEX_VERSION}")
    con.commit()


def _connect(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(db_path))
    # What is deleted or replaced is overwritten, not left in the file (#780).
    con.execute("PRAGMA secure_delete=ON")
    _drop_old_index(con)
    con.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5("
        "content, raw UNINDEXED, kind UNINDEXED, path UNINDEXED, page UNINDEXED,"
        f" tokenize=\"unicode61 tokenchars '{_MARKS}'\")"
    )
    con.execute("CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime REAL, size INTEGER)")
    return con


def _iter_targets(wiki_root: Path):
    """Yield (rel_path, kind, page, text) for every indexable unit."""
    for sub in _INDEX_DIRS:
        d = wiki_root / sub
        if not d.is_dir():
            continue
        for f in pages_inside(d, wiki_root):
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            # Drop YAML frontmatter: wikilink lists there drown real mentions
            # in snippets and pollute ranking.
            text = _FRONTMATTER_RE.sub("", text)
            yield (f"{sub}/{f.name}", _KIND[sub], None, text)
    src = wiki_root / "sources"
    if src.is_dir():
        for j in pages_inside(src, wiki_root, "*.json"):
            try:
                data = json.loads(j.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, list):
                continue
            for entry in data:
                if isinstance(entry, dict) and "page" in entry:
                    yield (
                        f"sources/{j.name}",
                        "page",
                        entry["page"],
                        str(entry.get("content", "")),
                    )


def _row_for(rel: str, kind: str, page, text: str):
    # Spaces around Chinese and Thai text: the query is cut there too ("ETA公司").
    text_of_index = _normalize(text)
    content = _bigramize(_runs(text_of_index).sub(r" \g<0> ", text_of_index), to_end=True)
    return (content, _clean(text), kind, rel, page)


def _sync(con: sqlite3.Connection, wiki_root: Path) -> tuple[int, int]:
    """Incremental update: returns (files_seen, rows_written)."""
    seen: dict[str, list] = {}
    files_seen = 0
    rows_written = 0

    # Group rows by file so each file is replaced atomically-ish.
    for rel, kind, page, text in _iter_targets(wiki_root):
        seen.setdefault(rel, []).append((rel, kind, page, text))

    # Lock before reading what is known: a second search that builds the index at
    # the same moment would otherwise add the same rows again.
    con.execute("BEGIN IMMEDIATE")
    cur = con.execute("SELECT path, mtime, size FROM files")
    known = {p: (m, s) for p, m, s in cur.fetchall()}

    wiki_files = {rel: (wiki_root / rel) for rel in seen}
    stale = [p for p in known if p not in seen]
    changed: dict[str, tuple[float, int]] = {}

    for rel in seen:
        f = wiki_files[rel]
        try:
            st = f.stat()
        except OSError:
            continue
        files_seen += 1
        if known.get(rel) != (st.st_mtime, st.st_size):
            changed[rel] = (st.st_mtime, st.st_size)

    # ``path`` has no index in an FTS5 table: each DELETE reads all of it. So
    # remove every old row in one pass, and nothing at all on a first build.
    outdated = stale + [rel for rel in changed if rel in known]
    if outdated:
        con.execute(
            "DELETE FROM fts WHERE path IN (SELECT value FROM json_each(?))",
            (json.dumps(outdated),),
        )
    con.executemany("DELETE FROM files WHERE path = ?", [(rel,) for rel in stale])

    for rel, (mtime, size) in changed.items():
        rows = seen[rel]
        con.executemany(
            "INSERT INTO fts (content, raw, kind, path, page) VALUES (?,?,?,?,?)",
            [_row_for(rel, kind, page, text) for rel, kind, page, text in rows],
        )
        con.execute(
            "INSERT OR REPLACE INTO files (path, mtime, size) VALUES (?,?,?)",
            (rel, mtime, size),
        )
        rows_written += len(rows)

    # A delete only marks the words in FTS5: their bytes go when it merges (#790).
    if outdated:
        con.execute("INSERT INTO fts(fts) VALUES('optimize')")
    con.commit()
    return files_seen, rows_written


def ensure_index(kb_dir: Path) -> Path:
    """Build the index if missing, else incrementally refresh it."""
    wiki_root = kb_dir / "wiki"
    db_path = fts_db_path(kb_dir)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = _connect(db_path)
    try:
        _sync(con, wiki_root)
    finally:
        con.close()
    return db_path


def rebuild_index(kb_dir: Path) -> tuple[int, int]:
    """Drop and rebuild the index. Returns (files_seen, rows_written)."""
    wiki_root = kb_dir / "wiki"
    db_path = fts_db_path(kb_dir)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = _connect(db_path)
    try:
        con.execute("DROP TABLE IF EXISTS fts")
        con.execute("DROP TABLE IF EXISTS files")
        con.commit()
        con.close()
        con = _connect(db_path)
        stats = _sync(con, wiki_root)
    finally:
        con.close()
    return stats


def _word_start(word: str) -> str:
    """Return the part of *word* to search for: long words without the ending.

    Many languages change the end of a word, so "администратора" has to find
    "администратор". Two letters less gave the best results on 461 Ukrainian
    questions (#505); preferring the exact form made them worse. Short words and
    names with digits or underscores are kept whole.
    """
    return word[:-2] if len(word) >= 6 and word.isalpha() else word


def _fts_expr(query: str, *, other_forms: bool = False) -> tuple[str, str, list[str]]:
    """Build (AND_expr, OR_expr, raw_terms) from a free-text query.

    With *other_forms* a Russian or Ukrainian word also matches its other forms.
    """
    clauses_and: list[str] = []
    clauses_or: list[str] = []
    raw_terms: list[str] = []
    for tok in _normalize(query).split():
        # Split on punctuation (quotes, parens, stars, dots...): pasted
        # punctuation can never break the MATCH expression, and punctuated
        # terms ("gpt-4", "foo.py") survive as adjacency phrases instead of
        # being glued into unmatchable "gpt4" / "foopy".
        pieces = [p for p in _PUNCT_RE.split(tok) if p]
        raw_terms.extend(pieces)
        subs: list[tuple[str, str]] = []
        for piece in pieces:
            pos = 0
            for m in _NGRAM_RE.finditer(piece):
                if m.start() > pos:
                    subs.append(("latin", piece[pos : m.start()]))
                subs.append(("ngram", m.group(0)))
                pos = m.end()
            if pos < len(piece):
                subs.append(("latin", piece[pos:]))
        # A run that something follows ends there, as in the index.
        parts = [
            _bigramize(s, to_end=i < len(subs)) if kind == "ngram" else s
            for i, (kind, s) in enumerate(subs, 1)
        ]
        n_ngram = sum(kind == "ngram" for kind, _ in subs)

        if not parts:
            continue
        # One Thai letter with its marks at the end: the bigrams that begin with it.
        single = _THAI_RE.match(parts[-1]) and len(_UNIT_RE.findall(parts[-1])) == 1
        one_letter = "*" if single else ""
        if len(parts) == 1:
            # Quoting keeps FTS5 keywords (AND/OR/NOT) as literal words.
            expr = f'"{parts[0]}"' if n_ngram else f'"{_word_start(parts[0])}"*'
            expr += one_letter
            if other_forms and (forms := _other_forms(parts[0])):
                # Whole words only: "ключа" finds "ключ", but not "ключица".
                expr = f"({expr} OR " + " OR ".join(f'"{form}"' for form in forms) + ")"
        else:
            # Mixed or punctuated token (e.g. "ETA公司", "gpt-4", "v0.5.1"):
            # adjacency phrase, no prefix star.
            expr = '"' + " ".join(parts) + '"' + one_letter
            if not n_ngram and len(parts[-1]) >= 4 and parts[-1].isalpha():
                # Ends in a word ("VPN-сервера"): find its other forms too.
                expr = '"' + " ".join([*parts[:-1], _without_ending(parts[-1])]) + '"*'
        clauses_and.append(expr)
        clauses_or.append(expr)
    return " AND ".join(clauses_and), " OR ".join(clauses_or), raw_terms


def _snippet(raw: str, terms: list[str], width: int = 90) -> str:
    """Return the text around the longest term that occurs in *raw*."""
    flat = re.sub(r"\s+", " ", raw)
    low = flat.lower()
    for term in sorted(terms, key=len, reverse=True):
        i = low.find(_word_start(term).lower())
        if i >= 0:
            break
    else:
        return flat[: width * 2] + ("…" if len(flat) > width * 2 else "")
    start = max(0, i - width)
    end = min(len(flat), i + width)
    return ("…" if start > 0 else "") + flat[start:end] + ("…" if end < len(flat) else "")


def _match(con: sqlite3.Connection, expr: str, limit: int) -> list[tuple]:
    """Return the best rows for one MATCH expression."""
    return con.execute(
        "SELECT rowid, kind, path, page, raw, bm25(fts) FROM fts"
        " WHERE fts MATCH ? ORDER BY bm25(fts) LIMIT ?",
        (expr, limit),
    ).fetchall()


def _count_pages(con: sqlite3.Connection, expr: str) -> int:
    """Return the number of rows that one MATCH expression finds."""
    return con.execute("SELECT count(*) FROM fts WHERE fts MATCH ?", (expr,)).fetchone()[0]


def _shorten(con: sqlite3.Connection, query: str) -> tuple[str, int]:
    """Keep the rarest words of a very long query, so that its time has a limit.

    Returns the query to search for and the number of different words left out.
    """
    words = [word for word in _PUNCT_RE.split(_normalize(query).lower()) if word]
    if len(words) <= _MAX_WORDS:
        return query, 0
    words = list(dict.fromkeys(words))
    pages = {}
    for word in words[:_MAX_WORDS_LOOKED_UP]:
        expr = _fts_expr(word)[0]
        pages[word] = _count_pages(con, expr)
        # On no page as written: it may still be found in another case.
        if not pages[word] and (forms := _fts_expr(word, other_forms=True)[0]) != expr:
            pages[word] = _count_pages(con, forms)
    # A word that is on no page cannot find one: it goes last.
    kept = sorted(pages, key=lambda word: pages[word] or float("inf"))[:_MAX_WORDS]
    return " ".join(kept), len(words) - len(kept)


def search(kb_dir: Path, query: str, limit: int = 8) -> list[dict]:
    """BM25-ranked keyword search.

    Returns [{kind, path, page, snippet, score, words_left_out}]. The last one is
    the number of words of a very long query that were not searched for, else 0.
    """
    db_path = ensure_index(kb_dir)
    con = sqlite3.connect(str(db_path))
    try:
        query, words_left_out = _shorten(con, query)
        and_expr, or_expr, terms = _fts_expr(query)
        if not and_expr:
            return []
        forms_and, forms_or, _ = _fts_expr(query, other_forms=True)
        rows = _match(con, and_expr, limit)
        # Then pages that have all the words in any form, then pages with some of them,
        # as written first. With one word two of these are the same: run it once.
        for expr in dict.fromkeys((forms_and, or_expr, forms_or)):
            if len(rows) < limit and expr != and_expr:
                found = {row[0] for row in rows}
                rows += [row for row in _match(con, expr, limit) if row[0] not in found]
    finally:
        con.close()
    return [
        {
            "kind": k,
            "path": p,
            "page": pg,
            "snippet": _snippet(raw or "", [_as_written(t, raw or "") for t in terms]),
            "score": round(score, 3),
            "words_left_out": words_left_out,
        }
        for _, k, p, pg, raw, score in rows[:limit]
    ]


_NEXT = (
    "Next: read_file() the .md hits; for 'page' hits call get_page_content(doc_name, pages) "
    "with doc_name = path minus 'sources/' and '.json'."
)


def format_hits(hits: list[dict], next_step: str = _NEXT) -> str:
    """Render hits as the text of a `search` tool; ``next_step`` names the tools to go on with."""
    if not hits:
        return (
            "No full-text hits. Fall back to navigation: read index.md, "
            "then summaries/concepts/entities."
        )
    lines = []
    for i, h in enumerate(hits, 1):
        loc = h["path"] + (f" (page {h['page']})" if h["page"] is not None else "")
        lines.append(f"[{i}] {h['kind']} | {loc}\n    {h['snippet']}")
    if left_out := hits[0]["words_left_out"]:
        lines.append(
            f"\nThe query was too long: only its {_MAX_WORDS} rarest words were searched,"
            f" {left_out} other words were left out. Search again with fewer words if"
            " something is missing."
        )
    lines.append(f"\n{next_step}")
    return "\n".join(lines)
