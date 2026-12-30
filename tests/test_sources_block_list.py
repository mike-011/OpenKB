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
QUOTED_KEY = BLOCK.replace("sources:", '"sources":')
QUOTED_KEY_ONE_LINE = INLINE.replace("sources:", "'sources' :")


@pytest.fixture(
    params=[
        BLOCK,
        INLINE,
        BLANK_LINE,
        COMMENT_LINE,
        COMMENTS_AROUND,
        QUOTED_KEY,
        QUOTED_KEY_ONE_LINE,
    ],
    ids=[
        "several-lines",
        "one-line",
        "blank-line",
        "comment-line",
        "comments-around",
        "quoted-key",
        "quoted-key-one-line",
    ],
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
    assert text.count("sources") == 1  # no second list (#848)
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


@pytest.mark.parametrize(
    ("others", "result"),
    [
        ("", {"modified": [], "deleted": ["x"]}),
        (', "summaries/b.md"', {"modified": ["x"], "deleted": []}),
    ],
    ids=["only source", "one of two"],
)
def test_name_with_an_escape_is_removed_as_the_preview_says(tmp_path, others, result):
    page = tmp_path / "wiki" / "concepts" / "x.md"
    page.parent.mkdir(parents=True)
    page.write_text(f'---\nsources: ["summaries/my\\u005fdoc.md"{others}]\n---\nBody\n')
    remaining = len(others and ["b"])
    assert compiler.scan_affected_pages(page.parent, "summaries/my_doc.md") == [("x", remaining)]
    assert compiler.remove_doc_from_concept_pages(tmp_path / "wiki", "my_doc") == result


def test_related_link_adds_the_source(page):
    compiler._add_related_link(page.parents[1], "x", "doc2", "summaries/doc2.md")

    assert _sources(page)[0] == "summaries/doc2.md"


@pytest.mark.parametrize("page_dir", ["concepts", "entities"])
def test_update_of_a_page_with_no_closing_line_keeps_its_sources(tmp_path, page_dir):
    """The page is written anew, with every document of the old list (#848)."""
    path = tmp_path / "wiki" / page_dir / "x.md"
    path.parent.mkdir(parents=True)
    head = "---\nsources:\n  - summaries/звіт.md\n  - summaries/doc0.md\n"
    path.write_text(f"{head}\n# Заголовок\n\n- пункт\n", encoding="utf-8")
    write = compiler._write_concept if page_dir == "concepts" else compiler._write_entity

    write(tmp_path / "wiki", "x", "Новий текст", "summaries/doc2.md", True)

    assert _sources(path) == ["summaries/doc2.md", "summaries/звіт.md", "summaries/doc0.md"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("---\nsources:\n- a\n- b\ntype: x\n\nBody", ["a", "b"]),
        ('---\n"sources": ["a", "b"]\n\nBody', ["a", "b"]),
        ("---\ntype: x\n\nsources:\n\n  # first\n  - a\n\n\n  - b\n\nBody", ["a", "b"]),
        # The body begins where the list ends, also with a bullet or a heading.
        ("---\nsources:\n- a\n\n- bullet", ["a"]),
        ("---\nsources:\n- a\n\n# Title\n- bullet", ["a"]),
        ("---\nsources:\n- a\nBody", ["a"]),
        # ... or with an indented block of code.
        ("---\nsources:\n  - a\n  - b\n\n    openkb add x\n\nBody", ["a", "b"]),
        ("---\nsources:\n- a\n\n\t# comment\n\tls -l\n- bullet", ["a"]),
        ("---\nsources:\n- a\n\n    --flag", ["a"]),
        ("---\nsources:\n- >-\n  a\n\nBody", []),  # not understood
        ("---\ntype: x\n\nBody", []),
    ],
)
def test_recover_list(text, expected):
    assert frontmatter.recover_list(text, "sources") == expected


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["---", "sources:", "  - a", '  - "b: c"', "type: x"], (1, 4, ["a", "b: c"])),
        (["---", 'sources: ["a"]'], (1, 2, ["a"])),
        (["---", "sources: []"], (1, 2, [])),
        (["---", "sources:", "- 2026-02-30"], (1, 3, ["2026-02-30"])),  # no such date: text
        (["---", "sources:", "type: x"], None),  # empty value, no list
        (["---", "sources: text"], None),
        (["---", "type: x"], None),
        (["---", "sources:", "- a", "", "# c", "- b", "", "# next", "type: x"], (1, 6, ["a", "b"])),
        (["---", "sources:", "  - a", "  -", "  - b"], (1, 5, ["a", "b"])),
        # An item over two lines is not read: better no list than half of it.
        (["---", "sources:", "  - a", "    long", "  - b"], None),
        (["---", "sources:", "", "# nothing", "type: x"], None),
        # A slip in the list is not the next key.
        (["---", "sources:", "- a", "-b", "type: x"], None),
        (["---", "sources:", "- a", "-\tb", "type: x"], None),
        (["---", "sources:", "- a", "-\u00a0b", "type: x"], None),
        (["---", "sources:", "- a", "* b", "type: x"], None),
        (["---", "sources:", "- a", "– b: c", "type: x"], None),
        (["---", "sources:", "- a", "-b: c", "type: x"], None),
        (["---", "sources:", "- a", "summaries/b.md", "type: x"], None),
        # These are keys.
        (["---", "sources:", "- a", "'my key': x"], (1, 3, ["a"])),
        (["---", "sources:", "- a", "опис сторінки:"], (1, 3, ["a"])),
        (["---", "sources:", "- a", "x-note.1: b"], (1, 3, ["a"])),
    ],
)
def test_find_list(lines, expected):
    assert frontmatter.find_list(lines, "sources") == expected


