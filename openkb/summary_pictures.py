"""Pictures of a long PDF on its summary page (#514).

The text of a long PDF is a JSON file that nobody opens, so its pictures were hidden
from a reader of the wiki. A few of them stand under the heading of their chapter now.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path
from typing import Any

# A book has hundreds of pictures; the page must stay a summary.
PER_CHAPTER = 3
PER_DOCUMENT = 40
# Pixels on the shorter side. Smaller ones are icons, signs and lines.
_SMALLEST = 120

_LINE_RE = re.compile(r"^!\[[^\]\n]*\]\(\.\./sources/images/[^\n]*\)\n+", re.MULTILINE)


def _short_side(png: bytes) -> int:
    """The shorter side of a PNG in pixels; 0 for anything else."""
    if png[:8] != b"\x89PNG\r\n\x1a\n" or len(png) < 24:
        return 0
    return min(int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big"))


def _worth_showing(pages: list[dict[str, Any]], wiki: Path) -> list[tuple[int, str]]:
    """``(page, path below wiki/)`` of the pictures that are no decoration.

    One that comes back, such as a logo on every page, is left out. When it stands on two
    pages, for example in the text and in the appendix, the first place counts.
    """
    folder = (wiki / "sources" / "images").resolve()
    found: list[tuple[int, str, str]] = []
    for page in pages:
        for image in page.get("images") or []:
            try:
                file = (wiki / image["path"]).resolve()
                if not file.is_relative_to(folder):
                    continue  # the list can come from PageIndex Cloud
                data = file.read_bytes()
            except (OSError, ValueError):
                continue
            if _short_side(data) >= _SMALLEST:
                found.append((page["page"], image["path"], hashlib.sha256(data).hexdigest()))
    times = Counter(digest for _, _, digest in found)
    first: dict[str, tuple[int, str]] = {}
    for number, path, digest in found:
        first.setdefault(digest, (number, path))
    return [place for digest, place in first.items() if times[digest] < 3]


def _chapters(nodes: list[dict]) -> list[dict]:
    """All chapters, each one before the chapters inside it."""
    return [found for node in nodes for found in (node, *_chapters(node.get("nodes") or []))]


def pictures_by_chapter(
    structure: list[dict], pages: list[dict[str, Any]], wiki: Path
) -> dict[int, list[str]]:
    """Markdown lines for each chapter, by the ``id()`` of its node in *structure*.

    A picture belongs to the smallest chapter that has its page.
    """
    ranges = [
        (node["end_index"] - node["start_index"], node["start_index"], node["end_index"], id(node))
        for node in _chapters(structure)
        if isinstance(node.get("start_index"), int) and isinstance(node.get("end_index"), int)
    ]
    lines: list[tuple[int, str]] = []
    count: Counter[int] = Counter()
    for number, path in _worth_showing(pages, wiki):
        holders = [
            (size, -start, key) for size, start, end, key in ranges if start <= number <= end
        ]
        if holders and count[key := min(holders)[2]] < PER_CHAPTER:
            count[key] += 1
            lines.append((key, f"![Page {number}](../{path})\n"))
    # Too many: leave some out everywhere, not all of them at the end of the book.
    if (total := len(lines)) > PER_DOCUMENT:
        lines = [lines[n * total // PER_DOCUMENT] for n in range(PER_DOCUMENT)]
    chosen: dict[int, list[str]] = {}
    for key, line in lines:
        chosen.setdefault(key, []).append(line)
    return chosen


def without_pictures(summary: str) -> str:
    """*summary* for a model: the links cost tokens and say nothing to it."""
    return _LINE_RE.sub("", summary)
