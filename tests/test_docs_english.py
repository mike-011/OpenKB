"""Markdown in this repository is in English (CONTRIBUTING.md, #172).

The published leaderboard sat in Russian until an audit noticed it. Same
mechanical proxy as tests/test_message_lint.py, narrowed to Cyrillic: that is
the script that actually slipped in. Files that legitimately quote non-English
text are listed with the reason.
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_CYRILLIC = re.compile(r"[\u0400-\u04FF]")

_QUOTES_NON_ENGLISH = (
    # Generated bench reports list the multilingual prompts verbatim.
    "docs/local-llm/*/*/report.md",
    # The suite's judge rules are explained with Russian and Ukrainian examples.
    "benchmarks/README.md",
)


def _tracked_markdown() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "*.md"], cwd=_REPO_ROOT, capture_output=True, check=True
    )
    return [name for name in out.stdout.decode().split("\0") if name]


def test_markdown_outside_the_allowlist_has_no_cyrillic():
    names = _tracked_markdown()
    assert "docs/local-llm/README.md" in names, "scan would be vacuous"
    problems = []
    for name in names:
        if any(fnmatch.fnmatch(name, pattern) for pattern in _QUOTES_NON_ENGLISH):
            continue
        for number, line in enumerate(
            (_REPO_ROOT / name).read_text(encoding="utf-8").splitlines(), start=1
        ):
            if _CYRILLIC.search(line):
                problems.append(f"{name}:{number}")
    assert not problems, (
        "Cyrillic text in Markdown; this repository is in English (CONTRIBUTING.md, #172). "
        "Translate it, or add the file to _QUOTES_NON_ENGLISH with the reason if it must "
        f"quote another language: {problems[:10]} ({len(problems)} lines)"
    )
