"""Unit tests for openkb.fts (FTS5 hybrid retrieval pre-filter).

All offline: builds tiny temporary wikis and exercises the index directly,
no LLM involved.
"""

import json
import sqlite3

import pytest

import pytest

from openkb.fts import (
    _bigramize,
    _fts_expr,
    ensure_index,
    format_hits,
    fts_db_path,
    rebuild_index,
    search,
)


def _make_kb(tmp_path):
    kb_dir = tmp_path / "kb"
    for sub in ("summaries", "concepts", "entities", "sources"):
        (kb_dir / "wiki" / sub).mkdir(parents=True, exist_ok=True)
    return kb_dir


class TestBigramize:
    def test_cjk_run_becomes_overlapping_bigrams(self):
        assert _bigramize("川普政府") == "川普 普政 政府"

    def test_single_cjk_char_kept(self):
        assert _bigramize("中") == "中"

    def test_latin_untouched(self):
        assert _bigramize("DeepSeek v3") == "DeepSeek v3"

    def test_mixed_transforms_cjk_run_in_place(self):
        assert _bigramize("ETA公司") == "ETA公司"


class TestFtsExpr:
    def test_cjk_terms_become_phrases(self):
        and_expr, or_expr, terms = _fts_expr("川普 政府")
        assert '"川普"' in and_expr and '"政府"' in and_expr
        assert " AND " in and_expr and " OR " in or_expr
        assert terms == ["川普", "政府"]

    def test_latin_gets_prefix_star(self):
        # Terms are quoted so keyword tokens stay literal words (#200).
        and_expr, _, _ = _fts_expr("transformer")
        assert and_expr == '"transform"*'

    def test_mixed_token_is_adjacency_phrase(self):
        and_expr, _, _ = _fts_expr("ETA公司")
        assert and_expr == '"ETA 公司"'

    def test_special_chars_stripped(self):
        and_expr, _, _ = _fts_expr('"豁免"(2025)')
        assert and_expr == '"豁免 2025"'

    def test_operator_keywords_become_quoted_terms(self):
        # "cats AND dogs" must search literal words, not break the FTS5
        # MATCH expression with bare AND*/OR*/NOT* (#200).
        and_expr, or_expr, _ = _fts_expr("cats AND dogs")
        assert and_expr == '"cats"* AND "AND"* AND "dogs"*'
        assert or_expr == '"cats"* OR "AND"* OR "dogs"*'

    def test_punctuated_token_becomes_adjacency_phrase(self):
        # "gpt-4" must not collapse into unmatchable "gpt4" (#200).
        and_expr, _, terms = _fts_expr("gpt-4")
        assert and_expr == '"gpt 4"'
        assert terms == ["gpt", "4"]


