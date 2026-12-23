"""Telegram notification for a completed GitHub Actions run (#101).

Reads the conclusion of a finished workflow run and posts one HTML-formatted
message to the owner's Telegram group/topic. Every completed run notifies --
including ``skipped`` and ``neutral`` -- with a status icon plus the ORIGINAL
GitHub conclusion text (see ``STATUS_MAP``).

Message shape (owner-final format, fourth round = PR-suffix strip + PR block):

    <icon> <original GitHub conclusion>            e.g.  "✅ success"
    <title minus trailing GitHub PR-suffix tokens> (<run URL>) (#<run number>)
    <empty line>
    PR #<n1>
    PR #<n2>
    <empty line>
    <DEV|PROD>: <environment URL, else the run URL>
    [<optional context line>]

When NO pull request is associated with the run's commits, the PR block and
its separating empty line are BOTH omitted -- the message keeps the earlier
shape: title line, empty line, env line (then the optional context line).

The optional context line comes from the ``context`` workflow_dispatch input
(always trusted -- a dispatch needs write access) or a ``CI-Context:`` trailer
in the head commit message. The trailer is attacker-controlled on
pull-request runs (any PR author, forks included), so it is honoured only for
push events onto protected branches -- see ``commit_trailer_allowed`` (#248).

Env line = the environment label, a colon and the address (the old literal
``URL`` label is gone). Two labels exist: ``DEV`` for dev builds and ``PROD``
for release builds (``PROD: http://ip.ad.dr.es:7566`` shape). ``PROD`` is
double-gated by ``resolve_environment`` -- BOTH a release build (a version
tag ref, fully qualified ``refs/tags/v…`` -- bare names never count, #251)
AND a non-empty prod URL secret are required. A ``workflow_run`` payload
carries only the BARE tag name (``head_branch``), so ``resolve_release_ref``
first proves it against the repository -- the tag exists, points at the
run's head commit, and no branch has that name (#389) -- so
with ``TELEGRAM_PROD_URL`` deliberately absent from the repo no run can select
it yet: every build reports ``DEV`` with ``secrets.TELEGRAM_DEV_URL``, and an
empty dev secret falls back to the run URL.

Line 2 rules: the title goes VERBATIM exactly as GitHub provides it (commit
subject or the ``title`` input) with ONE named exception -- GitHub's
squash-merge suffix, a trailing " (#<digits>)" token at the END of the title
is removed repeatedly until none remain (``strip_pr_suffix``): no other
prefix or substring is ever touched, and never by a fixed character count.
A separate delivery limit (#253) shortens an over-long message at the
4096-char Telegram cap -- the context line yields first, then the title --
see ``TELEGRAM_MESSAGE_LIMIT`` / ``fit_escaped``.
The trailing token of line 2 itself is " (#<run number>)" in GitHub's own
style, and that number must be the run number OF THE VERY RUN the URL points
to -- ``html_url`` and ``run_number`` are always read from one payload
(``run_source_from_env`` / the fetched run object), never mixed across runs.
Unknown number -> token omitted rather than guessed.

PR block rules: one ``PR #N`` line (hash, decimal, no link, no punctuation)
per pull request associated with the run's commits -- GitHub API
``GET /repos/{repo}/commits/{sha}/pulls`` (``Accept: application/vnd.github+json``)
for each commit of the run: the payload's ``commits`` when present, else the
run's ``head_sha`` commit (``collect_commit_shas``). Numbers are deduped and
sorted ascending (``fetch_pr_numbers``), and a failed lookup degrades to no
block rather than crashing a notification. The block always ends with a
second empty line before the env line.

Secrets: ``TELEGRAM_BOT_TOKEN`` (auth), ``TELEGRAM_DEV_URL`` (env line, dev
address) and ``TELEGRAM_PROD_URL`` (env line, release address -- name kept for
the gate, no such secret exists yet) are repository secrets -- never printed,
logged, committed or put in the repo. The environment URL is a private LAN
address: it may exist ONLY in the secret value and in the Telegram message
text sent to the private chat, never in repo files, issue/PR bodies or
comments, commit messages or CI logs. Every printed byte (preview, dry-run
payload) therefore masks it via ``redact`` -- raw AND HTML-escaped forms
(#253) -- see
``test_printed_output_masks_env_url_while_payload_carries_it``.
"""

