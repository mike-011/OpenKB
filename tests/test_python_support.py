"""The declared supported-Python range must be the same everywhere (#397).

`pyproject.toml` declared `requires-python = ">=3.10"` and a 3.10
classifier, but the pinned litellm did not import on 3.10, and CI ran 3.12
only, so nothing noticed. The range now lives in several places:
`requires-python`, the classifiers, `uv.lock`, the ruff and mypy targets,
the `CONTRIBUTING.md` statement and the CI `python-versions` matrix. These
tests fail when any of them drifts from the others, so the acceptance
criterion of #397 ("`pyproject.toml`, `uv.lock`, tool targets and
`CONTRIBUTING.md` state the same range") stays true after later edits.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

import openkb

_REPO_ROOT = Path(openkb.__file__).resolve().parent.parent


def _pyproject() -> dict:
    return tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _lock() -> dict:
    return tomllib.loads((_REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))


def _minor(version: str) -> tuple[int, int]:
    major, minor = version.split(".")[:2]
    return int(major), int(minor)


def _bounds() -> tuple[tuple[int, int], tuple[int, int]]:
    """(lowest supported, first unsupported) minor versions from requires-python."""
    spec = _pyproject()["project"]["requires-python"].replace(" ", "")
    low = re.search(r">=(\d+\.\d+)", spec)
    high = re.search(r"<(\d+\.\d+)", spec)
    assert low and high, f"requires-python must have a lower and an upper bound, got {spec!r}"
    return _minor(low.group(1)), _minor(high.group(1))


def _declared_versions() -> list[str]:
    low, high = _bounds()
    assert low[0] == high[0] == 3
    return [f"3.{m}" for m in range(low[1], high[1])]


def test_classifiers_match_requires_python():
    classifiers = _pyproject()["project"]["classifiers"]
    prefix = "Programming Language :: Python :: 3."
    listed = sorted(
        (c.rsplit("::", 1)[1].strip() for c in classifiers if c.startswith(prefix)),
        key=_minor,
    )
    assert listed == _declared_versions()


def test_lock_requires_python_matches_pyproject():
    # uv writes ", " between specifiers, pyproject writes ",".
    locked = _lock()["requires-python"].replace(" ", "")
    declared = _pyproject()["project"]["requires-python"].replace(" ", "")
    assert locked == declared


def test_tool_targets_match_lowest_supported_version():
    low, _ = _bounds()
    pyproject = _pyproject()
    assert pyproject["tool"]["ruff"]["target-version"] == f"py{low[0]}{low[1]}"
    assert _minor(pyproject["tool"]["mypy"]["python_version"]) == low


def test_contributing_states_the_same_range():
    versions = _declared_versions()
    text = (_REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    match = re.search(r"\*\*Supported Python: (\d+\.\d+)–(\d+\.\d+)\*\*", text)
    assert match, "CONTRIBUTING.md must state the supported Python range"
    assert [match.group(1), match.group(2)] == [versions[0], versions[-1]]


def test_readme_states_the_range_before_the_install_command():
    versions = _declared_versions()
    text = (_REPO_ROOT / "README.md").read_text(encoding="utf-8")
    install = text.split("### Install", 1)[1]
    before_first_command = install.split("```", 1)[0]
    assert f"Python {versions[0]}–{versions[-1]}" in before_first_command


def test_ci_runs_the_lowest_and_highest_supported_versions():
    versions = _declared_versions()
    ci = _REPO_ROOT / ".github" / "workflows" / "ci.yml"
    workflow = yaml.safe_load(ci.read_text(encoding="utf-8"))
    matrix = workflow["jobs"]["python-versions"]["strategy"]["matrix"]["python-version"]
    assert versions[0] in matrix and versions[-1] in matrix
    assert set(matrix) <= set(versions), "CI must only test declared versions"


def test_e2e_job_pins_a_supported_interpreter():
    """web-e2e installs the wheel with the runner's `python3`; the runner default
    can be newer than the upper bound, so the job must choose a version."""
    ci = _REPO_ROOT / ".github" / "workflows" / "ci.yml"
    steps = yaml.safe_load(ci.read_text(encoding="utf-8"))["jobs"]["web-e2e"]["steps"]
    pinned = [
        step["with"]["python-version"]
        for step in steps
        if step.get("uses", "").startswith("actions/setup-python@")
    ]
    assert pinned and set(pinned) <= set(_declared_versions())
