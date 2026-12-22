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

import re
from pathlib import Path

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
