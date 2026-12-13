"""Accuracy checks for SECURITY.md (issue #177).

The security policy is prose, and prose drifts from reality: it once
promised dedicated issue templates that never existed (only `task.md`
is there) and said nothing about supported versions. These checks pin
the two claims to what the repository actually has.

Convention they rely on: when SECURITY.md names an issue template, the
name is written in bold — "the **Task** template".
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SECURITY_MD = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
ISSUE_TEMPLATE_DIR = REPO_ROOT / ".github" / "ISSUE_TEMPLATE"

_NAMED_TEMPLATE_RE = re.compile(r"\*\*(?P<name>[A-Z][\w -]{0,40})\*\*\s+(?:issue\s+)?template\b")


def _issue_template_names() -> set[str]:
    """Frontmatter `name:` values of every issue template in the repo."""
    names = set()
    for path in sorted(ISSUE_TEMPLATE_DIR.glob("*.md")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("name:"):
                names.add(line.removeprefix("name:").strip())
                break
    return names


def test_supported_versions_are_stated():
    assert "supported versions" in SECURITY_MD.lower()


def test_named_issue_templates_exist():
    named = _NAMED_TEMPLATE_RE.findall(SECURITY_MD)
    assert named, (
        "SECURITY.md must point non-vulnerability reports at a concrete "
        "issue template (bold, like `**Task** template`) instead of "
        "promising templates that may not exist"
    )
    existing = _issue_template_names()
    for name in named:
        assert name in existing, (
            f"SECURITY.md names template {name!r}, "
            f"but .github/ISSUE_TEMPLATE has {sorted(existing)}"
        )
