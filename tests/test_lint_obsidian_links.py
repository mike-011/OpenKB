"""Links as Obsidian writes them survive the check and the repair (#480)."""

from __future__ import annotations

from pathlib import Path

import pytest

from openkb.lint import find_broken_links, find_orphans, fix_broken_links, strip_ghost_wikilinks

KNOWN = {"concepts/gist-memory", "summaries/paper"}


@pytest.mark.parametrize(
    "link",
    [
        "[[concepts/gist-memory#Notes]]",
        "[[concepts/gist-memory#Notes|the notes]]",
        "[[concepts/gist-memory#^a1b2c3]]",
        "![[concepts/gist-memory]]",
        "| [[concepts/gist-memory\\|Gist]] |",
        "[[#Top]]",
        "![[img_001.PNG]]",
        "[[report.pdf#page=3]]",
    ],
)
def test_working_links_are_kept(link):
    assert strip_ghost_wikilinks(f"See {link}.", KNOWN) == (f"See {link}.", [])


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("[[concepts/Gist_Memory#My Notes]]", "[[concepts/gist-memory#My Notes]]"),
        ("![[concepts/Gist_Memory#^x|G]]", "![[concepts/gist-memory#^x|G]]"),
        ("[[concepts/Gist_Memory\\|G]]", "[[concepts/gist-memory\\|G]]"),
    ],
)
def test_the_repair_keeps_heading_embed_and_escape(link, expected):
    assert strip_ghost_wikilinks(link, KNOWN) == (expected, [])


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("[[concepts/no-page#Notes]]", "no page"),
        ("![[concepts/no-page]]", "no page"),
        ("[[concepts/no-page#Notes|the notes]]", "the notes"),
        ("[[concepts/no-page\\|the notes]]", "the notes"),
    ],
)
def test_links_to_missing_pages_become_text(link, expected):
    assert strip_ghost_wikilinks(link, KNOWN) == (expected, ["concepts/no-page"])


def _wiki(tmp_path: Path, note: str) -> Path:
    for name, text in {"concepts/gist-memory": "# Gist", "explorations/note": note}.items():
        path = tmp_path / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def test_a_wiki_with_such_links_is_clean_and_unchanged(tmp_path):
    note = "[[concepts/gist-memory#Notes]] ![[img.png]] [[#Top]]\n"
    wiki = _wiki(tmp_path, note)
    assert find_broken_links(wiki) == []
    assert find_orphans(wiki) == []
    fix_broken_links(wiki)
    assert (wiki / "explorations/note.md").read_text(encoding="utf-8") == note


def test_a_missing_page_is_still_reported(tmp_path):
    wiki = _wiki(tmp_path, "[[concepts/no-page#Notes]]")
    assert find_broken_links(wiki) == ["Broken link [[concepts/no-page]] in explorations/note.md"]


def test_a_picture_does_not_connect_a_page(tmp_path):
    assert "explorations/note" in find_orphans(_wiki(tmp_path, "![[img.png]]"))