class TestIndexAndSearch:
    def _seed(self, kb_dir):
        (kb_dir / "wiki" / "entities" / "feras.md").write_text(
            "---\nsee also: [[concepts/eta]]\n---\n"
            "# Feras Khatib\n费拉斯·哈提布是 ETA 董事长，曾在美国海军情报部门服役。\n",
            encoding="utf-8",
        )
        (kb_dir / "wiki" / "summaries" / "deepseek-loi.md").write_text(
            "# DeepSeek 意向书\nETA 谋求 DeepSeek 技术在北美与欧盟的独家许可授权。\n",
            encoding="utf-8",
        )
        (kb_dir / "wiki" / "sources" / "long-doc.json").write_text(
            json.dumps(
                [
                    {"page": 1, "content": "封面与目录。"},
                    {"page": 7, "content": "卢特尼克提出芯片豁免的五项要求。"},
                ]
            ),
            encoding="utf-8",
        )

    def test_rebuild_and_cjk_search(self, tmp_path):
        kb_dir = _make_kb(tmp_path)
        self._seed(kb_dir)
        files, rows = rebuild_index(kb_dir)
        assert files == 3 and rows == 4  # 2 md rows + 2 page rows

        hits = search(kb_dir, "董事长")
        assert hits and hits[0]["path"] == "entities/feras.md"
        assert hits[0]["kind"] == "entity"
        assert "费拉斯" in hits[0]["snippet"]

    def test_frontmatter_stripped_from_snippets(self, tmp_path):
        kb_dir = _make_kb(tmp_path)
        self._seed(kb_dir)
        rebuild_index(kb_dir)
        hits = search(kb_dir, "eta")
        assert hits
        assert "see also" not in hits[0]["snippet"]

    def test_long_doc_page_hit(self, tmp_path):
        kb_dir = _make_kb(tmp_path)
        self._seed(kb_dir)
        rebuild_index(kb_dir)
        hits = search(kb_dir, "豁免 五项")
        assert hits
        page_hit = next(h for h in hits if h["kind"] == "page")
        assert page_hit["path"] == "sources/long-doc.json" and page_hit["page"] == 7

    @pytest.mark.parametrize(
        ("query", "text"),
        [
            ("дежурного администратора", "Отвечает дежурный администратор."),
            ("оновленням служби", "Оновлення служб триває годину."),
            ("aktualizacji serwerów", "Aktualizacja serwera trwa godzinę."),
            ("Prüfberichte", "Der Prüfbericht liegt bei."),
        ],
    )
    def test_other_endings_are_found_and_shown(self, tmp_path, query, text):
        kb_dir = _make_kb(tmp_path)
        page = kb_dir / "wiki" / "summaries" / "a.md"
        page.write_text("filler " * 100 + text, encoding="utf-8")
        (hit,) = search(kb_dir, query)
        assert hit["path"] == "summaries/a.md"
        assert text.split()[1] in hit["snippet"]

    def test_names_with_digits_and_short_words_are_not_shortened(self):
        expr, _, _ = _fts_expr("karta99x max_tokens port")
        assert expr == '"karta99x"* AND "max_tokens"* AND "port"*'

    def test_multi_term_and_with_or_fallback(self, tmp_path):
        kb_dir = _make_kb(tmp_path)
        self._seed(kb_dir)
        rebuild_index(kb_dir)
        # AND hits: both terms in one doc
        assert search(kb_dir, "DeepSeek 独家许可")[0]["path"] == "summaries/deepseek-loi.md"
        # No AND hit anywhere -> OR fallback still returns something
        hits = search(kb_dir, "独家许可 卢特尼克")
        assert len(hits) >= 2

    def test_no_hit_message(self, tmp_path):
        kb_dir = _make_kb(tmp_path)
        self._seed(kb_dir)
        rebuild_index(kb_dir)
        out = format_hits(search(kb_dir, "zqxwv 火星鲱鱼"))
        assert "No full-text hits" in out

    def test_operator_keywords_are_searchable(self, tmp_path):
        """Queries containing AND/OR/NOT are literal word searches
        (regression #200: they used to raise sqlite3.OperationalError)."""
        kb_dir = _make_kb(tmp_path)
        (kb_dir / "wiki" / "entities" / "boolean.md").write_text(
            "# Boolean\nThe flag AND gate OR NOT gate.\n", encoding="utf-8"
        )
        rebuild_index(kb_dir)
        for kw in ("AND", "OR", "NOT"):
            hits = search(kb_dir, kw)
            assert any(h["path"] == "entities/boolean.md" for h in hits), kw
        hits = search(kb_dir, "flag AND gate")
        assert any(h["path"] == "entities/boolean.md" for h in hits)

    def test_punctuated_terms_match(self, tmp_path):
        """gpt-4 / v0.5.1 / foo.py must hit their page (regression #200:
        punctuation was deleted from terms, so they matched nothing)."""
        kb_dir = _make_kb(tmp_path)
        (kb_dir / "wiki" / "entities" / "versions.md").write_text(
            "# Versions\nWe upgraded gpt-4, tagged v0.5.1 and patched foo.py.\n",
            encoding="utf-8",
        )
        rebuild_index(kb_dir)
        for q in ("gpt-4", "v0.5.1", "foo.py"):
            hits = search(kb_dir, q)
            assert any(h["path"] == "entities/versions.md" for h in hits), q
            assert any(q in h["snippet"] for h in hits), q

    def test_text_beyond_30k_chars_is_indexed(self, tmp_path):
        """The tail of a long page must be searchable and snippable
        (regression #200: only the first 30,000 chars were indexed)."""
        kb_dir = _make_kb(tmp_path)
        filler = "lorem ipsum " * 3000  # 36,000 chars before the marker
        (kb_dir / "wiki" / "entities" / "big.md").write_text(
            "# Big\n" + filler + "\ntail marker zqxwvneedle.\n", encoding="utf-8"
        )
        rebuild_index(kb_dir)
        hits = search(kb_dir, "zqxwvneedle")
        assert any(h["path"] == "entities/big.md" for h in hits)
        assert any("zqxwvneedle" in h["snippet"] for h in hits)

    def test_incremental_update_picks_up_new_file(self, tmp_path):
        kb_dir = _make_kb(tmp_path)
        self._seed(kb_dir)
        rebuild_index(kb_dir)
        (kb_dir / "wiki" / "entities" / "jester.md").write_text(
            "# Norman Jester\n环球交换电信负责人，在墨西哥创建全国性电信运营商。\n",
            encoding="utf-8",
        )
        # ensure_index (not rebuild) must notice the new file
        hits = search(kb_dir, "墨西哥")
        assert any(h["path"] == "entities/jester.md" for h in hits)

    def test_update_equals_rebuild_and_deletes_in_one_pass(self, tmp_path):
        from openkb import fts

        kb_dir = _make_kb(tmp_path)
        pages = kb_dir / "wiki" / "summaries"
        for name in ("same", "changed", "changed'2", "removed"):
            (pages / f"{name}.md").write_text(f"old {name}", encoding="utf-8")

        def sync():
            statements = []
            con = fts._connect(fts.fts_db_path(kb_dir))
            con.set_trace_callback(statements.append)
            fts._sync(con, kb_dir / "wiki")
            rows = con.execute("SELECT content, raw, kind, path, page FROM fts").fetchall()
            files = con.execute("SELECT path, mtime, size FROM files").fetchall()
            con.close()
            deletes = [s for s in statements if s.startswith("DELETE FROM fts WHERE")]
            return sorted(rows, key=str), sorted(files), len(deletes)

        fts.fts_db_path(kb_dir).parent.mkdir(parents=True, exist_ok=True)
        assert sync()[2] == 0
        for name in ("changed", "changed'2", "new"):
            (pages / f"{name}.md").write_text(f"a newer text of {name}", encoding="utf-8")
        (pages / "removed.md").unlink()
        rows, files, deletes = sync()
        assert deletes == 1
        fts.fts_db_path(kb_dir).unlink()
        assert sync() == (rows, files, 0)

    def test_two_searches_that_build_at_once_do_not_double_the_rows(self, tmp_path, monkeypatch):
        from openkb import fts

        kb_dir = _make_kb(tmp_path)
        self._seed(kb_dir)
        read_wiki = fts._iter_targets

        def other_search_finishes_first(wiki_root):
            targets = list(read_wiki(wiki_root))
            monkeypatch.setattr(fts, "_iter_targets", read_wiki)
            fts.ensure_index(kb_dir)
            return targets

        monkeypatch.setattr(fts, "_iter_targets", other_search_finishes_first)
        fts.ensure_index(kb_dir)
        with sqlite3.connect(fts.fts_db_path(kb_dir)) as con:
            places = con.execute("SELECT path, page FROM fts").fetchall()
        con.close()
        assert places and len(places) == len(set(places))

    def test_ensure_index_creates_db(self, tmp_path):
        kb_dir = _make_kb(tmp_path)
        self._seed(kb_dir)
        db = ensure_index(kb_dir)
        assert db == fts_db_path(kb_dir) and db.exists()
