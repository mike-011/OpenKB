"""Workflow lint for .github/workflows: pinned actions, sane secrets use.

CONTRIBUTING.md judges CI configuration on three axes - "workflows
reference only declared secrets, correct triggers, nothing hardcoded" -
and the repo already has the hard-won rules to back that up (commit b2871c5
"ci: pin all actions to commit SHAs"; the #231 incident was a hardcoded
sensitive value in a workflow). This module lints every workflow file:

1. **Actions are pinned to full commit SHAs** - a floating `@v4` / `@main`
   ref can change under the repo (supply-chain caution, per pyproject.toml).
   Local `./` action paths are fine.
2. **Only declared secrets are referenced** - `secrets.NAME` must appear in
   _DECLARED_SECRETS below. The repo cannot read GitHub settings, so this
   list is the mechanical declaration point: a workflow that gains
   `secrets.FOO` must declare FOO here in the same change, where review can
   see it (a typo'd name otherwise silently resolves to an empty string).
3. **Sensitive-named env values are never literals** - anything named like a
   credential or an endpoint (TOKEN, PAT, *_URL, CHAT_ID ...) must come from
   a `${{ ... }}` context expression, never from hardcoded text (the #77
   data-hygiene rule and the #231 incident class).
4. **Structural sanity** - the YAML parses, has `on` and `jobs`, and every
   job has `runs-on` or `uses`.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

import openkb

_PKG = Path(openkb.__file__).resolve().parent
_REPO_ROOT = _PKG.parent
_WORKFLOW_DIR = _REPO_ROOT / ".github" / "workflows"

# owner/repo[/path]@<40-hex sha>: the SHA-pinning policy (commit b2871c5).
_USES_PINNED_RE = re.compile(r"\A[\w.-]+/[\w.-]+(?:/[\w.-]+)*@[0-9a-f]{40}\Z")
_SECRET_REF_RE = re.compile(r"secrets\.([A-Za-z_][A-Za-z0-9_]*)")
# Key names that must never carry a literal value: credentials and the
# endpoint/chat identifiers whose hardcoding caused incidents (#77, #231).
_SENSITIVE_KEY_RE = re.compile(
    r"(?:TOKEN|SECRET|PAT|PASSWORD|CHAT_ID|THREAD_ID|WEBHOOK|URL|_KEY)\Z", re.IGNORECASE
)
_CONTEXT_VALUE_RE = re.compile(r"\A\$\{\{.*\}\}\Z")

# The secrets the workflows may reference. This is the mechanical
# declaration point (GitHub settings are not readable from the repo): a
# change that adds `secrets.X` to a workflow must add X here as well.
_DECLARED_SECRETS = {
    "OPENKB_COMMON_PAT",  # board automation PAT (board-watch, task notify)
    # Read-only R2 token and bucket location for the live S3 test (live-s3-r2).
    # The endpoint and bucket are not secret, but they were stored as secrets.
    "OPENKB_CLOUDFLARE_S3_ACCESS_KEY_ID",
    "OPENKB_CLOUDFLARE_S3_SECRET_ACCESS_KEY",
    "OPENKB_CLOUDFLARE_R2_ENDPOINT",
    "OPENKB_CLOUDFLARE_R2_BUCKET",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "TELEGRAM_DEV_URL",  # dev/prod notification webhook endpoints
    "TELEGRAM_PROD_URL",
    "TELEGRAM_THREAD_ALERTS",  # topic ids for the alerts / tasks threads
    "TELEGRAM_THREAD_TASKS",
}


def _workflow_files() -> list[Path]:
    return sorted(_WORKFLOW_DIR.glob("*.yml")) + sorted(_WORKFLOW_DIR.glob("*.yaml"))


def _walk_dicts(node):
    """Yield every dict nested anywhere inside a parsed YAML document."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk_dicts(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_dicts(value)


def iter_uses(doc) -> list[str]:
    return [d["uses"] for d in _walk_dicts(doc) if isinstance(d.get("uses"), str)]


def iter_env_pairs(doc) -> list[tuple[str, object]]:
    pairs: list[tuple[str, object]] = []
    for d in _walk_dicts(doc):
        env = d.get("env")
        if isinstance(env, dict):
            pairs.extend((str(k), v) for k, v in env.items())
    return pairs


def unpinned_uses(doc) -> list[str]:
    """Action references not pinned to a full commit SHA."""
    return [
        uses
        for uses in iter_uses(doc)
        if not uses.startswith("./") and not _USES_PINNED_RE.match(uses)
    ]


def undeclared_secrets(text: str) -> list[str]:
    return sorted({name for name in _SECRET_REF_RE.findall(text) if name not in _DECLARED_SECRETS})


