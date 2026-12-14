"""Enforce a per-module line limit so files stay legible to agents.

Failure messages carry remediation (rule + why + how to fix) so the guidance
lands directly in agent context. The gate covers every source file in the
repository - `openkb/` first, but also tests, benchmarks, scripts and the
frontend (review finding #214: a gate that scans one directory invites the
oversized modules to move). Existing over-limit files are grandfathered
below, each with a reason; maintainers additionally track them in
docs/internal/tech-debt.md (maintainer-local, not in git).
"""

from __future__ import annotations

import os
from pathlib import Path

import openkb

LIMIT = 800
# Resolve the package from the imported module (not path math relative to this
# file) so the gate cannot go silently vacuous if this test file moves.
_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent

# Source extensions the limit applies to (languages with "modules" in this
# repo). Add one when a new language arrives.
_SOURCE_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".mjs"}
# Directory names never scanned: dependency trees, build output and caches.
# "web" is openkb/web - the git-ignored built SPA bundle that ships in the
# wheel (minified bundles are not modules anyone edits).
_SKIP_DIRS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    ".worktrees",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "venv",
    "web",
}

# Grandfathered: existing debt. Keys are posix paths relative to the repo
# root; add a brief reason comment with every new entry.
_GRANDFATHERED = {
    "openkb/cli.py",  # monolithic Click entry point; split into command groups
    "openkb/agent/compiler.py",  # LLM wiki compiler; split into focused units
    "openkb/agent/chat.py",  # chat loop; extract cohesive concerns
    # Below: pre-existing over-limit files surfaced when the gate widened
    # beyond openkb/ (#214, this change). Split them by concern over time.
    "benchmarks/model_suite.py",  # harness + reporting; split by concern
    "frontend/src/components/KbSettingsSheet.tsx",  # settings sheet; split panels
    "frontend/src/pages/KbDetail.tsx",  # KB page; split panels/data loading
    "tests/test_add_command.py",  # add-command test module; split by concern
    "tests/test_api.py",  # REST API test module; split by endpoint group
    "tests/test_compiler.py",  # compiler test module; split by pipeline stage
    "tests/test_ollama_adapter.py",  # adapter test module; split by concern
    "tests/test_remove.py",  # remove-command test module; split by concern
}


def _line_count(path: Path) -> int:
    # Physical lines; splitlines() handles \n, \r\n, and bare \r alike, so an
    # unusual line-ending style cannot under-count and slip past the gate.
    return len(path.read_bytes().splitlines())


def _source_files(root: Path) -> list[Path]:
    """Every scan-eligible source file under root, dependency trees pruned."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        # Prune during the walk: rglob would descend into node_modules & co.
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix in _SOURCE_SUFFIXES:
                found.append(path)
    return found


def _files_over_limit(
    root: Path, files: list[Path], limit: int, grandfathered: set[str]
) -> list[tuple[str, int]]:
    over: list[tuple[str, int]] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        if rel in grandfathered:
            continue
        n = _line_count(path)
        if n >= limit:
            over.append((rel, n))
    return over


def test_detector_flags_oversize(tmp_path):
    (tmp_path / "big.py").write_text("x = 1\n" * 5)
    (tmp_path / "small.py").write_text("x = 1\n" * 2)
    over = _files_over_limit(tmp_path, _source_files(tmp_path), limit=3, grandfathered=set())
    assert [name for name, _ in over] == ["big.py"]


def test_exactly_at_limit_is_flagged(tmp_path):
    # Docs promise modules stay "under" the limit, so a file AT it violates.
    (tmp_path / "edge.py").write_text("x = 1\n" * 3)
    over = _files_over_limit(tmp_path, _source_files(tmp_path), limit=3, grandfathered=set())
    assert [name for name, _ in over] == ["edge.py"]


def test_bare_cr_line_endings_are_counted(tmp_path):
    (tmp_path / "cr.py").write_bytes(b"x = 1\r" * 10)
    assert _line_count(tmp_path / "cr.py") == 10


def test_grandfathered_files_are_exempt(tmp_path):
    (tmp_path / "old.py").write_text("x = 1\n" * 5)
    over = _files_over_limit(tmp_path, _source_files(tmp_path), limit=3, grandfathered={"old.py"})
    assert over == []


def test_scan_covers_every_module_language_and_prunes_junk(tmp_path):
    (tmp_path / "src.tsx").write_text("x\n" * 5)
    (tmp_path / "helper.mjs").write_text("x\n" * 5)
    (tmp_path / "notes.txt").write_text("x\n" * 500)
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "vendor.js").write_text("x\n" * 500)
    over = _files_over_limit(tmp_path, _source_files(tmp_path), limit=3, grandfathered=set())
    assert [name for name, _ in over] == ["helper.mjs", "src.tsx"]


def test_no_module_exceeds_limit():
    files = _source_files(_REPO_ROOT)
    assert files, f"no source files found under {_REPO_ROOT} - the scan would be vacuous"
    suffixes = {p.suffix for p in files}
    assert _SOURCE_SUFFIXES & suffixes == _SOURCE_SUFFIXES, (
        f"expected every scanned suffix {_SOURCE_SUFFIXES} to occur in the "
        f"repo, found only {suffixes} - a missing language is silently "
        "outside the gate"
    )
    over = _files_over_limit(_REPO_ROOT, files, LIMIT, _GRANDFATHERED)
    if over:
        lines = "\n".join(f"  - {rel}: {n} lines" for rel, n in over)
        raise AssertionError(
            f"These modules reach or exceed the {LIMIT}-line limit:\n{lines}\n\n"
            "How to fix: split cohesive groups into focused modules by "
            "responsibility (see docs/golden-principles.md#file-size). To "
            "grandfather an existing file instead, add its repo-relative path "
            "to _GRANDFATHERED in this test with a brief reason comment. "
            "(Maintainers additionally log grandfathered files in "
            "docs/internal/tech-debt.md — maintainer-local, not in git.)"
        )
