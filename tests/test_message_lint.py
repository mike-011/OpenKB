"""Commit and PR-title lint: ticket reference, conventional type, English.

CONTRIBUTING.md ("Change discipline") and docs/golden-principles.md
(#change-discipline) state the message rules; this module enforces them
mechanically for every commit of the change under test and for the PR title:

1. **Type** - the subject is `type(scope): description` (scope optional),
   with the type from the union of the two rule documents' lists
   (CONTRIBUTING: feat, fix, docs, ci, test, chore; golden-principles adds
   style). The lists disagree today (#168); the lint accepts the union so
   neither document's own examples can fail it.
2. **Ticket** - `(#N)` as the subject suffix (the squash subject carries it
   into history), or `Refs #N` / `Fixes #N` in the body (the form both rule
   documents prescribe).
3. **English** - no letters outside ASCII. "Everything in this repository is
   in English" (CONTRIBUTING.md) cannot be proven mechanically; the script
   proxy is: any Unicode letter beyond A-Z (Cyrillic, CJK, Greek ...) fails,
   while typographic punctuation is tolerated. Non-Latin prose is the failure
   mode history actually shows (review findings #164-#167).

CI wiring (asserted in test_ci_wires_the_message_lint): the `check` job runs
`git log` over the PR's own commits via `COMMIT_RANGE` and lints the PR title
via `PR_TITLE`; both are empty outside pull_request events, where the lint
has already run at PR time. Local runs fall back to `origin/dev..HEAD`.
Merge commits are exempt (`--no-merges`): a `Merge branch ...` subject is
not a change description.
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

# One source of truth for the commit types: the CI gate that already enforces
# CONTRIBUTING.md (scripts/commit_lint.py, #164). A second, narrower list here
# would make the two gates disagree about the same commit.
_spec = importlib.util.spec_from_file_location(
    "commit_lint_types", _REPO_ROOT / "scripts" / "commit_lint.py"
)
assert _spec is not None and _spec.loader is not None
_commit_lint = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_commit_lint)
_TYPES: frozenset[str] = _commit_lint.ALLOWED_TYPES

_SUBJECT_RE = re.compile(r"^(?P<type>[a-z]+)(?:\((?P<scope>[A-Za-z0-9._/-]+)\))?: \S")
_TICKET_IN_SUBJECT_RE = re.compile(r"\(#(\d+)\)\s*\Z")
_TICKET_IN_BODY_RE = re.compile(r"\b(?:Refs|Fixes)\s+#(\d+)")


def _non_latin_letters(text: str) -> list[str]:
    """Letters outside ASCII - the mechanical script proxy for 'is English'."""
    return sorted({ch for ch in text if ord(ch) > 127 and unicodedata.category(ch).startswith("L")})


_HOW_TO_FIX = (
    "How to fix (CONTRIBUTING.md 'Change discipline', "
    "docs/golden-principles.md#change-discipline): the subject is "
    "`type(scope): description` with type one of "
    f"{sorted(_TYPES)}; the ticket appears as a '(#N)' subject suffix or as "
    "'Refs #N'/'Fixes #N' in the body; the message is English (no non-Latin "
    "letters)."
)


def lint_message(subject: str, body: str = "") -> list[str]:
    """Return violation lines for one commit message (empty list = clean)."""
    problems: list[str] = []
    offenders = _non_latin_letters(subject + body)
    if offenders:
        problems.append(
            f"message must be English (CONTRIBUTING.md); non-Latin letters found: {offenders!r}"
        )
    match = _SUBJECT_RE.match(subject)
    if not match:
        problems.append(f"subject {subject!r} does not match 'type(scope): description'")
    elif match.group("type") not in _TYPES:
        problems.append(f"commit type {match.group('type')!r} is not one of {sorted(_TYPES)}")
    if not (_TICKET_IN_SUBJECT_RE.search(subject) or _TICKET_IN_BODY_RE.search(body)):
        problems.append(
            "no ticket reference: end the subject with '(#N)' or put "
            "'Refs #N'/'Fixes #N' in the body"
        )
    return problems


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(_REPO_ROOT), *args], capture_output=True, text=True)


def _commit_range() -> str | None:
    """The range to lint: CI's COMMIT_RANGE, else `origin/dev..HEAD`, else None.

    A set-but-empty COMMIT_RANGE (push events) means "nothing of ours to
    lint": the lint runs at PR time. None means git range resolution is not
    possible here (e.g. an sdist without git) - the test skips honestly.
    """
    if "COMMIT_RANGE" in os.environ:
        return os.environ["COMMIT_RANGE"]
    probe = _git("rev-parse", "--verify", "--quiet", "origin/dev")
    return "origin/dev..HEAD" if probe.returncode == 0 else None


def _lint_git_range(rng: str) -> list[tuple[str, list[str]]]:
    """Lint every non-merge commit of the range; returns (subject, problems)."""
    if not rng.strip():
        return []
    proc = _git("log", "--no-merges", "--format=%s%x00%b%x00%x1e", rng)
    if proc.returncode != 0:
        raise AssertionError(f"git log {rng} failed: {proc.stderr.strip()}")
    violations: list[tuple[str, list[str]]] = []
    for record in proc.stdout.split("\x1e"):
        record = record.strip("\n")
        if not record.strip():
            continue
        parts = record.split("\x00")
        subject, body = parts[0], (parts[1] if len(parts) > 1 else "")
        problems = lint_message(subject, body)
        if problems:
            violations.append((subject, problems))
    return violations


def test_clean_message_passes():
    assert lint_message("fix(cli): handle the empty response", "Fixes #226.\n") == []


def test_ticket_as_subject_suffix_passes():
    assert lint_message("docs: contribution flow (#226)") == []


def test_non_english_message_is_flagged():
    # The failure mode history shows (subjects of 4a2e3f6-era notify commits).
    non_ascii = "\u043f\u0440\u0438\u0432\u0435\u0442"
    problems = lint_message(f"ci: {non_ascii} notifications (#102)")
    assert problems and "must be English" in problems[0]


def test_typographic_punctuation_is_tolerated():
    # Em-dashes etc. are not a language signal - only non-Latin letters are.
    assert lint_message("docs: change discipline \u2014 ticket, tests, docs (#6)") == []


def test_missing_ticket_is_flagged():
    problems = lint_message("feat(notify): self-perpetuating tick chain")
    assert any("no ticket reference" in p for p in problems)


def test_missing_type_prefix_is_flagged():
    problems = lint_message("Reorder title and link format in README", "Refs #1")
    assert any("does not match" in p for p in problems)


def test_unknown_type_is_flagged():
    problems = lint_message("wip: cut v0.6.0 (#226)")
    assert any("is not one of" in p for p in problems)


def test_junk_type_separator_is_flagged():
    # A real historical subject (4a2e3f6): 'ci+fix' is not a conventional type.
    problems = lint_message("ci+fix: restore green CI (#55)")
    assert any("does not match" in p for p in problems)


def test_pr_title_rules_are_the_commit_rules_on_a_title():
    assert lint_message("test(rules): enforce the rules mechanically (#226)") == []
    assert any("no ticket reference" in p for p in lint_message("test(rules): enforce the rules"))


def test_commits_in_the_range_follow_the_message_rules():
    rng = _commit_range()
    if rng is None:
        pytest.skip("no git range available (CI feeds COMMIT_RANGE on pull_request)")
    violations = _lint_git_range(rng)
    if violations:
        lines = "\n".join(
            f"  - {subject!r}:\n" + "\n".join(f"      * {p}" for p in problems)
            for subject, problems in violations
        )
        raise AssertionError(
            f"These commits in {rng} break the message rules:\n{lines}\n\n{_HOW_TO_FIX}"
        )


def test_pr_title_follows_the_message_rules():
    title = os.environ.get("PR_TITLE") or ""
    if not title.strip():
        pytest.skip("no PR title in this context (CI sets PR_TITLE on pull_request)")
    problems = lint_message(title)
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
