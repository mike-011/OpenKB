"""Exact-pin gate for the dependency manifests.

``AGENTS.md`` states the hard invariant ("Deps are pinned **exactly**
(supply-chain caution)") and ``docs/dependency-pins.md`` records why: the
pip- and npm-based CI jobs resolve unpinned entries afresh on every run, so a
floating specifier silently re-tests something different every day. This gate
enforces the invariant for both manifests: ``pyproject.toml`` (core
dependencies and every optional extra) and ``frontend/package.json``
(dependencies and devDependencies). Anything that is not an exact pin fails,
with remediation in the failure message.

Pre-existing range pins are grandfathered below; each set is tied to the
review finding that owns the fix (#189 for pyproject.toml, #190 for
frontend/package.json). The staleness tests remove that slack automatically:
once a grandfathered entry stops violating, the gate demands the entry be
deleted in the same change, so the gate can only get stricter over time.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import openkb

try:  # Python 3.11+ stdlib; the suite still supports 3.10 (requires-python).
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - only hit on a 3.10 run
    tomllib = None  # type: ignore[assignment]

# Resolve the repo root from the imported package (not path math relative to
# this file) so the gate cannot go silently vacuous if this test file moves.
_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent

# Requirement grammar: name[extras] specifiers (; marker).
_REQ_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?P<extras>\[[^]\n]*\])?"
    r"\s*(?P<spec>[^;]*?)\s*(?:;.*)?$"
)
# An exact pip pin: a single == clause on a concrete version (pre-release
# tails like 0.1.8b1 are part of the version, not a range).
_EXACT_PIP_RE = re.compile(r"==\s*\d+(?:\.\d+)+(?:[A-Za-z0-9.+-]*)?\Z")
# An exact npm pin: a bare concrete version - no ^ ~ >=, no x wildcards.
_EXACT_NPM_RE = re.compile(r"\d+(?:\.\d+)+(?:[-+][0-9A-Za-z.-]+)?\Z")

_HOW_TO_FIX = (
    "How to fix: pin exactly (pyproject: `name==X.Y.Z`; package.json: "
    '"name": "X.Y.Z"). The supply-chain policy is "Deps are pinned exactly" '
    "(AGENTS.md hard invariants; rationale in docs/dependency-pins.md). A "
    "pre-existing range pin may stay grandfathered only while a tracked "
    "finding owns it (#189 pyproject.toml, #190 frontend/package.json); when "
    "the real pin lands, delete the grandfather entry in the same change - "
    "the staleness tests enforce exactly that."
)

# (a) pyproject.toml: raw requirement strings that are still open debt,
# owned by #189 (pin or remove tenacity, pin httpx). Remove each entry in the
# change that pins or removes the requirement - the staleness tests enforce
# the cleanup.
_GRANDFATHERED_PYPROJECT: set[str] = {
    "tenacity>=9.2.1",  # #189: a range, and not imported anywhere; pin or drop
    "httpx",  # #189: dev-extra test client, no version at all; pin to the lock
}

# (b) frontend/package.json: dependency NAMES that still carry a range.
# Pre-existing debt from v0.5.1 (review: 64 of 71 entries use ^/~), owned by
# #190 (exact-pin + npm audit gate). Remove each entry in the change that
# exact-pins it - the staleness tests enforce the cleanup.
_GRANDFATHERED_PACKAGE_JSON: set[str] = {
    "@eslint/js",
    "@hookform/resolvers",
    "@playwright/test",
    "@radix-ui/react-accordion",
    "@radix-ui/react-alert-dialog",
    "@radix-ui/react-aspect-ratio",
    "@radix-ui/react-avatar",
    "@radix-ui/react-checkbox",
    "@radix-ui/react-collapsible",
    "@radix-ui/react-context-menu",
    "@radix-ui/react-dialog",
    "@radix-ui/react-dropdown-menu",
    "@radix-ui/react-hover-card",
    "@radix-ui/react-label",
    "@radix-ui/react-menubar",
    "@radix-ui/react-navigation-menu",
    "@radix-ui/react-popover",
    "@radix-ui/react-progress",
    "@radix-ui/react-radio-group",
    "@radix-ui/react-scroll-area",
    "@radix-ui/react-select",
    "@radix-ui/react-separator",
    "@radix-ui/react-slider",
    "@radix-ui/react-slot",
    "@radix-ui/react-switch",
    "@radix-ui/react-tabs",
    "@radix-ui/react-toggle",
    "@radix-ui/react-toggle-group",
    "@radix-ui/react-tooltip",
    "@types/node",
    "@types/react",
    "@types/react-dom",
    "@vitejs/plugin-react",
    "autoprefixer",
    "class-variance-authority",
    "clsx",
    "cmdk",
    "date-fns",
    "embla-carousel-react",
    "eslint",
    "eslint-plugin-react-hooks",
    "eslint-plugin-react-refresh",
    "globals",
    "input-otp",
    "lucide-react",
    "next-themes",
    "postcss",
    "react",
    "react-day-picker",
    "react-dom",
    "react-hook-form",
    "react-resizable-panels",
    "react-router",
    "recharts",
    "sonner",
    "tailwind-merge",
    "tailwindcss",
    "tailwindcss-animate",
    "tw-animate-css",
    "typescript",
    "typescript-eslint",
    "vaul",
    "vite",
    "zod",
}


def _pyproject_requirements(data: dict) -> list[str]:
    """Raw requirement strings from [project] deps and every optional extra."""
    project = data.get("project", {})
    reqs = list(project.get("dependencies", []))
    for group in project.get("optional-dependencies", {}).values():
        reqs.extend(group)
    return reqs


def _pip_violations(
    requirements: list[str], project_name: str, grandfathered: set[str]
) -> list[str]:
    """Return one line per requirement that is not an exact == pin."""
    violations: list[str] = []
    for raw in requirements:
        if raw in grandfathered:
            continue
        match = _REQ_RE.match(raw)
        if not match:
            violations.append(f"{raw!r}: not parseable as a PEP 508 requirement")
            continue
        name = match.group("name")
        spec = (match.group("spec") or "").strip()
        if name == project_name and not spec:
            continue  # extra alias (`openkb[web]`) - not a registry dependency
        if not _EXACT_PIP_RE.fullmatch(spec):
            violations.append(f"{raw!r}: {spec or '(no version)'!r} is not an exact == pin")
    return violations


def _npm_violations(manifest: dict, grandfathered: set[str]) -> list[str]:
    """Return one line per package.json entry that is not an exact version."""
    violations: list[str] = []
    for section in ("dependencies", "devDependencies"):
        for name, spec in sorted(manifest.get(section, {}).items()):
            if name in grandfathered:
                continue
            if not _EXACT_NPM_RE.fullmatch(str(spec).strip()):
                violations.append(f"{section}.{name}: {spec!r} is not an exact version")
    return violations


def test_detector_flags_pip_ranges():
    violations = _pip_violations(
        ["tenacity>=9.2.1", "httpx", "foo==1.0,<2", "openkb[web]"],
        project_name="openkb",
        grandfathered=set(),
    )
    assert violations == [
        "'tenacity>=9.2.1': '>=9.2.1' is not an exact == pin",
        "'httpx': '(no version)' is not an exact == pin",
        "'foo==1.0,<2': '==1.0,<2' is not an exact == pin",
    ]


def test_detector_accepts_exact_pip_pins_and_extra_aliases():
    assert (
        _pip_violations(
            [
                "markitdown[docx,pptx,xlsx,xls]==0.1.8b1",
                "a==1.2.3",
                "b==1.0 ; python_version < '3.12'",
                "openkb[web]",
            ],
            project_name="openkb",
            grandfathered=set(),
        )
        == []
    )


def test_detector_flags_npm_ranges():
    violations = _npm_violations(
        {
            "dependencies": {"react": "^19.2.0", "typescript": "~5.9.3", "katex": "0.18.1"},
            "devDependencies": {"eslint": ">=9", "zod": "*"},
        },
        grandfathered=set(),
    )
    assert violations == [
        "dependencies.react: '^19.2.0' is not an exact version",
        "dependencies.typescript: '~5.9.3' is not an exact version",
        "devDependencies.eslint: '>=9' is not an exact version",
        "devDependencies.zod: '*' is not an exact version",
    ]


def test_detector_accepts_exact_npm_pins():
    assert (
        _npm_violations(
            {"dependencies": {"katex": "0.18.1"}, "devDependencies": {"preact": "10.25.4"}},
            grandfathered=set(),
        )
        == []
    )


def test_grandfathered_entries_are_ignored():
    assert _pip_violations(["tenacity>=9.2.1"], "openkb", grandfathered={"tenacity>=9.2.1"}) == []
    assert _npm_violations({"dependencies": {"react": "^19.2.0"}}, grandfathered={"react"}) == []


def test_pyproject_requirements_are_exact_pins():
    if tomllib is None:
        pytest.skip("pyproject parsing needs tomllib (Python 3.11+; the CI gate runs on 3.12)")
    data = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text())
    reqs = _pyproject_requirements(data)
    assert reqs, (
        f"no requirements found in {_REPO_ROOT / 'pyproject.toml'} - the scan would be vacuous"
    )
    violations = _pip_violations(reqs, data["project"]["name"], _GRANDFATHERED_PYPROJECT)
    if violations:
        lines = "\n".join(f"  - {v}" for v in violations)
        raise AssertionError(
            f"These pyproject.toml requirements are not exact pins:\n{lines}\n\n{_HOW_TO_FIX}"
        )


def test_package_json_requirements_are_exact_pins():
    manifest = json.loads((_REPO_ROOT / "frontend" / "package.json").read_text())
    sections = manifest.get("dependencies", {}) | manifest.get("devDependencies", {})
    assert sections, "no dependencies found in frontend/package.json - the scan would be vacuous"
    violations = _npm_violations(manifest, _GRANDFATHERED_PACKAGE_JSON)
    if violations:
        lines = "\n".join(f"  - {v}" for v in violations)
        raise AssertionError(
            f"These frontend/package.json entries are not exact pins:\n{lines}\n\n{_HOW_TO_FIX}"
        )


def test_pyproject_grandfather_entries_are_not_stale():
    """A grandfathered requirement that no violates must be deleted.

    The entry disappears from the manifest (or gets pinned exactly) the moment
    #189 lands - keeping the entry would grandfather whatever shows up under
    the same name next, so the gate demands cleanup in the same change.
    """
    if tomllib is None:
        pytest.skip("pyproject parsing needs tomllib (Python 3.11+; the CI gate runs on 3.12)")
    data = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text())
    reqs = _pyproject_requirements(data)
    stale = sorted(g for g in _GRANDFATHERED_PYPROJECT if g not in reqs)
    assert not stale, (
        f"Stale grandfather entries in _GRANDFATHERED_PYPROJECT: {stale} - the "
        "requirements are gone or now pinned exactly. Remove the entries from "
        "tests/test_dep_pins.py in the same change."
    )


def test_package_json_grandfather_entries_are_not_stale():
    manifest = json.loads((_REPO_ROOT / "frontend" / "package.json").read_text())
    current = {
        name
        for section in ("dependencies", "devDependencies")
        for name, spec in manifest.get(section, {}).items()
        if not _EXACT_NPM_RE.fullmatch(str(spec).strip())
    }
    stale = sorted(g for g in _GRANDFATHERED_PACKAGE_JSON if g not in current)
    assert not stale, (
        f"Stale grandfather entries in _GRANDFATHERED_PACKAGE_JSON: {stale} - "
        "the packages are gone or now pinned exactly. Remove the entries from "
        "tests/test_dep_pins.py in the same change."
    )
