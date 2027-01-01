"""Commit and PR-title lint: conventional subject, ticket reference, English.

CONTRIBUTING.md ("Change discipline") and docs/golden-principles.md
(#change-discipline) state the message rules; this module enforces them
mechanically for every commit of the change under test and for the PR title.

Rules 1 and 2 are NOT defined here. They are imported from
`scripts/commit_lint.py`, the stdlib-only gate CI runs before the install
(#164), so the two gates cannot disagree about a message (#389):

1. **Type** - `commit_lint.lint_subject`: `type(scope)!: description` with
   the type from `commit_lint.ALLOWED_TYPES` (scope and `!` optional).
2. **Ticket** - for a commit, `commit_lint.lint_commit`: `Refs #N` /
   `Fixes #N` in the message, in any letter case (the body is where
   CONTRIBUTING.md puts it; a trailing "(#N)" on a commit is the squash PR
   number and proves nothing). For the pull request,
   `commit_lint.lint_pr_title`: a `(#N)` suffix of the title, or `Refs #N` /
   `Fixes #N` in the description. Dependency pull requests are exempt
   (CONTRIBUTING.md "Dependency updates": the pull request itself is the
   record): CI computes `TICKETS=optional` for them once and feeds it to
   both gates; the subject rule still applies.
3. **English** - the one rule only this module has. "Everything in this
   repository is in English" (CONTRIBUTING.md) cannot be proven
   mechanically; the script proxy is: a letter from a non-Latin script
   (Cyrillic, Greek, CJK ...) fails. Latin letters with diacritics pass - a
   quoted loanword or a name does not make a message non-English - and so
   does typographic punctuation. The trailer lines that carry a person's
   name (`Co-authored-by:`, `Signed-off-by:`, `Reviewed-by:`) are not
   script-checked at all. Non-Latin prose is the failure mode history
   actually shows (review findings #164-#167). The rule applies to every
   author; whether it should is an open owner decision (#319).

CI wiring (asserted in test_ci_wires_the_message_lint and
test_ci_feeds_the_same_ticket_mode_to_both_gates): the commit lint step is in
the job `changes`; the `check` job runs
`git log` over the PR's own commits via `COMMIT_RANGE` and lints the PR title
via `PR_TITLE` (with `PR_BODY` for the description and `TICKETS` for the
dependency exemption); all are empty outside pull_request events, where the
lint has already run at PR time (the workflow expression is guarded by the
event name, and a range with an empty side is treated as "no range" here, so
a push or workflow_dispatch run skips instead of running `git log ..`).
Local runs fall back to `origin/dev..HEAD`.
Merge commits are exempt (`--no-merges`): a `Merge branch ...` subject is
not a change description. Commits already on `origin/main` are exempt too, as
in the CI step (`--ignore-reachable origin/main`, #815).
A local run without `origin/main` (a single-branch clone) lints every commit;
CI fails if that branch is missing (#1004).
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import unicodedata
from pathlib import Path

import pytest
import yaml

import openkb

_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent

# One source of truth for the rules: the CI gate that already enforces
# CONTRIBUTING.md (scripts/commit_lint.py, #164). Restating a type list or a
# subject/ticket pattern here would make the two gates disagree about the
# same message (#389) - so nothing below defines one.
_spec = importlib.util.spec_from_file_location(
    "commit_lint_rules", _REPO_ROOT / "scripts" / "commit_lint.py"
)
assert _spec is not None and _spec.loader is not None
_commit_lint = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_commit_lint)
_TYPES: frozenset[str] = _commit_lint.ALLOWED_TYPES

# The branch whose commits are not linted again (#815). The same value as in the
# commit lint step of ci.yml (tests/test_commit_lint_ignore_reachable.py).
_IGNORE_REACHABLE = "origin/main"


# Trailer lines that carry a person's name: a name is spelled the way its
# owner spells it, whatever the script, so these lines are not script-checked.
_NAME_TRAILER_RE = re.compile(r"^\s*(?:co-authored-by|signed-off-by|reviewed-by):", re.IGNORECASE)

# Unit symbols that Unicode files under "letter" but that belong to no script.
_UNIT_SIGNS = frozenset({"MICRO SIGN", "OHM SIGN", "KELVIN SIGN", "ANGSTROM SIGN"})


def _is_latin_letter(ch: str) -> bool:
    """True for Latin-script letters, diacritics included (and unit signs).

    Python has no script property; the character name is the deterministic
    proxy: every Latin-script letter is named `LATIN ...` (so fullwidth and
    other compatibility forms, named differently, stay out).
    """
    name = unicodedata.name(ch, "")
    return name.startswith("LATIN ") or name in _UNIT_SIGNS


def _non_latin_letters(text: str) -> list[str]:
    """Letters of a non-Latin script - the mechanical proxy for 'is English'.

    Name-trailer lines are skipped; Latin letters with diacritics pass.
    """
    checked = "\n".join(line for line in text.splitlines() if not _NAME_TRAILER_RE.match(line))
    return sorted(
        {
            ch
            for ch in checked
            if ord(ch) > 127
            and unicodedata.category(ch).startswith("L")
            and not _is_latin_letter(ch)
        }
    )


_HOW_TO_FIX = (
    "How to fix (CONTRIBUTING.md 'Change discipline', "
    "docs/golden-principles.md#change-discipline): the subject is "
    "`type(scope): description` with type one of "
    f"{sorted(_TYPES)}; a commit carries 'Refs #N'/'Fixes #N' in its body; "
    "the pull request names its ticket as a '(#N)' title suffix or as "
    "'Refs #N'/'Fixes #N' in the description (dependency pull requests are "
    "exempt from the ticket rule); the message is English (no letters "
    "from a non-Latin script; names in Co-authored-by/Signed-off-by/"
    "Reviewed-by trailers are not checked)."
)


def _language_problems(text: str) -> list[str]:
    offenders = _non_latin_letters(text)
    if not offenders:
        return []
    return [f"message must be English (CONTRIBUTING.md); non-Latin letters found: {offenders!r}"]


def lint_message(subject: str, body: str = "", *, require_ticket: bool = True) -> list[str]:
    """Return violation lines for one commit message (empty list = clean)."""
    return _language_problems(f"{subject}\n{body}") + _commit_lint.lint_commit(
        subject, body, require_ticket=require_ticket
    )


def lint_pr_title(title: str, body: str = "", *, require_ticket: bool = True) -> list[str]:
    """Return violation lines for a PR title; `body` is the PR description."""
    return _language_problems(title) + _commit_lint.lint_pr_title(
        title, body, require_ticket=require_ticket
    )


def _require_ticket() -> bool:
    """The ticket mode CI computed: TICKETS=optional for dependency PRs.

    Same enum as `commit_lint.py --tickets`; unset or empty means required
    (local runs, and push runs where nothing is linted anyway).
    """
    mode = os.environ.get("TICKETS", "").strip() or "required"
    assert mode in ("required", "optional"), (
        f"TICKETS={mode!r} is not a ticket mode: expected 'required' or "
        "'optional' (the --tickets values of scripts/commit_lint.py)"
    )
    return mode == "required"


def _pr_title_problems() -> list[str] | None:
    """Lint PR_TITLE from the environment; None when there is no title."""
    title = os.environ.get("PR_TITLE") or ""
    if not title.strip():
        return None
    return lint_pr_title(title, os.environ.get("PR_BODY") or "", require_ticket=_require_ticket())


def _git(*args: str, repo: Path = _REPO_ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


_RANGE_OPERATOR_RE = re.compile(r"\.{2,3}")


def _usable_range(raw: str) -> str | None:
    """Return the stripped range, or None when it names nothing to lint.

    Empty, whitespace, or a range operator with an empty side (`..`,
    `abc..`, `..abc`) all mean "no range": that is what a workflow hands
    over outside pull_request events when it joins two absent SHAs (#389).
    Anything else goes to git as is - a broken non-empty range must fail
    there, loudly, rather than be skipped here.
    """
    rng = raw.strip()
    if not rng:
        return None
    operator = _RANGE_OPERATOR_RE.search(rng)
    if operator and not (rng[: operator.start()].strip() and rng[operator.end() :].strip()):
        return None
    return rng


def _commit_range() -> str | None:
    """The range to lint: CI's COMMIT_RANGE, else `origin/dev..HEAD`, else None.

    None means there is no range to lint here and the test skips honestly:
    either COMMIT_RANGE is set but names no range (push and
    workflow_dispatch runs - the lint ran at PR time), or git range
    resolution is not possible (e.g. an sdist without git).
    """
    if "COMMIT_RANGE" in os.environ:
        return _usable_range(os.environ["COMMIT_RANGE"])
    probe = _git("rev-parse", "--verify", "--quiet", "origin/dev")
    return "origin/dev..HEAD" if probe.returncode == 0 else None


def _lint_git_range(
    rng: str,
    *,
    require_ticket: bool = True,
    ticketless_author: str | None = None,
    ignore_reachable: str | None = None,
    repo: Path = _REPO_ROOT,
) -> list[tuple[str, list[str]]]:
    """Lint every non-merge commit of the range; returns (subject, problems).

    Commits on the remote branch `ignore_reachable` are left out; ValueError if
    that branch does not exist. An empty range needs no such branch: a shallow
    checkout of a push to dev has origin/dev == HEAD and no origin/main.
    """
    exclude: list[str] = []
    if ignore_reachable is not None and _git("rev-list", "-n1", rng, repo=repo).stdout.strip():
        exclude = ["--not", _commit_lint.remote_branch_sha(ignore_reachable, repo)]
    proc = _git("log", "--no-merges", "--format=%an%x00%s%x00%b%x00%x1e", rng, *exclude, repo=repo)
    if proc.returncode != 0:
        raise AssertionError(f"git log {rng} failed: {proc.stderr.strip()}")
    violations: list[tuple[str, list[str]]] = []
    for record in proc.stdout.split("\x1e"):
        record = record.strip("\n")
        if not record.strip():
            continue
        parts = record.split("\x00")
        author, subject, body = parts[0], parts[1], (parts[2] if len(parts) > 2 else "")
        exempt = bool(ticketless_author) and author == ticketless_author
        problems = lint_message(subject, body, require_ticket=require_ticket and not exempt)
        if problems:
            violations.append((subject, problems))
    return violations


def test_clean_message_passes():
    assert lint_message("fix(cli): handle the empty response", "Fixes #226.\n") == []


def test_ticket_as_subject_suffix_passes():
    # The "(#N)" suffix is the pull-request form of the reference (#389):
    # on a commit the ticket goes in the body (see
    # test_commit_ticket_belongs_in_the_body_not_in_a_parenthetical).
    assert lint_pr_title("docs: contribution flow (#226)") == []


def test_non_english_message_is_flagged():
    # The failure mode history shows (subjects of 4a2e3f6-era notify commits).
    non_ascii = "\u043f\u0440\u0438\u0432\u0435\u0442"
    problems = lint_message(f"ci: {non_ascii} notifications", "Refs #102")
    assert problems and "must be English" in problems[0]


def test_typographic_punctuation_is_tolerated():
    # Em-dashes etc. are not a language signal - only non-Latin letters are.
    assert lint_message("docs: change discipline \u2014 ticket, tests, docs", "Refs #6") == []


# --- English means "not another script", not "ASCII only" (#389) -------------

# Person names from the fake pool, spelled with Latin diacritics.
_POLISH_NAME = "Micha\u0142 Longbottom"
_CYRILLIC_WORD = "\u043f\u0440\u0438\u0432\u0435\u0442"


def test_latin_letters_with_diacritics_are_english_enough():
    # 24aad8b on dev quotes two Polish words in an English body; a loanword
    # or a name with a diacritic is still Latin script.
    body = "Judge tokenizer keeps Polish diacritics whole (okr\u0105g, na\u00efve).\n\nRefs #79"
    assert lint_message("feat(bench): hallucination canaries", body) == []
    assert lint_pr_title("fix(bench): keep \u0141\u00f3d\u017a fixtures whole (#79)") == []


@pytest.mark.parametrize(
    "word",
    [
        _CYRILLIC_WORD,
        "\u03b1\u03b2\u03b3",  # Greek
        "\u4e2d\u6587",  # CJK
        "\u05e9\u05dc\u05d5\u05dd",  # Hebrew
        "\u0645\u0631\u062d\u0628\u0627",  # Arabic
        "\uff21\uff22",  # fullwidth forms are not the Latin block
    ],
)
def test_letters_from_other_scripts_are_flagged(word):
    problems = lint_message(f"ci: {word} notifications", "Refs #102")
    assert len(problems) == 1 and "must be English" in problems[0]
    assert any("must be English" in p for p in lint_pr_title(f"ci: {word} (#102)"))


@pytest.mark.parametrize("trailer", ["Co-authored-by", "Signed-off-by", "Reviewed-by"])
def test_name_trailers_are_not_script_checked(trailer):
    for name in (_POLISH_NAME, "\u0413\u0430\u0440\u0440\u0456 \u041c\u0435\u0441\u0441\u0456"):
        body = f"Refs #1\n\n{trailer}: {name} <lint@noname099.xyz>\n"
        assert lint_message("fix(x): y", body) == [], (trailer, name)
        assert lint_message("fix(x): y", body.replace(trailer, trailer.lower())) == []


def test_other_script_outside_a_name_trailer_is_still_flagged():
    body = (
        f"Refs #1\n\n{_CYRILLIC_WORD}\n\n"
        "Co-authored-by: Hermione Lewandowski <lint@noname099.xyz>\n"
    )
    assert any("must be English" in p for p in lint_message("fix(x): y", body))
    # Only the three name trailers are exempt, not any "Key: value" line.
    other = f"Refs #1\n\nNote-for: {_CYRILLIC_WORD}\n"
    assert any("must be English" in p for p in lint_message("fix(x): y", other))


def test_unit_signs_are_not_a_foreign_script():
    # Unicode files these under "letter", but they are unit symbols.
    assert lint_message("perf(index): cut 40 \u00b5s per page", "Refs #1") == []


def test_missing_ticket_is_flagged():
    problems = lint_message("feat(notify): self-perpetuating tick chain")
    assert any("no ticket reference" in p for p in problems)


def test_missing_type_prefix_is_flagged():
    problems = lint_message("Reorder title and link format in README", "Refs #1")
    assert any("not a conventional subject" in p for p in problems)


def test_unknown_type_is_flagged():
    problems = lint_message("wip: cut v0.6.0", "Refs #226")
    assert any("unknown commit type 'wip'" in p for p in problems)


def test_junk_type_separator_is_flagged():
    # A real historical subject (4a2e3f6): 'ci+fix' is not a conventional type.
    problems = lint_message("ci+fix: restore green CI (#55)")
    assert any("not a conventional subject" in p for p in problems)


def test_pr_title_rules_are_the_commit_rules_on_a_title():
    assert lint_pr_title("test(rules): enforce the rules mechanically (#226)") == []
    assert any("no ticket reference" in p for p in lint_pr_title("test(rules): enforce the rules"))


# --- one rule set with scripts/commit_lint.py (#389) -------------------------

_PARITY_CORPUS = [
    ("feat(api)!: drop v0 routes", "Refs #1"),
    ("fix(x): y", "refs #12"),
    ("fix(x): y", "FIXES #12."),
    ("docs: contribution flow (#226)", ""),
    ("fix(web): wiki output language is a select (#95) (#110)", "Details."),
    ("ci+fix: restore green CI (#55)", ""),
    ("wip: cut v0.6.0", "Refs #1"),
    ("Reorder title and link format in README", "Refs #1"),
    ("feat(not ify): x", "Refs #1"),
    ("release: v0.6.0", "Refs #1"),
    ("chore(deps): bump the python group with 22 updates", ""),
]


@pytest.mark.parametrize(("subject", "body"), _PARITY_CORPUS)
@pytest.mark.parametrize("require_ticket", [True, False])
def test_commit_verdict_is_the_commit_lint_verdict(subject, body, require_ticket):
    # Two gates read the same commits: they must give the same answer. The
    # corpus is ASCII, so the language rule (the one rule only this lint
    # has) adds nothing here.
    assert lint_message(subject, body, require_ticket=require_ticket) == _commit_lint.lint_commit(
        subject, body, require_ticket=require_ticket
    )


def test_breaking_change_marker_passes():
    assert lint_message("feat(api)!: drop v0 routes", "Refs #1") == []
    assert lint_pr_title("feat(api)!: drop v0 routes (#1)") == []


def test_lowercase_ticket_reference_in_the_body_passes():
    assert lint_message("fix(x): y", "refs #12") == []


def test_commit_ticket_belongs_in_the_body_not_in_a_parenthetical():
    # CONTRIBUTING.md: "the message body carries the ticket reference as
    # `Refs #N` or `Fixes #N`". On a commit a trailing "(#N)" is the squash
    # PR number, which proves nothing about a ticket.
    problems = lint_message("fix(web): wiki output language is a select (#95)", "Details.")
    assert any("no ticket reference" in p for p in problems)


def test_pr_title_ticket_in_the_description_passes():
    title = "ci: lint the merge result on dev and main for the ticket reference"
    assert lint_pr_title(title, "Refs #165") == []


def test_pr_title_without_suffix_or_description_reference_is_flagged():
    problems = lint_pr_title("docs: mark non-reproducible benchmark runs in leaderboard", "x")
    assert any("no ticket reference" in p for p in problems)


def test_dependency_pr_title_passes_without_a_ticket():
    title = "chore(deps): bump es-toolkit from 1.53.0 to 1.54.0 in /frontend"
    assert lint_pr_title(title, "Bumps es-toolkit.", require_ticket=False) == []
    assert lint_pr_title("Bump es-toolkit", "", require_ticket=False) != []


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, True), ("", True), ("required", True), ("optional", False), (" optional ", False)],
)
def test_ticket_mode_comes_from_the_environment(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("TICKETS", raising=False)
    else:
        monkeypatch.setenv("TICKETS", value)
    assert _require_ticket() is expected


def test_unknown_ticket_mode_fails_loudly(monkeypatch):
    monkeypatch.setenv("TICKETS", "sometimes")
    with pytest.raises(AssertionError, match="TICKETS"):
        _require_ticket()


def _throwaway_repo(tmp_path: Path, *messages: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)

    # Identity values from the fake pool (docs/golden-principles.md).
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Harry Potter")
    git("config", "user.email", "lint@noname099.xyz")
    git("config", "commit.gpgsign", "false")
    for message in messages:
        git("commit", "-q", "--allow-empty", "-m", message)
    return repo


def test_dependency_commits_in_the_range_pass_when_tickets_are_optional(tmp_path):
    repo = _throwaway_repo(
        tmp_path,
        "chore: baseline\n\nRefs #1",
        "chore(deps): bump vite from 1.0.0 to 2.0.0",
        "chore(deps): bump the python group with 22 updates",
    )
    assert _lint_git_range("HEAD~2..HEAD", require_ticket=False, repo=repo) == []
    flagged = _lint_git_range("HEAD~2..HEAD", require_ticket=True, repo=repo)
    assert len(flagged) == 2


def test_tickets_optional_still_flags_a_bad_subject_in_the_range(tmp_path):
    repo = _throwaway_repo(tmp_path, "chore: baseline\n\nRefs #1", "Bump vite")
    flagged = _lint_git_range("HEAD~1..HEAD", require_ticket=False, repo=repo)
    assert [subject for subject, _ in flagged] == ["Bump vite"]


def test_a_release_range_exempts_dependency_commits_by_author(tmp_path):
    # #395: squashed dependency commits keep dependabot as their author, and
    # inside a dev -> main range the pull request author is somebody else.
    repo = _throwaway_repo(tmp_path, "chore: baseline\n\nRefs #1")
    for author, subject in (
        ("dependabot[bot]", "chore(deps): bump vite from 1.0.0 to 2.0.0"),
        ("Harry Potter", "fix(x): no ticket"),
        ("dependabot[bot]", "Bump vite"),
    ):
        subprocess.run(
            [
                "git",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                subject,
                f"--author={author} <lint@noname099.xyz>",
            ],
            cwd=repo,
            check=True,
            capture_output=True,
        )
    flagged = _lint_git_range("HEAD~3..HEAD", ticketless_author="dependabot[bot]", repo=repo)
    # The human commit still needs a ticket; the subject rule still binds all.
    assert sorted(subject for subject, _ in flagged) == ["Bump vite", "fix(x): no ticket"]
    assert len(_lint_git_range("HEAD~3..HEAD", repo=repo)) == 3


def test_ci_removes_the_release_pull_request_exemption():
    # #1007: after the move to fast-forward releases there is no release pull
    # request anymore; the base_ref == 'main' exemption and its test are gone.
    workflow = yaml.safe_load((_REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text())
    lint_steps = workflow["jobs"]["changes"]["steps"]
    steps = workflow["jobs"]["check"]["steps"]
    lint_step = next(s for s in lint_steps if s.get("name") == "Commit lint (PR title + commits)")
    pytest_step = next(s for s in steps if "pytest" in str(s.get("run", "")))
    assert "TICKETLESS_AUTHOR" not in lint_step["env"]
    assert "TICKETLESS_AUTHOR" not in pytest_step["env"]
    assert "--ticketless-author" not in lint_step["run"]


def test_pr_title_from_the_environment(monkeypatch):
    title = "chore(deps): bump es-toolkit from 1.53.0 to 1.54.0 in /frontend"
    monkeypatch.setenv("PR_TITLE", title)
    monkeypatch.setenv("PR_BODY", "Bumps es-toolkit.")
    monkeypatch.setenv("TICKETS", "optional")
    assert _pr_title_problems() == []
    monkeypatch.setenv("TICKETS", "required")
    assert any("no ticket reference" in p for p in _pr_title_problems())
    monkeypatch.setenv("PR_BODY", "Fixes #190")
    assert _pr_title_problems() == []
    monkeypatch.setenv("PR_TITLE", "  ")
    assert _pr_title_problems() is None


def test_commits_in_the_range_follow_the_message_rules():
    rng = _commit_range()
    if rng is None:
        pytest.skip(
            "no commit range to lint here (CI feeds COMMIT_RANGE on pull_request "
            "only; local runs need origin/dev)"
        )
    require_ticket = _require_ticket()
    ticketless_author = os.environ.get("TICKETLESS_AUTHOR") or None
    hint = ""
    try:
        violations = _lint_git_range(
            rng,
            require_ticket=require_ticket,
            ticketless_author=ticketless_author,
            ignore_reachable=_IGNORE_REACHABLE,
        )
    except ValueError as exc:
        # A local single-branch clone may have no origin/main (#1004). Lint
        # every commit of its range there; CI itself must have the branch.
        if "COMMIT_RANGE" in os.environ or os.environ.get("CI"):
            raise
        hint = f"\n\nIf some of these commits are already on main: {exc}"
        violations = _lint_git_range(
            rng,
            require_ticket=require_ticket,
            ticketless_author=ticketless_author,
        )
    if violations:
        lines = "\n".join(
            f"  - {subject!r}:\n" + "\n".join(f"      * {p}" for p in problems)
            for subject, problems in violations
        )
        raise AssertionError(
            f"These commits in {rng} break the message rules:\n{lines}\n\n{_HOW_TO_FIX}{hint}"
        )


def test_pr_title_follows_the_message_rules():
    title = os.environ.get("PR_TITLE") or ""
    problems = _pr_title_problems()
    if problems is None:
        pytest.skip("no PR title in this context (CI sets PR_TITLE on pull_request)")
    if problems:
        lines = "\n".join(f"  * {p}" for p in problems)
        raise AssertionError(
            f"The PR title {title!r} breaks the message rules:\n{lines}\n\n{_HOW_TO_FIX}"
        )


def test_ci_wires_the_message_lint():
    """The lint is only enforced if CI feeds it: assert the wiring exists."""
    workflow = yaml.safe_load((_REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text())
    steps = workflow["jobs"]["check"]["steps"]
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout"))
    assert checkout.get("with", {}).get("fetch-depth") == 0, (
        "the check job's checkout must set fetch-depth: 0 - a shallow clone "
        "makes the commit lint vacuous (no history to diff against)"
    )
    pytest_step = next(s for s in steps if "pytest" in str(s.get("run", "")))
    env = pytest_step.get("env", {})
    assert "github.event.pull_request.title" in env.get("PR_TITLE", ""), (
        "the pytest step must pass the PR title as PR_TITLE "
        "(github.event.pull_request.title) or the PR-title lint never runs"
    )
    commit_range = env.get("COMMIT_RANGE", "")
    assert "pull_request.base.sha" in commit_range and "pull_request.head.sha" in commit_range, (
        "the pytest step must pass COMMIT_RANGE as "
        "<pull_request.base.sha>..<pull_request.head.sha> or the commit lint "
        "never sees the PR's own commits"
    )


def test_ci_feeds_the_same_ticket_mode_to_both_gates():
    """The dependency exemption is computed once and must reach both gates."""
    workflow = yaml.safe_load((_REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text())
    lint_steps = workflow["jobs"]["changes"]["steps"]
    steps = workflow["jobs"]["check"]["steps"]
    lint_step = next(s for s in lint_steps if "scripts/commit_lint.py" in str(s.get("run", "")))
    pytest_step = next(s for s in steps if "pytest" in str(s.get("run", "")))
    mode = lint_step["env"]["TICKETS"]
    assert "dependabot[bot]" in mode and "'optional'" in mode
    assert pytest_step.get("env", {}).get("TICKETS") == mode, (
        "the pytest step must receive the same TICKETS expression as the "
        "commit lint step, or tests/test_message_lint.py demands a ticket "
        "from dependency pull requests that CONTRIBUTING.md exempts"
    )
    assert "github.event.pull_request.body" in pytest_step["env"].get("PR_BODY", ""), (
        "the pytest step must pass the PR description as PR_BODY: a ticket "
        "reference there satisfies the PR-title rule"
    )


@pytest.mark.parametrize("raw", ["", "   ", "..", " .. ", "...", "abc..", "..abc", "abc...", "\n"])
def test_range_with_an_empty_side_is_no_range(monkeypatch, raw):
    # Push and workflow_dispatch runs have no pull request: a workflow that
    # joins two empty SHAs hands over the literal ".." (#389). That is "no
    # range", never an argument for git.
    monkeypatch.setenv("COMMIT_RANGE", raw)
    assert _commit_range() is None


def test_range_from_the_environment_is_used_verbatim(monkeypatch):
    monkeypatch.setenv("COMMIT_RANGE", " a7fbea0..HEAD ")
    assert _commit_range() == "a7fbea0..HEAD"


def test_malformed_range_fails_loudly_instead_of_skipping():
    # Both sides are present, so this is a range - and a broken one must be
    # a red test, not a silent skip that lints nothing.
    with pytest.raises(AssertionError, match="git log"):
        _lint_git_range("no-such-ref-389a..no-such-ref-389b")


def test_ci_commit_range_is_empty_outside_pull_requests():
    """COMMIT_RANGE must evaluate to '' on push/dispatch, never to a bare '..'."""
    workflow = yaml.safe_load((_REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text())
    steps = workflow["jobs"]["check"]["steps"]
    pytest_step = next(s for s in steps if "pytest" in str(s.get("run", "")))
    value = pytest_step["env"]["COMMIT_RANGE"]
    literal = re.sub(r"\$\{\{.*?\}\}", "", value)
    assert literal.strip() == "", (
        f"COMMIT_RANGE is {value!r}: the text {literal!r} outside the "
        "${{ }} expressions survives when the pull_request context is empty "
        "(push, workflow_dispatch), so the lint receives a bare range "
        "operator. How to fix: build the range inside one expression."
    )
    expression = value.strip().removeprefix("${{").removesuffix("}}").strip()
    assert expression.startswith("github.event_name == 'pull_request' && "), (
        "the COMMIT_RANGE expression must be guarded by the event name, "
        "e.g. github.event_name == 'pull_request' && format('{0}..{1}', "
        "base.sha, head.sha) || ''"
    )
    assert expression.endswith("|| ''"), (
        "the COMMIT_RANGE expression must fall back to '' outside pull requests"
    )
