"""Enforce a per-module line limit so files stay legible to agents.

Scope is declared, not incidental (Refs #214): the gate covers product and
tooling code — openkb/ (the shipped package), benchmarks/ (benchmark
harness driving the CLI) and scripts/ (repo tooling). tests/ and .github/
are excluded on purpose (test catalogs grow with coverage; CI workflow
glue is sized by the workflows), and every top-level directory holding
*.py must be declared in or out of scope — self-tests pin the
classification, so the scan cannot silently re-narrow the way it did
before #214 (it looked at openkb/ only).

Failure messages carry remediation (rule + why + how to fix) so the guidance
lands directly in agent context. Existing over-limit files are grandfathered
below, each with a reason; maintainers additionally track them in
docs/internal/tech-debt.md (maintainer-local, not in git).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import openkb

LIMIT = 800
# Resolve the package from the imported module (not path math relative to this
# file) so the gate cannot go silently vacuous if this test file moves.
_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent

# Scope declarations (Refs #214). In scope: product and tooling code — the
# modules agents read and maintain. Every top-level directory holding *.py
# must be declared either here or in _OUT_OF_SCOPE_DIRS;
# test_every_directory_with_python_is_declared enforces that classification.
_SCAN_DIRS = ("openkb", "benchmarks", "scripts")
# Deliberately out of scope — excluded on purpose, not by omission:
_OUT_OF_SCOPE_DIRS = {
    "tests": "test catalogs grow with coverage; length is not a focus defect",
    ".github": "CI workflow glue, sized by the workflows it serves",
}

# Scope policy pins (Refs #214). Deliberately literal — NOT derived from the
# constants above — so silently re-classifying a directory flips these tests
# instead of hiding behind them.
_POLICY_SCANNED = ("openkb", "benchmarks", "scripts")
_POLICY_OUT = ("tests", ".github")

# Directory names that hold vendored or build output rather than repo source;
# never counted when classifying directories.
_NOISE_DIR_NAMES = {
    "__pycache__",
    "node_modules",
    "venv",
    ".venv",
    "build",
    "dist",
    "site-packages",
}

_PROBE_NAME = "_size_gate_probe.py"

# Grandfathered: existing debt. Keys are posix paths relative to the repo
# root; add a brief reason comment with every new entry.
_GRANDFATHERED = {
    "openkb/cli.py",  # monolithic Click entry point; split into command groups
    "openkb/agent/compiler.py",  # LLM wiki compiler; split into focused units
    "openkb/agent/chat.py",  # chat loop; extract cohesive concerns
    # benchmark harness driving the real CLI end-to-end (openkb init/add/
    # query, 940 lines); split into per-scenario modules. Also logged in
    # docs/internal/tech-debt.md (maintainer-local, not in git).
    "benchmarks/model_suite.py",
}


def _line_count(path: Path) -> int:
    # Physical lines; splitlines() handles \n, \r\n, and bare \r alike, so an
    # unusual line-ending style cannot under-count and slip past the gate.
    return len(path.read_bytes().splitlines())


def _py_files(pkg: Path) -> list[Path]:
    return [p for p in sorted(pkg.rglob("*.py")) if "__pycache__" not in p.parts]


def _files_over_limit(
    root: Path, pkg: Path, limit: int, grandfathered: set[str]
) -> list[tuple[str, int]]:
    over: list[tuple[str, int]] = []
    for path in _py_files(pkg):
        rel = path.relative_to(root).as_posix()
        if rel in grandfathered:
            continue
        n = _line_count(path)
        if n >= limit:
            over.append((rel, n))
    return over


def _gate_scan() -> list[tuple[str, int]]:
    """Run the gate's scan over every declared directory — the single entry
    point shared by the gate test and the scope self-tests below.

    The self-tests call this too, so a change that re-narrows the scan (the
    pre-#214 gate looked at the openkb package only) turns them red.
    """
    over: list[tuple[str, int]] = []
    for name in _SCAN_DIRS:
        over += _files_over_limit(_REPO_ROOT, _REPO_ROOT / name, LIMIT, _GRANDFATHERED)
    return over


def test_detector_flags_oversize(tmp_path):
    (tmp_path / "big.py").write_text("x = 1\n" * 5)
    (tmp_path / "small.py").write_text("x = 1\n" * 2)
    over = _files_over_limit(tmp_path, tmp_path, limit=3, grandfathered=set())
    assert [name for name, _ in over] == ["big.py"]


def test_exactly_at_limit_is_flagged(tmp_path):
    # Docs promise modules stay "under" the limit, so a file AT it violates.
    (tmp_path / "edge.py").write_text("x = 1\n" * 3)
    over = _files_over_limit(tmp_path, tmp_path, limit=3, grandfathered=set())
    assert [name for name, _ in over] == ["edge.py"]


def test_bare_cr_line_endings_are_counted(tmp_path):
    (tmp_path / "cr.py").write_bytes(b"x = 1\r" * 10)
    assert _line_count(tmp_path / "cr.py") == 10


def test_grandfathered_files_are_exempt(tmp_path):
    (tmp_path / "old.py").write_text("x = 1\n" * 5)
    over = _files_over_limit(tmp_path, tmp_path, limit=3, grandfathered={"old.py"})
    assert over == []


def test_no_module_exceeds_limit():
    files = [p for name in _SCAN_DIRS for p in _py_files(_REPO_ROOT / name)]
    assert files, f"no Python files under {sorted(_SCAN_DIRS)} — the scan would be vacuous"
    over = _gate_scan()
    if over:
        lines = "\n".join(f"  - {rel}: {n} lines" for rel, n in over)
        scope = ", ".join(f"{name}/" for name in _SCAN_DIRS)
        excluded = ", ".join(f"{name}/" for name in sorted(_OUT_OF_SCOPE_DIRS))
        raise AssertionError(
            f"These modules reach or exceed the {LIMIT}-line limit "
            f"(scanned: {scope}; excluded on purpose: {excluded}):\n{lines}\n\n"
            "How to fix: split cohesive groups into focused modules by "
            "responsibility (see docs/golden-principles.md#file-size). To "
            "grandfather an existing file instead, add its repo-relative path "
            "to _GRANDFATHERED in this test with a brief reason comment. "
            "(Maintainers additionally log grandfathered files in "
            "docs/internal/tech-debt.md — maintainer-local, not in git.)"
        )


def _plant_probe(directory: str) -> Path:
    """Drop an at-limit probe module into a real top-level repo directory."""
    probe = _REPO_ROOT / directory / _PROBE_NAME
    probe.write_text("x = 1\n" * LIMIT)
    return probe


def _dir_holds_python(directory: Path) -> bool:
    """True when any *.py lives under directory (vendored noise pruned)."""
    for dirpath, dirnames, filenames in os.walk(directory):
        dirnames[:] = [d for d in dirnames if d not in _NOISE_DIR_NAMES and not d.startswith(".")]
        if any(name.endswith(".py") for name in filenames):
            return True
    return False


@pytest.mark.parametrize("directory", _POLICY_SCANNED)
def test_oversize_module_in_scanned_directory_is_reported(directory):
    # Coverage pin (Refs #214): an at-limit module must trip the gate in
    # every in-scope directory. Pre-fix, benchmarks/ and scripts/ were
    # invisible to the scan and this test failed for them.
    probe = _plant_probe(directory)
    try:
        reported = {rel for rel, _ in _gate_scan()}
        assert f"{directory}/{_PROBE_NAME}" in reported
    finally:
        probe.unlink()


@pytest.mark.parametrize("directory", _POLICY_OUT)
def test_oversize_module_out_of_scope_is_not_reported(directory):
    # Exclusion pin (Refs #214): the same at-limit module must NOT trip the
    # gate in an explicitly out-of-scope directory — the exclusion is a
    # decision, and this keeps a refactor from silently changing it.
    probe = _plant_probe(directory)
    try:
        reported = {rel for rel, _ in _gate_scan()}
        assert f"{directory}/{_PROBE_NAME}" not in reported
    finally:
        probe.unlink()


def test_scope_constants_match_pinned_policy():
    # The literals above and the declared scope must move together.
    assert sorted(_SCAN_DIRS) == sorted(_POLICY_SCANNED)
    assert sorted(_OUT_OF_SCOPE_DIRS) == sorted(_POLICY_OUT)


def test_every_directory_with_python_is_declared():
    # Exhaustive classification (Refs #214): a top-level directory holding
    # *.py must be declared in or out of scope in code, so new code cannot
    # land outside the gate by accident the way benchmarks/ did. Hidden
    # directories are ignored unless declared (.github is declared), and
    # vendored/build noise never counts as repo source.
    declared = set(_SCAN_DIRS) | set(_OUT_OF_SCOPE_DIRS)
    with_python = {
        entry.name
        for entry in _REPO_ROOT.iterdir()
        if entry.is_dir()
        and entry.name not in _NOISE_DIR_NAMES
        and (entry.name in declared or not entry.name.startswith("."))
        and _dir_holds_python(entry)
    }
    undeclared = sorted(with_python - declared)
    stale = sorted(declared - with_python)
    assert not undeclared, (
        f"directories holding Python but declared neither in nor out of "
        f"scope: {undeclared} — add each to _SCAN_DIRS or _OUT_OF_SCOPE_DIRS "
        f"in tests/test_file_size.py (with a reason) on purpose"
    )
    assert not stale, (
        f"declared scope directories that hold no Python any more: {stale} "
        f"— drop the stale declarations or restore the code"
    )
    stray = sorted(p.name for p in _REPO_ROOT.glob("*.py"))
    assert not stray, (
        f"Python files at the repo root are not covered by the gate: {stray} "
        f"— move them under a declared directory"
    )


def test_grandfathered_entries_stay_justified():
    # Exemption hygiene: an entry for a file that is gone or that has since
    # been brought under the limit would silently mask a future module
    # landing at the same path.
    stale = []
    for rel in sorted(_GRANDFATHERED):
        path = _REPO_ROOT / rel
        if not path.exists():
            stale.append(f"{rel}: no such file")
        elif _line_count(path) < LIMIT:
            stale.append(f"{rel}: now under the {LIMIT}-line limit")
    assert not stale, "stale _GRANDFATHERED entries — remove them: " + "; ".join(stale)