from __future__ import annotations

import argparse
import html
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path

# The shared bounded-retry sender lives in scripts/ (#389). The notify
# workflow checks the whole repository out (no sparse checkout -- pinned by
# test_notify_workflow_checkout_ships_the_shared_send_helper), so the sibling
# tree is always there at the same revision as this file.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from telegram_send import send_message  # noqa: E402

TELEGRAM_API = "https://api.telegram.org"
GITHUB_API = "https://api.github.com"

# Trailer honoured in the head commit message for an extra context line, e.g.
#   CI-Context: PROD : https://example.com
# Free text written by whoever authors the head commit -- honoured ONLY for
# push events onto protected branches (commit_trailer_allowed, #248).
CONTEXT_TRAILER = "ci-context"

# GitHub's squash-merge suffix: a trailing " (#<digits>)" token at the END of
# the title (round 4) -- a NAMED pattern, removed repeatedly until none
# remain. Nothing else is stripped: no other prefix/substring, never a fixed
# character count.
PR_SUFFIX_RE = re.compile(r" \(#\d+\)$")

# Media type for the PR-association lookup /repos/{repo}/commits/{sha}/pulls.
PULLS_ACCEPT = "application/vnd.github+json"

REDACTED = "<ENV URL masked: real infra identifiers never appear in logs>"

# Telegram's sendMessage hard limit: a message over 4096 characters is
# rejected ("message is too long") and the notify job fails on a long commit
# line. An over-long composed message is therefore shortened BEFORE send
# (#253) -- see fit_escaped() and build_text().
TELEGRAM_MESSAGE_LIMIT = 4096

# Env-line environment labels. DEV = every build; PROD = release builds only,
# and only when a prod URL secret exists (see resolve_environment).
DEV_LABEL = "DEV"
PROD_LABEL = "PROD"

# A release build = the ref is a version tag ref: "refs/tags/v0.6.0"
# (Actions' GITHUB_REF form), fully qualified ONLY (#251). A bare name is
# never accepted: "v0-fix" / "v0.6.0" cannot prove they came from a tag --
# a branch named v<digit>... would pass the PROD gate. Everything else --
# branches, pull refs, bare names, non-version tags -- is a dev build.
RELEASE_REF_RE = re.compile(r"^refs/tags/v\d")
# A bare name worth verifying as a tag (resolve_release_ref, #389): the same
# v<digit> shape. Anything else is never a release, so no lookup is spent.
BARE_VERSION_RE = re.compile(r"^v\d")
# Events whose head_branch can be a pushed/dispatched/released TAG. For
# pull_request runs head_branch is the PR author's branch (forks included).
RELEASE_EVENTS = frozenset({"push", "workflow_dispatch", "release"})

# Conclusion -> text glyph, mirroring GitHub's own status octicons (Telegram
# cannot render SVG icons, so the closest Unicode equivalent of each octicon is
# used). Mapping approved by the owner as FINAL (see #101 / PR #102):
#   success check-circle-fill -> ✅   failure x-circle-fill     -> ❌
#   cancelled stop-fill       -> ⏹️   skipped skip-fill         -> ⏭️
#   timed_out clock           -> ⏰   action_required attention -> ⚠️
#   neutral grey dot-fill     -> ⚪   stale refresh-ish         -> ♻️
#   startup_failure x-circle  -> 💥
# Line 1 always shows the ORIGINAL GitHub wording of the conclusion next to
# the glyph -- no human translation. Unknown conclusions fall back to
# UNKNOWN_GLYPH (a new conclusion must never crash the notifier).
STATUS_MAP: dict[str, str] = {
    "success": "\u2705",  # check-circle-fill
    "failure": "\u274c",  # x-circle-fill
    "cancelled": "\u23f9\ufe0f",  # stop-fill / circle-slash
    "skipped": "\u23ed\ufe0f",  # skip-fill
    "neutral": "\u26aa",  # grey/white dot-fill
    "timed_out": "\u23f0",  # clock
    "action_required": "\u26a0\ufe0f",  # yellow attention
    "stale": "\u267b\ufe0f",  # refresh (stale) mark
    "startup_failure": "\U0001f4a5",  # x-circle / boom
}
UNKNOWN_GLYPH = "\u2753"  # anything GitHub adds later


