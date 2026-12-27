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


def kv_line(key: str, value: str) -> str:
    """Render ``key: "value"`` with the value JSON-quoted (always single-line).

    JSON strings are a strict subset of YAML: always single-line, always
    correctly escaped (newlines, quotes, colons, control chars), and never
    auto-promoted to a block scalar.
    """
    return f"{key}: {json.dumps(value, ensure_ascii=False)}"


def list_line(key: str, items) -> str:
    """Render ``key: ["a", "b"]`` as JSON-style YAML (always single-line)."""
    return f"{key}: {json.dumps(list(items), ensure_ascii=False)}"


def block(lines: list[str]) -> str:
    """Assemble a complete frontmatter block (with delimiters + trailing blank)."""
    return "---\n" + "\n".join(lines) + "\n---\n\n"


def parse_list_value(line: str) -> list[str] | None:
    """Parse the right-hand side of ``key: [...]`` into a list of strings.

    Returns ``None`` when the value cannot be interpreted as a list — callers
    treat that as "leave the frontmatter alone".
    """
    colon = line.find(":")
    if colon == -1:
        return None
    try:
        parsed = yaml.safe_load(line[colon + 1 :])
    except yaml.YAMLError:
        return None
    if not isinstance(parsed, list):
        return None
    return [str(x) for x in parsed]


# A line that starts the next key: a name, quoted or not, and a colon. Anything
# else after a list ("-item" without the space, "* item") is not understood.
_KEY_LINE_RE = re.compile(r"""(?:"[^"]+"|'[^']+'|\w[\w .-]*):(?:\s|$)""")


def is_key_line(line: str, key: str) -> bool:
    """True when ``line`` starts the value of ``key``; the key may be quoted (#848)."""
    return re.match(rf"""\s*(["']?){re.escape(key)}\1\s*:""", line) is not None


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
        indent = len(line) - len(line.lstrip())
        end = start + 1  # after the last item: what follows it belongs to the next key
        entries: list[str] = []
        for i in range(start + 1, len(fm_lines)):
            entry = fm_lines[i].strip()
            if not entry or entry.startswith("#"):
                continue
            if entry == "-" or entry.startswith("- "):
                entries.append(entry[1:].strip())
                end = i + 1
            elif len(fm_lines[i]) - len(fm_lines[i].lstrip()) > indent:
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
    ``---`` or no line-anchored closing ``---``. Because the closing delimiter
    must start a line (``\\n---``), a ``---`` inside a quoted value is ignored.
    """
    if not text.startswith("---"):
        return None
    nl = text.find("\n---", 3)
    if nl == -1:
        return None
    after = text.find("\n", nl + 1)  # newline ending the closing '---' line
    if after == -1:
        return text, ""
    return text[: after + 1], text[after + 1 :]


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
        data = yaml.safe_load(inner)
    except yaml.YAMLError:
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
