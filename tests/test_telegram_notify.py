"""Tests for the Telegram CI notification helper (#101).

Loaded straight from ``.github/scripts/telegram_notify.py`` (it is tooling,
not package code) so the exact file the workflow runs is what gets tested.

Message shape (owner-final format, fourth round = PR-suffix strip + PR block):

    <icon> <original GitHub conclusion>
    <title minus trailing GitHub PR-suffix tokens> (<run URL>) (#<run number>)
    <empty line>
    PR #<n1>
    PR #<n2>
    <empty line>
    <DEV|PROD>: <environment URL, else the run URL>
    [<optional context line>]

When NO pull request is associated with the run's commits, the PR block and
its separating empty line are BOTH omitted -- the message keeps the round-3
shape: title line, empty line, env line (then the optional context line).

Line 2 consistency rule: ``html_url`` and ``run_number`` must come from the
SAME run payload -- GitHub's run URL carries the run *id* while the token
carries the run *number* (they are different values by design), so the only
possible bug class is mixing two runs; ``build_text`` therefore accepts a
single ``run`` mapping and reads both fields from it.

Title rule (round 4): verbatim exactly as GitHub provides it (commit subject
or the ``title`` input) with ONE named exception -- GitHub's squash-merge
suffix, a trailing `` (#<digits>)`` token, is removed from the END of the
title repeatedly until none remain (``fix(test): something (#107)`` ->
``fix(test): something``; ``foo (#107) (#108)`` -> ``foo``). No other
prefix, substring or character count is involved. The `` (#<run number>)``
token appended at the END of line 2 stays as round 3.

Delivery limit (#253): Telegram rejects messages longer than 4096 chars, so
an over-long composed message is shortened to fit -- the optional context
line yields first, then the title, and every cut is marked with an ellipsis;
status line, run link, run number, PR block and env line always survive.

PR block rules (round 4): one line per pull request associated with the
run's commits, formatted exactly ``PR #N`` (hash, decimal, no link, no
punctuation). Source: GitHub API ``GET /repos/{repo}/commits/{sha}/pulls``
(``Accept: application/vnd.github+json``) for each commit of the run --
the payload's commits when present, else the run's ``head_sha`` commit --
deduped by number and sorted ascending. A second empty line always separates
the block from the env line (mandatory while the block exists).

Env-line rules (round 3, unchanged): the label is ``DEV`` or ``PROD`` (the old literal
``URL`` label is gone). ``PROD`` is double-gated -- a release build (a
fully-qualified version tag ref ``refs/tags/v…``, never a bare name -- #251)
AND a non-empty prod URL secret -- and with
``TELEGRAM_PROD_URL`` deliberately deleted from the repo it is unreachable
today: every build reports ``DEV``. The dev address is a private LAN value:
it may live only in the repository secret and in the Telegram message to the
private chat, never in repo files, ticket/PR text, commit messages or CI
logs, so everything printed must mask it (see the ``main()`` masking test;
``redact`` masks the raw AND the HTML-escaped form of each value, #253).

Context-line rule (#248): the ``CI-Context:`` commit trailer is attacker-
controlled on pull-request runs (any PR author, forks included), so it is
honoured only for push events onto protected branches; every other event
drops it. The ``context`` workflow_dispatch input is maintainer-controlled
and always wins (see the commit-trailer trust-gate section).
"""

import importlib.util
import io
import json
import re
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import yaml

_SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "telegram_notify.py"
_spec = importlib.util.spec_from_file_location("telegram_notify", _SCRIPT)
assert _spec is not None and _spec.loader is not None
tn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tn)

# Every conclusion GitHub Actions can report (spec list).
ALL_CONCLUSIONS = [
    "success",
    "failure",
    "cancelled",
    "skipped",
    "neutral",
    "timed_out",
    "action_required",
    "stale",
    "startup_failure",
]

# The owner approved this exact icon map as FINAL (#101) -- lock it down.
APPROVED_ICONS = {
    "success": "\u2705",
    "failure": "\u274c",
    "cancelled": "\u23f9\ufe0f",
    "skipped": "\u23ed\ufe0f",
    "timed_out": "\u23f0",
    "action_required": "\u26a0\ufe0f",
    "neutral": "\u26aa",
    "stale": "\u267b\ufe0f",
    "startup_failure": "\U0001f4a5",
}

# One run payload: id + html_url + run_number always travel together.
RUN = {
    "id": 1234567890,
    "html_url": "https://github.com/example-org/example-repo/actions/runs/1234567890",
    "run_number": 100,
}
NEUTRAL_RUN_URL = RUN["html_url"]
# Fixture values come from the approved fake pools (LAN = 192.168.0.0/24,
# fictional domains) -- never this repo's real infrastructure.
NEUTRAL_DEV_URL = "http://192.168.0.77:7566"
NEUTRAL_PROD_URL = "https://prod.example.com"
_TITLE_BODY = "Telegram-уведомления о завершении прогонов"
SUBJECT = f"ci: {_TITLE_BODY} (#101) (#102)"


def _text(conclusion: str, **kwargs) -> str:
    params = {
        "title": SUBJECT,
        "run": RUN,
        "env_label": "DEV",
        "env_url": NEUTRAL_DEV_URL,
    }
    params.update(kwargs)
    return tn.build_text(conclusion, **params)


def _url_run_id(url: str) -> str:
    match = re.search(r"/runs/([0-9]+)", url)
    return match.group(1) if match else ""


def _printed_number(line2: str) -> str:
    match = re.search(r"\(#([0-9]+)\)\s*$", line2)
    return match.group(1) if match else ""


# ---------------------------------------------------------------- icon line


def test_every_conclusion_maps_to_an_icon():
    for conclusion in ALL_CONCLUSIONS:
        assert conclusion in tn.STATUS_MAP, f"no icon for {conclusion}"
        assert tn.STATUS_MAP[conclusion]


def test_icon_map_matches_owner_approved_mapping():
    assert tn.STATUS_MAP == APPROVED_ICONS
    for conclusion, icon in APPROVED_ICONS.items():
        assert tn.status_line(conclusion) == f"{icon} {conclusion}"


def test_status_line_keeps_original_github_wording():
    for conclusion in ALL_CONCLUSIONS:
        line = tn.status_line(conclusion)
        assert line.startswith(tn.STATUS_MAP[conclusion])
        # raw conclusion, untranslated (owner's format correction)
        assert line.split(" ", 1)[1] == conclusion


def test_unknown_conclusion_uses_fallback_and_never_crashes():
    assert tn.status_line("something_brand_new") == f"{tn.UNKNOWN_GLYPH} something_brand_new"
    assert tn.status_line("") == f"{tn.UNKNOWN_GLYPH} unknown"
    assert tn.status_line(None) == f"{tn.UNKNOWN_GLYPH} unknown"


# ------------------------------------------------------------------- title


def test_title_is_verbatim_except_the_trailing_pr_suffix():
    # Owner correction (rounds 2/4): the "ci: " prefix was stripped
    # ACCIDENTALLY before; the title goes exactly as GitHub provides it --
    # the ONE named exception is GitHub's trailing squash-merge PR suffix
    # pinned down by the next two tests. Never rewritten, never cut to a
    # fixed character count.
    for raw in (
        "ci: Telegram notify",
        "fix(web): connector cards",
        "feat(api)!: breaking change",
        "Merge pull request #86 from example/branch",
        "ci: Telegram notify (see #101)",
    ):
        lines = tn.build_text("success", raw, RUN).splitlines()
        assert tn.escape_html(raw) in lines[1]
    assert tn.build_text("success", "", RUN).splitlines()[1].startswith("<a href=")
    assert tn.build_text("success", None, RUN).splitlines()[1].startswith("<a href=")


def test_title_drops_trailing_github_pr_suffix_tokens_repeatedly():
    # Round-4 owner rule: GitHub's squash-merge suffix -- a trailing
    # " (#<digits>)" token at the END of the title -- is removed until none
    # remain. The title lives inside line 2's link text.
    cases = {
        "fix(test): something (#107)": "fix(test): something",
        "foo (#107) (#108)": "foo",
        SUBJECT: f"ci: {_TITLE_BODY}",
        "plain subject (#7)": "plain subject",
        "#107": "#107",  # no space+paren token at the end -- untouched
    }
    for raw, expected in cases.items():
        line = tn.build_text("success", raw, RUN).splitlines()[1]
        assert f">{tn.escape_html(expected)}</a>" in line, raw
        # only the title is stripped: line 2 still ends with THIS run's number
        assert line.endswith(" (#100)")


