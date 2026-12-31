"""The scripts in ``AGENTS/scripts`` that merge branches, on a small repository (#1177)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "AGENTS" / "scripts"))

import board  # noqa: E402
import integrate  # noqa: E402
import merges  # noqa: E402
import trial_merge  # noqa: E402
import update_branches  # noqa: E402

ME = "me"


class Hub:
    """A clone with a remote, and what ``gh`` would say about its pull requests."""

    def __init__(self, folder: Path):
        self.folder, self.open, self.merged = folder / "clone", [], []
        remote = folder / "remote"
        self.run("init", "-q", "--bare", "-b", "dev", str(remote), cwd=folder)
        self.run("clone", "-q", str(remote), str(self.folder), cwd=folder)
        self.run("config", "user.name", "x")
        self.run("config", "user.email", "wrong@localhost")
        self.run("checkout", "-q", "-b", "dev")
        self.change("dev", {"a": "1\n2\n3\n", "CHANGELOG.md": "# Log\n\nold\n"})

    def run(self, *args: str, cwd: Path | None = None) -> str:
        done = subprocess.run(
            ["git", *args], cwd=cwd or self.folder, capture_output=True, text=True, check=True
        )
        return done.stdout.strip()

    def change(self, branch: str, files: dict[str, str], start: str | None = None) -> str:
        if start or self.run("branch"):  # there is no branch before the first commit
            self.run("checkout", "-q", *(["-b", branch, start] if start else [branch]))
        for name, text in files.items():
            (self.folder / name).write_text(text)
        self.run("add", "-A")
        self.run("commit", "-q", "-m", f"change of {branch}")
        self.run("push", "-q", "origin", branch)
        return self.run("rev-parse", "HEAD")

    def pull(self, number, files, start="dev", login=ME, fork=False):
        head = self.change(f"b{number}", files, start)
        self.open.append(
            {
                "number": number,
                "headRefOid": head,
                "headRefName": f"b{number}",
                "isCrossRepository": fork,
                "author": {"login": login},
            }
        )
        return head

    def squash(self, number: int) -> None:
        """Merge a pull request as GitHub does it."""
        pull = next(p for p in self.open if p["number"] == number)
        self.open.remove(pull)
        self.run("checkout", "-q", "dev")
        self.run("merge", "-q", "--squash", pull["headRefName"])
        self.run("commit", "-q", "-m", f"pull {number}")
        self.run("push", "-q", "origin", "dev")
        oid = {"oid": self.run("rev-parse", "HEAD")}
        self.merged.append({**pull, "mergeCommit": oid, "mergedAt": f"{len(self.merged):03}"})

    def gh(self, *args: str) -> str:
        if args == ("api", "user"):
            return json.dumps({"id": 7, "login": ME})
        assert args[:2] == ("pr", "list"), args
        return json.dumps(self.open if args[args.index("-s") + 1] == "open" else self.merged)

    def show(self, commit: str, name: str = "a") -> str:
        return self.run("show", f"{commit}:{name}") + "\n"


@pytest.fixture
def hub(tmp_path, monkeypatch):
    for variable in ("GIT_DIR", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(variable, raising=False)
    made = Hub(tmp_path)
    monkeypatch.setattr(board, "gh", made.gh)
    monkeypatch.setattr(board, "ROOT", made.folder)
    return made


def _stack(hub: Hub) -> None:
    """2 is built on 1 and changes the same line; 1 lands, then dev goes on."""
    hub.pull(1, {"a": "1\none\n3\n"})
    hub.pull(2, {"a": "1\ntwo\n3\n"}, start="b1")
    hub.squash(1)
    hub.change("dev", {"c": "new\n"})


def test_a_branch_on_a_merged_one_has_no_false_conflict(hub):
    _stack(hub)
    head, paper = hub.open[0]["headRefOid"], merges.Paper()
    assert paper.merge(head, "origin/dev", "plain")[1] == ["a"]

    new, clash = paper.bring_up_to_date(head, merges.landed_on("dev"), "origin/dev")

    assert clash == []
    assert (hub.show(new), hub.show(new, "c")) == ("1\ntwo\n3\n", "new\n")
    assert merges.has(new, head) and merges.has(new, "origin/dev")
    assert merges.built_on(new, merges.landed_on("dev")) == []


def test_a_stack_of_three(hub):
    hub.pull(1, {"a": "1\none\n3\n"})
    hub.pull(2, {"a": "1\ntwo\n3\n"}, start="b1")
    hub.pull(3, {"a": "1\nthree\n3\n"}, start="b2")
    commit, good = integrate.batch([1, 2, 3], merges.open_pulls("dev"), "dev")
    assert good and hub.show(commit) == "1\nthree\n3\n"
    assert hub.run("rev-list", "--count", f"origin/dev..{commit}") == "3"
    assert hub.run("log", "-1", "--format=%B", commit) == "chore: pull request #3\n\nRefs #3"


def test_a_batch_leaves_out_what_does_not_fit(hub, capsys):
    hub.pull(1, {"a": "1\none\n3\n", "CHANGELOG.md": "# Log\n\n- one\nold\n"})
    hub.pull(2, {"a": "1\ntwo\n3\n"})
    hub.pull(3, {"b": "3\n", "CHANGELOG.md": "# Log\n\n- three\nold\n"})

    commit, good = integrate.batch([1, 2, 3, 4], merges.open_pulls("dev"), "dev")

    assert not good
    assert hub.show(commit) == "1\none\n3\n"
    assert hub.show(commit, "CHANGELOG.md") == "# Log\n\n- three\n- one\nold\n"
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "#1 fits"
    assert lines[1] == "#2 CONFLICT, left out: a"
    assert lines[2].startswith("#3 CHANGELOG.md: both entries stay")
    assert lines[3:] == ["#3 fits", "#4 is no open pull request into dev"]


def test_the_result_of_a_batch_is_tested_in_its_own_worktree(hub, tmp_path, monkeypatch):
    hub.pull(1, {"b": "1\n"})
    tree = tmp_path / "result"
    seen = "import pathlib, sys; sys.exit(not pathlib.Path('b').exists())"
    monkeypatch.setattr(integrate, "SUITE", [sys.executable, "-c", seen])
    before = hub.run("rev-parse", "HEAD"), hub.run("branch")

    assert integrate.main(["1", "--test", "--tree", str(tree)]) == 0
    assert integrate.main(["1", "--test", "--tree", str(tree)]) == 0  # the folder is used again
    monkeypatch.setattr(integrate, "SUITE", [sys.executable, "-c", "raise SystemExit(1)"])
    assert integrate.main(["1", "--test", "--tree", str(tree)]) == 1

    assert (hub.run("rev-parse", "HEAD"), hub.run("branch")) == before


def test_a_batch_never_overwrites_work(hub, tmp_path):
    hub.pull(1, {"b": "1\n"})
    tree, other = tmp_path / "result", tmp_path / "other"
    other.mkdir()
    assert integrate.main(["1", "--tree", str(tree)]) == 0
    (tree / "new").write_text("mine")
    with pytest.raises(SystemExit, match="has changes"):
        integrate.main(["1", "--tree", str(tree)])
    for folder in (other, hub.folder):
        with pytest.raises(SystemExit, match="not a second worktree"):
            integrate.main(["1", "--tree", str(folder)])
    hub.run("worktree", "add", "-q", "-b", "mine", str(tmp_path / "work"), "dev")
    with pytest.raises(SystemExit, match="has a branch checked out"):
        integrate.main(["1", "--tree", str(tmp_path / "work")])


def test_the_code_of_a_fork_is_not_run(hub, monkeypatch):
    hub.pull(1, {"b": "1\n"}, fork=True)
    monkeypatch.setattr(integrate, "check_out", lambda *a: pytest.fail("not expected"))
    with pytest.raises(SystemExit, match="from a fork, read the code first: 1"):
        integrate.main(["1", "--test"])


def test_only_new_conflicts_are_named(hub, capsys):
    hub.pull(1, {"a": "1\none\n3\n"})
    hub.pull(2, {"a": "1\ntwo\n3\n"})
    hub.pull(3, {"a": "1\nthree\n3\n"}, start="b1")
    hub.pull(4, {"d": "4\n"})
    hub.pull(5, {"old": "5\n"})
    hub.change("dev", {"old": "dev\n"})

    assert trial_merge.main(["b1"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "CONFLICT with #2: a",
        "1 new conflicts, 4 open pull requests",
    ]
    assert trial_merge.main(["b3"]) == 1  # built on 1, which is no conflict
    assert capsys.readouterr().out.startswith("CONFLICT with #2: a\n1 new")
    assert trial_merge.main(["b4"]) == 0
    assert trial_merge.main(["b5"]) == 1
    assert capsys.readouterr().out.endswith("CONFLICT with dev: old\n")


def test_branches_are_updated_only_with_push(hub, capsys):
    _stack(hub)
    hub.pull(3, {"d": "3\n"})  # up to date, not built on another one
    hub.pull(4, {"e": "4\n"}, login="somebody")
    old = hub.open[0]["headRefOid"]

    assert update_branches.main(["--stacked"]) == 0
    assert hub.run("ls-remote", "origin", "b2").split()[0] == old
    assert update_branches.main(["--stacked", "--push"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "#2 would get dev, without a conflict",
        "#2 updated; ask for a new review",
    ]
    new = hub.run("ls-remote", "origin", "b2").split()[0]
    assert merges.has(new, old) and merges.has(new, "origin/dev")
    mail = hub.run("log", "-1", "--format=%an %ae %ce", new)
    assert mail == "me 7+me@users.noreply.github.com 7+me@users.noreply.github.com"

    hub.pull(5, {"f": "5\n"}, fork=True)
    hub.pull(6, {"g": "6\n"})
    hub.open[-1]["headRefName"] = "dev"
    hub.change("dev", {"h": "newer\n"})
    before = hub.run("ls-remote", "origin")
    for number in ("4", "5", "6"):
        assert update_branches.main([number, "--push"]) == 1
        assert f"#{number} is no open pull request of me" in capsys.readouterr().out
    assert hub.run("ls-remote", "origin") == before


def test_a_push_of_somebody_else_is_not_overwritten(hub, monkeypatch, capsys):
    _stack(hub)
    known = merges.open_pulls("dev")
    newer = hub.change("b2", {"f": "newer\n"})
    monkeypatch.setattr(merges, "open_pulls", lambda target: known)

    assert update_branches.main(["2", "--push"]) == 1
    assert "updated" not in capsys.readouterr().out
    assert hub.run("ls-remote", "origin", "b2").split()[0] == newer


def test_a_relative_folder_is_the_same_for_git_and_the_tests(hub, tmp_path, monkeypatch):
    hub.pull(1, {"b": "1\n"})
    monkeypatch.setenv("GH_TOKEN", "secret")
    seen = "import os, sys; sys.exit(not os.path.exists('b') or 'GH_TOKEN' in os.environ)"
    monkeypatch.setattr(integrate, "SUITE", [sys.executable, "-c", seen])
    (tmp_path / "x" / "y").mkdir(parents=True)
    monkeypatch.chdir(tmp_path / "x" / "y")

    assert integrate.main(["1", "--test", "--tree", "../result"]) == 0
    assert (tmp_path / "x" / "result" / "b").exists()


def test_a_commit_or_a_rebase_in_the_folder_is_not_lost(hub, tmp_path):
    hub.pull(1, {"b": "1\n"})
    tree = tmp_path / "result"
    assert integrate.main(["1", "--tree", str(tree)]) == 0
    (tree / "b").write_text("repair")
    hub.run("commit", "-qam", "repair", cwd=tree)
    with pytest.raises(SystemExit, match="on no branch"):
        integrate.main(["1", "--tree", str(tree)])

    hub.run("checkout", "-q", "--detach", "origin/dev", cwd=tree)
    folder = Path(hub.run("rev-parse", "--absolute-git-dir", cwd=tree))
    (folder / "rebase-merge").mkdir()
    with pytest.raises(SystemExit, match="not finished"):
        integrate.main(["1", "--tree", str(tree)])
    (folder / "rebase-merge").rmdir()
    assert integrate.main(["1", "--tree", str(tree)]) == 0


def test_nothing_is_tested_when_nothing_fits(hub, monkeypatch, capsys):
    monkeypatch.setattr(integrate, "check_out", lambda *a: pytest.fail("not expected"))
    assert integrate.main(["99", "--test"]) == 1
    assert capsys.readouterr().out.endswith("nothing to try\n")


def test_a_file_name_in_ukrainian_can_be_read(hub, capsys):
    hub.pull(1, {"звіт": "one\n"})
    hub.pull(2, {"звіт": "two\n"})
    assert integrate.main(["1", "2"]) == 1
    assert "#2 CONFLICT, left out: звіт" in capsys.readouterr().out
