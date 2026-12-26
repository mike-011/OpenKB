"""Every CI job is bounded and installs what it names (#186).

Without ``timeout-minutes`` a hung job holds a runner for GitHub's default six
hours.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

_WORKFLOWS = sorted((Path(__file__).resolve().parents[1] / ".github" / "workflows").glob("*.yml"))
_JOBS = [
    (path.name, name, job)
    for path in _WORKFLOWS
    for name, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items()
]


# The weekly mutation run cannot be done in 30 minutes (#463).
_LONG_JOBS = {("mutation.yml", "mutmut"): 180}


@pytest.mark.parametrize(("workflow", "name", "job"), _JOBS, ids=[f"{w}:{n}" for w, n, _ in _JOBS])
def test_job_has_a_timeout(workflow, name, job):
    minutes = job.get("timeout-minutes")
    assert isinstance(minutes, int) and 0 < minutes <= _LONG_JOBS.get((workflow, name), 30), (
        f"{workflow}:{name}: {minutes!r}"
    )


def test_smoke_jobs_pin_the_helper_packages():
    ci = (_WORKFLOWS[0].parent / "ci.yml").read_text(encoding="utf-8")
    installs = [line for line in ci.splitlines() if "pip install" in line and "httpx" in line]
    assert installs, "scan would be vacuous"
    for line in installs:
        for package in ("httpx", "uvicorn"):
            assert not re.search(rf"\b{package}\b(?!==)", line), f"unpinned {package}: {line}"


def test_each_job_installs_the_frontend_once():
    for workflow, name, job in _JOBS:
        scripts = "\n".join(str(step.get("run", "")) for step in job.get("steps", []))
        assert scripts.count("npm ci") <= 1, f"{workflow}:{name} runs `npm ci` twice"
