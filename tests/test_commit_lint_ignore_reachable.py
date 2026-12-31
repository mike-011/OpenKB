"""``--ignore-reachable``: commits that are already on ``main`` are not linted again (#815).

A true merge of ``main`` into ``dev`` brings commits of ``main`` into the range of
the pull request. Their messages cannot be rewritten without losing the merge
ancestry, so both gates (``scripts/commit_lint.py`` and ``tests/test_message_lint.py``)
leave them out. Every other commit of the range is still checked.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cl = _load("commit_lint_ignore", _ROOT / "scripts" / "commit_lint.py")
gate = _load("message_lint_ignore", _ROOT / "tests" / "test_message_lint.py")

_ON_MAIN = "chore(deps): bump the actions group with 8 updates (#340)"
_BAD = "fix(x): no ticket here"
_IGNORE = ["--ignore-reachable", "origin/main"]


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _commit(repo: Path, message: str) -> None:
    _git(repo, "commit", "-q", "--allow-empty", "-m", message)


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    """A branch off dev that merged main, as in #999; main holds one ticketless commit."""
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "dev")
    _git(path, "config", "user.name", "Harry Potter")
    _git(path, "config", "user.email", "lint@noname099.xyz")
    _git(path, "config", "commit.gpgsign", "false")
    _commit(path, "chore: baseline\n\nRefs #1")
    _git(path, "checkout", "-q", "-b", "main")
    _commit(path, _ON_MAIN)
    _git(path, "update-ref", "refs/remotes/origin/main", "main")
    _git(path, "checkout", "-q", "-b", "align", "dev")
    _git(path, "merge", "-q", "--no-ff", "-m", "merge: bring main into dev\n\nRefs #1", "main")
    monkeypatch.chdir(path)
    monkeypatch.delenv("PR_TITLE", raising=False)
    return path


def _script(*options: str) -> int:
    return cl.main(["--range", "dev..align", *options])


def _flagged(repo: Path, ignore: str | None = "origin/main") -> list[str]:
    found = gate._lint_git_range("dev..align", ignore_reachable=ignore, repo=repo)
    return [subject for subject, _ in found]


def test_commits_already_on_main_are_skipped(repo):
    assert _script(*_IGNORE) == 0
    assert _flagged(repo) == []


def test_without_the_option_they_are_still_checked(repo, capsys):
    assert _script() == 1
    assert capsys.readouterr().out.count("no ticket reference") == 1
    assert _flagged(repo, None) == [_ON_MAIN]


def test_other_commits_of_the_same_range_are_still_checked(repo, capsys):
    _commit(repo, _BAD)
    assert _script(*_IGNORE) == 1
    out = capsys.readouterr().out
    assert f"commit {_git(repo, 'rev-parse', '--short=7', 'HEAD')}: no ticket" in out
    assert out.count("no ticket reference") == 1
    assert _flagged(repo) == [_BAD]


def test_a_missing_branch_fails_loudly(repo, capsys):
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    with pytest.raises(SystemExit) as failure:
        _script(*_IGNORE)
    assert failure.value.code == 2
    assert "origin/main" in capsys.readouterr().err
    with pytest.raises(ValueError, match="origin/main"):
        _flagged(repo)


def test_an_empty_range_needs_no_main(repo):
    # The python-version jobs on a push to dev: shallow, origin/dev == HEAD.
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert gate._lint_git_range("HEAD..HEAD", ignore_reachable="origin/main", repo=repo) == []


def test_an_empty_name_is_not_the_same_as_no_option(repo):
    with pytest.raises(SystemExit) as failure:
        _script("--ignore-reachable", "")
    assert failure.value.code == 2


@pytest.mark.parametrize("kind", ["tags", "heads"])
def test_a_tag_or_local_branch_of_that_name_does_not_widen_the_exemption(repo, kind):
    # CI fetches every tag, and git prefers refs/tags/origin/main over the
    # branch: whoever can push a tag could otherwise exempt their own commits.
    _commit(repo, _BAD)
    _git(repo, "update-ref", f"refs/{kind}/origin/main", "HEAD")
    assert _script(*_IGNORE) == 1
    assert _flagged(repo) == [_BAD]
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    with pytest.raises(SystemExit) as failure:
        _script(*_IGNORE)
    assert failure.value.code == 2


def test_a_tag_with_the_full_remote_ref_name_is_not_the_remote_branch(repo):
    # git rev-parse also looks under refs/tags/ for a name like refs/remotes/...
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    _git(repo, "update-ref", "refs/tags/refs/remotes/origin/main", "HEAD")
    with pytest.raises(SystemExit) as failure:
        _script(*_IGNORE)
    assert failure.value.code == 2
    with pytest.raises(ValueError, match="origin/main"):
        _flagged(repo)


def test_the_error_names_a_fetch_that_works_in_a_single_branch_clone(repo, tmp_path):
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--single-branch", "-b", "dev", repo.as_uri(), str(clone))
    with pytest.raises(ValueError) as failure:
        cl.remote_branch_sha("origin/main", clone)
    commands = re.findall(r"\`(git fetch [^\`]+)\`", str(failure.value))
    assert commands
    _git(clone, *commands[0].split()[1:])
    assert cl.remote_branch_sha("origin/main", clone) == _git(repo, "rev-parse", "main")


@pytest.mark.parametrize(
    ("commit", "in_ci", "outcome"),
    [
        (None, False, "passed"),
        (_BAD, False, "failed"),
        (None, True, "failed"),
    ],
    ids=["local-correct", "local-incorrect", "ci"],
)
def test_the_pytest_gate_without_main(repo, monkeypatch, commit, in_ci, outcome):
    # The repo fixture aligns on a commit of main that carries no ticket; use
    # the plain history of dev as a single-branch clone would.
    _git(repo, "checkout", "-q", "-b", "topic", "dev")
    _commit(repo, commit or "fix(x): a correct commit\n\nRefs #1")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "dev")
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")

    real_git = gate._git
    monkeypatch.setattr(gate, "_git", lambda *args, repo=repo: real_git(*args, repo=repo))
    lint = gate._lint_git_range
    monkeypatch.setattr(gate, "_lint_git_range", lambda rng, **kw: lint(rng, repo=repo, **kw))
    monkeypatch.delenv("COMMIT_RANGE", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("TICKETS", raising=False)
    monkeypatch.delenv("TICKETLESS_AUTHOR", raising=False)
    if in_ci:
        monkeypatch.setenv("CI", "true")
        monkeypatch.setenv("COMMIT_RANGE", "origin/dev..HEAD")

    if outcome == "passed":
        gate.test_commits_in_the_range_follow_the_message_rules()
    else:
        expected = ValueError if in_ci else AssertionError
        with pytest.raises(expected, match="git fetch origin main:refs/remotes/origin/main"):
            gate.test_commits_in_the_range_follow_the_message_rules()


def test_ci_passes_the_option_for_pull_requests_only():
    workflow = yaml.safe_load((_ROOT / ".github" / "workflows" / "ci.yml").read_text())
    all_steps = workflow["jobs"]["changes"]["steps"]
    steps = [s for s in all_steps if "commit_lint.py" in s.get("run", "")]
    on_pull_request = [s for s in steps if "'pull_request'" in s["if"]]
    on_push = [s for s in steps if "'push'" in s["if"]]
    assert len(on_pull_request) == len(on_push) == 1
    assert f"--ignore-reachable {gate._IGNORE_REACHABLE} " in on_pull_request[0]["run"]
    # On a push to main the new commits are already reachable from origin/main:
    # with the option that step would check nothing at all.
    assert "--ignore-reachable" not in on_push[0]["run"]
