"""Docs-vs-workflow assertions: CI promises made in docs must hold.

CONTRIBUTING.md, AGENTS.md and docs/dependency-pins.md make checkable
promises about CI ("the `check` and `web` checks are green", commands the
`check` job runs, which jobs install the wheel ...). Documentation drifts
from workflows slowly and silently (review findings #176-#178 class). Each
claim below pairs a verbatim quote with the workflow fact it promises, and
the tests check BOTH directions:

- the quote still exists in the named document (whitespace-normalized), so
  rewording a doc line forces this table to be re-verified; and
- the fact still holds in the workflows, so changing CI forces the docs (or
  this table) to follow.

Add a claim by adding a row; keep quotes short but unique.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import openkb

_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent
_WORKFLOW_DIR = _REPO_ROOT / ".github" / "workflows"


def _norm(text: str) -> str:
    """Whitespace-normalized text so line-broken quotes still match."""
    return " ".join(text.split())


def _load_workflows() -> dict[str, dict]:
    docs: dict[str, dict] = {}
    for path in sorted(_WORKFLOW_DIR.glob("*.yml")):
        docs[path.name] = yaml.safe_load(path.read_text())
    return docs


def _runs_of_job(workflows: dict[str, dict], wf_name: str, job: str) -> str:
    steps = workflows[wf_name]["jobs"][job]["steps"]
    return "\n".join(str(step.get("run", "")) for step in steps)


def _all_runs(workflows: dict[str, dict]) -> str:
    chunks: list[str] = []
    for doc in workflows.values():
        for job in doc.get("jobs", {}).values():
            for step in job.get("steps", []) or []:
                chunks.append(str(step.get("run", "")))
    return "\n".join(chunks)


def fact_problems(fact: tuple, workflows: dict[str, dict]) -> list[str]:
    """Problems of one workflow fact (empty list = the fact holds)."""
    kind = fact[0]
    if kind == "jobs_exist":
        _, wf_name, jobs = fact
        defined = set(workflows[wf_name].get("jobs", {}))
        return [f"{wf_name} does not define job {j!r}" for j in jobs if j not in defined]
    if kind == "job_runs_contain":
        _, wf_name, job, needles = fact
        runs = _runs_of_job(workflows, wf_name, job)
        return [f"{wf_name}:{job} runs nothing like {n!r}" for n in needles if n not in runs]
    if kind == "any_workflow_runs_contain":
        (_, needles) = fact
        runs = _all_runs(workflows)
        return [f"no workflow runs anything like {n!r}" for n in needles if n not in runs]
    raise ValueError(f"unknown fact kind {kind!r}")


# (id, document, verbatim quote, promised workflow fact)
_CLAIMS: list[tuple[str, str, str, tuple]] = [
    (
        "merge-gate-jobs",
        "CONTRIBUTING.md",
        "The `check` and `web` checks are green on the merge result",
        ("jobs_exist", "ci.yml", ["check", "web"]),
    ),
    (
        "agents-merge-gate-jobs",
        "AGENTS.md",
        "the `check` and `web` checks must be green on the same revision",
        ("jobs_exist", "ci.yml", ["check", "web"]),
    ),
    (
        "local-install-command",
        "CONTRIBUTING.md",
        "Everything installs with one command: `uv sync --extra dev --extra api --python 3.12`.",
        ("job_runs_contain", "ci.yml", "check", ["uv sync", "--extra dev", "--extra api"]),
    ),
    (
        "pre-push-commands",
        "CONTRIBUTING.md",
        "Before every push, four things: `ruff check .` and `ruff format --check .`"
        " for style, `mypy openkb` for types, `pytest` for tests, and"
        " `python scripts/commit_lint.py --range origin/dev..HEAD`",
        (
            "job_runs_contain",
            "ci.yml",
            "check",
            [
                "ruff check .",
                "ruff format --check .",
                "mypy openkb",
                "pytest",
                "scripts/commit_lint.py",
            ],
        ),
    ),
    (
        "e2e-in-ci",
        "CONTRIBUTING.md",
        "They are the slowest, so locally they are run on purpose, and the full set is left to CI.",
        ("any_workflow_runs_contain", ["playwright test"]),
    ),
    (
        "wheel-install-jobs",
        "docs/dependency-pins.md",
        "Two CI jobs install the **built wheel** and deliberately ignore `uv.lock`:",
        ("jobs_exist", "ci.yml", ["container-smoke", "web-e2e"]),
    ),
]


@pytest.mark.parametrize("claim", _CLAIMS, ids=[c[0] for c in _CLAIMS])
def test_claim_is_still_documented(claim):
    """The quoted promise must still exist - rewording docs re-opens review."""
    _, doc_name, quote, _ = claim
    text = (_REPO_ROOT / doc_name).read_text()
    assert _norm(quote) in _norm(text), (
        f"the claim {claim[0]!r} quotes a line that no longer exists in "
        f"{doc_name}:\n  {quote!r}\n\nHow to fix: re-verify the workflow fact "
        "behind the claim, then update the quote (or drop the row) in "
        "tests/test_docs_workflow.py in the same change."
    )


@pytest.mark.parametrize("claim", _CLAIMS, ids=[c[0] for c in _CLAIMS])
def test_claim_matches_the_workflows(claim):
    """The promised workflow fact must hold - CI changes must drag docs along."""
    claim_id, _, quote, fact = claim
    problems = fact_problems(fact, _load_workflows())
    assert not problems, (
        f"docs promise ({claim_id}: {quote!r}) but the workflows break it:\n"
        + "\n".join(f"  - {p}" for p in problems)
        + "\n\nHow to fix: restore the promised CI behavior, or change the doc "
        "line and the claim row together (docs-vs-workflow drift is the "
        "#176-#178 finding class)."
    )


def test_fact_detectors_flag_mismatches():
    workflows = {"ci.yml": {"jobs": {"check": {"steps": [{"run": "pytest"}]}}}}
    assert fact_problems(("jobs_exist", "ci.yml", ["check", "web"]), workflows) == [
        "ci.yml does not define job 'web'"
    ]
    assert fact_problems(("job_runs_contain", "ci.yml", "check", ["pytest"]), workflows) == []
    assert fact_problems(("job_runs_contain", "ci.yml", "check", ["mypy openkb"]), workflows) == [
        "ci.yml:check runs nothing like 'mypy openkb'"
    ]
    assert fact_problems(("any_workflow_runs_contain", ["playwright test"]), workflows) == [
        "no workflow runs anything like 'playwright test'"
    ]
