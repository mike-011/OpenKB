"""Rules for the GitHub workflows, all in one place.

The first half holds rules for every workflow, each with an example that breaks
it. The second half holds the promises of single workflows: `ci.yml` checks
every merge result, `board-watch.yml` keeps its token and holds no runner,
`publish.yml` releases only a version tag from a job that builds nothing.
"""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any, Iterator, NamedTuple

import pytest
import yaml

import openkb

# From the imported package, so the checks keep their files if this one moves.
_REPO_ROOT = Path(openkb.__file__).resolve().parents[1]


class Workflow(NamedTuple):
    name: str
    text: str

    @property
    def doc(self) -> dict[Any, Any]:
        return yaml.safe_load(self.text)

    @property
    def triggers(self) -> dict[str, Any]:
        """``on: push``, ``on: [push]`` and ``on: {push: ...}`` in one form."""
        value = self.doc[True]  # YAML 1.1 reads a bare `on` as true
        if isinstance(value, str):
            value = [value]
        return value if isinstance(value, dict) else dict.fromkeys(value)

    @property
    def secrets(self) -> list[str]:
        """Every use of a secret as it is written, in capitals or as a whole too."""
        # Written anew, so that a comment does not count.
        text = yaml.safe_dump(self.doc, width=10**6)
        return re.findall(r"(?i)\bsecrets\s*(?:\.\s*[\w*]+|\[[^\]]*\]|\)|: inherit)", text)

    @property
    def jobs(self) -> dict[str, dict]:
        return self.doc["jobs"]

    @property
    def steps(self) -> list[dict]:
        return [step for job in self.jobs.values() for step in job.get("steps", [])]


_WORKFLOWS = {
    path.name: Workflow(path.name, path.read_text(encoding="utf-8"))
    for path in sorted((_REPO_ROOT / ".github" / "workflows").glob("*.y*ml"))
}

