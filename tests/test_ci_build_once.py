"""CI builds the frontend and the wheel once, and keeps downloads between runs (#1018).

`needs` and the conditions of the jobs are in tests/test_ci_changes.py.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

import openkb

_ROOT = Path(openkb.__file__).resolve().parents[1]


def _jobs(workflow: str) -> dict[str, dict]:
    text = (_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
    return yaml.safe_load(text)["jobs"]


_CI = _jobs("ci.yml")
_USERS = ["container-smoke", "web-e2e"]


def _runs(job: str) -> str:
    return "\n".join(step.get("run", "") for step in _CI[job]["steps"])


def _position(job: str, part: str) -> int:
    """The one step of the job with this text in its `uses` or `run`."""
    [position] = [
        number
        for number, step in enumerate(_CI[job]["steps"])
        if part in step.get("uses", "") + step.get("run", "")
    ]
    return position


def _pin_of_the_release(action: str) -> str:
    """publish.yml passes its build on with the same two actions."""
    [pin] = [
        step["uses"]
        for job in _jobs("publish.yml").values()
        for step in job["steps"]
        if step.get("uses", "").startswith(f"actions/{action}@")
    ]
    return pin


def test_only_web_builds_the_frontend_and_the_wheel():
    build = re.compile(r"npm run build|uv build|python3? -m build|pip wheel|stamp_build")
    assert [name for name in _CI if build.search(_runs(name))] == ["web"]


def test_web_uploads_the_wheel_right_after_the_build():
    upload = _position("web", "actions/upload-artifact@")
    # A failed lint or audit must not keep the wheel from the other jobs.
    assert _position("web", "uv build --wheel") == upload - 1
    assert upload < _position("web", "npm run lint")
    assert _CI["web"]["steps"][upload] == {
        "uses": _pin_of_the_release("upload-artifact"),
        "with": {
            "name": "wheel",
            "path": "dist/*.whl",
            "if-no-files-found": "error",
            "retention-days": 7,
            "overwrite": True,  # a re-run of the job uploads the same name again
        },
    }


@pytest.mark.parametrize("job", _USERS)
def test_the_wheel_of_web_is_tested_or_the_job_fails(job):
    """By `name`: a missing artifact is then an error, with `pattern` it is none."""
    download = _position(job, "actions/download-artifact@")
    assert _CI[job]["steps"][download] == {
        "uses": _pin_of_the_release("download-artifact"),
        "with": {"name": "wheel", "path": "dist"},
    }
    assert download < _position(job, "dist/*.whl")
    assert "continue-on-error" not in yaml.safe_dump(_CI[job])


def test_every_install_of_the_frontend_keeps_the_npm_downloads():
    jobs = [name for name in _CI if "npm ci" in _runs(name)]
    assert jobs == ["web", "web-e2e"]
    for name in jobs:
        options = _CI[name]["steps"][_position(name, "actions/setup-node@")]["with"]
        assert options["cache"] == "npm", name
        assert options["cache-dependency-path"] == "frontend/package-lock.json", name


def test_the_browsers_are_kept_for_one_version_of_playwright():
    cache = _position("web-e2e", "actions/cache@")
    install = _position("web-e2e", "playwright install --with-deps chromium")
    assert cache < install
    # No `restore-keys`, and no `if:` on the install: a hit lacks the system packages.
    assert _CI["web-e2e"]["steps"][cache]["with"] == {
        "path": "~/.cache/ms-playwright",
        "key": "playwright-${{ runner.os }}-${{ hashFiles('frontend/package-lock.json') }}",
    }
    assert "if" not in _CI["web-e2e"]["steps"][install]


def test_a_release_is_built_without_any_cache():
    """A cache written by another run could put its files into the release."""
    for job in _jobs("publish.yml").values():
        for step in job["steps"]:
            assert not step.get("uses", "").startswith("actions/cache"), step
            options = step.get("with", {})
            assert not {"cache", "enable-cache"} & set(options), step
    # setup-node caches by itself when package.json names the package manager.
    manifest = json.loads((_ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert "packageManager" not in manifest
    assert "packageManager" not in manifest.get("devEngines", {})
