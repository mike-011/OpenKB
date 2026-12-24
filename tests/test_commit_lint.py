"""Tests for the PR-title / commit-message lint (#164).

Loaded straight from ``scripts/commit_lint.py`` (it is tooling, not package
code) so the exact file the CI workflow runs is what gets tested. Pure unit
tests plus one git integration test over a throw-away repository (the fake
pool from docs/golden-principles.md is used for identity values).

Rules pinned here (CONTRIBUTING.md "Change discipline",
docs/golden-principles.md#change-discipline):

1. subject is conventional — ``type(scope)?: description``;
2. the message references a ticket — ``Refs #N`` / ``Fixes #N``.

The one documented exception (CONTRIBUTING.md "Dependency updates",
review round 1 finding 1): dependency pull requests are exempt from rule 2
— the pull request itself is the record — so CI runs the lint with
``--tickets optional`` for them. Rule 1 applies there too.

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


# ---------------------------------------------- pull-request title (#389)

# The pull request as a whole must name its ticket too: either as the
# "(#N)" suffix of the title (the squash subject carries it into history)
# or as `Refs #N` / `Fixes #N` in the description. tests/test_message_lint.py
# imports this rule instead of restating it - one rule set for both gates.


def test_pr_title_with_ticket_suffix_passes():
    assert cl.lint_pr_title("fix(bench): report --ctx scope honestly (#219)") == []


def test_pr_title_with_ticket_in_the_description_passes():
    title = "ci: lint the merge result on dev and main for the ticket reference"
    assert cl.lint_pr_title(title, "## Change\n\nRefs #165\n") == []
    assert cl.lint_pr_title(title, "fixes #165") == []


def test_pr_title_with_no_reference_anywhere_is_rejected():
    problems = cl.lint_pr_title("docs: mark non-reproducible benchmark runs", "No reference.")
    assert len(problems) == 1 and "no ticket reference" in problems[0]


def test_pr_title_parenthetical_in_the_middle_is_not_a_suffix():
    problems = cl.lint_pr_title("fix: cleanup of (#208) correctness findings", "")
    assert any("no ticket reference" in p for p in problems)


def test_pr_title_breaking_change_marker_passes():
    assert cl.lint_pr_title("feat(api)!: drop v0 routes (#1)") == []


def test_dependency_pr_title_needs_no_ticket_but_a_conventional_subject():
    title = "chore(deps): bump es-toolkit from 1.53.0 to 1.54.0 in /frontend"
    assert cl.lint_pr_title(title, "Bumps es-toolkit.", require_ticket=False) == []
    assert any("no ticket reference" in p for p in cl.lint_pr_title(title, "Bumps es-toolkit."))
    problems = cl.lint_pr_title(_OFFENDER_SUBJECT_FORK, "", require_ticket=False)
    assert problems and "conventional" in problems[0]


# ------------------------------------------------------------------- parse


def test_parse_log_roundtrip():
    raw = "abc1234\x1ffix(x): y\x1fFixes #1\n\x1edef5678\x1fdocs: z\x1fRefs #2\n\x1e"
    commits = cl.parse_log(raw)
    assert [c.sha for c in commits] == ["abc1234", "def5678"]
    assert [c.subject for c in commits] == ["fix(x): y", "docs: z"]
    assert commits[0].message == "Fixes #1\n"


def test_parse_log_empty_input():
    assert cl.parse_log("") == []


def test_parse_log_unparseable_record_is_a_usage_error(capsys):
    # Review round 1, finding 3: git accepts control bytes in commit
    # messages, and a \x1e inside one splits the record into fragments that
    # lack the two \x1f field separators. That used to escape as an uncaught
    # ValueError (traceback, exit 1) instead of the documented
    # "2 = usage/git error" — and must carry a clear message.
    with pytest.raises(SystemExit) as excinfo:
        cl.parse_log("abc1234\x1ffix(x): y\x1fFixes #1\x1egarbled fragment\n")
    assert excinfo.value.code == 2
    assert "unparseable" in capsys.readouterr().err


def test_parse_log_embedded_separator_fails_closed_instead_of_truncating():
    # A \x1f inside a subject must not truncate the subject that gets
    # linted: the record below would lint as the clean "fix(x): good" while
    # the real subject continues after the embedded separator. Refuse the
    # record (exit 2) instead of linting a fabricated clean subject.
    raw = "abc1234\x1ffix(x): good\x1fFork: evil\x1fRefs #1\n\x1e"
    with pytest.raises(SystemExit) as excinfo:
        cl.parse_log(raw)
    assert excinfo.value.code == 2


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


def test_nothing_to_lint_is_a_usage_error(monkeypatch):
    # Re-contracted (review round 1 finding 2): assert the documented exit
    # code 2 and clear PR_TITLE so a shell with it exported cannot turn this
    # usage error into a title lint.
    monkeypatch.delenv("PR_TITLE", raising=False)
    with pytest.raises(SystemExit) as excinfo:
        cl.main([])
    assert excinfo.value.code == 2


# --------------------------------- dependency-PR ticket exemption (round 1)

# Review round 1, finding 1: CONTRIBUTING.md "Dependency updates" documents
# dependency pull requests as the one exception to the ticket rule ("the
# pull request itself is the record"), and the flow merges them on their own.
# The gate must honor that: `--tickets optional` (how CI runs it for
# `dependabot[bot]` PRs) skips rule 2 only — rule 1 and the PR-title rule
# still apply.

_DEPENDABOT_SUBJECT = "chore(deps): bump the python group with 22 updates"


def test_tickets_optional_skips_the_ticket_rule():
    assert cl.lint_commit(_DEPENDABOT_SUBJECT, "", require_ticket=False) == []


def test_tickets_optional_still_applies_the_subject_rule():
    problems = cl.lint_commit(_OFFENDER_SUBJECT_FORK, "", require_ticket=False)
    assert problems and "conventional" in problems[0]
    assert not any("ticket" in p for p in problems)


def test_tickets_required_is_the_default():
    problems = cl.lint_commit("fix(x): y", "")
    assert any("ticket" in p for p in problems)


def test_dependency_pull_request_range_passes_without_tickets(tmp_path, monkeypatch, capsys):
    # The real dependabot commit subject shape (PRs #149-#158): no ticket
    # reference exists for these, by policy.
    repo = _init_repo(tmp_path)
    _git(repo, "commit", "-q", "--allow-empty", "-m", _DEPENDABOT_SUBJECT)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "chore(deps): bump vite from 1.0.0 to 2.0.0")
    monkeypatch.chdir(repo)
    rc = cl.main(["--tickets", "optional", "--range", "HEAD"])
    assert rc == 0
    assert "OK" in capsys.readouterr().out


def test_tickets_optional_still_rejects_bad_subjects_in_the_range(tmp_path, monkeypatch, capsys):
    repo = _init_repo(tmp_path)
    _git(repo, "commit", "-q", "--allow-empty", "-m", _OFFENDER_SUBJECT_FORK)
    monkeypatch.chdir(repo)
    rc = cl.main(["--tickets", "optional", "--range", "HEAD"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "conventional" in out
    # The ticket RULE must not fire (the static remediation footer always
    # mentions the word "ticket", so assert the violation phrase instead).
    assert "no ticket reference" not in out


def test_default_range_still_requires_tickets(tmp_path, monkeypatch, capsys):
    repo = _init_repo(tmp_path)
    _git(repo, "commit", "-q", "--allow-empty", "-m", _DEPENDABOT_SUBJECT)
    monkeypatch.chdir(repo)
    rc = cl.main(["--range", "HEAD"])
    assert rc == 1
    assert "ticket" in capsys.readouterr().out


def test_tickets_flag_rejects_unknown_values():
    # Pins the flag surface to the two documented modes. Note: this passes
    # even before the fix (argparse rejects any unknown flag with exit 2) —
    # it guards the choices list of the implemented flag, not the fix itself.
    with pytest.raises(SystemExit) as excinfo:
        cl.main(["--tickets", "sometimes", "--pr-title", "docs: x"])
    assert excinfo.value.code == 2


# ------------------------------------------------------- merge results (#165)

_BOT = "dependabot[bot]"


def _commit_as(repo: Path, author: str, subject: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "--allow-empty"]
        + [f"--author={author} <harry.potter@noname099.xyz>", "-m", subject],
        check=True,
    )


def test_merge_result_without_a_ticket_is_rejected(tmp_path, monkeypatch, capsys):
    """A squash message carrying only the PR number fails (review #162, #165)."""
    repo = _init_repo(tmp_path)
    _commit_as(repo, "Harry Potter", "fix(x): only the PR number (#44)")
    monkeypatch.chdir(repo)
    rc = cl.main(["--range", "HEAD", "--ticketless-author", _BOT])
    assert rc == 1
    assert "no ticket reference" in capsys.readouterr().out


def test_merge_result_of_a_dependency_update_needs_no_ticket(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    _commit_as(repo, _BOT, "chore(deps): bump something (#45)")
    monkeypatch.chdir(repo)
    assert cl.main(["--range", "HEAD", "--ticketless-author", _BOT]) == 0


def test_ticketless_author_still_obeys_the_subject_rule(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    _commit_as(repo, _BOT, "Bump something")
    monkeypatch.chdir(repo)
    assert cl.main(["--range", "HEAD", "--ticketless-author", _BOT]) == 1


def test_ci_lints_the_merge_result_on_push():
    workflow = (_SCRIPT.parent.parent / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    assert '--range "$BEFORE..$AFTER"' in workflow
    assert "if: github.event_name == 'push'" in workflow


def test_blank_pr_title_is_treated_as_absent(tmp_path, monkeypatch):
    # The CI workflow exports PR_TITLE on push runs too, where the expression
    # `github.event.pull_request.title` evaluates to an empty string. A blank
    # title is not a title to lint: only the commits in the range are (#389).
    repo = _init_repo(tmp_path)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "fix(x): real fix\n\nFixes #2")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PR_TITLE", "")
    assert cl.main(["--range", "HEAD"]) == 0