# GitHub settings cannot be read from here, so a new secret is declared in this
# list, where a review sees it. A misspelled name would be an empty string.
_DECLARED_SECRETS = {
    "OPENKB_COMMON_PAT",  # board automation PAT (board-watch only, see below)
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
# The weekly mutation run cannot be done in 30 minutes (#463).
_LONG_JOBS = {("mutation.yml", "mutmut"): 180}
# Read-only access to a test bucket, for branches of this repository only: GitHub gives a
# fork no secrets. The owner decides whether that stays (#1173).
_SECRETS_IN_PULL_REQUESTS = {"live-s3-r2.yml"}
_PINNED_ACTION = re.compile(r"\./.*|[\w.-]+(/[\w.-]+)+@[0-9a-f]{40}")
_SENSITIVE_NAME = re.compile(
    r"(TOKEN|SECRET|PAT|PASSWORD|CHAT_ID|THREAD_ID|WEBHOOK|URL|_KEY)\Z", re.IGNORECASE
)
# These run code of others: npm scripts, Python build hooks.
_RUNS_FOREIGN_CODE = re.compile(r"npm ci|pip install|python -m build")


def _dicts(node: Any) -> Iterator[dict]:
    if isinstance(node, dict):
        yield node
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            yield from _dicts(child)


def _script(job: dict) -> str:
    return "\n".join(str(step.get("run", "")) for step in job.get("steps", []))


def _may_write(workflow: Workflow, job: dict) -> bool:
    permissions = job.get("permissions", workflow.doc.get("permissions"))
    # Without any `permissions:` the setting of the repository decides, so expect the worst.
    return permissions is None or "write" in permissions.values()


# --- rules for every workflow: each returns what is wrong -------------------


def has_a_trigger_and_runners(workflow: Workflow) -> list[str]:
    """Give the workflow an `on:` block and every job a `runs-on` or `uses`."""
    bad = [name for name, job in workflow.jobs.items() if not {"runs-on", "uses"} & set(job)]
    return bad if workflow.doc.get(True) else ["no trigger", *bad]


def pins_every_action(workflow: Workflow) -> list[str]:
    """Pin to owner/repo@<full commit SHA>; a tag or a branch can change under us."""
    used = [node["uses"] for node in _dicts(workflow.doc) if isinstance(node.get("uses"), str)]
    return [action for action in used if not _PINNED_ACTION.fullmatch(action)]


def uses_only_declared_secrets(workflow: Workflow) -> list[str]:
    """Add the name to _DECLARED_SECRETS here, or correct its spelling."""
    declared = {f"secrets.{name}" for name in _DECLARED_SECRETS}
    return sorted(set(workflow.secrets) - declared)


def has_no_literal_credentials(workflow: Workflow) -> list[str]:
    """Take the value from `${{ secrets.NAME }}` or another context (#77, #231)."""
    pairs = [pair for node in _dicts(workflow.doc) for pair in (node.get("env") or {}).items()]
    return [
        name
        for name, value in pairs
        if _SENSITIVE_NAME.search(name) and not re.fullmatch(r"\$\{\{.*\}\}", str(value).strip())
    ]


def limits_the_time_of_every_job(workflow: Workflow) -> list[str]:
    """Set `timeout-minutes` to 30 or less; a hung job holds a runner for six hours (#186)."""
    return [
        name
        for name, job in workflow.jobs.items()
        if not 0 < job.get("timeout-minutes", 0) <= _LONG_JOBS.get((workflow.name, name), 30)
    ]


def drops_the_checkout_credentials(workflow: Workflow) -> list[str]:
    """Set `persist-credentials: false`, so that later steps cannot use the token (#252, #253)."""
    return [
        step["uses"]
        for step in workflow.steps
        if step.get("uses", "").startswith("actions/checkout@")
        and (step.get("with") or {}).get("persist-credentials") is not False
    ]


def pins_every_pip_install(workflow: Workflow) -> list[str]:
    """Write `name==X.Y.Z`; only the wheel that the job built itself has no version."""
    scripts = "\n".join(map(_script, workflow.jobs.values()))
    installs = re.findall(r"pip install\s+(.+)", scripts)
    words = " ".join(re.sub(r'"\$\{WHL\}\[[\w,]+\]"', "", line) for line in installs).split()
    return [word for word in words if not word.startswith("-") and "==" not in word]


def installs_the_frontend_once(workflow: Workflow) -> list[str]:
    """Run `npm ci` once in a job; the second run only costs time (#186)."""
    return [name for name, job in workflow.jobs.items() if _script(job).count("npm ci") > 1]


def builds_without_write_access(workflow: Workflow) -> list[str]:
    """Move the build into a job without write permissions (#252)."""
    return [
        name
        for name, job in workflow.jobs.items()
        if _may_write(workflow, job) and _RUNS_FOREIGN_CODE.search(_script(job))
    ]


def gives_pull_requests_no_secret(workflow: Workflow) -> list[str]:
    """Move the step to a run after the merge: the code of a pull request reads its secrets."""
    if "pull_request" not in workflow.triggers or workflow.name in _SECRETS_IN_PULL_REQUESTS:
        return []
    return sorted(set(workflow.secrets))


def keeps_foreign_code_from_the_token(workflow: Workflow) -> list[str]:
    """Do not check out a pull request here: these runs have the secrets and may write."""
    if not {"pull_request_target", "workflow_run", "issue_comment"} & set(workflow.triggers):
        return []
    refs = [
        str((step.get("with") or {}).get(key, ""))
        for step in workflow.steps
        if step.get("uses", "").startswith("actions/checkout@")
        for key in ("ref", "repository")
    ]
    fetches = re.findall(r"gh pr checkout|git fetch .*pull/", workflow.text)
    return [ref for ref in refs if "${{" in ref] + fetches


_GOOD = """
on: push
jobs:
  build:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    permissions: {contents: read}
    env: {CHAT_ID: "${{ secrets.TELEGRAM_CHAT_ID }}"}
    steps:
      - uses: actions/checkout@692973e3d937129bcbf40652eb9f2f61becf3332
        with: {persist-credentials: false}
      - uses: ./.github/actions/local
      - run: npm ci
      - run: pip install -q httpx==0.29.0 "${WHL}[web,api]"
"""
# One way to break each rule: the rule, a part of the good example, its replacement.
_BROKEN = [
    (has_a_trigger_and_runners, "on: push", "name: x"),
    (has_a_trigger_and_runners, "runs-on: ubuntu-latest", "name: x"),
    (pins_every_action, "@692973e3d937129bcbf40652eb9f2f61becf3332", "@v4"),
    (uses_only_declared_secrets, "TELEGRAM_CHAT_ID", "TELEGRAM_CHAT_IDD"),
    (uses_only_declared_secrets, "secrets.TELEGRAM_CHAT_ID", "toJSON(secrets)"),
    (uses_only_declared_secrets, "secrets.TELEGRAM_CHAT_ID", "SECRETS.OTHER"),
    (uses_only_declared_secrets, "secrets.TELEGRAM_CHAT_ID", "secrets['OTHER']"),
    (has_no_literal_credentials, "${{ secrets.TELEGRAM_CHAT_ID }}", "42424242"),
    (limits_the_time_of_every_job, "timeout-minutes: 30", "timeout-minutes: 31"),
    (limits_the_time_of_every_job, "timeout-minutes: 30", "name: x"),
    (drops_the_checkout_credentials, "persist-credentials: false", "fetch-depth: 0"),
    (pins_every_pip_install, "httpx==0.29.0", "httpx"),
    (pins_every_pip_install, "${WHL}[web,api]", "openkb[web,api]"),
    (installs_the_frontend_once, "run: npm ci", "run: npm ci && npm ci"),
    (builds_without_write_access, "contents: read", "contents: write"),
    (gives_pull_requests_no_secret, "on: push", "on: {pull_request: {branches: [dev]}}"),
    (
        keeps_foreign_code_from_the_token,
        "on: push\n",
        "on: {pull_request_target: {}}\nx-ref: gh pr checkout 5\n",
    ),
    (builds_without_write_access, "permissions: {contents: read}", "name: x"),
]
_RULES = list(dict.fromkeys(rule for rule, _, _ in _BROKEN))


@pytest.mark.parametrize("rule", _RULES, ids=lambda rule: rule.__name__)
def test_every_workflow(rule):
    assert _WORKFLOWS, "no workflow found, the check would be empty"
    problems = {name: found for name, w in _WORKFLOWS.items() if (found := rule(w))}
    assert not problems, f"{problems}. How to fix: {rule.__doc__}"


@pytest.mark.parametrize("on", ["workflow_run", "[push, issue_comment]", "{workflow_run: {}}"])
def test_the_head_of_a_pull_request_is_foreign_code(on):
    trigger = _GOOD.replace("on: push", f"on: {on}")
    assert keeps_foreign_code_from_the_token(Workflow("example.yml", trigger)) == []
    ref = "ref: '${{ github.event.workflow_run.head_sha }}', persist-credentials: false"
    text = trigger.replace("persist-credentials: false", ref)
    assert keeps_foreign_code_from_the_token(Workflow("example.yml", text))


@pytest.mark.parametrize(("rule", "good", "bad"), _BROKEN)
def test_the_rule_notices(rule, good, bad):
    assert good in _GOOD
    assert rule(Workflow("example.yml", _GOOD)) == []
    assert rule(Workflow("example.yml", _GOOD.replace(good, bad)))


def test_versions_in_workflows_match_pyproject():
    """Dependabot does not edit these lines, and pip then finds two versions."""
    pin = re.compile(r"([A-Za-z][\w.-]*)==([0-9][0-9A-Za-z.]*)")
    project = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    groups = [project["dependencies"], *project["optional-dependencies"].values()]
    declared = dict(pin.findall(" ".join(line for group in groups for line in group)))
    typed = [(w.name, *found) for w in _WORKFLOWS.values() for found in pin.findall(w.text)]
    shared = [entry for entry in typed if entry[1] in declared]
    assert shared, "no shared pin found, the check would be empty"
    assert [entry for entry in shared if entry[2] != declared[entry[1]]] == []


# --- ci.yml -----------------------------------------------------------------


def test_the_mutation_run_copies_every_file_of_the_project():
    """It tests in a copy, and a file missing there stops it before the first mutant (#1187)."""
    root = Path(__file__).resolve().parent.parent
    settings = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "mutmut"
    ]
    copied = {name.rstrip("/") for name in settings["source_paths"] + settings["also_copy"]}
    copied |= {"tests", "pyproject.toml"}  # mutmut copies these by itself
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
    names = listed.stdout.decode("utf-8").split("\0")
    assert {name.split("/")[0] for name in names if name} - copied == set()


