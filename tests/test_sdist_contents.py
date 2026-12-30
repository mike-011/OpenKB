"""Leftovers of a build stay out of the source archive of a release (#1009).

hatchling takes every file of the checkout into the sdist that the root
``.gitignore`` does not name. It does not read ``frontend/.gitignore``, so the
sdist of a release shipped ``frontend/node_modules``. The tests ask git about the
root file alone: hatchling is not installed where the suite runs.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "path",
    [
        "frontend/node_modules/x/index.js",
        "frontend/test-results/run/trace.zip",
        "frontend/playwright-report/index.html",
        "frontend/playwright/.cache/x.js",
        "frontend/playwright.config.test.ts",
        "frontend/.env.local",
        "frontend/npm-debug.log",
        ".venv-e2e/bin/python",
    ],
)
def test_root_gitignore_names_the_leftover(tmp_path, path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    shutil.copy(REPO_ROOT / ".gitignore", tmp_path / ".gitignore")
    found = subprocess.run(
        ["git", "-c", "core.excludesFile=", "check-ignore", "-q", path], cwd=tmp_path
    )
    assert found.returncode == 0, f"{path} would ship in the sdist"


def test_root_gitignore_names_no_source_of_the_interface():
    dropped = subprocess.run(
        ["git", "ls-files", "-ci", "--exclude-from=.gitignore", "--", "frontend", "openkb"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert not dropped, "tracked files that would be missing from the sdist"
