"""Tell a JSON answer of a model from a Markdown one (#610).

The first character does not answer this: ``[Title](url)``, ``[TOC]``, ``[x]``
and ``[1] Vaswani et al.`` are Markdown. ``json_repair`` does not answer it
either: it finds a list or an object in almost any prose. An answer is JSON if it
is JSON as a whole, or if an object with the keys that the prompts ask for stands
in it with only an introduction or a remark around it. Everything else is prose
and is kept whole.
"""

from __future__ import annotations

import json
import re
from itertools import islice
from typing import Any, NamedTuple

_ANSWER_KEYS = frozenset({"content", "description"})
# The start of an object, also with a comment, without quotes or in a list.
_COMMENT = r"(?://[^\n]*\n|/\*[^*]{0,500}\*/)"
_OBJECT_START_RE = re.compile(rf"(?:\[\s*)?\{{\s*(?:{_COMMENT}\s*)*[\"'“]?\w+[\"'”]?\s*:")
# Tried last: the first key of the object may be broken.
_BARE_START_RE = re.compile(r"(?:\[\s*)?\{")
_FIRST_KEY_RE = re.compile(rf"\{{\s*(?:{_COMMENT}\s*)*[\"'“]?(?:content|description)\b")
_KEY_RE = re.compile(r"\b(?:content|description)\b")
_QUOTED_CONTENT_RE = re.compile(r"content[\"'”]?(?:\s*:\s*|\s+)[\"'“]")
_THINKING_RE = re.compile(r"\A\s*(?:<think(?:ing)?>)?.*?</think(?:ing)?>\s*", re.S | re.I)
_FENCE_BEFORE_RE = re.compile(r"[`~]{3,}[ \t]*\w*\s*\Z")
_LEFT_OVER = "`~]};, \t\r\n"  # a closing fence or bracket too many
_HEADING_RE = re.compile(r"^ {0,3}#{1,6}[ \t]", re.M)
_MAX_REMARK = 300
_MAX_INTRODUCTION = 2000
_MAX_CANDIDATES = 3  # of each kind; the repair of a large broken text is slow
_DECODER = json.JSONDecoder(strict=False)  # raw line breaks inside strings are common


class _Found(NamedTuple):
    value: Any
    before: str
    size: int
    behind: str


def _strict_whole(text: str) -> tuple[bool, Any]:
    """Read a text that is nothing but one or more JSON objects or arrays."""
    values: list[Any] = []
    while text.startswith(("{", "[")):
        try:
            value, end = _DECODER.raw_decode(text)
        except (ValueError, RecursionError):
            return False, None
        values.append(value)
        text = text[end:].strip()
    if not values or text:
        return False, None
    if len(values) == 1:
        return True, values[0]
    # Two versions of the answer: the later one counts, as it always did.
    versions = [v for v in map(_single, values) if _is_complete(v)]
    return True, versions[-1] if versions else values


def _single(value: Any) -> Any:
    """Unwrap ``[{...}]``: some models put the object in a list."""
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        return value[0]
    return value


def _is_complete(value: Any) -> bool:
    return isinstance(value, dict) and value.keys() >= _ANSWER_KEYS


def _object_at(text: str, start: int) -> _Found | None:
    """The answer object that starts at ``start``, repaired if it is broken."""
    rest = text[start:]
    try:
        value, end = _DECODER.raw_decode(rest)
    except (ValueError, RecursionError):
        from json_repair import repair_json

        try:
            value = json.loads(repair_json(rest))
        except (ValueError, RecursionError):
            return None
        # The repair drops what stands behind the object. In an object without
        # its last brace the text behind the last "}" is still in the value, if
        # that value has a quote at its start; ``{"content": x} is ...`` has not.
        end = rest.rfind("}") + 1 or len(rest)
        words = re.findall(r"\w+", rest[end:])
        is_quoted = _QUOTED_CONTENT_RE.search(rest) is not None
        if is_quoted and words and words[-1] in json.dumps(value, ensure_ascii=False):
            end = len(rest)
    value = _single(value)
    if not isinstance(value, dict) or _ANSWER_KEYS.isdisjoint(value):
        return None
    before = _FENCE_BEFORE_RE.sub("", text[:start]).strip()
    return _Found(value, before, end, rest[end:].strip(_LEFT_OVER))


def _is_the_answer(found: _Found) -> bool:
    """Whether the text around the object is no page of its own.

    A page has headings, an introduction has none. An object with both keys is
    what the prompts ask for, so it may be shorter than its introduction.
    """
    outside = len(found.before) + len(found.behind)
    if _HEADING_RE.search(found.behind) or len(found.behind) > max(_MAX_REMARK, found.size):
        return False
    is_complete = _is_complete(found.value)
    if _HEADING_RE.search(found.before):
        return is_complete and not found.behind and outside <= found.size
    if is_complete:
        return len(found.before) <= max(_MAX_INTRODUCTION, found.size)
    return outside <= max(_MAX_REMARK, found.size)


def read_answer(raw: str) -> tuple[bool, Any]:
    """Return ``(is_json, value)`` for the answer of a model; never raises.

    ``value`` is a dict or a list; ``[{...}]`` is unwrapped. For prose the
    result is ``(False, None)``.
    """
    text = _THINKING_RE.sub("", raw.lstrip("\ufeff"), count=1).strip()
    if fence := re.match(r"```(?:json)?[ \t]*\r?\n", text, re.I):
        text = text[fence.end() :].removesuffix("```").strip()
    is_json, value = _strict_whole(text)
    if is_json:
        return True, _single(value)
    starts, known, bare = (
        [m.start() for m in islice(pattern.finditer(text), _MAX_CANDIDATES)]
        for pattern in (_OBJECT_START_RE, _FIRST_KEY_RE, _BARE_START_RE)
    )
    for start in dict.fromkeys(sorted(starts + known) + bare):
        found = _object_at(text, start) if _KEY_RE.search(text, start) else None
        if found is None or not _is_the_answer(found):
            continue
        later = _OBJECT_START_RE.search(found.behind)
        version = _object_at(found.behind, later.start()) if later else None
        if version and _is_complete(version.value):
            return True, version.value  # the later of two versions
        return True, found.value
    return False, None