def test_ci_installs_the_built_wheel_without_naming_the_package():
    """After a rename of the package pip refuses a line with the old name (#995)."""
    jobs = _WORKFLOWS["ci.yml"].jobs
    for name in ("container-smoke", "web-e2e"):
        script = _script(jobs[name])
        assert "dist/*.whl)" in script and '"${WHL}[web,api' in script, name
        assert not re.search(r"openkb(_ce)?-\*|openkb\S*\[|@ file:", script), name


def test_ci_checks_every_merge_result():
    """A merge can break `dev` although its pull request was green (#185)."""
    ci = _WORKFLOWS["ci.yml"]
    assert {"main", "dev"} <= set(ci.triggers["push"]["branches"])
    # Every push has its own group, so the next merge does not cancel this run.
    group = " ".join(ci.doc["concurrency"]["group"].split())
    assert "github.event_name == 'push' && github.run_id" in group


# --- board-watch.yml --------------------------------------------------------

# In two parts: tools that hide secrets may change the whole name in a file.
_BOARD_TOKEN = "OPENKB" + "_COMMON_PAT"


def test_only_the_board_watcher_gets_the_board_token():
    """The token can write. Anyone can start the issue workflow, so not there (#249)."""
    assert [w.name for w in _WORKFLOWS.values() if _BOARD_TOKEN in w.text] == ["board-watch.yml"]


