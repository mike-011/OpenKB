"""A ``sources:`` list over several lines is updated like one on one line (#611)."""

from __future__ import annotations

import pytest

import openkb.agent.compiler as compiler
from openkb import frontmatter

BLOCK = (
    "---\ntype: Concept\nsources:\n  - summaries/doc1.md\n  - 'summaries/doc0.md'\n"
    "description: d\n---\n\nBody\n"
)
INLINE = (
    '---\ntype: Concept\nsources: ["summaries/doc1.md", "summaries/doc0.md"]\n'
    "description: d\n---\n\nBody\n"
)


BLANK_LINE = BLOCK.replace("doc1.md\n", "doc1.md\n\n")
COMMENT_LINE = BLOCK.replace("doc1.md\n", "doc1.md\n# added by hand\n")
COMMENTS_AROUND = BLOCK.replace("sources:\n", "sources:  # documents\n\n  # first\n")


@pytest.fixture(
    params=[BLOCK, INLINE, BLANK_LINE, COMMENT_LINE, COMMENTS_AROUND],
    ids=["several-lines", "one-line", "blank-line", "comment-line", "comments-around"],
)
def page(request, tmp_path):
    path = tmp_path / "wiki" / "concepts" / "x.md"
    path.parent.mkdir(parents=True)
    path.write_text(request.param, encoding="utf-8")
    return path


def _sources(path) -> list[str]:
    return frontmatter.parse(path.read_text(encoding="utf-8"))["sources"]


def test_update_adds_the_new_document_to_the_sources(page):
    compiler._write_concept(page.parents[1], "x", "New body", "summaries/doc2.md", True)

    assert _sources(page) == ["summaries/doc2.md", "summaries/doc1.md", "summaries/doc0.md"]
    text = page.read_text(encoding="utf-8")
    assert "New body" in text
    assert 'description: "d"' in text or "description: d" in text
    assert "  - " not in text  # written back on one line


def test_remove_takes_the_document_out_and_agrees_with_the_preview(page):
    wiki = page.parents[1]
    preview = compiler.scan_affected_pages(wiki / "concepts", "summaries/doc1.md")

    result = compiler.remove_doc_from_concept_pages(wiki, "doc1")

    assert preview == [("x", 1)]
    assert result == {"modified": ["x"], "deleted": []}
    assert _sources(page) == ["summaries/doc0.md"]


def test_removing_the_last_source_deletes_the_page(page):
    wiki = page.parents[1]
    compiler.remove_doc_from_concept_pages(wiki, "doc1")

    result = compiler.remove_doc_from_concept_pages(wiki, "doc0")

    assert result == {"modified": [], "deleted": ["x"]}
    assert not page.exists()


def test_related_link_adds_the_source(page):
    compiler._add_related_link(page.parents[1], "x", "doc2", "summaries/doc2.md")

    assert _sources(page)[0] == "summaries/doc2.md"


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["---", "sources:", "  - a", '  - "b: c"', "type: x"], (1, 4, ["a", "b: c"])),
        (["---", 'sources: ["a"]'], (1, 2, ["a"])),
        (["---", "sources: []"], (1, 2, [])),
        (["---", "sources:", "type: x"], None),  # empty value, no list
        (["---", "sources: text"], None),
        (["---", "type: x"], None),
        (["---", "sources:", "- a", "", "# c", "- b", "", "# next", "type: x"], (1, 6, ["a", "b"])),
        (["---", "sources:", "  - a", "  -", "  - b"], (1, 5, ["a", "b"])),
        # An item over two lines is not read: better no list than half of it.
        (["---", "sources:", "  - a", "    long", "  - b"], None),
        (["---", "sources:", "", "# nothing", "type: x"], None),
    ],
)
def test_find_list(lines, expected):
    assert frontmatter.find_list(lines, "sources") == expected
