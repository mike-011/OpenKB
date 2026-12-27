"""Tell a JSON answer of a model from a Markdown one (#610).

The first character does not answer this: ``[Title](url)``, ``[TOC]``, ``[x]``
and ``[1] Vaswani et al.`` are Markdown. ``json_repair`` does not answer it
either: it finds a list or an object in almost any prose. An answer is JSON only
if it parses as JSON, or if it starts as an object and the repair finds one of
the keys that the prompts ask for. Everything else is prose and is kept whole.
"""

from __future__ import annotations

import json
import re
from typing import Any

# Decides whether a text that is not strict JSON was meant as an answer object.
_ANSWER_KEYS = frozenset({"content", "description"})
_OBJECT_START_RE = re.compile(r"(?:\[\s*)?\{\s*[\"'“]\w+[\"'”]\s*:")
_FENCE_RE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)(?:\r?\n[ \t]*```)?\s*\Z", re.S | re.I)
# A line that starts like this is a part of a page, not a remark of the model.
_MARKUP_RE = re.compile(r"[ \t]*(?:[#>|*+\-\[{`~=!<]|\d+[.)])")
_MAX_REMARK = 300
_DECODER = json.JSONDecoder(strict=False)  # raw line breaks inside strings are common


def _is_remark(text: str) -> bool:
    """Whether ``text`` is only a short remark around the JSON, or empty."""
    text = text.strip().removeprefix("```")
    lines = [line for line in text.splitlines() if line.strip()]
    return (
        len(text) <= _MAX_REMARK
        and len(lines) <= 3
        and not any(_MARKUP_RE.match(line) for line in lines)
    )


def _unfence(text: str) -> str:
    match = _FENCE_RE.match(text)
    return match[1].strip() if match else text


def _strict(text: str) -> tuple[bool, Any]:
    """Read one or more JSON values, with at most a short remark behind them."""
    values: list[Any] = []
    rest = text
    while rest.startswith(("{", "[")):
        try:
            value, end = _DECODER.raw_decode(rest)
        except (ValueError, RecursionError):
            break
        values.append(value)
        rest = rest[end:].strip()
    if not values:
        return False, None
    value = values[0] if len(values) == 1 else values
    if not rest:
        return True, value
    return (True, value) if _is_whole_answer(value) and _is_remark(rest) else (False, None)


def _single(value: Any) -> Any:
    """Unwrap ``[{...}]``: some models put the object in a list."""
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        return value[0]
    return value


def _is_whole_answer(value: Any) -> bool:
    """Whether ``value`` is an object with every key that the prompts ask for."""
    value = _single(value)
    return isinstance(value, dict) and value.keys() >= _ANSWER_KEYS


def _read(text: str) -> tuple[bool, Any]:
    text = _unfence(text)
    is_json, value = _strict(text)
    if is_json or not _OBJECT_START_RE.match(text):
        return is_json, value
    try:
        _DECODER.raw_decode(text)
    except (ValueError, RecursionError):
        pass
    else:
        return False, None  # a whole object with a page of prose behind it
    from json_repair import repair_json

    try:
        value = json.loads(repair_json(text))
    except (ValueError, RecursionError):
        return False, None
    # The repair drops what stands behind the object; a page there is prose. In
    # an object without its last brace the text behind "}" is still in the value.
    _, brace, behind = text.rpartition("}")
    if brace and not _is_remark(behind):
        words = re.findall(r"\w+", behind)
        if not words or words[-1] not in json.dumps(value, ensure_ascii=False):
            return False, None
    obj = _single(value)
    is_answer = isinstance(obj, dict) and not _ANSWER_KEYS.isdisjoint(obj)
    return (True, value) if is_answer else (False, None)


def read_answer(raw: str) -> tuple[bool, Any]:
    """Return ``(is_json, value)`` for the answer of a model; never raises.

    ``value`` is a dict or a list; ``[{...}]`` is unwrapped. For prose the
    result is ``(False, None)``. An introduction before the JSON is skipped only
    if it is a short remark and the object has both keys that the prompts ask
    for. So a page that shows a JSON example stays a page.
    """
    text = raw.strip()
    is_json, value = _read(text)
    if is_json:
        return True, _single(value)
    start = re.search(r"```(?:json)?[ \t]*\r?\n\s*[\[{]|[\[{]", text, re.I)
    if start and start.start() and _is_remark(text[: start.start()]):
        is_json, value = _read(text[start.start() :])
        if is_json and _is_whole_answer(value):
            return True, _single(value)
    return False, None