def status_line(conclusion: str | None) -> str:
    """``"failure"`` -> ``"❌ failure"``; unknown text keeps its own wording."""
    text = (conclusion or "").strip() or "unknown"
    emoji = STATUS_MAP.get(text.lower(), UNKNOWN_GLYPH)
    return f"{emoji} {text}"


def escape_html(text: str) -> str:
    """Escape user-controlled text for Telegram's HTML parse mode."""
    return html.escape(text or "", quote=True)


def fit_escaped(raw: str, budget: int) -> str:
    """``raw`` shortened so its ESCAPED form fits ``budget`` characters.

    The cut lands in the raw text and never inside an HTML entity (entities
    are produced afterwards), a trailing "…" marks it honestly, and the kept
    part is always a raw prefix of the input. ``budget <= 0`` yields "".
    """
    if budget <= 0:
        return ""
    if len(escape_html(raw)) <= budget:
        return raw
    keep = budget - 1  # one character for the ellipsis marker
    low, high = 0, len(raw)
    while low < high:  # binary-search the longest prefix that fits `keep`
        mid = (low + high + 1) // 2
        if len(escape_html(raw[:mid])) <= keep:
            low = mid
        else:
            high = mid - 1
    return raw[:low] + "\u2026"


def first_line(text: str | None) -> str:
    """First non-empty line of a commit message (the run title)."""
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def strip_pr_suffix(title: str | None) -> str:
    """Drop GitHub's trailing squash-merge PR-suffix tokens from ``title``.

    ``"fix(test): something (#107)"`` -> ``"fix(test): something"``; the strip
    repeats until no trailing ``" (#<digits>)"`` token remains
    (``"foo (#107) (#108)"`` -> ``"foo"``). Everything else -- prefixes,
    interior tokens, non-digit tokens, length -- is untouched: this is a
    named pattern, never a fixed character count (round-4 owner rule).
    """
    text = title or ""
    while True:
        stripped = PR_SUFFIX_RE.sub("", text)
        if stripped == text:
            return stripped
        text = stripped


def context_from_commit(message: str | None) -> str:
    """Value of the ``CI-Context:`` trailer in a commit message, or ''."""
    for line in (message or "").splitlines():
        key, sep, value = line.strip().partition(":")
        if sep and key.strip().lower() == CONTEXT_TRAILER:
            return value.strip()
    return ""


def is_release_ref(ref: str | None) -> bool:
    """True only for a version tag ref (``refs/tags/v…``, fully qualified).

    Bare names never match (#251): a branch named ``v0-fix`` is
    indistinguishable from a bare tag name, and ``BUILD_REF`` carries
    ``head_branch`` -- a bare name -- for ordinary runs. A bare name becomes
    a qualified tag ref only through ``resolve_release_ref``, which proves
    it against the repository first (#389).
    """
    return bool(RELEASE_REF_RE.match((ref or "").strip()))


def _release_unverified(reason: str, warn: bool = False) -> None:
    """One log line for a version-shaped name that is NOT labelled PROD.

    The name itself is never printed (it is free text chosen by whoever
    pushed the ref, and this line starts with a workflow command).
    """
    level = "warning" if warn else "notice"
    print(f"::{level}::release check: {reason}; labelling DEV")


