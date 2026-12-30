"""Shared helpers for the YAML frontmatter blocks of OpenKB wiki pages.

Single source of truth for building, splitting, parsing, and mutating the
``---`` frontmatter used by summaries / concepts / entities. The closing
delimiter is always matched at the start of a line (``\\n---``), so a ``---``
that appears inside a quoted value never truncates the block — the failure
mode that ad-hoc ``text.find("---", 3)`` parsing was prone to.
"""

from __future__ import annotations

import json
import re

import yaml

# Frontmatter delimiters are lines of their own (#612).
_OPENING_RE = re.compile(r"---[ \t]*\r?\n")
_CLOSING_RE = re.compile(r"\n---[ \t]*(?:\r?\n|\Z)")
# A block of a model that is not valid YAML, for example with a second colon in
# an unquoted title: keys of a page at the start of the lines, no blank line.
_BROKEN_BLOCK_RE = re.compile(
    r"---[ \t]*\r?\n(?:(?:title|type|description|sources|aliases|tags)[ \t]*:[^\n]*\n"
    r"(?:(?:[ \t]+|-[ \t])[^\s][^\n]*\n)*)+---[ \t]*(?:\r?\n|\Z)"
)


def _json_utf8(value) -> str:
    """JSON that can be written as UTF-8: half of a character pair stays an escape (#894)."""
    text = json.dumps(value, ensure_ascii=False)
    return re.sub("[\ud800-\udfff]", lambda half: f"\\u{ord(half[0]):04x}", text)


def kv_line(key: str, value: str) -> str:
    """Render ``key: "value"`` with the value JSON-quoted (always single-line).

    JSON strings are a strict subset of YAML: always single-line, always
    correctly escaped (newlines, quotes, colons, control chars), and never
    auto-promoted to a block scalar.
    """
    return f"{key}: {_json_utf8(value)}"


def list_line(key: str, items) -> str:
    """Render ``key: ["a", "b"]`` as JSON-style YAML (always single-line)."""
    return f"{key}: {_json_utf8(list(items))}"


def block(lines: list[str]) -> str:
    """Assemble a complete frontmatter block (with delimiters + trailing blank)."""
    return "---\n" + "\n".join(lines) + "\n---\n\n"


def load_yaml(text: str) -> object:
    """The value of a piece of page frontmatter; ``ValueError`` with the reason if it has none.

    For a wrong value PyYAML raises whatever its constructor hits, not a
    ``YAMLError``: ``ValueError`` for the date 2026-02-30, ``KeyError`` for
    ``!!bool x``, ``RecursionError`` for a list that is nested too deep (#849).
    """
    try:
        return yaml.safe_load(text)
    except (yaml.YAMLError, ValueError) as exc:
        raise ValueError(str(exc)) from exc
    except Exception as exc:
        raise ValueError(repr(exc)) from exc


def parse_list_value(line: str) -> list[str] | None:
    """Parse the right-hand side of ``key: [...]`` into a list of strings.

    Returns ``None`` when the value cannot be interpreted as a list — callers
    treat that as "leave the frontmatter alone".
    """
    colon = line.find(":")
    if colon == -1:
        return None
    try:
        parsed = load_yaml(line[colon + 1 :])
    except ValueError:
        return None
    if not isinstance(parsed, list):
        return None
    return [str(x) for x in parsed]


# A line that starts the next key: a name, quoted or not, and a colon. Anything
# else after a list ("-item" without the space, "* item") is not understood.
_KEY_LINE_RE = re.compile(r"""(?:"[^"]+"|'[^']+'|\w[\w .-]*):(?:\s|$)""")


def is_key_line(line: str, key: str) -> bool:
    """True when ``line`` starts the value of ``key``; the key may be quoted (#848).

    Only at the start of the line: an indented line belongs to another key (#877).
    """
    return re.match(rf"""(["']?){re.escape(key)}\1\s*:""", line) is not None


def find_list(fm_lines: list[str], key: str) -> tuple[int, int, list[str]] | None:
    """Find the list ``key`` in frontmatter lines: ``(start, end, items)``.

    ``fm_lines[start:end]`` are the lines that hold the list, so a caller can
    replace them with one :func:`list_line`. Both YAML forms are read (#611):
    ``key: ["a", "b"]`` on one line, and the form over several lines that
    editors such as Obsidian write::

        key:
          - a
          - b

    Blank lines and ``#`` comment lines between the items belong to the list
    (and are gone when it is written back on one line).

    Returns ``None`` when there is no ``key:`` line, its value is not a list, or
    the list has a line that is not understood: a list that is read only in
    part would make a caller drop the rest.
    """
    for start, line in enumerate(fm_lines):
        if not is_key_line(line, key):
            continue
        value = line.partition(":")[2].strip()
        if value and not value.startswith("#"):
            items = parse_list_value(line)
            return None if items is None else (start, start + 1, items)
        end = start + 1  # after the last item: what follows it belongs to the next key
        entries: list[str] = []
        for i in range(start + 1, len(fm_lines)):
            entry = fm_lines[i].strip()
            if not entry or entry.startswith("#"):
                continue
            if entry == "-" or entry.startswith("- "):
                entries.append(entry[1:].strip())
                end = i + 1
            elif fm_lines[i][0].isspace():
                return None  # e.g. the second line of a long item
            elif _KEY_LINE_RE.match(entry):
                break  # the next key
            else:
                return None  # e.g. "-item": a list with a slip in it
        return (start, end, [_scalar(e) for e in entries if e]) if entries else None
    return None


