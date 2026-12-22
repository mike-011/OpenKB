"""Keep the docs/.gitignore allowlist honest: every ``!entry`` line must name
a path that exists.

docs/ is default-closed (see the header comment in docs/.gitignore): content
reaches git only through an explicit allowlist entry. When an allowlisted doc
is deleted, its entry goes stale — git ignores nothing wrong, but the
allowlist stops being a trustworthy registry of published docs and quietly
re-opens the door to a dead doc being added back. Failure messages carry
remediation (rule + why + how to fix) so the guidance lands directly in agent
context (pattern: tests/test_file_size.py).
"""

from __future__ import annotations

import re
from pathlib import Path

import openkb

# Resolve the repo root from the imported module (not path math relative to
# this file) so the gate cannot go silently vacuous if this test file moves.
_REPO_ROOT = Path(openkb.__file__).resolve().parent.parent
_GITIGNORE = _REPO_ROOT / "docs" / ".gitignore"

_GLOB_CHARS = re.compile(r"[*?[]")


def _allowlist_entries(gitignore: Path) -> list[str]:
    """Negated (``!...``) patterns — the lines that re-include docs/ content."""
    entries: list[str] = []
    for raw in gitignore.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("!"):
            entries.append(line[1:])
    return entries


def _static_prefix(pattern: str) -> str:
    """Longest leading directory of a glob pattern without wildcard chars.

    ``local-llm/**/*.md`` -> ``local-llm``: matches must live under this
    prefix, so the prefix itself has to exist. An empty result means there is
    no directory constraint to check.
    """
    match = _GLOB_CHARS.search(pattern)
    head = pattern[: match.start()] if match else pattern
    if "/" in head:
        return head[: head.rindex("/")].rstrip("/")
    return ""


def _stale_entries(docs_dir: Path, entries: list[str]) -> list[str]:
    """Entries that re-include nothing because the path they name is gone."""
    stale: list[str] = []
    for pattern in entries:
        if _GLOB_CHARS.search(pattern):
            prefix = _static_prefix(pattern)
            if prefix and not (docs_dir / prefix).exists():
                stale.append("!" + pattern)
        elif not (docs_dir / pattern).exists():
            stale.append("!" + pattern)
    return stale


def test_entry_for_missing_file_is_flagged(tmp_path):
    (tmp_path / ".gitignore").write_text("*\n!here.md\n!ghost.md\n")
    entries = _allowlist_entries(tmp_path / ".gitignore")
    (tmp_path / "here.md").write_text("# doc\n")
    assert _stale_entries(tmp_path, entries) == ["!ghost.md"]


def test_entries_for_existing_paths_pass(tmp_path):
    (tmp_path / "doc.md").write_text("# doc\n")
    (tmp_path / "bench").mkdir()
    entries = ["doc.md", "bench/", "bench/**/*.md", "bench/**/*.json"]
    assert _stale_entries(tmp_path, entries) == []


def test_glob_entry_is_flagged_when_static_prefix_is_gone(tmp_path):
    entries = ["gone/**/*.md"]
    assert _stale_entries(tmp_path, entries) == ["!gone/**/*.md"]


def test_no_allowlist_entry_is_stale():
    assert _GITIGNORE.exists(), f"expected {_GITIGNORE} to exist"
    entries = _allowlist_entries(_GITIGNORE)
    assert entries, f"no allowlist entries in {_GITIGNORE} — the scan would be vacuous"
    stale = _stale_entries(_GITIGNORE.parent, entries)
    if stale:
        lines = "\n".join(f"  - {entry}" for entry in stale)
        raise AssertionError(
            f"These docs/.gitignore allowlist entries name deleted paths:\n{lines}\n\n"
            "How to fix: remove the stale `!name` line from docs/.gitignore (or "
            "restore the file it names). The allowlist is the registry of "
            "published docs/ content — every entry must name a path that exists "
            "(see the header comment in docs/.gitignore)."
        )