def test_title_keeps_everything_that_is_not_a_trailing_pr_suffix():
    # Named-pattern strip ONLY: interior tokens, non-digit tokens and
    # prefixes all survive -- no blind prefix/substring cutting.
    keep = [
        "Merge pull request #86 from example/branch",
        "(#107)",  # token must be preceded by a space
        "fix (#abc)",  # not digits
        "release (#v1)",  # not digits
        "feat (#107) and a trailing word",  # not at the END
        "ci: Telegram notify (see #101)",  # not a bare (#digits) token
        "x" * 400 + " tail",  # the strip never cuts; only the 4096 cap does (#253)
    ]
    for raw in keep:
        line = tn.build_text("success", raw, RUN).splitlines()[1]
        assert f">{tn.escape_html(raw)}</a>" in line, raw


# ------------------------------------------------------------- message shape


def test_message_is_four_lines_with_an_empty_third_line():
    lines = _text("success").splitlines()
    assert len(lines) == 4, lines
    assert lines[0] == "\u2705 success"
    assert lines[2] == "", "line 3 must be empty"


def test_line_two_is_title_link_then_run_number_token():
    lines = _text("failure", title=SUBJECT).splitlines()
    line2 = lines[1]
    # round 4: the subject's trailing GitHub PR-suffix tokens are stripped ...
    assert line2.startswith(
        f'<a href="{NEUTRAL_RUN_URL}">{tn.escape_html(f"ci: {_TITLE_BODY}")}</a>'
    )
    assert "(#101)" not in line2 and "(#102)" not in line2
    # ... while the prefix stays and line 2 still ends with THIS run's number
    assert line2.endswith(" (#100)")
    assert "ci: Telegram" in line2
    # no big run-id suffix
    assert "(1234567890)" not in line2


def test_number_comes_from_the_same_run_as_the_url():
    # The bug the owner flagged: URL of run A printed with number of run B.
    base = "https://github.com/example-org/example-repo/actions/runs/"
    run_a = {"id": 111, "html_url": f"{base}111", "run_number": 100}
    run_b = {"id": 222, "html_url": f"{base}222", "run_number": 101}
    line_a = tn.build_text("success", "title", run_a).splitlines()[1]
    line_b = tn.build_text("success", "title", run_b).splitlines()[1]

    for run, line in ((run_a, line_a), (run_b, line_b)):
        assert f'href="{run["html_url"]}"' in line
        # the URL carries this run's id ...
        assert _url_run_id(line) == str(run["id"])
        # ... and the token carries THIS run's number -- never the other one
        assert _printed_number(line) == str(run["run_number"])

    # explicit anti-mixing assertions
    assert _printed_number(line_a) == "100" and "runs/111" in line_a
    assert _printed_number(line_b) == "101" and "runs/222" in line_b
    assert _printed_number(line_a) != _printed_number(line_b)


def test_line_two_omits_token_when_number_unavailable():
    lines = tn.build_text(
        "success", "plain subject", {"id": 7, "html_url": "https://x.example/runs/7"}
    ).splitlines()
    assert lines[1] == '<a href="https://x.example/runs/7">plain subject</a>'
    # nothing at all is appended -- a wrong number is worse than none
    assert "(#" not in lines[1]


# ------------------------------------------------------- PR block (round 4)


def test_pr_block_sits_between_title_and_env_line():
    lines = tn.build_text(
        "success",
        "ci: thing",
        RUN,
        env_label="DEV",
        env_url=NEUTRAL_DEV_URL,
        prs=[101, 107],
    ).splitlines()
    assert lines[0] == "\u2705 success"
    assert lines[1].startswith("<a href=")
    assert lines[2] == "", "the title line is still followed by one empty line"
    assert lines[3] == "PR #101"
    assert lines[4] == "PR #107"
    assert lines[5] == "", "a second empty line separates block from env line"
    assert lines[6] == f"DEV: {NEUTRAL_DEV_URL}"
    assert len(lines) == 7


def test_pr_block_is_deduped_and_sorted_ascending():
    lines = _text("success", prs=[107, 7, 107, 102]).splitlines()
    assert [line for line in lines if line.startswith("PR #")] == [
        "PR #7",
        "PR #102",
        "PR #107",
    ]


def test_pr_line_format_is_hash_decimal_no_link_no_punctuation():
    for number in (1, 105, 12345):
        lines = tn.build_text(
            "success", "t", RUN, env_url=NEUTRAL_DEV_URL, prs=[number]
        ).splitlines()
        line = lines[3]
        assert line == f"PR #{number}"
        assert re.fullmatch(r"PR #[0-9]+", line)
        assert "<a" not in line and "http" not in line
        assert not re.search(r"[.,;:]$", line)


def test_no_prs_omits_the_block_and_its_empty_line():
    # Round-4 rule: with no PRs the message is exactly line2, empty, env.
    for prs in ([], None):
        lines = tn.build_text(
            "success", "t", RUN, env_label="DEV", env_url=NEUTRAL_DEV_URL, prs=prs
        ).splitlines()
        assert len(lines) == 4, prs
        assert lines[2] == ""
        assert lines[3] == f"DEV: {NEUTRAL_DEV_URL}"
        assert not any(line.startswith("PR #") for line in lines)


def test_context_line_follows_the_env_line_with_a_pr_block():
    lines = tn.build_text(
        "success",
        "t",
        RUN,
        env_label="DEV",
        env_url=NEUTRAL_DEV_URL,
        context="PROD : https://example.com",
        prs=[3],
    ).splitlines()
    assert lines[3] == "PR #3"
    assert lines[4] == ""
    assert lines[5] == f"DEV: {NEUTRAL_DEV_URL}"
    assert lines[6] == "PROD : https://example.com"


# -------------------------------------------------- environment label (env line)


def test_url_line_carries_dev_label_with_dev_url():
    # Owner's mock shape (pool value, never real infra):
    # "DEV: http://192.168.0.77:7566" -- label, colon, address. The old
    # literal "URL" label is gone entirely.
    lines = _text("success", env_label="DEV", env_url=NEUTRAL_DEV_URL).splitlines()
    assert lines[3] == f"DEV: {NEUTRAL_DEV_URL}"
    assert not lines[3].startswith("URL:")


def test_url_line_falls_back_to_run_url_when_dev_secret_empty():
    for missing in ("", "   "):
        lines = _text("success", env_label="DEV", env_url=missing).splitlines()
        assert lines[3] == f"DEV: {NEUTRAL_RUN_URL}"


def test_url_line_defaults_to_dev_label_when_label_missing():
    # A missing label must never fall back to the old "URL" placeholder.
    lines = tn.build_text("success", "t", RUN, env_url=NEUTRAL_DEV_URL).splitlines()
    assert lines[3] == f"DEV: {NEUTRAL_DEV_URL}"


def test_prod_label_requires_release_ref_and_prod_secret():
    release_ref = "refs/tags/v0.6.0"
    branch_ref = "refs/heads/main"

    # both conditions -> PROD (the only way to get it)
    label, url = tn.resolve_environment(release_ref, NEUTRAL_DEV_URL, NEUTRAL_PROD_URL)
    assert (label, url) == ("PROD", NEUTRAL_PROD_URL)

    # release build but no prod secret -> DEV with the dev URL
    assert tn.resolve_environment(release_ref, NEUTRAL_DEV_URL, "") == (
        "DEV",
        NEUTRAL_DEV_URL,
    )

    # prod secret present but not a release build -> still DEV
    assert tn.resolve_environment(branch_ref, NEUTRAL_DEV_URL, NEUTRAL_PROD_URL) == (
        "DEV",
        NEUTRAL_DEV_URL,
    )

    # neither -> DEV
    assert tn.resolve_environment(branch_ref, NEUTRAL_DEV_URL, "") == (
        "DEV",
        NEUTRAL_DEV_URL,
    )


