"""``lint --fix`` keeps short links such as ``[[attention]]`` (#563)."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

import pytest
from click.testing import CliRunner

from openkb.cli import cli
from openkb.lint import find_broken_links, fix_broken_links
from openkb.page_ops import delete_wiki_page

NOTE = "explorations/note"


def _write(wiki: Path, pages: dict[str, str]) -> None:
    for name, text in pages.items():
        path = wiki / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _fix(wiki: Path, note: str, *pages: str) -> str:
    """Repair a wiki with *pages* and a note; return the text of the note."""
    _write(wiki, {**dict.fromkeys(pages, "# Page\n"), NOTE: note})
    fix_broken_links(wiki)
    return (wiki / f"{NOTE}.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("page", "link", "expected"),
    [
        ("concepts/attention", "[[attention]]", "[[concepts/attention]]"),
        ("concepts/attention", "[[attention|focus]]", "[[concepts/attention|focus]]"),
        ("concepts/gist-memory", "[[Gist_Memory]]", "[[concepts/gist-memory]]"),
        ("concepts/внимание", "[[внимание]]", "[[concepts/внимание]]"),
        ("concepts/внимание", "[[Внимание|фокус]]", "[[concepts/внимание|фокус]]"),
        ("entities/Київ", "[[Київ]]", "[[entities/Київ]]"),
        ("entities/Київ", "[[київ|столиця]]", "[[entities/Київ|столиця]]"),
        ("concepts/їжак", "[[Їжак/]]", "[[concepts/їжак]]"),
        ("concepts/їжак", "[[/Concepts/Їжак|вона]]", "[[concepts/їжак|вона]]"),
    ],
)
def test_one_page_with_the_name_gives_the_full_path(tmp_path, page, link, expected):
    assert _fix(tmp_path, f"see {link}\n", page) == f"see {expected}\n"
    assert find_broken_links(tmp_path) == []


def test_a_name_typed_on_a_mac_finds_the_page(tmp_path):
    decomposed = unicodedata.normalize("NFD", "Київ")
    assert decomposed != "Київ"
    assert _fix(tmp_path, f"[[{decomposed}]]", "entities/Київ") == "[[entities/Київ]]"


@pytest.mark.parametrize(
    ("name", "link"),
    [
        ("attention", "[[attention]]"),
        ("attention", "[[Attention|focus]]"),
        ("внимание", "[[внимание]]"),
        ("увага", "[[Увага|фокус]]"),
        ("a-b", "[[A_B]]"),
    ],
)
def test_several_pages_with_the_name_leave_the_link(tmp_path, name, link):
    note = f"see {link}\n"
    assert _fix(tmp_path, note, f"concepts/{name}", f"entities/{name}") == note
    assert find_broken_links(tmp_path) == []  # the report asks for no repair (#877)


@pytest.mark.parametrize(
    ("link", "pages"),
    [
        ("[[notes]]", ["notes"]),
        ("[[notes]]", ["notes", "concepts/notes"]),
        ("[[log]]", ["log", "concepts/log"]),
        ("[[AGENTS]]", ["AGENTS"]),
        ("[[index]]", ["index", "concepts/index"]),
        ("[[/concepts/внимание]]", ["concepts/внимание"]),
        ("[[concepts/увага/]]", ["concepts/увага"]),
    ],
)
def test_a_link_that_the_report_accepts_is_not_changed(tmp_path, link, pages):
    note = f"see {link}\n"
    _write(tmp_path, {**dict.fromkeys(pages, "# Page\n"), NOTE: note})
    assert find_broken_links(tmp_path) == []
    assert _fix(tmp_path, note, *pages) == note


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("[[no-page]]", "no page"),
        ("[[нет-страницы]]", "нет страницы"),
        ("[[summaries/внимание]]", "внимание"),
        ("[[agents]]", "agents"),
        ("[[/увага/]]", "увага"),
        ("[[concepts/gone/]]", "gone"),
    ],
)
def test_a_link_without_a_page_still_becomes_text(tmp_path, link, expected):
    assert _fix(tmp_path, link, "concepts/внимание", "AGENTS") == expected


def test_lint_fix_command_keeps_short_links(kb_dir):
    _write(kb_dir / "wiki", {"concepts/внимание": "# Внимание\n", NOTE: "[[внимание]]\n"})
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "lint", "--fix"])
    assert result.exit_code == 0, result.output
    note = kb_dir / "wiki" / f"{NOTE}.md"
    assert note.read_text(encoding="utf-8") == "[[concepts/внимание]]\n"


def test_remove_keeps_short_links_to_the_pages_that_stay(kb_dir):
    """``remove`` repairs the pages it changes: only links to deleted pages go."""
    registry = {
        key: {"name": f"{doc}.pdf", "doc_name": doc, "type": "short", "path": f"raw/{doc}.pdf"}
        for key, doc in (("h_a", "alpha"), ("h_b", "beta"))
    }
    (kb_dir / ".openkb" / "hashes.json").write_text(json.dumps(registry), encoding="utf-8")
    both = "---\nsources: [summaries/alpha.md, summaries/beta.md]\n---\n"
    links = "[[внимание]] [[Київ|столиця]] [[mask]] [[only-alpha]] [[alpha]] [[beta]]\n"
    wiki = kb_dir / "wiki"
    _write(
        wiki,
        {
            "summaries/alpha": "# Alpha\n",
            "summaries/beta": "# Beta\n",
            "concepts/only-alpha": "---\nsources: [summaries/alpha.md]\n---\n# Only alpha\n",
            "sources/only-alpha": "text of another document",  # not what the link means (#877)
            "concepts/внимание": both + links,
            "concepts/mask": "# Mask\n",
            "entities/mask": "# Mask\n",
            "entities/Київ": both + links,
            "index": f"# Index\n\n## Concepts\n\n## Notes\n{links}",
        },
    )

    result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "remove", "alpha.pdf", "--yes"])

    assert result.exit_code == 0, result.output
    assert not (wiki / "concepts" / "only-alpha.md").exists()
    expected = (
        "[[concepts/внимание]] [[entities/Київ|столиця]] [[mask]] only alpha alpha "
        "[[summaries/beta]]\n"
    )
    for page in ("concepts/внимание", "entities/Київ", "index"):
        assert (wiki / f"{page}.md").read_text(encoding="utf-8").endswith(expected), page


def test_deleting_a_page_keeps_other_short_links_in_the_index(kb_dir):
    wiki = kb_dir / "wiki"
    _write(
        wiki,
        {
            "concepts/внимание": "# Внимание\n",
            "concepts/old": "# Old\n",
            "index": "# Index\n\n## Concepts\n- [[concepts/old]]\n\n[[внимание]] [[old]]\n",
        },
    )
    assert delete_wiki_page(kb_dir, "concepts/old")["status"] == "deleted"
    assert (wiki / "index.md").read_text(encoding="utf-8").endswith("[[concepts/внимание]] old\n")
