"""Enforce the exact-pin supply-chain policy for the frontend npm manifest.

AGENTS.md hard invariant: "Deps are pinned exactly (supply-chain caution).
Vet before bumping." frontend/package.json used to float 64 of 71 direct
dependencies behind ^/~ ranges (#190), so a plain `npm install` could pull
unvetted versions. This gate fails on any range specifier and on a missing
production audit gate, so the regression cannot come back unnoticed. The CI
half of the audit gate is checked on the parsed workflow, not on its text:
the `web` job must have a step that runs exactly the audit command, with
nothing that swallows its exit code (#389).

Failure messages carry remediation (rule + why + how to fix) so the guidance
lands directly in agent context, mirroring tests/test_file_size.py.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

import openkb

# Resolve the repo root from the imported package (not path math relative to
# this file) so the gate cannot go silently vacuous if this test file moves.
_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent
_MANIFEST = _REPO_ROOT / "frontend" / "package.json"
_CI_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "ci.yml"
_PINS_DOC = _REPO_ROOT / "docs" / "dependency-pins.md"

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


def _override_paths(overrides: dict, prefix: str = "overrides") -> list[str]:
    paths: list[str] = []
    for name, value in sorted(overrides.items()):
        path = f"{prefix}.{name}"
        if isinstance(value, dict):
            paths.extend(_override_paths(value, path))
        else:
            paths.append(path)
    return paths


def test_every_npm_override_is_explained_in_the_pins_doc():
    # An override silently replaces what a dependency asked for. It is a
    # vetting decision, so it must be findable outside a commit message
    # (#389: `overrides.mermaid.katex` landed with no record in docs/).
    paths = _override_paths(_load_manifest().get("overrides", {}))
    doc = _PINS_DOC.read_text(encoding="utf-8")
    missing = [path for path in paths if f"`{path}`" not in doc]
    if missing:
        raise AssertionError(
            f"{_PINS_DOC.relative_to(_REPO_ROOT)} does not explain these "
            f"frontend/package.json overrides: {missing}. How to fix: name "
            "each one there in backticks (e.g. `overrides.mermaid.katex`) "
            "with the reason and the advisory it answers."
        )


def _audit_gate_problems(workflow_text: str) -> list[str]:
    """Return why the workflow does not enforce the audit gate (empty = ok).

    The workflow is parsed as YAML and the step is checked structurally: a
    substring match on the file text is satisfied by a commented-out line or
    by `npm audit --omit=dev || true` (#389).
    """
    workflow = yaml.safe_load(workflow_text)
    job = (workflow.get("jobs") or {}).get("web")
    if not isinstance(job, dict):
        return ["there is no `web` job"]
    problems: list[str] = []
    if job.get("continue-on-error"):
        problems.append("the `web` job sets `continue-on-error`")
    audit_steps = [
        step for step in job.get("steps") or [] if "npm audit" in str(step.get("run", ""))
    ]
    exact = [step for step in audit_steps if str(step["run"]).strip() == _AUDIT_COMMAND]
    if not exact:
        found = [str(step["run"]).strip() for step in audit_steps]
        problems.append(
            f"no step of the `web` job has `run` exactly `{_AUDIT_COMMAND}`"
            + (f" (found: {found})" if found else "")
        )
        return problems
    if len(audit_steps) > len(exact):
        problems.append("the `web` job has another, altered `npm audit` step")
    step = exact[0]
    if "continue-on-error" in step:
        problems.append("the audit step sets `continue-on-error`")
    if "if" in step:
        problems.append("the audit step is conditional (`if:`)")
    if step.get("working-directory") != "frontend":
        problems.append("the audit step does not run in `working-directory: frontend`")
    return problems


def test_ci_runs_the_production_audit_gate():
    problems = _audit_gate_problems(_CI_WORKFLOW.read_text(encoding="utf-8"))
    if problems:
        lines = "\n".join(f"  - {p}" for p in problems)
        raise AssertionError(
            f"{_CI_WORKFLOW.relative_to(_REPO_ROOT)} does not enforce the "
            f"production audit gate:\n{lines}\n\nThe gate is declared but not "
            "enforced, so production advisories can land silently. How to "
            f"fix: the `web` job needs one step whose `run` is exactly "
            f"`{_AUDIT_COMMAND}` (after `npm ci`, working-directory "
            "frontend) with no `||`, no pipe, no `if` and no "
            "`continue-on-error` (ticket #190)."
        )


_AUDIT_STEP = f"""      - name: Audit production dependencies
        working-directory: frontend
        run: {_AUDIT_COMMAND}
"""

# Ways to keep the command text in the file while switching the gate off
# (#389): the old substring check accepted every one of them.
_DISARMED_AUDIT_STEPS = {
    "or-true": _AUDIT_STEP.replace(_AUDIT_COMMAND, f"{_AUDIT_COMMAND} || true"),
    "piped": _AUDIT_STEP.replace(_AUDIT_COMMAND, f"{_AUDIT_COMMAND} | tee audit.log"),
    "semicolon-true": _AUDIT_STEP.replace(_AUDIT_COMMAND, f"{_AUDIT_COMMAND}; true"),
    "commented-out": _AUDIT_STEP.replace("        run: ", "        run: echo skipped  # "),
    "comment-only": "      # " + _AUDIT_COMMAND + "\n",
    "continue-on-error": _AUDIT_STEP + "        continue-on-error: true\n",
    "never-runs": _AUDIT_STEP + "        if: false\n",
    "multi-line-or-true": _AUDIT_STEP.replace(
        f"run: {_AUDIT_COMMAND}", f"run: |\n          {_AUDIT_COMMAND} || true"
    ),
    "wrong-directory": _AUDIT_STEP.replace("working-directory: frontend", "working-directory: ."),
}


def test_the_real_workflow_contains_the_canonical_audit_step():
    # Guards the mutation tests below: if the step text drifts, the
    # replacements would be no-ops and the mutations vacuous.
    assert _CI_WORKFLOW.read_text(encoding="utf-8").count(_AUDIT_STEP) == 1


@pytest.mark.parametrize("variant", sorted(_DISARMED_AUDIT_STEPS))
def test_a_disarmed_audit_step_is_rejected(variant):
    text = _CI_WORKFLOW.read_text(encoding="utf-8")
    mutated = text.replace(_AUDIT_STEP, _DISARMED_AUDIT_STEPS[variant])
    assert mutated != text
    assert _audit_gate_problems(mutated), f"variant {variant!r} must not pass the gate check"


def test_audit_step_in_another_job_does_not_count():
    text = _CI_WORKFLOW.read_text(encoding="utf-8")
    moved = (
        text.replace(_AUDIT_STEP, "")
        + "\n  elsewhere:\n    runs-on: ubuntu-latest\n    steps:\n"
        + _AUDIT_STEP
    )
    assert _audit_gate_problems(moved)


def test_job_level_continue_on_error_is_rejected():
    text = _CI_WORKFLOW.read_text(encoding="utf-8")
    mutated = text.replace(
        "  web:\n    runs-on: ubuntu-latest\n",
        "  web:\n    runs-on: ubuntu-latest\n    continue-on-error: true\n",
    )
    assert mutated != text
    assert _audit_gate_problems(mutated)
