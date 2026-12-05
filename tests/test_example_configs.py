"""Guard shipped example configs against conflict markers and invalid YAML.

config.yaml.example shipped a bare ``<<<<<<< HEAD`` line for ~12 days
(74a2cfe / PR #59), making the copy-paste example invalid YAML. No test
loaded any example config, so CI stayed green on the broken file. Every
shipped example config must parse as YAML and carry no merge-conflict
markers. Failure messages carry remediation (file + line + how to fix), the
same shape as tests/test_file_size.py.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

import openkb

# Resolve the package from the imported module (not path math relative to
# this file) so the gate cannot go silently vacuous if this test file moves.
_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent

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


def _problems(path: Path, root: Path) -> list[str]:
    """One 'file:line: problem. How to fix: ...' entry per violation."""
    rel = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8")
    problems = [
        f"{rel}:{lineno}: merge-conflict marker {line.strip()!r} left in a "
        "shipped file. How to fix: finish the merge (or delete the leftover "
        "marker line) and commit the resolved file."
        for lineno, line in enumerate(text.splitlines(), 1)
        if _CONFLICT_MARKER.match(line)
    ]
    try:
        yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 1 if mark is not None else "?"
        problems.append(
            f"{rel}:{line}: does not parse as YAML. How to fix: repair the "
            "syntax so yaml.safe_load accepts the file - shipped examples "
            "must stay copy-pasteable."
        )
    return problems


def test_no_example_config_has_conflict_markers_or_yaml_errors():
    configs = _example_configs(_REPO_ROOT)
    assert any(p.name == "config.yaml.example" for p in configs), (
        f"config.yaml.example is missing under {_REPO_ROOT} - the shipped "
        "example config is the file this gate protects; restore it."
    )
    for path in configs:
        problems = _problems(path, _REPO_ROOT)
        assert not problems, "\n".join(problems)
