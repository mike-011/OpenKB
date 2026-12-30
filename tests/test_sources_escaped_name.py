"""A source whose name is written with an escape in the page (#913)."""

from __future__ import annotations

import pytest

from openkb.agent import compiler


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
