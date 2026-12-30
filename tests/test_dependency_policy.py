"""Dependencies are pinned exactly, and `npm audit` guards the frontend.

AGENTS.md hard invariant: "Deps are pinned exactly (supply-chain caution)".
Some CI jobs install without the lock file, so a range or a bare name there
means another version every day; docs/dependency-pins.md tells what happened.

One file for both manifests: every dependency in pyproject.toml and in
frontend/package.json has one exact version, npm overrides are explained, and
the `web` job really runs the audit.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest
import yaml

import openkb

# From the imported package, so the checks keep their files if this one moves.
_REPO_ROOT = Path(openkb.__file__).resolve().parents[1]
_PYPROJECT = _REPO_ROOT / "pyproject.toml"
_MANIFEST = _REPO_ROOT / "frontend" / "package.json"
_CI_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "ci.yml"
_PINS_DOC = _REPO_ROOT / "docs" / "dependency-pins.md"

_AUDIT_SCRIPT = "audit:prod"
_AUDIT_COMMAND = "npm audit --omit=dev"

# name[extras]==1.2.3: one `==` clause with a full version, pre-releases included.
_EXACT_PIP = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._,-]+\])?==\d+(\.\d+)+[A-Za-z0-9.+-]*"
)
# x.y.z with an optional pre-release or build suffix; no ^, ~, >=, * or tag.
_EXACT_NPM = re.compile(r"\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?")

_HOW_TO_FIX = (
    "How to fix: pin the version that uv.lock or package-lock.json already "
    'resolves (`name==X.Y.Z`; `"name": "X.Y.Z"`), then refresh the lock file. '
    "Raise a pin only after vetting the release; see docs/dependency-pins.md."
)


def _is_exact_pip(requirement: str) -> bool:
    """True for an exact pin. `openkb[web]`, our own extra, has no version to pin."""
    spec = "".join(requirement.split(";", 1)[0].split())  # without marker and spaces
    return bool(_EXACT_PIP.fullmatch(spec) or re.fullmatch(r"openkb\[[a-z0-9,]+\]", spec))


@pytest.mark.parametrize(
    ("requirement", "exact"),
    [
        ("httpx==0.28.1", True),
        ("httpx == 0.28.1", True),
        ("markitdown[docx,pptx]==0.1.8b1", True),
        ("pageindex==0.3.0.dev3", True),
        ("httpx==0.28.1; python_version < '3.12'", True),
        ("openkb[web]", True),
        ("other[web]", False),
        ("httpx", False),
        ("httpx>=0.28.1", False),
        ("httpx~=0.28", False),
        ("httpx!=0.28.1", False),
        ("httpx>=0.28.1; python_version < '3.12'", False),
        ("httpx==0.28.1,<2", False),
        ("httpx==0.28.*", False),
        ("httpx==1", False),
    ],
)
def test_what_counts_as_an_exact_python_pin(requirement, exact):
    assert _is_exact_pip(requirement) is exact


@pytest.mark.parametrize(
    ("version", "exact"),
    [
        ("0.18.1", True),
        ("1.0.0-beta.2", True),
        ("^19.2.0", False),
        ("~5.9.3", False),
        (">=9.0.0", False),
        ("*", False),
        ("1.2", False),
        ("1.2.x", False),
        ("latest", False),
    ],
)
def test_what_counts_as_an_exact_npm_pin(version, exact):
    assert bool(_EXACT_NPM.fullmatch(version)) is exact


def _load_manifest() -> dict:
    return json.loads(_MANIFEST.read_text(encoding="utf-8"))


def test_every_python_dependency_is_pinned_exactly():
    manifest = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    project = manifest["project"]
    groups = [
        manifest["build-system"]["requires"],
        project["dependencies"],
        *project["optional-dependencies"].values(),
    ]
    requirements = [requirement for group in groups for requirement in group]
    assert requirements, "no dependencies found, the check would be empty"
    loose = [requirement for requirement in requirements if not _is_exact_pip(requirement)]
    assert not loose, f"not pinned exactly in pyproject.toml: {loose}. {_HOW_TO_FIX}"


def test_every_frontend_dependency_is_pinned_exactly():
    manifest = _load_manifest()
    pins = {**manifest["dependencies"], **manifest["devDependencies"]}
    assert pins, "no dependencies found, the check would be empty"
    loose = {name: version for name, version in pins.items() if not _EXACT_NPM.fullmatch(version)}
    assert not loose, f"not pinned exactly in frontend/package.json: {loose}. {_HOW_TO_FIX}"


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


_STEP = f"""      - name: Audit
        working-directory: frontend
        run: {_AUDIT_COMMAND}
"""
_WEB = "jobs:\n  web:\n    steps:\n" + _STEP


def test_an_armed_audit_step_is_accepted():
    assert _audit_gate_problems(_WEB) == []


# Each way to switch the gate off while its command stays in the file (#389).
@pytest.mark.parametrize(
    "workflow",
    [
        pytest.param(_WEB.replace("omit=dev", "omit=dev || true"), id="result-ignored"),
        pytest.param(_WEB.replace("run: ", "run: 'true' # "), id="only-a-comment"),
        pytest.param(_WEB + "        continue-on-error: true\n", id="step-may-fail"),
        pytest.param(_WEB + "        if: false\n", id="never-runs"),
        pytest.param(_WEB.replace(": frontend", ": ."), id="in-another-directory"),
        pytest.param(
            _WEB.replace("web:\n", "web:\n    continue-on-error: true\n"), id="job-may-fail"
        ),
        pytest.param(
            "jobs:\n  web:\n    steps: []\n  other:\n    steps:\n" + _STEP, id="in-another-job"
        ),
    ],
)
def test_a_disarmed_audit_step_is_rejected(workflow):
    assert _audit_gate_problems(workflow)
