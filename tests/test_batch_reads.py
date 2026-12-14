"""Behavioral tests for batch multi-file reads and wiki catalog pre-load.

Ported feature (pes-innovation-lab/SLM-Wiki e3a1195) shipped with only a
tool-count/name assertion; these pin the actual behavior.

Regression coverage for #199: the pre-loaded catalog must be capped so a huge
index.md cannot balloon the system prompt, and the never-generated tags.md
must not be injected at all.
"""

from __future__ import annotations

import re

from openkb.agent.query import _read_wiki_section, build_query_agent
from openkb.agent.tools import read_wiki_files


class TestReadWikiFiles:
    def test_concatenates_with_path_headers(self, tmp_path):
        wiki = tmp_path / "wiki"
        (wiki / "summaries").mkdir(parents=True)
        (wiki / "summaries" / "a.md").write_text("Alpha body", encoding="utf-8")
        (wiki / "summaries" / "b.md").write_text("Beta body", encoding="utf-8")

        out = read_wiki_files(["summaries/a.md", "summaries/b.md"], str(wiki))

        assert "Alpha body" in out
        assert "Beta body" in out
        assert "=== summaries/a.md ===" in out
        assert "=== summaries/b.md ===" in out

    def test_order_is_preserved(self, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        (wiki / "first.md").write_text("one", encoding="utf-8")
        (wiki / "second.md").write_text("two", encoding="utf-8")

        out = read_wiki_files(["second.md", "first.md"], str(wiki))

        assert out.index("=== second.md ===") < out.index("=== first.md ===")


class TestReadWikiSection:
    def test_reads_existing_section(self, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        (wiki / "index.md").write_text("Catalog line", encoding="utf-8")

        assert _read_wiki_section(str(wiki), "index.md") == "Catalog line"

    def test_missing_section_placeholder(self, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()

        assert "(missing.md not found)" == _read_wiki_section(str(wiki), "missing.md")


class TestCatalogCap:
    """#199: the catalog is pre-loaded into the system prompt verbatim
    (5.6 MB index.md → 5.2 M chars in the prompt). It must be capped on a
    line boundary with a truncation notice; the full file stays reachable
    via the read_file tool."""

    @staticmethod
    def _big_index() -> str:
        # ~2000 variable-length lines, > 30k chars total.
        return "\n".join(f"line-{i:04d}-{'x' * (i % 7)}" for i in range(2000))

    def test_read_wiki_section_truncates_on_line_boundary(self, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        (wiki / "index.md").write_text(self._big_index(), encoding="utf-8")

        out = _read_wiki_section(str(wiki), "index.md")

        assert "(index.md truncated" in out
        # Whole pre-load stays small (cap + short notice).
        assert len(out) < 25_000
        # Head is kept, tail is dropped.
        assert "line-0000-" in out
        assert "line-1999-" not in out
        # Only complete lines are kept: every kept line matches the source
        # line shape exactly (a mid-line cut would leave a partial line).
        kept = out.split("(index.md truncated")[0]
        for line in kept.splitlines():
            assert re.fullmatch(r"line-\d{4}-x*", line), f"partial line kept: {line!r}"

    def test_agent_instructions_stay_bounded(self, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        (wiki / "index.md").write_text(self._big_index(), encoding="utf-8")

        agent = build_query_agent(str(wiki), "gpt-4o-mini")

        assert "(index.md truncated" in agent.instructions
        # Template + schema + capped catalog + notices stay well under 35k.
        assert len(agent.instructions) < 35_000

    def test_small_catalog_is_not_truncated(self, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        (wiki / "index.md").write_text("paper-one: short doc", encoding="utf-8")

        agent = build_query_agent(str(wiki), "gpt-4o-mini")

        assert "paper-one: short doc" in agent.instructions
        assert "(index.md truncated" not in agent.instructions


class TestCatalogPreload:
    def test_query_agent_prompt_contains_catalog(self, tmp_path):
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        (wiki / "index.md").write_text("paper-one: short doc", encoding="utf-8")

        agent = build_query_agent(str(wiki), "gpt-4o-mini")

        assert "paper-one: short doc" in agent.instructions

    def test_tags_md_is_not_injected(self, tmp_path):
        """#199: tags.md is referenced but produced nowhere — even when a file
        with that name exists it must not leak into the system prompt."""
        wiki = tmp_path / "wiki"
        wiki.mkdir()
        (wiki / "index.md").write_text("paper-one: short doc", encoding="utf-8")
        (wiki / "tags.md").write_text("#tag/infra", encoding="utf-8")

        agent = build_query_agent(str(wiki), "gpt-4o-mini")

        assert "#tag/infra" not in agent.instructions
        assert "tags.md" not in agent.instructions
