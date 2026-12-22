"""Guard every tracked text file against leftover merge-conflict markers,
and the shipped example configs against invalid YAML.

config.yaml.example shipped a bare ``<<<<<<< HEAD`` line for ~12 days
(74a2cfe / PR #59), making the copy-paste example invalid YAML. No test
loaded any example config, so CI stayed green on the broken file. Review
#162 then measured the marker gate reaching 1 of 374 tracked text files -
a conflict marker in any other tracked file (``.env.example``, sources,
docs) stayed invisible to CI.

So the conflict-marker scan covers every git-tracked text file, while the
YAML check stays scoped to the shipped example configs (334 of 374 tracked
files are not YAML at all and would fail it instantly). Failure messages
carry remediation (file + line + how to fix), the same shape as
tests/test_file_size.py.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

import openkb

# Resolve the package from the imported module (not path math relative to
# this file) so the gate cannot go silently vacuous if this test file moves.
_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent

# git's own conflict-marker lines: 7 '<' + space, a bare 7-'=' separator,
# 7 '>' + space. A bare ``=======`` line is also a legitimate Markdown
# setext underline or comment banner; nothing in the tracked tree is shaped
# like that today, so the scan keeps git's exact marker forms. This test
# file is deliberately NOT excluded from the scan: its marker examples stay
# inside string literals (no source line can start with a marker), so a real
# conflict left in this file must fail the gate too.
_CONFLICT_MARKER = re.compile(r"^(<<<<<<< |=======$|>>>>>>> )")


def _example_configs(root: Path) -> list[Path]:
    """Collect the shipped example configs.

    config.yaml.example is always collected; the examples/ globs add
    ``*.example`` / ``*.yaml`` files when any exist (skipped silently when
    none do).
    """
    found = [root / "config.yaml.example"]
    for pattern in ("examples/**/*.example", "examples/**/*.yaml"):
        found.extend(sorted(root.glob(pattern)))
    return [p for p in found if p.is_file()]


def _tracked_files(root: Path) -> list[Path]:
    """Every file git tracks under root (index contents, sorted).

    ``git ls-files`` is the source of truth for "tracked": it includes
    staged additions (how QA probe C2 stages its file) and excludes
    untracked build artifacts (.venv, __pycache__) that a directory walk
    would drag in.
    """
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise AssertionError(
            f"git ls-files failed under {root} ({exc}) - the conflict-marker "
            "gate reads the tracked set from git. How to fix: run the test "
            "suite from a git checkout of the repository."
        ) from exc
    names = [name for name in result.stdout.split("\0") if name]
    return sorted(p for p in (root / name for name in names) if p.is_file())


def _read_text(path: Path) -> str | None:
    """UTF-8 text of the file, or None when the file is not text.

    Classification is by strict UTF-8 decode (plus a NUL sniff), never by
    extension: examples/docs/deepseek-r1.pdf is tracked, has no NUL in its
    first 8 KiB and still raises UnicodeDecodeError at byte 10 on dev
    (a9c87bc). Binary files cannot hold reviewable text conflict markers,
    so they are skipped - what must never happen is a raw UnicodeDecodeError
    traceback where a report belongs.
    """
    data = path.read_bytes()
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _marker_problems(path: Path, root: Path) -> list[str]:
    """One 'file:line: problem. How to fix: ...' per conflict marker.

    Binary files are skipped (see _read_text): a marker inside binary
    bytes is not a reviewable conflict.
    """
    text = _read_text(path)
    if text is None:
        return []
    rel = path.relative_to(root).as_posix()
    return [
        f"{rel}:{lineno}: merge-conflict marker {line.strip()!r} left in a "
        "tracked text file. How to fix: finish the merge (or delete the "
        "leftover marker line) and commit the resolved file."
        for lineno, line in enumerate(text.splitlines(), 1)
        if _CONFLICT_MARKER.match(line)
    ]


def _yaml_problems(path: Path, root: Path) -> list[str]:
    """One 'file:line: problem. How to fix: ...' per YAML parse failure."""
    rel = path.relative_to(root).as_posix()
    text = _read_text(path)
    if text is None:
        return [
            f"{rel}:1: is not UTF-8 text. How to fix: save the shipped "
            "example config as UTF-8 text - shipped examples must stay "
            "copy-pasteable."
        ]
    try:
        yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark is not None else "?"
        return [
            f"{rel}:{line}: does not parse as YAML. How to fix: repair the "
            "syntax so yaml.safe_load accepts the file - shipped examples "
            "must stay copy-pasteable."
        ]
    return []


def test_no_conflict_marker_in_any_tracked_text_file():
    files = _tracked_files(_REPO_ROOT)
    assert len(files) >= 100, (
        f"git ls-files returned only {len(files)} tracked files under "
        f"{_REPO_ROOT} - the scan would be vacuous. How to fix: run the "
        "suite from a git checkout of the repository."
    )
    problems = [problem for path in files for problem in _marker_problems(path, _REPO_ROOT)]
    assert not problems, "\n".join(problems)


def test_shipped_example_configs_parse_as_yaml():
    configs = _example_configs(_REPO_ROOT)
    assert any(p.name == "config.yaml.example" for p in configs), (
        f"config.yaml.example is missing under {_REPO_ROOT} - the shipped "
        "example config is the file this gate protects; restore it."
    )
    for path in configs:
        problems = _yaml_problems(path, _REPO_ROOT)
        assert not problems, "\n".join(problems)


def test_detector_flags_markers_and_ignores_clean_file(tmp_path):
    dirty = tmp_path / "dirty.md"
    dirty.write_text("first line\n<<<<<<< HEAD\nmine\n=======\ntheirs\n>>>>>>> branch\n")
    clean = tmp_path / "clean.md"
    clean.write_text("first line\na ======= b comparison banner\n")
    problems = _marker_problems(dirty, tmp_path) + _marker_problems(clean, tmp_path)
    assert problems == [
        "dirty.md:2: merge-conflict marker '<<<<<<< HEAD' left in a tracked "
        "text file. How to fix: finish the merge (or delete the leftover "
        "marker line) and commit the resolved file.",
        "dirty.md:4: merge-conflict marker '=======' left in a tracked "
        "text file. How to fix: finish the merge (or delete the leftover "
        "marker line) and commit the resolved file.",
        "dirty.md:6: merge-conflict marker '>>>>>>> branch' left in a tracked "
        "text file. How to fix: finish the merge (or delete the leftover "
        "marker line) and commit the resolved file.",
    ]


def test_binary_files_are_skipped_not_crashed(tmp_path):
    # A NUL-bearing payload is binary even though NUL decodes fine in UTF-8.
    nul = tmp_path / "nul.txt"
    nul.write_bytes(b"ok\n\x00<<<<<<< \x00\n")
    # ... and a NUL-free payload that is not valid UTF-8 either, shaped like
    # the measured counter-example examples/docs/deepseek-r1.pdf (invalid
    # start byte at byte 10 on dev a9c87bc). Both must be skipped silently -
    # a raw UnicodeDecodeError traceback must never replace a report.
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.7\n\xff\xfe<<<<<<< \n")
    assert _read_text(nul) is None
    assert _read_text(pdf) is None
    assert _marker_problems(nul, tmp_path) == []
    assert _marker_problems(pdf, tmp_path) == []


def test_tracked_collector_follows_git_index_not_the_directory(tmp_path):
    # "Tracked" is git's index: QA probe C2 stages its file with git add,
    # while untracked leftovers (.venv, __pycache__) must stay out even
    # though a directory walk would drag them in.
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "staged.md").write_text("x\n")
    (tmp_path / "untracked.md").write_text("y\n")
    subprocess.run(["git", "add", "staged.md"], cwd=tmp_path, check=True)
    rels = {p.relative_to(tmp_path).as_posix() for p in _tracked_files(tmp_path)}
    assert rels == {"staged.md"}