def literal_sensitive_env(doc) -> list[str]:
    return [
        f"{key} = {value!r}"
        for key, value in iter_env_pairs(doc)
        if _SENSITIVE_KEY_RE.search(key) and not _CONTEXT_VALUE_RE.match(str(value).strip())
    ]


def structural_problems(doc) -> list[str]:
    problems: list[str] = []
    if not isinstance(doc, dict) or not any(k in doc for k in ("on", True)):
        problems.append("no `on:` trigger block")
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict) or not jobs:
        problems.append("no `jobs:` block")
        return problems
    for name, job in jobs.items():
        if not isinstance(job, dict):
            problems.append(f"job {name!r} is not a mapping")
        elif not ("runs-on" in job or "uses" in job):
            problems.append(f"job {name!r} has neither `runs-on` nor `uses`")
    return problems


def test_the_scan_is_not_vacuous():
    files = _workflow_files()
    assert files, f"no workflow files found under {_WORKFLOW_DIR} - the lint would be vacuous"


def test_every_workflow_file_parses_with_on_and_jobs():
    for path in _workflow_files():
        doc = yaml.safe_load(path.read_text())
        problems = structural_problems(doc)
        assert not problems, (
            f"{path.name}: {problems}\n\n"
            "How to fix: give the workflow an `on:` trigger block and a `jobs:` "
            "block where every job has `runs-on` (or `uses` for a reusable "
            "workflow)."
        )


def test_every_action_is_pinned_to_a_commit_sha():
    for path in _workflow_files():
        offenders = unpinned_uses(yaml.safe_load(path.read_text()))
        assert not offenders, (
            f"{path.name}: these `uses:` refs are not pinned to a commit SHA: "
            f"{offenders}\n\nHow to fix: pin to owner/repo@<40-hex sha> with the "
            "release in a trailing comment (policy: commit b2871c5; floating "
            "tags/branches can change under a public repo)."
        )


def test_only_declared_secrets_are_referenced():
    for path in _workflow_files():
        offenders = undeclared_secrets(path.read_text())
        assert not offenders, (
            f"{path.name}: these secrets are not declared in "
            f"tests/test_workflow_lint.py:_DECLARED_SECRETS: {offenders}\n\n"
            "How to fix: add the name to _DECLARED_SECRETS (the mechanical "
            "declaration point for the repo's GitHub secrets) in the same "
            "change - an undeclared name like a typo silently resolves to an "
            "empty string at runtime."
        )


def test_sensitive_env_values_are_never_literals():
    for path in _workflow_files():
        offenders = literal_sensitive_env(yaml.safe_load(path.read_text()))
        assert not offenders, (
            f"{path.name}: sensitive-named env values are hardcoded: {offenders}\n\n"
            "How to fix: source them from `${{ secrets.NAME }}` or another "
            "${{ ... }} context. Hardcoded credentials/endpoints are banned "
            "(docs/golden-principles.md 'Data hygiene', #77; incident #231)."
        )


def test_detector_flags_unpinned_uses():
    assert unpinned_uses({"jobs": {"a": {"steps": [{"uses": "actions/checkout@v4"}]}}}) == [
        "actions/checkout@v4"
    ]
    assert (
        unpinned_uses(
            {
                "jobs": {
                    "a": {
                        "steps": [
                            {"uses": "actions/checkout@692973e3d937129bcbf40652eb9f2f61becf3332"},
                            {"uses": "./.github/actions/local"},
                        ]
                    }
                }
            }
        )
        == []
    )


def test_detector_flags_undeclared_secrets():
    assert undeclared_secrets("env: X: ${{ secrets.TELEGRAM_BOT_TOKN }}") == ["TELEGRAM_BOT_TOKN"]
    assert undeclared_secrets("env: X: ${{ secrets.TELEGRAM_BOT_TOKEN }}") == []


def test_detector_flags_literal_sensitive_env():
    doc = {"jobs": {"a": {"env": {"TELEGRAM_CHAT_ID": "42424242"}, "steps": []}}}
    assert literal_sensitive_env(doc) == ["TELEGRAM_CHAT_ID = '42424242'"]
    ok = {"jobs": {"a": {"env": {"TELEGRAM_CHAT_ID": "${{ secrets.TELEGRAM_CHAT_ID }}"}}}}
    assert literal_sensitive_env(ok) == []


def test_detector_flags_structural_problems():
    assert structural_problems({"jobs": {}}) == ["no `on:` trigger block", "no `jobs:` block"]
    assert structural_problems({"on": "push", "jobs": {"a": {}}}) == [
        "job 'a' has neither `runs-on` nor `uses`"
    ]
    assert structural_problems({"on": "push", "jobs": {"a": {"runs-on": "ubuntu-latest"}}}) == []
