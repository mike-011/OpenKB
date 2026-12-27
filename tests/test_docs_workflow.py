"""What the documents promise about CI is true in the workflows.

CONTRIBUTING.md, AGENTS.md and docs/dependency-pins.md name jobs and commands.
This file checks the facts and not the sentences, so the documents can be
reworded freely. Who changes a fact here changes the documents as well.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import openkb

_WORKFLOWS = Path(openkb.__file__).resolve().parents[1] / ".github" / "workflows"
_JOBS = yaml.safe_load((_WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"]


@pytest.mark.parametrize(
    ("job", "commands"),
    [
        # "Before every push": the same commands decide in CI, after the same install.
        (
            "check",
            [
                "uv sync --locked --extra dev --extra api",
                "ruff check .",
                "ruff format --check .",
                "mypy openkb",
                "pytest",
                "scripts/commit_lint.py",
            ],
        ),
        ("web", ["npm run build"]),  # with `check` the second required job
        ("web-e2e", ["playwright test", "dist/openkb-*.whl"]),  # the full set is left to CI
        ("container-smoke", ["dist/openkb-*.whl"]),  # both install the built wheel
    ],
)
def test_the_job_runs_what_the_documents_promise(job, commands):
    script = "\n".join(str(step.get("run", "")) for step in _JOBS[job]["steps"])
    assert [command for command in commands if command not in script] == []
