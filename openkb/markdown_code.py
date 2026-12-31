"""Find the code blocks of a Markdown text."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator

_LIST_MARKER = re.compile(r"(?:[-+*]|\d{1,9}[.)])(?=[ \t\r]|$)")
# A note of MkDocs (``!!! note``, ``??? note``, ``=== "Tab"``). Its text is indented by
# four columns and belongs to it, as in a footnote (``[^1]: text``) or a definition.
_NOTE = re.compile(r"(?:!!!|\?\?\?\+?)[ \t]+\S|===[!+]*[ \t]+[\"']")
_NOTE_TEXT = re.compile(r"\[\^[^\]\s]+\]:|:(?=[ \t]+\S)")
# A heading, a setext underline or a thematic break: a code block may follow at once.
_BLOCK_LINE = re.compile(r"(?:#{1,6}(?:[ \t\r]|$)|=+[ \t\r]*$|([-*_])(?:[ \t]*\1){2,}[ \t\r]*$)")
_FENCE = re.compile(r"`{3,}(?=[^`]*$)|~{3,}")
_UNDERLINE = re.compile(r"-+[ \t\r]*$")  # makes the paragraph above a heading
# An HTML block goes on until the pattern beside it is found, or else until a blank line.
# Nothing in it is Markdown, so ``>`` on its own line is the end of a tag, not a quote.
_RAW = r"(?:pre|script|style|textarea)"
_HTML: tuple[tuple[re.Pattern[str], re.Pattern[str] | None], ...] = (
    (re.compile(rf"<{_RAW}(?=[\s>]|$)", re.IGNORECASE), re.compile(rf"</{_RAW}>", re.IGNORECASE)),
    (re.compile(r"<!--"), re.compile(r"--!?>")),
    (
        re.compile(
            r"</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col"
            r"|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer"
            r"|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main"
            r"|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary"
            r"|table|tbody|td|tfoot|th|thead|title|tr|track|ul)(?=[\s>]|/>|$)",
            re.IGNORECASE,
        ),
        None,
    ),
)
# Any other tag that is alone on its line begins such a block too, but not in a paragraph.
_LONE_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>[ \t\r]*$")
_SPACE = re.compile(r"[ \t\r]*")
_QUOTE = -1  # an open quote; an open list item or note is the width of its indent
_MAX_DEPTH = 20  # more containers in each other are only in a crafted text


class _Line:
    """A line that is read from the left, one container after the other."""

    def __init__(self, line: str) -> None:
        self.line = line
        self.at = 0  # where the text after the read containers begins
        self.column = 0  # its column, with tabs of four
        self.base = 0  # the column where the content of the last container begins
        self._skip_space()

    def _skip_space(self) -> None:
        end = _SPACE.match(self.line, self.at).end()  # type: ignore[union-attr]
        for character in self.line[self.at : end]:
            self.column += 4 - self.column % 4 if character == "\t" else 1
        self.at = end

    @property
    def blank(self) -> bool:
        return self.at == len(self.line)

    @property
    def indent(self) -> int:
        return self.column - self.base

    def match(self, pattern: re.Pattern[str]) -> re.Match[str] | None:
        return pattern.match(self.line, self.at)

    def take_quote(self) -> bool:
        """Read ``>`` and the space after it, if they are next."""
        if self.indent > 3 or not self.line.startswith(">", self.at):
            return False
        self.at += 1
        self.column += 1
        self.base = self.column + (self.line[self.at : self.at + 1] in (" ", "\t"))
        self._skip_space()
        return True

    def take_marker(self, marker: re.Match[str]) -> int:
        """Read a list marker. Returns the width of the indent of its item."""
        before = self.base
        self.column += marker.end() - self.at
        self.at = marker.end()
        self.base = self.column + 1
        self._skip_space()
        if not self.blank and self.indent < 4:
            self.base = self.column
        return self.base - before


def _enter(line: _Line, containers: list[int]) -> int:
    """Read the open containers that go on in *line*. Returns how many do."""
    for number, width in enumerate(containers):
        if width == _QUOTE:
            if not line.take_quote():
                return number
        elif line.blank or line.indent >= width:
            line.base += width
        else:
            return number
    return len(containers)


def _starts_block(line: _Line, in_paragraph: bool) -> bool:
    """Whether *line* begins something new, so it does not continue a paragraph.

    *in_paragraph*: the paragraph is in the same container. There, only a list item with
    text begins a list, and only one with the number 1.
    """
    if line.indent > 3:
        return False
    if line.line.startswith(">", line.at):
        return True
    if any(line.match(pattern) for pattern in (_BLOCK_LINE, _NOTE, _NOTE_TEXT, _FENCE)):
        return True
    if any(line.match(begin) for begin, _ in _HTML):
        return True
    marker = line.match(_LIST_MARKER)
    if marker is None or not in_paragraph:
        return marker is not None
    has_text = _SPACE.match(line.line, marker.end()).end() < len(line.line)  # type: ignore[union-attr]
    return has_text and (marker[0] in "-+*" or int(marker[0][:-1]) == 1)


def code_blocks(markdown: str) -> Iterator[tuple[int, int]]:
    """The start and end of each run of code lines in *markdown*, fenced or indented.

    Code in a list item, a quote or a note counts too; it ends with them. Code spans are
    not reported. The text is read once, line by line.
    """
    containers: list[int] = []
    fence = ""  # the marker of the open fenced block
    paragraph = html = False
    html_end: re.Pattern[str] | None = None
    begin = end = position = 0
    for text in markdown.split("\n"):
        start, position = position, min(position + len(text) + 1, len(markdown))
        line = _Line(text)
        entered = _enter(line, containers)
        same = entered == len(containers)
        code = False
        if fence and same:
            code = True
            if line.indent <= 3 and text.startswith(fence, line.at):
                if not text[line.at :].rstrip().strip(fence[0]):
                    fence = ""
        elif html and same and not (html_end is None and line.blank):
            html = html_end is None or not html_end.search(text, line.at)
        elif paragraph and same and line.indent <= 3 and line.match(_UNDERLINE):
            paragraph = False
        elif not line.blank and paragraph and not _starts_block(line, same):
            pass  # the paragraph goes on, also without the marks of its containers
        else:
            fence, paragraph, html = "", False, False
            del containers[entered:]
            while not line.blank:
                if line.indent > 3:
                    code = True
                elif len(containers) >= _MAX_DEPTH:
                    paragraph = True
                elif line.take_quote():
                    containers.append(_QUOTE)
                    continue
                elif line.match(_BLOCK_LINE):
                    pass
                elif note := line.match(_NOTE_TEXT):
                    containers.append(line.indent + 4)
                    paragraph = bool(text[note.end() :].strip())
                elif line.match(_NOTE):
                    containers.append(line.indent + 4)
                elif marker := line.match(_LIST_MARKER):
                    containers.append(line.take_marker(marker))
                    continue
                elif opening := line.match(_FENCE):
                    fence, code = opening[0], True
                elif tag := next((found for found in _HTML if line.match(found[0])), None):
                    html_end = tag[1]
                    html = html_end is None or not html_end.search(text, line.at)
                elif line.match(_LONE_TAG):
                    html, html_end = True, None
                else:
                    paragraph = True
                break
        if code:
            if start != end:
                if begin < end:
                    yield begin, end
                begin = start
            end = position
    if begin < end:
        yield begin, end


def change_outside_code(markdown: str, change: Callable[[str], str]) -> str:
    """*markdown* with *change* done on each part between its code blocks."""
    parts: list[str] = []
    done = 0
    for start, end in code_blocks(markdown):
        parts += change(markdown[done:start]), markdown[start:end]
        done = end
    parts.append(change(markdown[done:]))
    return "".join(parts)
