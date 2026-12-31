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


def _matches(pattern: str, path: str) -> bool:
    """As GitHub reads the two forms that the file uses."""
    if pattern.startswith("/"):
        return f"/{path}".startswith(pattern) if pattern.endswith("/") else f"/{path}" == pattern
    # A bare name counts in every folder.
    return f"/{pattern}" in f"/{path}" if pattern.endswith("/") else path.split("/")[-1] == pattern


def _owners(path: str) -> list[str]:
    found: list[str] = []
    for pattern, *owners in _LINES:
        if _matches(pattern, path):
            found = owners  # the last line that matches counts
    return found


@pytest.mark.parametrize("pattern", [line[0] for line in _LINES])
def test_every_line_is_a_place_that_exists_or_a_bare_name(pattern):
    """After a rename the file would silently have no owner any more."""
    if not pattern.startswith("/"):
        assert re.fullmatch(r"[\w.-]+/?", pattern)
        return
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
        "openkb/agent/CLAUDE.md",
        "frontend/.claude/settings.json",
        "frontend/.npmrc",
        "docs/golden-principles.md",
    ],
)
def test_the_owner_approves_sensitive_files(path):
    assert _owners(path) == ["@mike-011"]


def test_ordinary_files_have_no_owner():
    for path in ("openkb/cli.py", "tests/test_cli.py", "docs/container.md", "frontend/src/App.tsx"):
        assert _owners(path) == []
