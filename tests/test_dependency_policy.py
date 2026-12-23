"""Enforce the exact-pin supply-chain policy for the frontend npm manifest.

AGENTS.md hard invariant: "Deps are pinned exactly (supply-chain caution).
Vet before bumping." frontend/package.json used to float 64 of 71 direct
dependencies behind ^/~ ranges (#190), so a plain `npm install` could pull
unvetted versions. This gate fails on any range specifier and on a missing
production audit gate, so the regression cannot come back unnoticed.

Failure messages carry remediation (rule + why + how to fix) so the guidance
lands directly in agent context, mirroring tests/test_file_size.py.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import openkb

# Resolve the repo root from the imported package (not path math relative to
# this file) so the gate cannot go silently vacuous if this test file moves.
_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent
_MANIFEST = _REPO_ROOT / "frontend" / "package.json"
_CI_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "ci.yml"

# The production audit gate's script name and command; kept here so the two
# halves of the gate (declared script, CI wiring) cannot drift apart silently.
_AUDIT_SCRIPT = "audit:prod"
_AUDIT_COMMAND = "npm audit --omit=dev"

# An exact pin: one full x.y.z version, optionally with a prerelease or
# build suffix. Anything else (^, ~, >=, *, x-ranges, ||, tags) is a range
# and silently floats on the next install.
_EXACT_PIN = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def _direct_dependencies(manifest: Path) -> dict[str, str]:
    data = json.loads(manifest.read_text(encoding="utf-8"))
    merged: dict[str, str] = {}
    for section in ("dependencies", "devDependencies"):
        merged.update(data.get(section, {}))
    return merged


def _load_manifest() -> dict:
    assert _MANIFEST.is_file(), (
        f"{_MANIFEST} not found — the scan would be vacuous. This test "
        "resolves the repo root from the imported `openkb` package; if the "
        "frontend moved, update _MANIFEST accordingly."
    )
    return json.loads(_MANIFEST.read_text(encoding="utf-8"))


def test_every_frontend_dependency_is_exactly_pinned():
    deps = _direct_dependencies(_MANIFEST)
    assert deps, f"no dependencies found in {_MANIFEST} — the scan would be vacuous"
    ranged = {name: spec for name, spec in sorted(deps.items()) if not _EXACT_PIN.match(spec)}
    if ranged:
        lines = "\n".join(f"  - {name}: {spec}" for name, spec in ranged.items())
        raise AssertionError(
            f"These frontend dependencies are not exactly pinned:\n{lines}\n\n"
            "How to fix: replace every range specifier (^, ~, >=, *) with the "
            "exact version currently resolved in frontend/package-lock.json "
            "(bump only for a vetted reason — e.g. a security advisory), then "
            "run `npm install` in frontend/ to refresh the lockfile. Rule: "
            "AGENTS.md hard invariant 'Deps are pinned exactly'; ticket #190."
        )


def test_package_json_declares_the_production_audit_gate():
    scripts = _load_manifest().get("scripts", {})
    declared = scripts.get(_AUDIT_SCRIPT)
    if declared != _AUDIT_COMMAND:
        raise AssertionError(
            f"frontend/package.json must declare the production audit gate: "
            f'"{_AUDIT_SCRIPT}": "{_AUDIT_COMMAND}" (found: {declared!r}). '
            "How to fix: add the script so developers and CI run the identical "
            "command (AGENTS.md hard invariant 'Deps are pinned exactly'; "
            "ticket #190)."
        )


def test_ci_runs_the_production_audit_gate():
    text = _CI_WORKFLOW.read_text(encoding="utf-8")
    if _AUDIT_COMMAND not in text:
        raise AssertionError(
            f"{_CI_WORKFLOW.relative_to(_REPO_ROOT)} never runs "
            f"`{_AUDIT_COMMAND}` — the audit gate is declared but not "
            "enforced, so production advisories can land silently. How to "
            "fix: run `npm run audit:prod` in the `web` job after installing "
            "the frontend dependencies (ticket #190)."
        )
