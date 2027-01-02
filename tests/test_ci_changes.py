"""The filter that lets CI run less for some pull requests (#1018)."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from document_tests import READS_DOCUMENTS

import openkb

_REPO_ROOT = Path(openkb.__file__).resolve().parents[1]
_SCRIPT = _REPO_ROOT / "scripts" / "ci_changes.py"
_CI = yaml.safe_load((_REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))


def _git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *identity, *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "code.py").write_text("print('a line that git can follow')\n" * 20)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "first")
    return tmp_path


def _lines(repo: Path) -> list[str]:
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "second")
    command = [sys.executable, str(_SCRIPT), "HEAD^1", "HEAD"]
    result = subprocess.run(command, cwd=repo, check=True, capture_output=True, text=True)
    return result.stdout.splitlines()


def _answer(repo: Path) -> str:
    """The first line: documentation only or not."""
    return _lines(repo)[0]


def _build(repo: Path) -> str:
    """The second line: did the build change. There is no third one."""
    _, build = _lines(repo)
    return build


@pytest.mark.parametrize(
    ("paths", "answer"),
    [
        (["README.md"], "true"),
        (["CHANGELOG.md", "docs/a/вступ.md", "docs/a/b.png", "examples/x/README.md"], "true"),
        (["LICENSE"], "true"),
        (["AGENTS/rules/tickets.md"], "true"),
        (["AGENTS/scripts/board.py"], "true"),
        (["AGENTS/rules/tickets.md", "AGENTS/scripts/work.py", "AGENTS.md"], "true"),
        (["AGENTS/scripts/notes.txt"], "false"),
        (["README.md", "openkb/cli.py"], "false"),
        # These look like documents, but code or a build reads them.
        (["openkb/prompts/skill_create.md"], "false"),
        (["skills/openkb/SKILL.md"], "false"),
        (["tests/data/page.md"], "false"),
        (["benchmarks/README.md"], "false"),
        ([".env.example"], "false"),
        (["examples/configuration/config.yaml"], "false"),
        (["docs/.gitignore"], "false"),
        (["docs/results.json"], "false"),
        ([".github/pull_request_template.md"], "false"),
        (["pyproject.toml"], "false"),
        (["README.md.py"], "false"),
        (["docs/a.md.py"], "false"),
        ([], "false"),
        # A line break or a byte that is not UTF-8 in the name (surrogateescape).
        (["docs/a\nb.md"], "true"),
        (["docs/a\r\nb.md"], "true"),
        (["docs/caf\udce9.md"], "true"),
        (["docs/a\nb.md", "AGENTS/scripts/a\nb.py"], "true"),
        (["docs/caf\udce9.md", "openkb/a.py"], "false"),
    ],
)
def test_only_documents_take_the_short_way(repo, paths, answer):
    for path in paths:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("text\n")
    assert _answer(repo) == f"docs_only={answer}"


def test_code_moved_to_the_documents_is_a_change_of_code(repo):
    (repo / "docs").mkdir()
    _git(repo, "mv", "code.py", "docs/code.md")
    assert _answer(repo) == "docs_only=false"


@pytest.mark.parametrize(
    ("paths", "answer"),
    [
        ([".github/workflows/ci.yml"], "true"),
        ([".github/scripts/boot_smoke.py"], "true"),
        ([".github/pull_request_template.md"], "true"),
        (["pyproject.toml"], "true"),
        (["uv.lock"], "true"),
        (["uv.toml"], "true"),
        ([".python-version"], "true"),
        (["scripts/import_check.py"], "true"),
        (["scripts/estimate.json"], "true"),
        (["conftest.py"], "true"),
        (["tests/conftest.py"], "true"),
        (["tests/live/conftest.py"], "true"),
        (["tests/network_guard/child/sitecustomize.py"], "true"),
        (["pytest.ini"], "true"),
        ([".pytest.toml"], "true"),
        (["tox.ini"], "true"),
        (["setup.cfg"], "true"),
        (["hatch_build.py"], "true"),
        # Nothing changed: there is nothing to be sure about.
        ([], "true"),
        # One file of the build among others is enough.
        (["README.md", "openkb/cli.py", "uv.lock"], "true"),
        (["openkb/cli.py"], "false"),
        (["openkb/cli.py", "tests/test_cli.py", "README.md"], "false"),
        (["README.md"], "false"),
        (["AGENTS/scripts/board.py"], "false"),
        (["openkb/scripts/a.py"], "false"),
        (["docs/pyproject.toml"], "false"),
        (["tests/my_conftest.py"], "false"),
        (["pyproject.toml.bak"], "false"),
        # A line break in a name: `.` must cross it, or the build file is not named.
        (["scripts/a\nb.py"], "true"),
        (["scripts/a\rb.py"], "true"),
        ([".github/workflows/ci\n.yml"], "true"),
        (["a\nb/conftest.py"], "true"),
        (["openkb/a\nb.py"], "false"),
        (["scripts/caf\udce9.py"], "true"),
    ],
)
def test_a_change_of_the_build_is_named(repo, paths, answer):
    for path in paths:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("text\n")
    assert _build(repo) == f"build_changed={answer}"


@pytest.mark.parametrize(
    ("old", "new"), [("code.py", "scripts/code.py"), ("uv.lock", "docs/uv.lock")]
)
def test_a_file_moved_from_or_to_the_build_is_a_change_of_the_build(repo, old, new):
    if old != "code.py":
        _git(repo, "mv", "code.py", old)
        _git(repo, "commit", "-q", "-m", "a file of the build")
    (repo / new).parent.mkdir()
    _git(repo, "mv", old, new)
    assert _build(repo) == "build_changed=true"


def test_a_file_name_cannot_start_a_line_of_the_log(repo):
    (repo / "a\n::set-output name=docs_only::true").write_text("text\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "second")
    command = [sys.executable, str(_SCRIPT), "HEAD^1", "HEAD"]
    result = subprocess.run(command, cwd=repo, check=True, capture_output=True, text=True)
    assert "set-output" in result.stderr
    assert not any(line.startswith("::") for line in result.stderr.splitlines())


def test_an_unknown_revision_is_an_error_and_gives_no_answer(repo):
    result = subprocess.run(
        [sys.executable, str(_SCRIPT), "no-such-revision", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert result.stdout == ""


def test_a_call_without_two_revisions_gives_no_answer(repo):
    """A wrong call is an error and an empty answer, so CI runs every job."""
    for args in (["HEAD"], ["HEAD", "HEAD", "extra"]):
        result = subprocess.run(
            [sys.executable, str(_SCRIPT), *args],
            cwd=repo,
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert result.stdout == ""
        assert "usage: ci_changes.py <base> <head>" in result.stderr


def test_the_workflow_starts_for_every_pull_request():
    """With a filter on the trigger the required checks would never report."""
    assert _CI[True]["pull_request"] is None  # YAML 1.1 reads a bare `on` as true


def _step(job: str, name: str) -> dict:
    [step] = [step for step in _CI["jobs"][job]["steps"] if step.get("name") == name]
    return step


def test_only_a_pull_request_into_dev_or_main_can_take_the_short_way():
    """Checks belong to the head commit, and a new base starts no new run.

    From any other base, code could reach `dev` with the checks of a short run.
    """
    [files] = [step for step in _CI["jobs"]["changes"]["steps"] if step.get("id") == "files"]
    assert files["if"] == (
        "github.event_name == 'pull_request' "
        '&& contains(fromJSON(\'["dev", "main"]\'), github.base_ref)'
    )


def test_the_short_way_condition_is_case_insensitive():
    """GitHub's `contains()` ignores case, so `DEV` also matches.

    A reviewer could replace `contains()` with a case-sensitive check and
    not notice until a fork named `Dev` ran the short pipeline.
    """
    [files] = [step for step in _CI["jobs"]["changes"]["steps"] if step.get("id") == "files"]
    assert "contains(" in files["if"]


def test_the_mypy_step_is_pinned():
    """The Mypy condition must live in a test so nobody loses it."""
    [step] = [step for step in _CI["jobs"]["check"]["steps"] if step.get("name") == "Mypy"]
    assert step == {
        "name": "Mypy",
        "if": "needs.changes.outputs.docs_only != 'true'",
        "run": "uv run --no-sync mypy openkb",
    }


def test_the_answer_comes_from_the_script_alone():
    """An error must leave the answer empty, so the line has no fallback."""
    job = _CI["jobs"]["changes"]
    assert job["outputs"] == {
        "docs_only": "${{ steps.files.outputs.docs_only }}",
        "build_changed": "${{ steps.files.outputs.build_changed }}",
    }
    checkout, files = job["steps"][:2]
    # The merge commit and, for the commit lint, the full history.
    assert checkout["with"]["fetch-depth"] == 0
    assert "ref" not in checkout["with"]
    assert files["id"] == "files"
    assert files["run"] == 'python3 scripts/ci_changes.py HEAD^1 HEAD >> "$GITHUB_OUTPUT"'


# What answers in seconds; `mypy` is not one of these and stays in `check`.
_QUICK = ("commit_lint.py", '/actionlint" ', "ruff check", "ruff format")


@pytest.mark.parametrize("command", _QUICK)
def test_the_quick_checks_run_before_every_other_job_and_only_there(command):
    jobs = [
        name
        for name, job in _CI["jobs"].items()
        if any(command in step.get("run", "") for step in job["steps"])
    ]
    assert jobs == ["changes"]


def test_a_quick_check_that_fails_makes_its_job_fail():
    """Every event starts the job, and no step of it lets a failure pass."""
    job = _CI["jobs"]["changes"]
    assert "if" not in job and "needs" not in job
    assert "continue-on-error" not in yaml.safe_dump(job)
    conditions = [step["if"] for step in job["steps"] if "if" in step]
    # A status function would start a step after a failed one.
    assert [c for c in conditions if re.search(r"(always|cancelled|failure|success)\(", c)] == []


def test_no_failure_of_the_first_job_skips_a_required_check_unnoticed():
    """A skipped required check counts as passed, so `check` must run and be red."""
    jobs = {name: job for name, job in _CI["jobs"].items() if name != "changes"}
    assert {"check", "web", "container-smoke", "web-e2e"} <= set(jobs)
    # On a pull request the others do not start after a failed quick check. On a
    # push and a manual run, and without an answer of the filter, they run.
    full = (
        "${{ !cancelled() && needs.changes.outputs.docs_only != 'true' "
        "&& (github.event_name != 'pull_request' || needs.changes.result != 'failure') }}"
    )
    # These two also wait for the wheel of `web` (tests/test_ci_build_once.py).
    of_web = dict.fromkeys(["container-smoke", "web-e2e"], ["changes", "web"])
    for name, job in jobs.items():
        assert job["needs"] == of_web.get(name, "changes"), name
        assert job["if"] == ("${{ !cancelled() }}" if name == "check" else full), name


def test_the_mypy_step_is_in_check_not_in_changes():
    """Mypy is expensive and runs only in `check`, not in the quick `changes`."""
    assert not any("mypy" in step.get("run", "") for step in _CI["jobs"]["changes"]["steps"])
    assert any(step.get("name") == "Mypy" for step in _CI["jobs"]["check"]["steps"])


def test_check_is_red_at_once_on_a_pull_request_without_passed_quick_checks():
    """Also when `changes` was cut off: then nothing has linted."""
    first = _CI["jobs"]["check"]["steps"][0]
    assert first["if"] == (
        "github.event_name == 'pull_request' && needs.changes.result != 'success'"
    )
    assert "exit 1" in first["run"].splitlines()
    assert "continue-on-error" not in first


def test_check_runs_in_full_on_a_push_and_is_red_at_its_end():
    steps = _CI["jobs"]["check"]["steps"]
    last = steps[-1]
    assert last["if"] == (
        "${{ !cancelled() && github.event_name != 'pull_request' "
        "&& needs.changes.result != 'success' }}"
    )
    assert "exit 1" in last["run"].splitlines()
    assert "continue-on-error" not in last


def test_the_reviewer_gets_the_risky_lines_after_a_failed_quick_check():
    steps = _CI["jobs"]["check"]["steps"]
    [checkout] = [step for step in steps if step.get("uses", "").startswith("actions/checkout@")]
    assert checkout["if"] == "${{ !cancelled() }}"
    assert checkout["with"]["fetch-depth"] == 0
    lines = _step("check", "Lines to understand before the merge")
    assert lines["if"] == "${{ !cancelled() && github.event_name == 'pull_request' }}"


def test_the_supported_versions_skip_the_suite_only_on_a_clear_answer():
    """An empty output is not 'false', so without an answer the suite runs."""
    steps = _CI["jobs"]["python-versions"]["steps"]
    [step] = [step for step in steps if step.get("name") == "Pytest"]
    assert step == {
        "name": "Pytest",
        "if": "needs.changes.outputs.build_changed != 'false'",
        "run": "uv run --no-sync pytest -n 4 --dist worksteal",
    }
    [check] = [step for step in steps if step.get("name") == "Import check"]
    assert check == {
        "name": "Import check",
        "run": "uv run --no-sync python scripts/import_check.py",
    }


def test_nothing_else_is_skipped_by_an_unchanged_build():
    """The answer is for one step only; no other job or step may use it."""
    assert yaml.safe_dump(_CI, width=10**6).count("needs.changes.outputs.build_changed") == 1


def test_documentation_still_runs_the_tests_that_read_it():
    [step] = [step for step in _CI["jobs"]["check"]["steps"] if step.get("name") == "Pytest"]
    assert "docs_only == 'true' && '-m docs' || ''" in step["run"]
    assert "if" not in step


def test_the_list_of_document_tests_names_real_files():
    tests = Path(__file__).parent
    assert [name for name in sorted(READS_DOCUMENTS) if not (tests / name).is_file()] == []