def _write_page(tmp_path, sources: str, closing: str = "---"):
    path = tmp_path / "wiki" / "concepts" / "x.md"
    path.parent.mkdir(parents=True)
    text = f"---\ntype: Concept\n{sources}\ndescription: d\n{closing}\n\nBody\n"
    path.write_text(text, encoding="utf-8")
    return path


# doc1 and doc0 are listed, but the list cannot be read in full.
NOT_READ = {
    "no space after the dash": "sources:\n- summaries/doc1.md\n-summaries/doc0.md",
    "tab after the dash": "sources:\n- summaries/doc1.md\n-\tsummaries/doc0.md",
    "no-break space after the dash": "sources:\n- summaries/doc1.md\n-\u00a0summaries/doc0.md",
    "asterisk": "sources:\n- summaries/doc1.md\n* summaries/doc0.md",
    "wrapped one-line list": 'sources: ["summaries/doc1.md",\n  "summaries/doc0.md"]',
    "folded item": "sources:\n- >-\n  summaries/doc1.md\n- summaries/doc0.md",
    "anchor": "sources: &s\n- summaries/doc1.md\n- summaries/doc0.md",
    "escaped name": 'sources: ["summaries/\\u0064oc1.md",\n  "summaries/doc0.md"]',
}


@pytest.mark.parametrize("sources", NOT_READ.values(), ids=list(NOT_READ))
def test_page_with_a_list_that_is_not_read_stays_and_is_reported(tmp_path, sources):
    from openkb.cli import _build_remove_plan

    page = _write_page(tmp_path, sources)
    before = page.read_text(encoding="utf-8")
    (tmp_path / ".openkb").mkdir()
    meta = {"name": "doc1.md", "doc_name": "doc1", "type": "md"}

    plan = _build_remove_plan(tmp_path, "0" * 64, meta, keep_raw=False, keep_empty=False)
    result = compiler.remove_doc_from_concept_pages(tmp_path / "wiki", "doc1")

    named = [(a.tag, a.target) for a in plan.actions if "x.md" in a.target]
    note = "sources list not understood: take this doc out by hand"
    assert named == [("KEEP", f"wiki/concepts/x.md  ({note})")]
    assert result == {"modified": [], "deleted": []}
    assert page.read_text(encoding="utf-8") == before


def test_page_of_another_document_is_not_reported(tmp_path):
    page = _write_page(tmp_path, "sources:\n- summaries/doc0.md\n-summaries/doc2.md")

    assert compiler.pages_with_unread_sources(page.parent, "summaries/doc1.md") == []


def test_preview_names_a_page_with_a_fault_in_another_key(tmp_path):
    """The removal changes this page, so the preview has to say so."""
    page = _write_page(tmp_path, 'sources: ["summaries/doc1.md"]\nnote: a: b')

    preview = compiler.scan_affected_pages(page.parent, "summaries/doc1.md")
    result = compiler.remove_doc_from_concept_pages(tmp_path / "wiki", "doc1")

    assert preview == [("x", 0)]
    assert result == {"modified": [], "deleted": ["x"]}


def test_spaces_after_the_closing_line_survive_a_change(tmp_path):
    page = _write_page(
        tmp_path, 'sources: ["summaries/doc1.md", "summaries/doc0.md"]', closing="---  "
    )

    compiler.remove_doc_from_concept_pages(tmp_path / "wiki", "doc1")

    text = page.read_text(encoding="utf-8")
    assert text.endswith("description: d\n---  \n\nBody\n")
    assert _sources(page) == ["summaries/doc0.md"]


BODY_ONLY = (
    '---\ntype: Concept\nsources: ["summaries/doc1.md"]\n---\n\n'
    "Compare with summaries/doc2.md and [[summaries/doc2]].\n"
)
PATH_ONLY = BODY_ONLY.replace(" and [[summaries/doc2]]", "")
LINK_ONLY = BODY_ONLY.replace("summaries/doc2.md and ", "")


@pytest.mark.parametrize(
    "write, folder, body",
    [
        (compiler._write_concept, "concepts", PATH_ONLY),
        (compiler._write_entity, "entities", PATH_ONLY),
    ],
    ids=["concept", "entity"],
)
def test_update_counts_only_the_sources_list(tmp_path, write, folder, body):
    path = tmp_path / folder / "x.md"
    path.parent.mkdir()
    path.write_text(body, encoding="utf-8")

    # The rewrite names the path in its body too, as the old page did.
    write(tmp_path, "x", "See summaries/doc2.md.", "summaries/doc2.md", True)

    assert _sources(path) == ["summaries/doc2.md", "summaries/doc1.md"]


@pytest.mark.parametrize("body", [PATH_ONLY, LINK_ONLY], ids=["path-in-body", "link-in-body"])
def test_related_link_counts_only_the_sources_list(tmp_path, body):
    path = tmp_path / "concepts" / "x.md"
    path.parent.mkdir()
    path.write_text(body, encoding="utf-8")

    compiler._add_related_link(tmp_path, "x", "doc2", "summaries/doc2.md")

    assert _sources(path) == ["summaries/doc2.md", "summaries/doc1.md"]
    assert path.read_text(encoding="utf-8").count("[[summaries/doc2]]") == 1