@pytest.mark.parametrize("mode", ["restore", "save"])
def test_the_state_steps_get_the_board_token(mode):
    """Without it the state is lost, and with it every message about a moved card (#389)."""
    steps = _WORKFLOWS["board-watch.yml"].steps
    [step] = [step for step in steps if f"state_repo.py {mode}" in step.get("run", "")]
    assert step["env"][_BOARD_TOKEN] == "${{ secrets." + _BOARD_TOKEN + " }}"


def test_the_board_watcher_holds_no_runner_between_ticks():
    """It once slept 14 minutes in each run and then started the next one (#184)."""
    watcher = _WORKFLOWS["board-watch.yml"]
    assert list(watcher.jobs) == ["watch"]  # one check on the head of the branch per tick
    script = _script(watcher.jobs["watch"])
    assert "sleep" not in script and "gh workflow run" not in script
    # The outside timer starts it, and the schedule is the reserve (#122).
    assert {"workflow_dispatch", "schedule"} <= set(watcher.triggers)


def test_a_long_tick_of_the_board_watcher_still_saves_its_state():
    """The step must end before the job does, or the next tick repeats its messages (#1000)."""
    job = _WORKFLOWS["board-watch.yml"].jobs["watch"]
    [notify] = [step for step in job["steps"] if "task_events.py watch" in step.get("run", "")]
    [save] = [step for step in job["steps"] if "state_repo.py save" in step.get("run", "")]
    assert notify["timeout-minutes"] <= job["timeout-minutes"] - 2
    assert "!cancelled()" in save["if"]
    assert job["steps"].index(save) > job["steps"].index(notify)


def test_a_run_of_the_board_watcher_is_never_cancelled():
    """A cancelled run would lose moved cards."""
    concurrency = _WORKFLOWS["board-watch.yml"].doc["concurrency"]
    assert concurrency == {"group": "board-watch", "cancel-in-progress": False}


# --- publish.yml ------------------------------------------------------------


def test_the_job_that_publishes_only_passes_on_the_build():
    publish = _WORKFLOWS["publish.yml"]
    jobs = publish.jobs
    assert [name for name, job in jobs.items() if _may_write(publish, job)] == ["publish"]
    assert jobs["publish"]["needs"] == "build"
    assert "if" not in jobs["publish"], "an `if:` could publish after a failed build"
    uses = [step.get("uses", "") for step in jobs["publish"]["steps"]]
    assert any(action.startswith("actions/download-artifact@") for action in uses)


@pytest.mark.parametrize(
    ("ref", "allowed"),
    [
        ("refs/tags/v0.5.1", True),
        ("refs/tags/v0.2.0rc1", True),
        ("refs/heads/main", False),
        ("refs/heads/v1-hotfix", False),
        ("refs/tags/nightly", False),
    ],
)
def test_release_runs_only_on_a_version_tag(ref, allowed):
    """#183: started from a branch, it would name the release after the branch."""
    guard = _WORKFLOWS["publish.yml"].jobs["build"]["steps"][0]  # before anything else
    result = subprocess.run(
        ["bash", "-e", "-c", guard["run"]],
        env={"PATH": os.environ["PATH"], "GITHUB_REF": ref},
        capture_output=True,
    )
    assert (result.returncode == 0) is allowed


@pytest.mark.parametrize("use", ["secrets.A", "SECRETS.A", "secrets['A']", "toJSON( secrets )"])
@pytest.mark.parametrize("on", ["pull_request", "[pull_request]", "{pull_request: {}}"])
def test_no_way_to_write_a_secret_gets_into_a_pull_request(on, use):
    text = _GOOD.replace("on: push", f"on: {on}").replace("secrets.TELEGRAM_CHAT_ID", use)
    assert gives_pull_requests_no_secret(Workflow("example.yml", text))