def test_prod_is_impossible_without_the_prod_secret():
    # There is no v0.6.0 release and TELEGRAM_PROD_URL was deleted: with an
    # empty prod secret NO ref can ever select PROD.
    refs = [
        "refs/tags/v0.6.0",
        "v0.6.0",
        "refs/tags/v1.0.0",
        "refs/heads/main",
        "refs/heads/fix/ci-notify-env-line",
        "refs/pull/105/merge",
        "",
    ]
    for ref in refs:
        label, url = tn.resolve_environment(ref, NEUTRAL_DEV_URL, "")
        assert label == "DEV", ref
        assert url == NEUTRAL_DEV_URL, ref
        built = tn.build_text("success", "t", RUN, env_label=label, env_url=url)
        assert built.splitlines()[3].startswith("DEV: "), ref


def test_release_ref_detection_is_version_tags_only():
    # Re-contracted for #251: only the fully-qualified refs/tags/v… form is
    # a release ref. Bare names ("v0.6.0", "v1.0.0-rc1") were accepted before
    # and are indistinguishable from branch names (see the regression test).
    release = ["refs/tags/v0.6.0", "refs/tags/v1", "refs/tags/v1.0.0-rc1"]
    not_release = [
        "refs/heads/main",
        "refs/tags/0.6.0",
        "refs/tags/rc1",
        "refs/tags/v",
        "refs/tags/versioning",
        "refs/heads/v2-experiment",
        "v0.6.0",
        "v1.0.0-rc1",
        "v0-fix",
        "v2-experiment",
        "",
    ]
    for ref in release:
        assert tn.is_release_ref(ref), ref
    for ref in not_release:
        assert not tn.is_release_ref(ref), ref


def test_branch_named_like_a_version_tag_never_selects_prod():
    # Regression (#251): is_release_ref("v0-fix") returned True -- a branch
    # named v<digit>... passed the PROD gate. BUILD_REF carries head_branch,
    # a BARE name for ordinary runs, so a bare name must never be trusted:
    # it cannot prove it came from a tag.
    label, url = tn.resolve_environment("v0-fix", NEUTRAL_DEV_URL, NEUTRAL_PROD_URL)
    assert (label, url) == ("DEV", NEUTRAL_DEV_URL)
    assert not tn.is_release_ref("v0-fix")
    # the qualified tag ref form is the only way to PROD
    assert tn.resolve_environment("refs/tags/v0.6.0", NEUTRAL_DEV_URL, NEUTRAL_PROD_URL) == (
        "PROD",
        NEUTRAL_PROD_URL,
    )


def test_dev_secret_empty_falls_back_to_run_url_through_resolve():
    label, url = tn.resolve_environment("refs/heads/main", "", "", NEUTRAL_RUN_URL)
    assert (label, url) == ("DEV", NEUTRAL_RUN_URL)


def test_context_line_is_appended_after_the_url_line():
    assert len(_text("success").splitlines()) == 4
    lines = _text("success", context="PROD : https://example.com").splitlines()
    assert len(lines) == 5
    assert lines[3].startswith("DEV: ")
    assert lines[4] == "PROD : https://example.com"


def test_every_conclusion_builds_a_message_without_crashing():
    for conclusion in ALL_CONCLUSIONS:
        lines = _text(conclusion).splitlines()
        assert len(lines) == 4
        assert lines[0] == f"{tn.STATUS_MAP[conclusion]} {conclusion}"
        assert lines[2] == ""
        assert lines[3].startswith("DEV: ")


def test_empty_and_none_conclusion_are_handled():
    lines = tn.build_text(None, "t", RUN, env_url="").splitlines()
    assert len(lines) == 4
    assert lines[0] == f"{tn.UNKNOWN_GLYPH} unknown"


# ----------------------------------------------------------------- escaping


def test_user_controlled_text_is_html_escaped():
    nasty = 'CI "fix" <script>alert(1)</script> & burn'
    text = _text("failure", title=nasty)
    line2 = text.splitlines()[1]
    assert "<script>" not in line2
    assert "&lt;script&gt;" in line2
    assert "&amp;" in line2
    assert text.splitlines()[0] == "\u274c failure"


def test_url_line_is_escaped_for_html_parse_mode():
    run = {
        "id": 1,
        "html_url": "https://github.com/example-org/example-repo/actions/runs/1?a=1&b=2",
        "run_number": 5,
    }
    lines = _text("success", run=run, env_url="").splitlines()
    assert "a=1&amp;b=2" in lines[3]
    assert lines[3].startswith("DEV: ")
    href = '<a href="https://github.com/example-org/example-repo/actions/runs/1?a=1&amp;b=2">'
    assert href in lines[1]


def test_preview_redacts_the_environment_urls():
    assert tn.redact(NEUTRAL_DEV_URL, NEUTRAL_DEV_URL) == tn.REDACTED
    assert tn.redact("keep this", NEUTRAL_DEV_URL) == "keep this"
    assert tn.redact("x", "") == "x"
    # both secret values are masked in one pass
    both = f"DEV: {NEUTRAL_DEV_URL} / PROD: {NEUTRAL_PROD_URL}"
    masked = tn.redact(both, NEUTRAL_DEV_URL, NEUTRAL_PROD_URL)
    assert NEUTRAL_DEV_URL not in masked
    assert NEUTRAL_PROD_URL not in masked
    assert masked.count(tn.REDACTED) == 2


# --------------------------------------------------- log masking guarantee