def resolve_release_ref(ref: str | None, head_sha: str | None, event: str | None, repo: str, fetch):
    """``refs/tags/<name>`` when a bare ``v<digit>...`` name is PROVEN a tag.

    ``telegram-notify.yml`` can only pass ``workflow_run.head_branch`` -- for
    a run on a tag that is the BARE tag name, and the payload does not say
    whether it was a tag or a branch. ``is_release_ref`` rightly refuses bare
    names (#251), so without this step a real release run is labelled DEV
    (#389). The proof, all three required:

    1. ``GET /repos/{repo}/git/ref/tags/{name}`` returns exactly that tag;
    2. it points at the run's head commit (an annotated tag is peeled via
       ``GET /repos/{repo}/git/tags/{sha}``);
    3. ``GET /repos/{repo}/git/ref/heads/{name}`` is 404 -- no branch of the
       same name exists, so the run cannot have come from one.

    Plus the event gate (``RELEASE_EVENTS``). Anything else -- no tag, tag
    elsewhere, a same-named branch, any lookup error -- returns ``ref``
    unchanged, which ``is_release_ref`` then rejects: DEV, with one log line.
    Fail closed, never guess. ``fetch(path) -> (status, body)`` is injected
    (production: ``github_status_json`` with the job's read-only token;
    ``contents: read`` is enough). Refs that are not a bare ``v<digit>...``
    name are returned untouched without any lookup.
    """
    name = (ref or "").strip()
    sha = (head_sha or "").strip().lower()
    if not BARE_VERSION_RE.match(name):
        return ref
    if (event or "").strip().lower() not in RELEASE_EVENTS:
        return ref
    if not (sha and repo):
        _release_unverified("no head commit to compare the tag with")
        return ref
    quoted = urllib.parse.quote(name, safe="/")
    status, body = fetch(f"/repos/{repo}/git/ref/tags/{quoted}")
    if status == 404:
        _release_unverified("the version-shaped ref is not a tag")
        return ref
    if status != 200:
        _release_unverified(f"tag lookup failed (status {status})", warn=True)
        return ref
    if not isinstance(body, dict) or body.get("ref") != f"refs/tags/{name}":
        _release_unverified("tag lookup returned no exact match", warn=True)
        return ref
    target = body.get("object")
    for _ in range(3):  # peel annotated tag objects down to the commit
        if not isinstance(target, dict) or target.get("type") != "tag":
            break
        status, peeled = fetch(f"/repos/{repo}/git/tags/{target.get('sha')}")
        if status != 200 or not isinstance(peeled, dict):
            _release_unverified(f"annotated tag lookup failed (status {status})", warn=True)
            return ref
        target = peeled.get("object")
    if not isinstance(target, dict) or target.get("type") != "commit":
        _release_unverified("the tag does not resolve to a commit", warn=True)
        return ref
    if str(target.get("sha") or "").lower() != sha:
        _release_unverified("the tag points at another commit than this run")
        return ref
    status, _body = fetch(f"/repos/{repo}/git/ref/heads/{quoted}")
    if status == 200:
        _release_unverified("a branch of the same name exists (ambiguous)")
        return ref
    if status != 404:
        _release_unverified(f"branch lookup failed (status {status})", warn=True)
        return ref
    return f"refs/tags/{name}"


def branch_name(ref: str | None) -> str:
    """Bare branch name of a branch ref, ``""`` for anything else.

    Accepts both forms the workflow passes (``refs/heads/main`` and the bare
    ``main`` of ``workflow_run.head_branch``); tags and pull refs are not
    branches and yield ``""``.
    """
    text = (ref or "").strip()
    if text.startswith("refs/heads/"):
        return text[len("refs/heads/") :]
    if text.startswith("refs/"):
        return ""
    return text


def resolve_environment(
    ref: str,
    dev_url: str,
    prod_url: str,
    run_url: str = "",
) -> tuple[str, str]:
    """Env-line ``(label, address)`` for this build.

    ``PROD`` requires BOTH conditions at once: a release build (version tag
    ref) AND a non-empty prod URL secret. No prod secret exists yet (the old
    ``TELEGRAM_PROD_URL`` was deliberately deleted, there is no v0.6.0), so
    the PROD branch is currently impossible to reach -- every build resolves
    to ``DEV``. With an empty dev secret the address falls back to the run
    URL rather than printing nothing.
    """
    prod = (prod_url or "").strip()
    if prod and is_release_ref(ref):
        return PROD_LABEL, prod
    return DEV_LABEL, (dev_url or "").strip() or (run_url or "").strip()