def _scalar(text: str) -> str:
    """One YAML scalar as text (quotes removed); the raw text if it is not one."""
    try:
        value = yaml.safe_load(text)
    except Exception:  # an impossible date is a ValueError, not a YAMLError
        return text.strip()
    return text.strip() if isinstance(value, (list, dict)) or value is None else str(value)


def recover_list(text: str, key: str) -> list[str]:
    """The items of the list ``key`` in a page whose frontmatter has no closing ``---``.

    The body may follow the list at once, so the list ends at the first line that
    cannot belong to it. After a blank line only an indented item can: a bullet
    or a heading at the start of a line and an indented block are body text.
    Returns ``[]`` when there is no such list or :func:`find_list` does not
    understand it.
    """
    lines = text.split("\n")
    start = next((i for i, line in enumerate(lines) if is_key_line(line, key)), len(lines))
    end = start + 1
    after_blank = False  # since the last item
    for i in range(start + 1, len(lines)):
        entry = lines[i].strip()
        if not entry:
            after_blank = True
            continue
        if after_blank and not lines[i][0].isspace():
            break
        if entry == "-" or entry.startswith("- "):
            after_blank = False
        elif entry.startswith("#"):
            continue
        elif after_blank or not lines[i][0].isspace():
            break  # the body, also when it starts with an indented block
        end = i + 1
    found = find_list(lines[start:end], key)
    return found[2] if found else []


def split(text: str) -> tuple[str, str] | None:
    """Split ``text`` into ``(frontmatter_block, body)``.

    ``frontmatter_block`` includes both ``---`` delimiters and the newline that
    ends the closing delimiter line; ``body`` is everything after, so
    ``frontmatter_block + body == text`` exactly (lossless).

    Returns ``None`` when ``text`` has no well-formed frontmatter: no leading
    ``---`` line or no closing ``---`` line. Both delimiters must be a line of
    their own (#612): ``----``, ``---|---`` or ``--- text`` are Markdown, not
    delimiters. Because the closing delimiter must start a line, a ``---``
    inside a quoted value is ignored.
    """
    opening = _OPENING_RE.match(text)
    if opening is None:
        return None
    closing = _CLOSING_RE.search(text, opening.end() - 1)
    if closing is None:
        return None
    return text[: closing.end()], text[closing.end() :]


def strip_generated(text: str) -> str:
    """Remove a frontmatter block that a model put in front of its text.

    Only a block that holds YAML keys is removed, or one that has only the keys
    of a page but is not valid YAML. Text that merely starts with
    a horizontal rule and has a second one later is left alone (#612): there
    the "block" is the first part of the page.
    """
    parts = split(text)
    if parts is None or not (parse(parts[0]) or _BROKEN_BLOCK_RE.fullmatch(parts[0])):
        return text
    return parts[1].lstrip("\n")


def parse(text: str) -> dict:
    """Return the frontmatter as a dict (``{}`` when absent or malformed)."""
    parts = split(text)
    if parts is None:
        return {}
    fm_block = parts[0]
    inner = fm_block[3:]  # drop opening '---'
    close = inner.rfind("\n---")  # drop closing '---' line
    if close != -1:
        inner = inner[:close]
    try:
        data = load_yaml(inner)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def set_line(fm_block: str, key: str, value: str) -> str:
    """Set or insert a single scalar ``key:`` line in a frontmatter block.

    Replaces an existing line for ``key``; otherwise inserts it right after the
    opening ``---``. A lambda replacement is used so values containing regex
    backrefs (``\\1``, ``\\g<…>``) are inserted literally.
    """
    line = kv_line(key, value)
    if re.search(rf"^{re.escape(key)}:", fm_block, flags=re.MULTILINE):
        return re.sub(
            rf"^{re.escape(key)}:.*", lambda _m: line, fm_block, count=1, flags=re.MULTILINE
        )
    return fm_block.replace("---\n", f"---\n{line}\n", 1)


def drop_line(fm_block: str, key: str) -> str:
    """Remove any ``key:`` line from a frontmatter block (no-op if absent)."""
    return re.sub(rf"^{re.escape(key)}:.*\n?", "", fm_block, flags=re.MULTILINE)
