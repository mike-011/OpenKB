"""Security contract for ``.github/workflows/publish.yml`` (Refs #252).

The publish workflow builds and ships the package. Arbitrary third-party
code runs during the build (npm lifecycle scripts, Python build hooks), so
the contract enforced here is a privilege split:

- untrusted build work (``npm ci``, ``pip install``, ``python -m build``)
  must never run in a job holding ``id-token: write`` or ``contents: write``;
- ``actions/checkout`` must not persist credentials into the workspace;
- every ``pip install`` must pin its requirements exactly (the repo's
  exact-pin supply-chain policy, see pyproject.toml).

Each test is a red regression for one clause of review finding #252.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

_WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "publish.yml"

# Steps that execute untrusted code: npm lifecycle scripts run on install,
# Python build backend hooks run during `python -m build`, and pip runs
# arbitrary setup code from whatever it installs.
_UNTRUSTED_MARKERS = ("npm ci", "pip install", "python -m build")

_PIP_INSTALL = re.compile(r"pip install\s+(?P<args>[^\n]+)")


def _workflow():
    return yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))


def _run_scripts(job):
    return [
        str(step["run"])
        for step in job.get("steps", [])
        if isinstance(step, dict) and "run" in step
    ]


def _holds_write_permissions(job):
    perms = job.get("permissions") or {}
    return perms.get("id-token") == "write" or perms.get("contents") == "write"


def _runs_untrusted(job):
    scripts = "\n".join(_run_scripts(job))
    return any(marker in scripts for marker in _UNTRUSTED_MARKERS)


def test_untrusted_build_steps_never_run_with_write_permissions():
    offenders = sorted(
        name
        for name, job in _workflow()["jobs"].items()
        if _runs_untrusted(job) and _holds_write_permissions(job)
    )
    assert offenders == [], (
        "jobs running npm ci / pip install / python -m build must not hold "
        f"id-token: write or contents: write, got: {offenders}"
    )


def test_privileged_job_publishes_prebuilt_artifacts_only():
    jobs = _workflow()["jobs"]
    privileged = sorted(name for name, job in jobs.items() if _holds_write_permissions(job))
    assert privileged, "expected at least one job with publish permissions"
    for name in privileged:
        job = jobs[name]
        assert not _runs_untrusted(job), f"privileged job {name!r} must not run build/install steps"
        assert job.get("needs"), (
            f"privileged job {name!r} must consume the build job's output via needs"
        )
        uses = [str(step.get("uses", "")) for step in job.get("steps", [])]
        assert any(u.startswith("actions/download-artifact") for u in uses), (
            f"privileged job {name!r} must download prebuilt artifacts"
        )


def test_checkout_never_persists_credentials():
    for name, job in _workflow()["jobs"].items():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("actions/checkout"):
                persisted = (step.get("with") or {}).get("persist-credentials")
                assert persisted is False, (
                    f"checkout in job {name!r} must set persist-credentials: false, "
                    f"got {persisted!r}"
                )


def test_pip_installs_are_pinned():
    for name, job in _workflow()["jobs"].items():
        for script in _run_scripts(job):
            for match in _PIP_INSTALL.finditer(script):
                for token in match.group("args").split():
                    if token.startswith("-"):
                        continue
                    assert "==" in token, (
                        f"job {name!r} installs unpinned requirement {token!r} "
                        "— pin it with == (exact-pin policy)"
                    )


def _guard_step() -> dict:
    """The first step of the first job: nothing may run before the ref check."""
    jobs = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    return jobs["build"]["steps"][0]


@pytest.mark.parametrize(
    ("ref", "allowed"),
    [
        ("refs/tags/v0.5.1", True),
        ("refs/tags/v0.2.0rc1", True),
        ("refs/heads/main", False),
        ("refs/heads/v1-hotfix", False),
        ("refs/tags/nightly", False),
    ],
)
def test_release_runs_only_on_a_version_tag(ref, allowed):
    """#183: dispatched from a branch, the workflow would name the release after it."""
    step = _guard_step()
    assert "run" in step, "the first build step must be the ref guard"
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={"PATH": os.environ["PATH"], "GITHUB_REF": ref},
        capture_output=True,
    )
    assert (result.returncode == 0) is allowed


def test_publish_job_waits_for_the_guarded_build():
    jobs = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    assert jobs["publish"]["needs"] == "build"
    assert "if" not in jobs["publish"], "an `if:` could run publish after a failed guard"