def test_printed_output_masks_env_url_while_payload_carries_it(monkeypatch, capsys):
    """The whole security contract of the environment URL, in one test.

    The dev address is a private LAN value: it may exist only in the repo
    secret and in the Telegram message text sent to the private chat. Run
    ``main()`` with a fake ``send`` that captures the outgoing payload and
    assert (a) the payload text CARRIES ``DEV: <env URL>`` and (b) stdout --
    what CI logs show -- does NOT contain the address, only the mask.
    """
    env_url = NEUTRAL_DEV_URL
    sent: list[dict] = []

    def fake_send(payload: dict, token: str) -> dict:
        sent.append(payload)
        return {"result": {"message_id": 42}}

    monkeypatch.setattr(tn, "send", fake_send)
    for name in ("GITHUB_TOKEN", "DRY_RUN", "TELEGRAM_PROD_URL", "DISPATCH_CONTEXT", "TITLE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "000000:fake-token-for-tests")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    monkeypatch.setenv("TELEGRAM_THREAD_ID", "111")
    monkeypatch.setenv("TELEGRAM_DEV_URL", env_url)
    monkeypatch.setenv("BUILD_REF", "refs/heads/main")
    monkeypatch.setenv("RUN_ID", "1234567890")
    monkeypatch.setenv("RUN_URL", NEUTRAL_RUN_URL)
    monkeypatch.setenv("RUN_NUMBER", "100")
    monkeypatch.setenv("DISPATCH_CONCLUSION", "success")
    monkeypatch.setenv("TITLE", "masking smoke test (#101)")

    assert tn.main([]) == 0
    out = capsys.readouterr().out

    # (a) the Telegram payload carries the labelled environment URL
    assert len(sent) == 1
    payload_text = sent[0]["text"]
    assert f"DEV: {env_url}" in payload_text

    # (b) nothing printed to stdout / CI logs shows the address
    assert env_url not in out
    assert tn.REDACTED in out
    assert f"DEV: {tn.REDACTED}" in out


# ------------------------------- redaction of HTML-escaped URL forms (#253)


def test_redact_masks_the_html_escaped_form_of_the_url():
    secret = "http://192.168.0.77:7566/?a=1&b=2"
    escaped = tn.escape_html(secret)
    assert escaped != secret, "the fixture must exercise the escaping path"
    # the message text is HTML-escaped, so the preview shows &amp;-forms --
    # redact() must mask those too, not only the raw value
    assert tn.redact(f"DEV: {escaped}", secret) == f"DEV: {tn.REDACTED}"
    assert tn.redact(f"DEV: {secret}", secret) == f"DEV: {tn.REDACTED}"


def test_printed_output_masks_the_escaped_env_url_form(monkeypatch, capsys):
    """End-to-end #253: neither the raw nor the escaped address in CI logs."""
    env_url = "http://192.168.0.77:7566/?a=1&b=2"
    sent: list[dict] = []

    def fake_send(payload: dict, token: str) -> dict:
        sent.append(payload)
        return {"result": {"message_id": 43}}

    monkeypatch.setattr(tn, "send", fake_send)
    for name in ("GITHUB_TOKEN", "DRY_RUN", "TELEGRAM_PROD_URL", "DISPATCH_CONTEXT", "TITLE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "000000:fake-token-for-tests")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    monkeypatch.setenv("TELEGRAM_THREAD_ID", "111")
    monkeypatch.setenv("TELEGRAM_DEV_URL", env_url)
    monkeypatch.setenv("BUILD_REF", "refs/heads/main")
    monkeypatch.setenv("RUN_ID", "1234567890")
    monkeypatch.setenv("RUN_URL", NEUTRAL_RUN_URL)
    monkeypatch.setenv("RUN_NUMBER", "100")
    monkeypatch.setenv("DISPATCH_CONCLUSION", "success")
    monkeypatch.setenv("TITLE", "escaped-url masking test")

    assert tn.main([]) == 0
    out = capsys.readouterr().out

    # the delivered payload carries the address (HTML-escaped as sent) ...
    assert tn.escape_html(env_url) in sent[0]["text"]
    # ... while stdout / CI logs show neither form of it
    assert env_url not in out
    assert tn.escape_html(env_url) not in out
    assert tn.REDACTED in out


# ------------------------------------------- 4096-char delivery cap (#253)


def test_fit_escaped_cuts_raw_text_and_never_splits_html_entities():
    raw = "a&b" * 200  # every triple escapes to 7 chars ("a&amp;b")
    fitted = tn.fit_escaped(raw, 50)
    assert raw.startswith(fitted[:-1]), "cut the RAW text, keep its prefix"
    assert fitted.endswith("\u2026"), "every cut is honestly marked"
    assert len(tn.escape_html(fitted)) <= 50  # the budget counts escaped chars
    # a raw-text cut can never leave a half-written entity behind
    escaped = tn.escape_html(fitted)
    assert escaped.count("&") == escaped.count(";")


def test_message_is_capped_at_the_telegram_limit_for_a_long_commit_line():
    text = _text("success", title="x" * 10000)
    assert len(text) <= 4096, "Telegram rejects longer messages -- the job must not"
    lines = text.splitlines()
    assert lines[0] == "\u2705 success"
    assert lines[1].startswith(f'<a href="{NEUTRAL_RUN_URL}">x')
    assert lines[1].endswith("\u2026</a> (#100)")  # marked cut, closed anchor
    assert lines[2] == ""
    assert lines[3] == f"DEV: {NEUTRAL_DEV_URL}"


def test_message_is_capped_at_the_telegram_limit_for_a_long_context_line():
    text = _text("success", title="t", context="y" * 10000)
    assert len(text) <= 4096
    lines = text.splitlines()
    # the context line yields first: the title keeps its full wording
    assert lines[1] == f'<a href="{NEUTRAL_RUN_URL}">t</a> (#100)'
    assert lines[3] == f"DEV: {NEUTRAL_DEV_URL}"
    assert lines[4].startswith("y")
    assert lines[4].endswith("\u2026")


def test_a_message_that_fits_the_limit_is_never_cut():
    base = _text("success", title="")
    room = 4096 - len(base)  # one escaped char per "x" inside the link
    text = _text("success", title="x" * room)
    assert len(text) == 4096
    assert "\u2026" not in text
    assert f">{'x' * room}</a>" in text


# ----------------------------------------------------------- commit metadata


def test_context_from_commit_trailer():
    message = "fix: thing\n\nRefs #1\nCI-Context: PROD : https://example.com\n"
    assert tn.context_from_commit(message) == "PROD : https://example.com"
    assert tn.context_from_commit("fix: thing\n") == ""
    assert tn.context_from_commit(None) == ""


def test_resolve_context_prefers_explicit_input():
    # Re-contracted for #248: the explicit dispatch input wins ALWAYS (it
    # needs write access to run), but the commit trailer is honoured only
    # when the caller reports a trusted source -- see the trust-gate section.
    assert tn.resolve_context("from input", "CI-Context: from trailer", True) == "from input"
    assert tn.resolve_context("from input", "CI-Context: from trailer", False) == "from input"
    assert tn.resolve_context("", "CI-Context: from trailer", True) == "from trailer"
    assert tn.resolve_context("", "CI-Context: from trailer", False) == ""
    assert tn.resolve_context("  ", "no trailer", True) == ""


def test_build_payload_targets_thread_without_token():
    payload = tn.build_payload("-1001234567890", "111", "text")
    assert payload["chat_id"] == "-1001234567890"
    assert payload["message_thread_id"] == 111
    assert payload["parse_mode"] == "HTML"
    # token never belongs in the payload body
    assert all("token" not in str(v).lower() for v in payload.values())


def test_build_payload_without_thread():
    payload = tn.build_payload("-1001234567890", "", "text")
    assert "message_thread_id" not in payload


def test_first_line_picks_commit_subject():
    subject = "Merge pull request #86 from example/branch"
    assert tn.first_line(f"{subject}\n\nbody") == subject
    assert tn.first_line("\n\n body ") == "body"
    assert tn.first_line(None) == ""


def test_run_source_from_env_never_mixes_runs():
    # Both fields are taken from ONE event payload (workflow_run) or ONE
    # dispatch run -- never url from one and number from another.
    env = {
        "RUN_URL": "https://github.com/example-org/example-repo/actions/runs/111",
        "RUN_NUMBER": "100",
        "RUN_ID": "111",
    }
    source = tn.run_source_from_env(env, "example-org/example-repo")
    assert source == {
        "html_url": env["RUN_URL"],
        "run_number": env["RUN_NUMBER"],
        "id": env["RUN_ID"],
    }
    line = tn.build_text("success", "t", source).splitlines()[1]
    assert _url_run_id(line) == "111" and _printed_number(line) == "100"

    # dispatch fallback: no RUN_URL -> the URL is built from THIS run's id and
    # the number is this run's own number
    dispatch = tn.run_source_from_env(
        {"RUN_NUMBER": "101", "RUN_ID": "222"}, "example-org/example-repo"
    )
    assert dispatch["html_url"].endswith("/runs/222")
    line = tn.build_text("success", "t", dispatch).splitlines()[1]
    assert _url_run_id(line) == "222" and _printed_number(line) == "101"


# ------------------------------------------------- PR list source (round 4)


class _FakeResponse:
    """Minimal urllib response stand-in returning canned JSON."""

    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_commit_sha_source_is_payload_commits_else_head_sha():
    # workflow_run payload commits when present (deduped, order kept) ...
    payload = {"commits": [{"sha": "aaa"}, {"sha": "bbb"}, {"sha": "aaa"}]}
    assert tn.collect_commit_shas(payload, {}) == ["aaa", "bbb"]
    # ... else the run's head_sha commit (run object first, env fallback)
    assert tn.collect_commit_shas({"head_sha": "ccc"}, {"HEAD_SHA": "wrong"}) == ["ccc"]
    assert tn.collect_commit_shas({}, {"HEAD_SHA": "ddd"}) == ["ddd"]
    assert tn.collect_commit_shas({}, {}) == []


def test_fetch_pr_numbers_calls_commits_pulls_per_commit(monkeypatch):
    answers = {
        "aaa": [{"number": 105}, {"number": 102}],
        "bbb": [{"number": 102}, {"number": 7}],
    }
    requests: list = []

    def fake_urlopen(request, timeout=None):
        requests.append(request)
        sha = request.full_url.split("/commits/")[1].split("/")[0]
        return _FakeResponse(answers[sha])

    monkeypatch.setattr(tn.urllib.request, "urlopen", fake_urlopen)
    numbers = tn.fetch_pr_numbers("example-org/example-repo", ["aaa", "bbb"], "fake-token")
    # deduped across commits, sorted ascending
    assert numbers == [7, 102, 105]
    # one GET per commit at /repos/{repo}/commits/{sha}/pulls
    assert sorted(r.full_url for r in requests) == [
        "https://api.github.com/repos/example-org/example-repo/commits/aaa/pulls",
        "https://api.github.com/repos/example-org/example-repo/commits/bbb/pulls",
    ]
    for request in requests:
        headers = {
            key.lower(): value
            for key, value in {
                **request.headers,
                **getattr(request, "unredirected_hdrs", {}),
            }.items()
        }
        assert headers["accept"] == "application/vnd.github+json"
        assert headers["authorization"].startswith("Bearer ")


def test_fetch_pr_numbers_degrades_to_empty_when_the_api_fails(monkeypatch):
    def boom(request, timeout=None):
        raise tn.urllib.error.HTTPError(request.full_url, 404, "Not Found", None, None)

    monkeypatch.setattr(tn.urllib.request, "urlopen", boom)
    # a failed lookup must never crash a notification: no PR block instead
    assert tn.fetch_pr_numbers("example-org/example-repo", ["aaa"], "fake-token") == []


def test_main_builds_the_pr_block_from_the_api(monkeypatch, capsys):
    """Round-4 wiring: main() feeds deduped/sorted PR numbers into the message."""
    sent: list[dict] = []

    def fake_send(payload: dict, token: str) -> dict:
        sent.append(payload)
        return {"result": {"message_id": 77}}

    def fake_fetch_pr_numbers(repo, shas, token):
        assert repo == "example-org/example-repo"
        assert shas == ["abc123"]  # no payload commits -> head_sha
        return [107, 3, 107]

    monkeypatch.setattr(tn, "send", fake_send)
    monkeypatch.setattr(tn, "fetch_pr_numbers", fake_fetch_pr_numbers)
    monkeypatch.setattr(tn, "fetch_run", lambda repo, run_id, token: {})
    for name in (
        "DRY_RUN",
        "TELEGRAM_PROD_URL",
        "DISPATCH_CONTEXT",
        "TITLE",
        "HEAD_MESSAGE",
        "DISPLAY_TITLE",
        "GITHUB_REF",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "000000:fake-token-for-tests")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    monkeypatch.setenv("TELEGRAM_THREAD_ID", "111")
    monkeypatch.setenv("TELEGRAM_DEV_URL", NEUTRAL_DEV_URL)
    monkeypatch.setenv("GITHUB_REPOSITORY", "example-org/example-repo")
    monkeypatch.setenv("BUILD_REF", "refs/heads/main")
    monkeypatch.setenv("RUN_ID", "1234567890")
    monkeypatch.setenv("RUN_URL", NEUTRAL_RUN_URL)
    monkeypatch.setenv("RUN_NUMBER", "100")
    monkeypatch.setenv("DISPATCH_CONCLUSION", "success")
    monkeypatch.setenv("HEAD_SHA", "abc123")

    assert tn.main([]) == 0
    lines = sent[0]["text"].splitlines()
    assert lines[3] == "PR #3"
    assert lines[4] == "PR #107"
    assert lines[5] == ""
    assert lines[6] == f"DEV: {NEUTRAL_DEV_URL}"
    # CI logs still never show the environment address
    out = capsys.readouterr().out
    assert NEUTRAL_DEV_URL not in out
    assert tn.REDACTED in out


# --------------------------------------------- commit trailer trust gate (#248)
#
# The CI-Context trailer is free text inside the head commit message, so ANY
# pull-request author -- forks included -- controls it; posted under the
# bot's name (Telegram auto-links URLs) it is a spoofing vector. It is
# therefore honoured ONLY for push events onto protected branches, where the
# commit message passed server-side review (CONTRIBUTING: direct pushes are
# rejected, every change lands via a PR merged by the owner). Every other
# source drops the trailer; the explicit workflow_dispatch input stays
# trusted because running a dispatch already needs write access.


def test_branch_name_parses_refs_and_bare_names():
    assert tn.branch_name("refs/heads/main") == "main"
    assert tn.branch_name("main") == "main"
    assert tn.branch_name("refs/heads/fix/topic") == "fix/topic"
    # tags and other refs are not branches -- no branch, no gate pass
    assert tn.branch_name("refs/tags/v0.6.0") == ""
    assert tn.branch_name("refs/pull/5/merge") == ""
    assert tn.branch_name("") == ""
    assert tn.branch_name(None) == ""


def test_commit_trailer_allowed_only_for_push_onto_a_protected_branch(monkeypatch):
    calls: list[tuple[str, str, str]] = []

    def fake_protected(repo, branch, token):
        calls.append((repo, branch, token))
        return branch == "main"

    monkeypatch.setattr(tn, "fetch_branch_protected", fake_protected, raising=False)

    assert tn.commit_trailer_allowed("push", "refs/heads/main", "org/repo", "tok")
    assert tn.commit_trailer_allowed("push", "main", "org/repo", "tok")
    # the attack: a pull-request run (forks included) never qualifies ...
    assert not tn.commit_trailer_allowed("pull_request", "refs/heads/main", "org/repo", "tok")
    # ... and neither does a push onto an unprotected branch, a tag ref or a
    # missing/unknown event (fail closed)
    assert not tn.commit_trailer_allowed("push", "refs/heads/topic", "org/repo", "tok")
    assert not tn.commit_trailer_allowed("push", "refs/tags/v0.6.0", "org/repo", "tok")
    assert not tn.commit_trailer_allowed("", "refs/heads/main", "org/repo", "tok")
    assert not tn.commit_trailer_allowed("workflow_dispatch", "refs/heads/main", "org/repo", "tok")
    # the protection lookup runs ONLY for push events onto a real branch
    assert [branch for _, branch, _ in calls] == ["main", "main", "topic"]


def test_fetch_branch_protected_reads_the_branch_object_and_fails_closed(monkeypatch):
    answers = {
        "main": {"protected": True},
        "topic": {"protected": False},
    }
    requests: list = []

    def fake_urlopen(request, timeout=None):
        requests.append(request)
        branch = request.full_url.rsplit("/", 1)[-1]
        return _FakeResponse(answers.get(branch, []))

    monkeypatch.setattr(tn.urllib.request, "urlopen", fake_urlopen)
    assert tn.fetch_branch_protected("org/repo", "main", "fake-token") is True
    assert tn.fetch_branch_protected("org/repo", "topic", "fake-token") is False
    # unknown branch (the API answers []) fails closed ...
    assert tn.fetch_branch_protected("org/repo", "gone", "fake-token") is False
    # ... as does every missing input
    assert tn.fetch_branch_protected("org/repo", "main", "") is False
    assert tn.fetch_branch_protected("", "main", "fake-token") is False
    assert tn.fetch_branch_protected("org/repo", "", "fake-token") is False
    # slashed branch names are URL-encoded in the lookup path
    assert tn.fetch_branch_protected("org/repo", "fix/topic", "fake-token") is False
    assert [r.full_url for r in requests] == [
        "https://api.github.com/repos/org/repo/branches/main",
        "https://api.github.com/repos/org/repo/branches/topic",
        "https://api.github.com/repos/org/repo/branches/gone",
        "https://api.github.com/repos/org/repo/branches/fix%2Ftopic",
    ]


def _wire_main(monkeypatch, sent: list[dict], **env: str) -> None:
    """Common ``main()`` wiring: fake send, recorded payload, clean env.

    The head commit message always carries the attacker-shaped trailer so the
    trust gate is what decides whether it reaches the message.
    """

    def fake_send(payload: dict, token: str) -> dict:
        sent.append(payload)
        return {"result": {"message_id": 77}}

    monkeypatch.setattr(tn, "send", fake_send)
    monkeypatch.setattr(tn, "fetch_run", lambda repo, run_id, token: {})
    monkeypatch.setattr(tn, "fetch_pr_numbers", lambda repo, shas, token: [])
    for name in (
        "DRY_RUN",
        "TELEGRAM_PROD_URL",
        "DISPATCH_CONTEXT",
        "TITLE",
        "HEAD_MESSAGE",
        "DISPLAY_TITLE",
        "GITHUB_REF",
        "BUILD_EVENT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "000000:fake-token-for-tests")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1001234567890")
    monkeypatch.setenv("TELEGRAM_THREAD_ID", "111")
    monkeypatch.setenv("TELEGRAM_DEV_URL", NEUTRAL_DEV_URL)
    monkeypatch.setenv("GITHUB_REPOSITORY", "example-org/example-repo")
    monkeypatch.setenv("BUILD_REF", "refs/heads/main")
    monkeypatch.setenv("RUN_ID", "1234567890")
    monkeypatch.setenv("RUN_URL", NEUTRAL_RUN_URL)
    monkeypatch.setenv("RUN_NUMBER", "100")
    monkeypatch.setenv("DISPATCH_CONCLUSION", "success")
    monkeypatch.setenv("HEAD_MESSAGE", "fix: thing\n\nCI-Context: https://spam.example/advert\n")
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def test_main_drops_the_commit_trailer_for_pull_request_runs(monkeypatch):
    # The #248 repro: a PR author's commit message carries a CI-Context
    # trailer; the run is a pull_request run, so the trailer must NOT become
    # a free-text line under the bot's name.
    sent: list[dict] = []
    _wire_main(monkeypatch, sent, BUILD_EVENT="pull_request")
    assert tn.main([]) == 0
    lines = sent[0]["text"].splitlines()
    assert len(lines) == 4, lines
    assert lines[3].startswith("DEV: ")
    assert "spam.example" not in sent[0]["text"]


def test_main_honours_the_commit_trailer_on_a_push_to_a_protected_branch(monkeypatch):
    sent: list[dict] = []
    gate: list[tuple[str, str, str]] = []

    def fake_protected(repo, branch, token):
        gate.append((repo, branch, token))
        return True

    monkeypatch.setattr(tn, "fetch_branch_protected", fake_protected, raising=False)
    _wire_main(monkeypatch, sent, BUILD_EVENT="push", BUILD_REF="refs/heads/main")
    assert tn.main([]) == 0
    lines = sent[0]["text"].splitlines()
    assert len(lines) == 5, lines
    assert lines[3].startswith("DEV: ")
    assert lines[4] == "https://spam.example/advert"
    # the trust decision is wired through the branch-protection lookup
    assert gate == [("example-org/example-repo", "main", "fake-token")]


def test_main_drops_the_commit_trailer_on_a_push_to_an_unprotected_branch(monkeypatch):
    sent: list[dict] = []

    def fake_protected(repo, branch, token):
        return False

    monkeypatch.setattr(tn, "fetch_branch_protected", fake_protected, raising=False)
    _wire_main(monkeypatch, sent, BUILD_EVENT="push", BUILD_REF="refs/heads/feature")
    assert tn.main([]) == 0
    lines = sent[0]["text"].splitlines()
    assert len(lines) == 4, lines
    assert "spam.example" not in sent[0]["text"]


def test_main_keeps_the_explicit_context_input_for_dispatch(monkeypatch):
    # Behaviour pin (green before and after the fix): the workflow_dispatch
    # `context` input is maintainer-controlled and keeps working unchanged.
    sent: list[dict] = []
    _wire_main(
        monkeypatch,
        sent,
        BUILD_EVENT="workflow_dispatch",
        DISPATCH_CONTEXT="from input",
    )
    assert tn.main([]) == 0
    lines = sent[0]["text"].splitlines()
    assert len(lines) == 5, lines
    assert lines[4] == "from input"


# ------------------------------------------------ bounded send retries (#389)
#
# The CI alert used ONE send attempt: while the same bot is rate limited (the
# board watcher floods it), a merge-result alert answered with HTTP 429 was
# lost with a red notify run. The send now goes through the shared bounded
# helper (scripts/telegram_send.py): 429 waits the server's retry_after,
# capped, a few attempts, then a loud non-zero exit.

_WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "telegram-notify.yml"
_BOT_TOKEN = "000000:" + "fake-token-for-tests"
_OK_BODY = json.dumps({"ok": True, "result": {"message_id": 77}}).encode("utf-8")
_SECRET_TITLE = "fix: Hermione repairs the Polyjuice retry"


def _rate_limited(retry_after):
    payload = {
        "ok": False,
        "error_code": 429,
        "description": f"Too Many Requests: retry after {retry_after}",
        "parameters": {"retry_after": retry_after},
    }
    return urllib.error.HTTPError(
        "https://api.telegram.org/bot<masked>/sendMessage",
        429,
        "Too Many Requests",
        Message(),
        io.BytesIO(json.dumps(payload).encode("utf-8")),
    )


class _Telegram:
    """Fake urlopen for sendMessage: results in call order, texts recorded."""

    def __init__(self, *results):
        self.queue = list(results)
        self.texts: list[str] = []

    def __call__(self, request, timeout=None):
        self.texts.append(json.loads(request.data)["text"])
        item = self.queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return io.BytesIO(item)


def _wire_network(monkeypatch, telegram, waits):
    """The REAL send path against a fake Telegram; sleeps recorded, not slept."""
    monkeypatch.setattr(urllib.request, "urlopen", telegram)
    monkeypatch.setattr(time, "sleep", waits.append)


def _wire_real_send(monkeypatch, telegram, waits):
    real_send = tn.send
    _wire_main(monkeypatch, [], BUILD_EVENT="workflow_dispatch", TITLE=_SECRET_TITLE)
    monkeypatch.setattr(tn, "send", real_send)  # _wire_main stubbed it out
    _wire_network(monkeypatch, telegram, waits)


def test_main_retries_a_rate_limited_alert_and_delivers_it_once(monkeypatch, capsys):
    telegram = _Telegram(_rate_limited(35), _OK_BODY)
    waits: list[float] = []
    _wire_real_send(monkeypatch, telegram, waits)
    assert tn.main([]) == 0
    assert waits == [35.0]  # the server's retry_after, exactly
    assert len(telegram.texts) == 2  # two attempts ...
    assert len(set(telegram.texts)) == 1  # ... of ONE message
    out = capsys.readouterr().out
    assert "message_id=77" in out
    assert "attempt 1/3 failed: HTTP 429; retrying in 35s" in out


def test_main_persistent_rate_limit_exits_non_zero_with_a_clear_line(monkeypatch, capsys):
    telegram = _Telegram(*[_rate_limited(600) for _ in range(3)])
    waits: list[float] = []
    _wire_real_send(monkeypatch, telegram, waits)
    try:
        tn.main([])
    except SystemExit as exc:
        failure = str(exc.code)
        assert exc.code not in (0, None)  # a string code = exit status 1
    else:
        raise AssertionError("a lost alert must fail the notify run loudly")
    assert len(telegram.texts) == 3
    # bounded: every wait capped, so the job cannot hang on one flood wait
    assert waits == [120.0, 120.0]
    assert "sendMessage failed: HTTP 429" in failure
    assert "Too Many Requests" in failure
    captured = capsys.readouterr()
    send_lines = [line for line in captured.out.splitlines() if "sendMessage" in line]
    assert len(send_lines) == 2  # one line per retried attempt
    for line in [failure, *send_lines]:
        assert _BOT_TOKEN not in line
        assert _SECRET_TITLE not in line  # never the message body
    assert _BOT_TOKEN not in captured.out + captured.err


def test_send_retries_a_read_timeout_too(monkeypatch):
    telegram = _Telegram(TimeoutError("The read operation timed out"), _OK_BODY)
    waits: list[float] = []
    _wire_network(monkeypatch, telegram, waits)
    body = tn.send({"text": "hi"}, _BOT_TOKEN)
    assert body["result"]["message_id"] == 77
    assert len(telegram.texts) == 2


def test_send_permanent_error_is_not_retried(monkeypatch):
    bad = urllib.error.HTTPError(
        "https://api.telegram.org/bot<masked>/sendMessage",
        400,
        "Bad Request",
        Message(),
        io.BytesIO(b'{"ok": false, "description": "chat not found"}'),
    )
    telegram = _Telegram(bad)
    waits: list[float] = []
    _wire_network(monkeypatch, telegram, waits)
    try:
        tn.send({"text": "hi"}, _BOT_TOKEN)
    except SystemExit as exc:
        assert "HTTP 400" in str(exc.code)
    else:
        raise AssertionError("a permanent failure must exit")
    assert len(telegram.texts) == 1
    assert waits == []


def test_notify_workflow_checkout_ships_the_shared_send_helper():
    """The script imports scripts/telegram_send.py: the checkout must be whole."""
    assert (Path(__file__).resolve().parents[1] / "scripts" / "telegram_send.py").is_file()
    data = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    steps = data["jobs"]["notify"]["steps"]
    checkouts = [
        step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert len(checkouts) == 1
    options = checkouts[0].get("with", {})
    assert "sparse-checkout" not in options
    assert "path" not in options
    runs = [str(step.get("run", "")) for step in steps]
    assert any("python3 .github/scripts/telegram_notify.py" in run for run in runs)


# ------------------------- the board watcher's own failures are reported (#389)
#
# "Board watch" ticks every 15 minutes. Its failures used to be invisible
# (only CI / Publish to PyPI were reported), and a per-tick alert would flood
# the bot. So for that ONE workflow the alert is per TRANSITION: one message
# when it turns red, one when it turns green again, nothing in between. Every
# CI / Publish alert is untouched (still one per completed run).


def _watch_run(number, conclusion, status="completed"):
    return {"id": 9000 + number, "run_number": number, "status": status, "conclusion": conclusion}


def test_previous_decisive_conclusion_skips_newer_unfinished_and_indecisive_runs():
    runs = [
        _watch_run(13, None, status="in_progress"),
        _watch_run(12, "failure"),  # the current run itself
        _watch_run(11, "cancelled"),  # a replaced pending tick says nothing
        _watch_run(10, "skipped"),
        _watch_run(9, "success"),
        _watch_run(8, "failure"),
    ]
    assert tn.previous_decisive_conclusion(runs, 12) == "success"
    assert tn.previous_decisive_conclusion(runs, 9) == "failure"
    assert tn.previous_decisive_conclusion(runs, 8) is None
    assert tn.previous_decisive_conclusion([], 12) is None
    assert tn.previous_decisive_conclusion([{"run_number": "x"}, "junk", None], 12) is None


def test_watch_alert_kind_fires_on_transitions_only():
    kind = tn.watch_alert_kind
    # turning red: one alert
    assert kind("failure", "success") == "failed"
    assert kind("timed_out", "success") == "failed"
    assert kind("startup_failure", "success") == "failed"
    # staying red: nothing (the outage was already announced)
    assert kind("failure", "failure") is None
    assert kind("failure", "timed_out") is None
    # turning green again: one recovery message
    assert kind("success", "failure") == "recovered"
    # staying green: nothing -- this is the per-tick success that would flood
    assert kind("success", "success") is None
    # a cancelled / skipped tick carries no verdict
    assert kind("cancelled", "success") is None
    assert kind("skipped", "failure") is None


def test_watch_alert_kind_never_loses_a_failure_when_history_is_unknown():
    # No history or a failed lookup: a failure is still reported (a duplicate
    # is acceptable, a lost alert is not); an unverifiable recovery is not.
    assert tn.watch_alert_kind("failure", None) == "failed"
    assert tn.watch_alert_kind("success", None) is None


def test_watch_alert_text_names_the_workflow_and_links_the_run():
    run = {"html_url": NEUTRAL_RUN_URL, "run_number": "4321"}
    failed = tn.build_watch_text("failed", "failure", "Board watch", run)
    assert failed.splitlines() == [
        "\u274c failure",
        f'<a href="{NEUTRAL_RUN_URL}">Board watch</a> (#4321)',
        "",
        "The board watcher started failing: status-change alerts are delayed until it recovers.",
        "One alert per outage; the next message is the recovery.",
    ]
    recovered = tn.build_watch_text("recovered", "success", "Board watch", run)
    assert recovered.splitlines() == [
        "\u2705 success",
        f'<a href="{NEUTRAL_RUN_URL}">Board watch</a> (#4321)',
        "",
        "The board watcher recovered: status-change alerts are flowing again.",
    ]


def _wire_watch(monkeypatch, sent, conclusion, history, **env):
    lookups: list[str] = []

    def fake_github_json(path, token):
        lookups.append(path)
        return history

    _wire_main(monkeypatch, sent, BUILD_EVENT="schedule", **env)
    monkeypatch.setattr(tn, "github_json", fake_github_json)
    monkeypatch.delenv("DISPATCH_CONCLUSION", raising=False)
    monkeypatch.setenv("WORKFLOW_NAME", "Board watch")
    monkeypatch.setenv("WORKFLOW_ID", "5550001")
    monkeypatch.setenv("CONCLUSION", conclusion)
    monkeypatch.setenv("RUN_NUMBER", "12")
    return lookups


def _history(*conclusions):
    """Newest first, the current run (#12) on top -- the API's order."""
    numbers = range(12, 12 - len(conclusions), -1)
    return {"workflow_runs": [_watch_run(n, c) for n, c in zip(numbers, conclusions)]}


def test_main_alerts_once_when_the_board_watcher_turns_red(monkeypatch, capsys):
    sent: list[dict] = []
    lookups = _wire_watch(monkeypatch, sent, "failure", _history("failure", "success"))
    assert tn.main([]) == 0
    assert len(sent) == 1
    lines = sent[0]["text"].splitlines()
    assert lines[0] == "\u274c failure"
    assert ">Board watch</a> (#12)" in lines[1]
    assert "started failing" in lines[3]
    # never the head commit subject of the default branch, never a DEV line
    assert "fix: thing" not in sent[0]["text"]
    assert "DEV:" not in sent[0]["text"]
    assert sent[0]["message_thread_id"] == 111
    assert lookups == [
        "/repos/example-org/example-repo/actions/workflows/5550001/runs?status=completed&per_page=30"
    ]


def test_main_stays_silent_while_the_board_watcher_keeps_failing(monkeypatch, capsys):
    sent: list[dict] = []
    _wire_watch(monkeypatch, sent, "failure", _history("failure", "failure", "success"))
    assert tn.main([]) == 0
    assert sent == []
    assert "no alert" in capsys.readouterr().out


def test_main_stays_silent_on_every_green_board_watcher_tick(monkeypatch, capsys):
    sent: list[dict] = []
    _wire_watch(monkeypatch, sent, "success", _history("success", "success"))
    assert tn.main([]) == 0
    assert sent == []


def test_main_reports_the_board_watcher_recovery_once(monkeypatch):
    sent: list[dict] = []
    _wire_watch(monkeypatch, sent, "success", _history("success", "cancelled", "failure"))
    assert tn.main([]) == 0
    assert len(sent) == 1
    assert sent[0]["text"].splitlines()[0] == "\u2705 success"
    assert "recovered" in sent[0]["text"]


def test_main_still_reports_a_watcher_failure_when_the_history_lookup_fails(monkeypatch):
    sent: list[dict] = []
    _wire_watch(monkeypatch, sent, "failure", [])  # github_json degrades to []
    assert tn.main([]) == 0
    assert len(sent) == 1
    assert "started failing" in sent[0]["text"]


def test_ci_and_publish_runs_are_never_transition_filtered(monkeypatch):
    # Strictly additive: every CI / Publish run still gets its own alert,
    # success after success included, and never asks for the run history.
    for name in ("CI", "Publish to PyPI", ""):
        sent: list[dict] = []
        lookups = _wire_watch(monkeypatch, sent, "success", _history("success", "success"))
        monkeypatch.setenv("WORKFLOW_NAME", name)
        assert tn.main([]) == 0
        assert len(sent) == 1, name
        assert sent[0]["text"].splitlines()[0] == "\u2705 success"
        assert "DEV: " in sent[0]["text"]
        assert lookups == []


def test_notify_workflow_watches_the_board_watcher_and_passes_its_identity():
    data = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    triggers = data.get("on") or data[True]
    assert triggers["workflow_run"]["workflows"] == ["CI", "Publish to PyPI", "Board watch"]
    assert triggers["workflow_run"]["types"] == ["completed"]
    # the notifier itself must never be a source (notification loop)
    assert data["name"] not in triggers["workflow_run"]["workflows"]
    env = data["jobs"]["notify"]["steps"][-1]["env"]
    assert env["WORKFLOW_NAME"] == "${{ github.event.workflow_run.name }}"
    assert env["WORKFLOW_ID"] == "${{ github.event.workflow_run.workflow_id }}"
    # reading the run history needs nothing beyond what the job already had
    assert data["permissions"] == {"contents": "read", "actions": "read"}
    watcher = yaml.safe_load((_WORKFLOW.parent / "board-watch.yml").read_text(encoding="utf-8"))
    assert watcher["name"] in tn.TRANSITION_ONLY_WORKFLOWS


# --------------------------- a real tag run is a release build again (#389)
#
# is_release_ref accepts only refs/tags/v... (#251: a BRANCH named v1 must
# never be labelled PROD), but for a workflow_run the workflow can only pass
# head_branch -- the BARE tag name -- so a real release run was labelled DEV
# with the dev URL. The payload does not say whether head_branch was a tag,
# so the script asks the repository: the tag must exist, point at the run's
# head commit, and no branch of that name may exist.

_TAG_SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
_OTHER_SHA = "ffffffffffffffffffffffffffffffffffffffff"
_REPO = "example-org/example-repo"


def _refs(**paths):
    """Fake fetcher over ``{path suffix: (status, body)}``; unknown -> 404."""
    calls: list[str] = []

    def fetch(path):
        calls.append(path)
        prefix = f"/repos/{_REPO}/git/"
        assert path.startswith(prefix), path
        return paths.get(path[len(prefix) :].replace("/", "_").replace(".", "_"), (404, None))

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


def _tag_ref(name, sha, kind="commit"):
    return (200, {"ref": f"refs/tags/{name}", "object": {"type": kind, "sha": sha}})


def _label(ref, fetch, event="push", sha=_TAG_SHA):
    resolved = tn.resolve_release_ref(ref, sha, event, _REPO, fetch)
    return tn.resolve_environment(resolved, NEUTRAL_DEV_URL, NEUTRAL_PROD_URL)[0]


def test_tag_run_with_the_tag_at_the_head_commit_is_prod():
    fetch = _refs(ref_tags_v0_6_0=_tag_ref("v0.6.0", _TAG_SHA))
    assert tn.resolve_release_ref("v0.6.0", _TAG_SHA, "push", _REPO, fetch) == "refs/tags/v0.6.0"
    assert _label("v0.6.0", fetch) == "PROD"
    assert fetch.calls[:2] == [
        f"/repos/{_REPO}/git/ref/tags/v0.6.0",
        f"/repos/{_REPO}/git/ref/heads/v0.6.0",
    ]


def test_annotated_tag_is_peeled_to_its_commit():
    fetch = _refs(
        ref_tags_v0_6_0=_tag_ref("v0.6.0", "7a9c0000000000000000000000000000000000aa", "tag"),
        tags_7a9c0000000000000000000000000000000000aa=(
            200,
            {"object": {"type": "commit", "sha": _TAG_SHA}},
        ),
    )
    assert _label("v0.6.0", fetch) == "PROD"


def test_branch_named_like_a_version_is_dev(capsys):
    # #251 stays closed: a branch v1 with no tag v1 is never a release.
    fetch = _refs(ref_heads_v1=(200, {"ref": "refs/heads/v1"}))
    assert tn.resolve_release_ref("v1", _TAG_SHA, "push", _REPO, fetch) == "v1"
    assert _label("v1", fetch) == "DEV"


def test_tag_that_points_elsewhere_is_dev(capsys):
    fetch = _refs(ref_tags_v0_6_0=_tag_ref("v0.6.0", _OTHER_SHA))
    assert _label("v0.6.0", fetch) == "DEV"
    assert "labelling DEV" in capsys.readouterr().out


def test_tag_and_branch_of_the_same_name_is_dev(capsys):
    # Ambiguous: the run may have come from the branch. Never guess.
    fetch = _refs(
        ref_tags_v1=_tag_ref("v1", _TAG_SHA),
        ref_heads_v1=(200, {"ref": "refs/heads/v1"}),
    )
    assert _label("v1", fetch) == "DEV"
    assert "labelling DEV" in capsys.readouterr().out


def test_release_check_api_error_is_dev_with_a_log_line(capsys):
    for broken in ((500, None), (0, None), (403, None)):
        fetch = _refs(ref_tags_v0_6_0=broken)
        assert _label("v0.6.0", fetch) == "DEV"
        out = capsys.readouterr().out
        assert "::warning::" in out
        assert "labelling DEV" in out
    # the branch lookup failing is just as unverified
    fetch = _refs(ref_tags_v0_6_0=_tag_ref("v0.6.0", _TAG_SHA), ref_heads_v0_6_0=(502, None))
    assert _label("v0.6.0", fetch) == "DEV"
    assert "::warning::" in capsys.readouterr().out


def test_release_check_rejects_a_prefix_match_and_malformed_bodies():
    for body in (
        {"ref": "refs/tags/v0.6.0-rc1", "object": {"type": "commit", "sha": _TAG_SHA}},
        [{"ref": "refs/tags/v0.6.0", "object": {"type": "commit", "sha": _TAG_SHA}}],
        {"ref": "refs/tags/v0.6.0"},
        None,
    ):
        assert _label("v0.6.0", _refs(ref_tags_v0_6_0=(200, body))) == "DEV"


def test_release_check_never_trusts_pull_request_runs():
    # head_branch of a pull_request run is the PR author's branch name (forks
    # included) and its head commit can be the tagged one.
    fetch = _refs(ref_tags_v0_6_0=_tag_ref("v0.6.0", _TAG_SHA))
    for event in ("pull_request", "pull_request_target", "schedule", ""):
        assert _label("v0.6.0", fetch, event=event) == "DEV", event
    assert fetch.calls == []


def test_release_check_costs_nothing_for_ordinary_refs():
    fetch = _refs()
    for ref in (
        "main",
        "dev",
        "feature/v1",
        "versioning",
        "refs/heads/v1",
        "refs/pull/7/merge",
        "",
    ):
        assert tn.resolve_release_ref(ref, _TAG_SHA, "push", _REPO, fetch) == ref
    # an already qualified tag ref needs no lookup either (dispatch on a tag)
    assert _label("refs/tags/v0.6.0", fetch) == "PROD"
    assert _label("v0.6.0", fetch, sha="") == "DEV"  # no head commit to compare
    assert fetch.calls == []


def test_main_labels_a_real_tag_run_prod(monkeypatch):
    sent: list[dict] = []
    _wire_main(monkeypatch, sent, BUILD_EVENT="push", BUILD_REF="v0.6.0", HEAD_SHA=_TAG_SHA)
    monkeypatch.setenv("TELEGRAM_PROD_URL", NEUTRAL_PROD_URL)
    monkeypatch.setattr(tn, "fetch_branch_protected", lambda repo, branch, token: False)
    seen: list[tuple[str, str]] = []

    def fake_status_json(path, token):
        seen.append((path, token))
        if path.endswith("/git/ref/tags/v0.6.0"):
            return _tag_ref("v0.6.0", _TAG_SHA)
        return (404, None)

    monkeypatch.setattr(tn, "github_status_json", fake_status_json)
    assert tn.main([]) == 0
    assert f"PROD: {NEUTRAL_PROD_URL}" in sent[0]["text"]
    assert [token for _path, token in seen] == ["fake-token", "fake-token"]


def test_main_labels_a_version_named_branch_run_dev(monkeypatch):
    sent: list[dict] = []
    _wire_main(monkeypatch, sent, BUILD_EVENT="push", BUILD_REF="v1", HEAD_SHA=_TAG_SHA)
    monkeypatch.setenv("TELEGRAM_PROD_URL", NEUTRAL_PROD_URL)
    monkeypatch.setattr(tn, "fetch_branch_protected", lambda repo, branch, token: False)
    monkeypatch.setattr(tn, "github_status_json", lambda path, token: (404, None))
    assert tn.main([]) == 0
    assert f"DEV: {NEUTRAL_DEV_URL}" in sent[0]["text"]
    assert "PROD" not in sent[0]["text"]