def redact(text: str, *secret_values: str) -> str:
    """Mask every environment URL in anything that gets printed or logged.

    Both the raw value and its HTML-escaped form are masked (#253): the
    message text is escaped for Telegram's HTML parse mode, so a URL carrying
    ``&`` reaches the preview as ``&amp;``-text -- masking only the raw form
    would leak it into the CI logs. The escaped form is replaced first so the
    two replacements cannot interfere with each other.
    """
    for secret_value in secret_values:
        value = (secret_value or "").strip()
        if value:
            for form in (escape_html(value), value):
                text = text.replace(form, REDACTED)
    return text


def run_source_from_env(env: Mapping[str, str], repo: str) -> dict:
    """Build the single run mapping used for line 2 from ONE event source.

    ``html_url`` and ``run_number`` always come from the same payload (the
    ``workflow_run`` event fields, or this dispatch run's own id/number) --
    mixing a URL of one run with the number of another is the bug this
    function exists to make impossible.
    """
    run_id = str(env.get("RUN_ID", "") or "").strip()
    run_url = str(env.get("RUN_URL", "") or "").strip()
    if not run_url and repo and run_id:
        run_url = f"https://github.com/{repo}/actions/runs/{run_id}"
    return {
        "html_url": run_url,
        "run_number": str(env.get("RUN_NUMBER", "") or "").strip(),
        "id": run_id,
    }


def build_text(
    conclusion: str | None,
    title: str,
    run: dict | None = None,
    env_label: str = "",
    env_url: str = "",
    context: str = "",
    prs: Sequence[int] | None = None,
) -> str:
    """Compose the owner-final HTML message (round 4).

    ``title`` is used VERBATIM (commit subject or the ``title`` input) with
    ONE named exception -- ``strip_pr_suffix`` removes GitHub's trailing
    squash-merge suffix, ``" (#<digits>)"`` tokens at the END, until none
    remain; nothing else about it changes (owner correction to #101).

    Line 2 = ``<title minus the suffix> (<run URL>) (#<run number>)``: both
    run fields are read from the SAME ``run`` mapping (see
    ``run_source_from_env``) so a URL of one run can never be paired with the
    number of another. GitHub's run URL carries the run *id*, the token
    carries the run *number*. If the number is unknown the token is omitted --
    a wrong number is worse than none.

    PR block = one ``PR #N`` line per entry of ``prs`` (deduped, ascending),
    preceded by the format's empty line and followed by a SECOND empty line.
    When ``prs`` is empty the whole block -- including that separating empty
    line -- vanishes, so line 2 is followed directly by the env line.

    Env line = ``<DEV|PROD>: <address>`` -- the label comes from
    ``resolve_environment`` (never the old literal ``URL``; a missing label
    still defaults to ``DEV``), the address from ``env_url`` with the run URL
    as fallback when the secret is empty.

    Delivery cap (#253): the result never exceeds ``TELEGRAM_MESSAGE_LIMIT``
    (4096) characters -- Telegram rejects longer messages and the notify job
    must never fail on a long commit line. Over budget, the optional context
    line is shortened first, then the title (each via ``fit_escaped``, marked
    with "…"); everything else survives.
    """
    run = run or {}
    run_url = str(run.get("html_url") or "")
    number = str(run.get("run_number") or "").strip()
    title_text = strip_pr_suffix(title)
    label = (env_label or "").strip() or DEV_LABEL
    target = (env_url or "").strip() or run_url
    # PR block (round 4): normalized here too (deduped, ascending) so the
    # printed order never depends on the API's response order.
    block = sorted({int(pr) for pr in prs or ()})

    def compose(name: str, note: str) -> str:
        link = f'<a href="{escape_html(run_url)}">{escape_html(name)}</a>'
        line2 = link + (f" (#{escape_html(number)})" if number.isdigit() else "")
        parts = [status_line(conclusion), line2, ""]
        if block:
            parts.extend(f"PR #{pr}" for pr in block)
            parts.append("")
        parts.append(f"{label}: {escape_html(target)}")
        if note:
            parts.append(escape_html(note))
        return "\n".join(parts)

    text = compose(title_text, context)
    # Delivery cap (#253): never hand Telegram more than it accepts. The
    # optional context line yields first, then the title; each element gives
    # at most its own escaped length and every cut is marked with "…".
    over = len(text) - TELEGRAM_MESSAGE_LIMIT
    if over > 0:
        context = fit_escaped(context, max(0, len(escape_html(context)) - over))
        text = compose(title_text, context)
        over = len(text) - TELEGRAM_MESSAGE_LIMIT
        if over > 0:
            title_text = fit_escaped(title_text, max(0, len(escape_html(title_text)) - over))
            text = compose(title_text, context)
    return text


