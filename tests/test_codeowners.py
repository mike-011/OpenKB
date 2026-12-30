"""`.github/CODEOWNERS` covers what can run code in CI or steer the agents (#1173)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import openkb

_ROOT = Path(openkb.__file__).resolve().parents[1]
_LINES = [
    line.split()
    for line in (_ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8").splitlines()
    if line and not line.startswith("#")
]


def _owners(path: str) -> list[str]:
    """As GitHub reads it: the last line that matches counts."""
    found: list[str] = []
    for pattern, *owners in _LINES:
        name = pattern.removeprefix("/")
        if path == name or (name.endswith("/") and path.startswith(name)):
            found = owners
    return found


@pytest.mark.parametrize("pattern", [line[0] for line in _LINES])
def test_every_line_names_something_that_exists(pattern):
    """After a rename the file would silently have no owner any more."""
    assert re.fullmatch(r"/[\w./-]+", pattern), "keep to plain paths from the root"
    path = _ROOT / pattern.removeprefix("/")
    assert path.is_dir() if pattern.endswith("/") else path.is_file()


@pytest.mark.parametrize(
    "path",
    [
        ".github/CODEOWNERS",
        ".github/workflows/publish.yml",
        "scripts/commit_lint.py",
        "pyproject.toml",
        "uv.lock",
        "frontend/package-lock.json",
        "Dockerfile",
        "openkb/api_security.py",
        "AGENTS.md",
        "docs/golden-principles.md",
    ],
)
def test_the_owner_approves_sensitive_files(path):
    assert _owners(path) == ["@mike-011"]
