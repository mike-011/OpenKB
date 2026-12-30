"""Long scripts, split into pages at their functions.

A long script takes the way of a long PDF, without PageIndex: the pages go to
``wiki/sources/<name>.json`` and an outline of functions and comments becomes
the summary the compiler works with.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from openkb.script_text import Comment, Definition, fenced, read_script, scan

if TYPE_CHECKING:
    from openkb.indexer import IndexResult

# About 20,000 tokens. Longer scripts would fill much of a 64k context.
LONG_SCRIPT_CHARS = 60_000
PAGE_CHARS = 8_000
# The outline shows the beginning of a comment; the page has all of it.
_OUTLINE_CHARS = 200


def is_long_script(path: Path) -> bool:
    return len(read_script(path)) > LONG_SCRIPT_CHARS


def split_pages(code: str, definitions: list[Definition]) -> list[tuple[int, str]]:
    """Split *code* into ``(first line, text)`` pages, between functions if possible.

    Joined together, the pages are the code again. Only a function longer than
    a page is divided, at a line end; a single line longer than a page too.
    """
    lines = re.findall(r"[^\n]*\n|[^\n]+", code)
    starts = {d.start for d in definitions}
    units: list[tuple[int, list[str]]] = []  # joined once: a unit can be the whole file
    for number, line in enumerate(lines, start=1):
        if number in starts or not units:
            units.append((number, [line]))
        else:
            units[-1][1].append(line)
    pages: list[tuple[int, str]] = []
    for first, parts in units:
        unit = "".join(parts)
        if pages and len(pages[-1][1]) + len(unit) <= PAGE_CHARS:
            pages[-1] = (pages[-1][0], pages[-1][1] + unit)
            continue
        done = 0  # the rest is not copied for every page
        while len(unit) - done > PAGE_CHARS:
            cut = unit.rfind("\n", done, done + PAGE_CHARS) + 1 or done + PAGE_CHARS
            pages.append((first, unit[done:cut]))
            first += unit.count("\n", done, cut)
            done = cut
        pages.append((first, unit[done:]))
    return pages


def _outline(comment: Comment) -> str:
    text = comment.text
    if len(text) > _OUTLINE_CHARS:
        text = text[:_OUTLINE_CHARS].rsplit(" ", 1)[0] + " …"
    return f"`{comment.owner}`: {text}" if comment.owner else text


def index_long_script(path: Path, kb_dir: Path, doc_name: str) -> IndexResult:
    """Write the pages and the outline of the script at *path* into the wiki."""
    # Imported here: PageIndex takes seconds to load and the converter does not need it.
    from openkb.indexer import IndexResult, _write_long_doc_artifacts

    suffix = path.suffix.lower()
    code = read_script(path)
    definitions, comments = scan(code, suffix)
    pages, nodes = [], []
    for number, (first, text) in enumerate(split_pages(code, definitions), start=1):
        last = first + max(text.rstrip("\n").count("\n"), 0)
        names = ", ".join(f"`{d.name}`" for d in definitions if first <= d.line <= last)
        notes = [f"- {_outline(c)}" for c in comments if first <= c.line <= last]
        title = f"Lines {first} to {last}"
        pages.append(
            {"page": number, "content": f"{title}\n\n{fenced(text, suffix)}", "images": []}
        )
        nodes.append(
            {
                "title": f"{title}: {names}" if names else title,
                "start_index": number,
                "end_index": number,
                "summary": "\n".join(["", *notes]) if notes else "",
            }
        )
    tree = {"doc_name": doc_name, "doc_description": "", "structure": nodes}
    doc_id = f"script:{doc_name}"  # not in PageIndex; `recompile` asks for one
    _write_long_doc_artifacts(tree, pages, doc_name, doc_id, kb_dir)
    return IndexResult(doc_id=doc_id, description="", tree=tree)