def build_payload(chat_id: str, thread_id: str, text: str) -> dict:
    payload: dict = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if thread_id:
        payload["message_thread_id"] = int(thread_id)
    return payload


def send(payload: dict, token: str) -> dict:
    """POST to Telegram sendMessage; return the response JSON (has message_id).

    Goes through the shared bounded-retry sender (``scripts/telegram_send.py``,
    #389) -- the policy the board alerts already use. A CI alert used to get
    ONE attempt, so an HTTP 429 while the bot was rate limited lost it. Now:
    429 waits the server's ``retry_after`` (capped at 120 s), 5xx / network
    errors / read timeouts wait 2 s, three attempts in all -- at most ~4 min
    of waiting, so the job cannot hang. Exhausted or permanent failures raise
    ``SystemExit`` (red run) with the HTTP status and Telegram's own error
    text; the request URL (it carries the bot token) and the message text are
    never part of a retry or failure line. A retry after a timeout can
    duplicate the alert -- accepted: a duplicate is fine, a loss is not.
    """
    return send_message(token, payload)


def fetch_run(repo: str, run_id: str, token: str) -> dict:
    """Fetch run details (title, url, conclusion) from the GitHub API."""
    request = urllib.request.Request(
        f"{GITHUB_API}/repos/{repo}/actions/runs/{run_id}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError) as exc:
        kind = exc.__class__.__name__
        print(f"::warning::could not fetch run details ({kind}); using event payload")
        return {}


def collect_commit_shas(run: Mapping, env: Mapping[str, str]) -> list[str]:
    """Commits whose pull requests the PR block must list (deduped, in order).

    The run payload's ``commits`` when present (workflow_run), else the run's
    ``head_sha`` commit -- falling back to the ``HEAD_SHA`` env the workflow
    passes for the trigger run's head commit (round-4 rule).
    """
    shas: list[str] = []
    commits = run.get("commits")
    if isinstance(commits, list):
        for commit in commits:
            sha = ""
            if isinstance(commit, dict):
                sha = str(commit.get("sha") or "").strip()
            if sha:
                shas.append(sha)
    if not shas:
        sha = str(run.get("head_sha") or env.get("HEAD_SHA") or "").strip()
        if sha:
            shas.append(sha)
    ordered: list[str] = []
    seen: set[str] = set()
    for sha in shas:
        if sha not in seen:
            seen.add(sha)
            ordered.append(sha)
    return ordered


def github_json(path: str, token: str) -> object:
    """GET a GitHub API path; return the parsed JSON or ``[]`` on any failure.

    A failed lookup must never crash or suppress a notification: warn with the
    error KIND only (auth travels in the header, never the URL) and let the
    caller degrade.
    """
    request = urllib.request.Request(
        f"{GITHUB_API}{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": PULLS_ACCEPT,
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, ValueError) as exc:
        print(f"::warning::GitHub lookup failed ({exc.__class__.__name__}); continuing without it")
        return []


def github_status_json(path: str, token: str) -> tuple[int, object]:
    """GET a GitHub API path; ``(HTTP status, parsed JSON or None)``.

    Unlike ``github_json`` the status survives, so a caller can tell "not
    there" (404) from "could not ask" (any other code; 0 = no answer at
    all). Never raises; the token travels in the header only.
    """
    request = urllib.request.Request(
        f"{GITHUB_API}{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": PULLS_ACCEPT,
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return int(response.status), json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return int(exc.code), None
    except (OSError, ValueError, http.client.HTTPException):
        return 0, None


def fetch_branch_protected(repo: str, branch: str, token: str) -> bool:
    """True only when the GitHub API reports ``branch`` as protected (#248).

    ``GET /repos/{repo}/branches/{branch}`` -> the branch object's
    ``protected`` flag. Every degraded path answers False: missing token,
    unknown branch, failed lookup (``github_json`` degrades to ``[]``) -- an
    unverified branch never qualifies (fail closed).
    """
    if not (repo and branch and token):
        return False
    quoted = urllib.parse.quote(branch, safe="")
    data = github_json(f"/repos/{repo}/branches/{quoted}", token)
    return bool(isinstance(data, dict) and data.get("protected") is True)


def fetch_pr_numbers(repo: str, shas: Sequence[str], token: str) -> list[int]:
    """PR numbers linked to ``shas`` via ``GET /repos/{repo}/commits/{sha}/pulls``.

    One lookup per commit of the run, deduped by number, sorted ascending --
    exactly the order the PR block prints (round-4 rule).
    """
    numbers: set[int] = set()
    for sha in shas:
        data = github_json(f"/repos/{repo}/commits/{sha}/pulls", token)
        if not isinstance(data, list):
            continue
        for pull in data:
            if not isinstance(pull, dict):
                continue
            number = pull.get("number")
            if isinstance(number, int):
                numbers.add(number)
            elif isinstance(number, str) and number.isdigit():
                numbers.add(int(number))
    return sorted(numbers)


def commit_trailer_allowed(event_name: str, ref: str, repo: str, token: str) -> bool:
    """True only for a push event onto a protected branch (#248).

    Trust gate for the ``CI-Context:`` commit trailer. The head commit message
    is controlled by the PR author -- forks included -- so the trailer is a
    free-text line under the bot's name from anyone who opens a PR. It is
    honoured only where the commit message is trusted: a push onto a PROTECTED
    branch, where the server rejects direct pushes and every change lands via
    a reviewed pull request merged by the owner (CONTRIBUTING). Fail closed:
    any other event, a tag or other non-branch ref, or a branch whose
    protection cannot be verified -> not allowed.
    """
    if (event_name or "").strip().lower() != "push":
        return False
    branch = branch_name(ref)
    if not branch:
        return False
    return fetch_branch_protected(repo, branch, token)


def resolve_context(explicit: str, commit_message: str, trailer_trusted: bool) -> str:
    """Dispatch input wins; the CI-Context commit trailer only when trusted.

    ``explicit`` is the workflow_dispatch ``context`` input -- running a
    dispatch needs write access, so it is always honoured. The commit trailer
    is attacker-controlled for pull-request runs (see
    ``commit_trailer_allowed``), so it counts only when ``trailer_trusted``
    says the commit message passed server-side review (#248).
    """
    explicit = (explicit or "").strip()
    if explicit:
        return explicit
    if trailer_trusted:
        return context_from_commit(commit_message)
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send a Telegram CI notification")
    parser.add_argument("--dry-run", action="store_true", help="print payload, do not send")
    args = parser.parse_args(argv)

    env = os.environ
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = env.get("TELEGRAM_CHAT_ID", "").strip()
    thread_id = env.get("TELEGRAM_THREAD_ID", "").strip()
    dev_url = env.get("TELEGRAM_DEV_URL", "").strip()
    prod_url = env.get("TELEGRAM_PROD_URL", "").strip()
    # Release detection: the triggering build's ref (tag) when available,
    # else this workflow run's own ref. Only a version tag counts -- see
    # is_release_ref.
    build_ref = env.get("BUILD_REF", "").strip() or env.get("GITHUB_REF", "").strip()
    repo = env.get("GITHUB_REPOSITORY", "").strip()
    github_token = env.get("GITHUB_TOKEN", "").strip()
    run_id = env.get("RUN_ID", "").strip()
    dry_run = args.dry_run or env.get("DRY_RUN", "").strip().lower() in {"1", "true", "yes"}

    # One source for url+number: the API object of THIS run when available,
    # otherwise the event payload fields (both from the same event).
    run: dict = {}
    if run_id and repo and github_token:
        run = fetch_run(repo, run_id, github_token)
    if not run.get("html_url"):
        run = run_source_from_env(env, repo)

    head_commit = (run.get("head_commit") or {}) if isinstance(run.get("head_commit"), dict) else {}
    commit_message = head_commit.get("message") or env.get("HEAD_MESSAGE", "")
    commit_message = commit_message or ""

    conclusion = (
        env.get("DISPATCH_CONCLUSION", "").strip()
        or run.get("conclusion")
        or env.get("CONCLUSION", "").strip()
        or "neutral"
    )
    title = (
        env.get("TITLE", "").strip()
        or first_line(commit_message)
        or run.get("display_title")
        or env.get("DISPLAY_TITLE", "").strip()
        or run.get("name")
        or "GitHub Actions"
    )
    # Context line trust gate (#248): the commit trailer is free text any PR
    # author can write, so it is honoured only for push events onto protected
    # branches (the triggering build's own event via BUILD_EVENT). The
    # explicit dispatch input is maintainer-controlled and always wins.
    event_name = env.get("BUILD_EVENT", "").strip()
    trailer_trusted = commit_trailer_allowed(event_name, build_ref, repo, github_token)
    context = resolve_context(env.get("DISPATCH_CONTEXT", ""), commit_message, trailer_trusted)
    if not str(run.get("run_number") or "").strip():
        print("::warning::run_number unavailable; line 2 will omit the (#N) token")

    # PR block (round 4): pull requests of the run's commits -- the payload's
    # commits when present, else head_sha -- via commits/{sha}/pulls. Without
    # a token there is no authenticated lookup: skip it and simply send no PR
    # block (never guess numbers).
    shas = collect_commit_shas(run, env)
    pr_numbers: list[int] = []
    if shas and repo and github_token:
        pr_numbers = fetch_pr_numbers(repo, shas, github_token)
    elif shas:
        print("::notice::no GITHUB_TOKEN; PR block omitted")

    if not chat_id:
        raise SystemExit("TELEGRAM_CHAT_ID is not set")
    if not token and not dry_run:
        raise SystemExit(
            "TELEGRAM_BOT_TOKEN is not set -- add it as a repository secret "
            "(gh secret set TELEGRAM_BOT_TOKEN)"
        )

    # Label + address for the env line, from ONE decision point (double gate).
    # A bare v<digit> name (workflow_run.head_branch of a tag run) is first
    # proven to be a tag at this run's head commit (#389); unproven -> DEV.
    run_url = str(run.get("html_url") or "")
    head_sha = str(run.get("head_sha") or env.get("HEAD_SHA") or "").strip()
    release_ref = build_ref
    if prod_url and github_token:  # no prod URL -> PROD is unreachable anyway
        release_ref = resolve_release_ref(
            build_ref,
            head_sha,
            event_name,
            repo,
            lambda path: github_status_json(path, github_token),
        )
    env_label, env_address = resolve_environment(release_ref, dev_url, prod_url, run_url)
    text = build_text(
        conclusion,
        title,
        run,
        env_label=env_label,
        env_url=env_address,
        context=context,
        prs=pr_numbers,
    )
    payload = build_payload(chat_id, thread_id, text)

    # Logs are public in this repo: never let the environment URL reach them.
    print("message preview (environment URL masked):")
    print(redact(text, dev_url, prod_url))

    if dry_run:
        safe_payload = dict(payload, text=redact(payload["text"], dev_url, prod_url))
        print(json.dumps(safe_payload, ensure_ascii=False, indent=2))
        print("dry-run: payload printed, nothing sent")
        return 0

    body = send(payload, token)
    # The message_id is the evidence that the notification actually arrived.
    print(f"message_id={body['result'].get('message_id')} chat={chat_id} thread={thread_id or '-'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
