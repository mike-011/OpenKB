"""Tests for the PR-title / commit-message lint (#164).

Loaded straight from ``scripts/commit_lint.py`` (it is tooling, not package
code) so the exact file the CI workflow runs is what gets tested. Pure unit
tests plus one git integration test over a throw-away repository (the fake
pool from docs/golden-principles.md is used for identity values).

Rules pinned here (CONTRIBUTING.md "Change discipline",
docs/golden-principles.md#change-discipline):

1. subject is conventional — ``type(scope)?: description``;
2. the message references a ticket — ``Refs #N`` / ``Fixes #N``.

Regression grounding: review #162 (GitHub #164) found commits 463ca1e
("Fork: OpenKB CE by sysadmins") and 8f74bdf ("Reorder title and link
format in README") with non-conventional subjects and no ticket reference
anywhere. Both must be rejected by every rule below.
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "commit_lint.py"
_spec = importlib.util.spec_from_file_location("commit_lint", _SCRIPT)
assert _spec is not None and _spec.loader is not None
cl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cl)

# The two real offending subjects from review #162 / GitHub #164.
_OFFENDER_SUBJECT_FORK = "Fork: OpenKB CE by sysadmins"
_OFFENDER_SUBJECT_README = "Reorder title and link format in README"


# ---------------------------------------------------------------- subjects


def test_offending_subjects_from_164_are_rejected():
    """The exact subjects from commits 463ca1e/8f74bdf fail the subject rule."""
    for subject in (_OFFENDER_SUBJECT_FORK, _OFFENDER_SUBJECT_README):
        problems = cl.lint_subject(subject)
        assert problems, f"subject must be rejected: {subject!r}"
        assert "conventional" in problems[0]


def test_offending_subjects_have_no_ticket_either():
    """Commits 463ca1e/8f74bdf also violated the ticket rule (grep for
    ``#[0-9]+`` found nothing) — both rules must fire on their messages."""
    for subject in (_OFFENDER_SUBJECT_FORK, _OFFENDER_SUBJECT_README):
        problems = cl.lint_commit(subject, "")
        assert len(problems) == 2, f"both rules must fire for {subject!r}"
        assert any("ticket" in p for p in problems)


def test_conventional_subject_with_scope_passes():
    assert cl.lint_subject("feat(notify): new-issue message gains the status line") == []


def test_bare_type_without_scope_passes():
    assert cl.lint_subject("docs: align ollama adapter docs with current code behavior") == []


def test_unknown_type_is_rejected():
    problems = cl.lint_subject("fork: OpenKB CE by sysadmins")
    assert problems and "fork" in problems[0]


def test_uppercase_type_is_rejected():
    problems = cl.lint_subject("Fork: OpenKB CE by sysadmins")
    assert problems


def test_empty_description_is_rejected():
    for subject in ("feat:", "feat: ", "feat(notify):"):
        assert cl.lint_subject(subject), f"subject must be rejected: {subject!r}"


def test_scope_must_be_a_single_parenthesized_token():
    assert cl.lint_subject("feat(): x") != []
    assert cl.lint_subject("feat(not ify): x") != []
    assert cl.lint_subject("feat(notify): x") == []


def test_trailing_pr_parenthetical_is_allowed():
    # History style: "fix(web): wiki output language is a select of language
    # names (#95) (#110)" — parenthetical refs ride in the free-form tail.
    assert cl.lint_subject("fix(web): wiki output language is a select (#95) (#110)") == []


# ----------------------------------------------------------------- tickets


def test_missing_ticket_reference_is_rejected():
    problems = cl.lint_commit("fix(web): connector cards without a KB", "No reference at all.")
    assert any("ticket" in p for p in problems)


def test_fixes_and_refs_variants_are_accepted():
    for message in ("Fixes #5.", "Refs #122.", "Refs #60, #41, #63", "fixes #5"):
        assert cl.lint_commit("fix(x): y", message) == [], message


def test_bare_parenthetical_is_not_a_ticket_reference():
    # "(#95)" in the subject is a PR/issue parenthetical, not the documented
    # `Refs #N` / `Fixes #N` body reference.
    problems = cl.lint_commit("fix(web): wiki output language is a select (#95)", "Details.")
    assert any("ticket" in p for p in problems)


def test_good_message_passes_every_rule():
    subject = "feat(notify): new-issue message gains the single status line"
    message = f"{subject}\n\nRefs #122\n"
    assert cl.lint_commit(subject, message) == []


# ------------------------------------------------------------------- parse


def test_parse_log_roundtrip():
    raw = "abc1234\x1ffix(x): y\x1fFixes #1\n\x1edef5678\x1fdocs: z\x1fRefs #2\n\x1e"
    commits = cl.parse_log(raw)
    assert [c.sha for c in commits] == ["abc1234", "def5678"]
    assert [c.subject for c in commits] == ["fix(x): y", "docs: z"]
    assert commits[0].message == "Fixes #1\n"


def test_parse_log_empty_input():
    assert cl.parse_log("") == []


# --------------------------------------------------------------- git range


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    # Identity values from the fake pool (docs/golden-principles.md).
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Harry Potter")
    _git(repo, "config", "user.email", "lint@noname099.xyz")
    _git(repo, "config", "commit.gpgsign", "false")
    return repo


def test_range_walk_flags_bad_commit_and_skips_merges(tmp_path, monkeypatch, capsys):
    repo = _init_repo(tmp_path)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "chore: baseline\n\nRefs #1")
    _git(repo, "checkout", "-q", "-b", "feature")
    _git(repo, "commit", "-q", "--allow-empty", "-m", _OFFENDER_SUBJECT_README)
    _git(repo, "checkout", "-q", "main")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "docs: second change\n\nRefs #1")
    # Non-conventional merge subject — must be skipped, not flagged.
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge branch 'feature'", "feature")

    monkeypatch.chdir(repo)
    rc = cl.main(["--range", "HEAD~2..HEAD"])
    out = capsys.readouterr().out
    assert rc == 1
    assert _OFFENDER_SUBJECT_README in out
    assert "conventional" in out
    assert "Merge branch" not in out


def test_range_walk_passes_on_clean_history(tmp_path, monkeypatch, capsys):
    repo = _init_repo(tmp_path)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "chore: baseline\n\nRefs #1")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "fix(x): real fix\n\nFixes #2")

    monkeypatch.chdir(repo)
    rc = cl.main(["--range", "HEAD"])
    assert rc == 0
    assert "OK" in capsys.readouterr().out


def test_pr_title_from_env(monkeypatch, capsys):
    monkeypatch.setenv("PR_TITLE", _OFFENDER_SUBJECT_FORK)
    rc = cl.main([])
    assert rc == 1
    assert "PR title" in capsys.readouterr().out


def test_pr_title_flag_takes_precedence_over_env(monkeypatch, capsys):
    monkeypatch.setenv("PR_TITLE", _OFFENDER_SUBJECT_FORK)
    rc = cl.main(["--pr-title", "ci: add the commit lint"])
    assert rc == 0
    assert "OK" in capsys.readouterr().out


def test_nothing_to_lint_is_a_usage_error(capsys):
    with pytest.raises(SystemExit):
        cl.main([])
