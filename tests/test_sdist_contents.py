"""Only files of the project get into the source archive of a release (#1009, #1017).

hatchling packs every file of the checkout, except those that the root
``.gitignore`` names: it does not read ``docs/.gitignore``, ``frontend/.gitignore``
or ``.git/info/exclude``. The list of files in ``pyproject.toml`` keeps the others
out. The tests build a real archive from a copy of the project. They need `uv`
with hatchling in its cache, which `uv sync` puts there; they need no network and
no `npm`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Made by the release build, ignored by git; they must ship.
_BUILT = {
    "openkb/web/index.html",
    "openkb/web/assets/app.js",
    "openkb/_build_stamp",
    "openkb/_build_channel",
}
_PRIVATE = [
    "docs/private-note.md",  # hidden by docs/.gitignore
    "frontend/logs/run.txt",  # these three by frontend/.gitignore
    "frontend/.idea/workspace.xml",
    "frontend/.vscode/settings.json",
    "private/notes.md",  # by .git/info/exclude
    "openkb/private-note.md",  # by .git/info/exclude, inside the package
    ".env.local",
    "todo.txt",  # by nothing, `git status` shows it
]


def _cannot_build(reason: str) -> None:
    """Skip on a machine without the tools; CI has them, so there it is a failure."""
    if os.environ.get("CI"):
        pytest.fail(f"cannot build the sdist: {reason}")
    pytest.skip(reason)


def _write(root: Path, name: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text("x\n", encoding="utf-8")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout


@pytest.fixture(scope="module")
def release(tmp_path_factory):
    """An sdist, and a wheel made from it, of a copy of the project with private files."""
    uv = os.environ.get("UV") or shutil.which("uv")
    if not uv:
        _cannot_build("uv is not installed")
    root = tmp_path_factory.mktemp("release") / "project"
    tracked = [n for n in _git(REPO_ROOT, "ls-files", "-z").split("\0") if n]
    for name in tracked:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        if name.startswith("examples/docs/"):
            (root / name).touch()  # 25 MB of PDFs, only their names matter
        else:
            shutil.copy(REPO_ROOT / name, root / name)
    _git(root, "init", "-q")
    _git(root, "add", "-A", "-f")
    (root / ".git/info/exclude").write_text("/private/\n/openkb/private-note.md\n")
    for name in [*_BUILT, *_PRIVATE]:
        _write(root, name)

    build = subprocess.run(
        [uv, "build", "--offline", "--python", sys.executable, "--out-dir", "dist"],
        cwd=root,
        capture_output=True,
        text=True,
        env={**os.environ, "SETUPTOOLS_SCM_PRETEND_VERSION": "1.2.3"},
    )
    if "network was disabled" in build.stderr:
        _cannot_build("the build tools are not in the cache of uv: run `uv sync` first")
    assert build.returncode == 0, build.stderr
    sdist = root / "dist/openkb-1.2.3.tar.gz"
    with tarfile.open(sdist) as archive:
        in_sdist = {m.name.partition("/")[2] for m in archive if m.isfile()}
    with zipfile.ZipFile(root / "dist/openkb-1.2.3-py3-none-any.whl") as archive:
        in_wheel = set(archive.namelist())
    return SimpleNamespace(root=root, sdist=sdist, in_sdist=in_sdist, in_wheel=in_wheel)


@pytest.mark.parametrize("path", _PRIVATE)
def test_a_file_that_git_does_not_track_stays_out(release, path):
    assert path not in release.in_sdist
    assert path not in release.in_wheel


def test_the_built_interface_and_the_stamps_ship(release):
    assert _BUILT <= release.in_sdist
    assert _BUILT <= release.in_wheel, "the wheel is built from the sdist"


def _check(root: Path, sdist: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(root / "scripts/check_sdist.py"), str(sdist)],
        capture_output=True,
        text=True,
    )


def test_the_check_accepts_the_real_sdist(release):
    """A tracked file is missing here? Name it in the sdist `include` of pyproject.toml."""
    result = _check(release.root, release.sdist)
    assert result.returncode == 0, result.stderr
    assert "warning" not in result.stdout, result.stdout


@pytest.mark.parametrize(
    ("change", "code", "says"),
    [
        pytest.param({"docs/note.md": True}, 1, "docs/note.md", id="not-in-git"),
        pytest.param({"openkb/a.py": False}, 0, "openkb/a.py", id="tracked-file-missing"),
        pytest.param({"examples/docs/b.pdf": False}, 0, "", id="left-out-on-purpose"),
    ],
)
def test_the_check_names_the_difference(tmp_path, change, code, says):
    shutil.copytree(REPO_ROOT / "scripts", tmp_path / "scripts")
    names = {"openkb/a.py", "examples/docs/b.pdf"}
    for name in names:
        _write(tmp_path, name)
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "openkb", "examples")
    names |= {"PKG-INFO", *_BUILT} | {n for n, added in change.items() if added}
    names -= {n for n, added in change.items() if not added}
    sdist = tmp_path / "x.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        for name in names:
            archive.addfile(tarfile.TarInfo(f"openkb-1/{name}"))
    result = _check(tmp_path, sdist)
    assert result.returncode == code, result.stderr
    if says:
        assert says in result.stdout + result.stderr
    else:
        assert "warning" not in result.stdout


def test_the_check_fails_on_a_file_that_is_no_archive(tmp_path):
    (tmp_path / "x.tar.gz").write_text("x")
    assert _check(REPO_ROOT, tmp_path / "x.tar.gz").returncode == 2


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
        ".env.local",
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
