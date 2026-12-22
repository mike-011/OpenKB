"""Data-hygiene gate for docs prose (golden-principles rule #77).

Regression guard for #231: literal Telegram topic numbers must never appear
in ``docs/task-events-notify.md`` — destination identifiers live in the
workflows' env blocks, not in documentation. The doc's inline-code example
placeholders are intentionally exempt (a backticked number is a documented
fake value, not a leak).
"""

from __future__ import annotations

import re
from pathlib import Path

import openkb

# Resolve the repo root through the imported package (same trick as
# tests/test_file_size.py) so the gate cannot go silently vacuous on a move.
_REPO_ROOT = Path(openkb.__file__).resolve().parent.parent
_DOC = _REPO_ROOT / "docs" / "task-events-notify.md"

# A bare "thread" immediately followed by digits. The documented placeholder
# writes its number inside inline code, so it cannot match this pattern.
_THREAD_LITERAL = re.compile(r"thread \d+")


def _thread_literals(text: str) -> list[str]:
    return sorted(set(_THREAD_LITERAL.findall(text)))


def test_detector_catches_prose_literals_but_not_code_spans(tmp_path):
    doc = tmp_path / "doc.md"
    doc.write_text(
        "topic (thread 42 — split from thread 7)\nplaceholder: thread `111`.\n",
        encoding="utf-8",
    )
    assert _thread_literals(doc.read_text(encoding="utf-8")) == ["thread 42", "thread 7"]


def test_task_events_doc_prose_has_no_literal_thread_numbers():
    assert _DOC.is_file(), f"expected {_DOC} to exist — the gate would be vacuous"
    found = _thread_literals(_DOC.read_text(encoding="utf-8"))
    assert found == [], (
        "docs/task-events-notify.md names literal Telegram topic numbers in "
        f"prose: {found}. Data-hygiene rule #77 (docs/golden-principles.md): "
        "infrastructure identifiers must never land in this repo. Replace the "
        "numbers with generic wording and point at the workflows' env blocks."
    )
