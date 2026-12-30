"""Find the indented code blocks of a Markdown text."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable

_LIST_MARKER = re.compile(r"(?:[-+*]|\d{1,9}[.)])(?=[ \t]|$)")
# A note of MkDocs (``!!! note``, ``??? note``, ``=== "Tab"``). Its text is indented by
# four columns and belongs to it, as in a footnote (``[^1]: text``) or a definition.
_NOTE = re.compile(r"(?:!!!|\?\?\?\+?)[ \t]+\S|===[!+]*[ \t]+[\"']")
_NOTE_TEXT = re.compile(r"\[\^[^\]\s]+\]:|:(?=[ \t]+\S)")
# A heading, a setext underline or a thematic break: a code block may follow at once.
_BLOCK_LINE = re.compile(r"(?:#{1,6}(?:[ \t]|$)|=+[ \t]*$|([-*_])(?:[ \t]*\1){2,}[ \t]*$)")
_FENCE = re.compile(r"(`{3,}(?=[^`]*$)|~{3,})")


def indented_code(markdown: str) -> Callable[[int], bool]:
    """A test whether a position of *markdown* is inside an indented code block.

    Such a line has four columns more than the text around it (the content of
    the list item or note, if it is in one) and does not continue a paragraph. Fenced
    blocks and code spans are not reported. The text is read once, line by line.
    """
    starts: list[int] = []
    ends: list[int] = []
    items: list[int] = []  # content columns of the open list items and notes
    fence = ""  # the marker of the open fenced block
    paragraph = False
    position = 0
    for line in markdown.split("\n"):
        start, position = position, position + len(line) + 1
        text = line.strip()
        if fence:
            if text.startswith(fence) and not text.strip(fence[0]):
                fence = ""
            continue
        if not text:
            paragraph = False
            continue
        indent = len(line[: len(line) - len(line.lstrip(" \t"))].expandtabs(4))
        block_line = _BLOCK_LINE.match(text)
        marker = None if block_line else _LIST_MARKER.match(text)
        note_text = _NOTE_TEXT.match(text)
        note = note_text or _NOTE.match(text)
        # A line that only continues a paragraph does not close a list item.
        if not paragraph or marker or note:
            while items and indent < items[-1]:
                items.pop()
        code = indent >= (items[-1] if items else 0) + 4
        if code and not paragraph:
            starts.append(start)
            ends.append(position)
        elif note and not code:
            items.append(indent + 4)
            paragraph = note_text is not None and bool(text[note_text.end() :].strip())
        elif marker and not code:
            rest = text[marker.end() :]
            spaces = len(rest) - len(rest.lstrip())
            items.append(indent + marker.end() + (spaces if rest and spaces <= 4 else 1))
            paragraph = bool(rest)
        elif opening := _FENCE.match(text):
            fence, paragraph = opening[1], False
        else:
            paragraph = block_line is None

    def inside(at: int) -> bool:
        index = bisect_right(starts, at) - 1
        return index >= 0 and at < ends[index]

    return inside
