"""One knowledge base never decides where the requests of another one go (#909).

``server_of_many.py`` runs one API server with three knowledge bases. Each has
its own key; ``a`` and ``b`` have their own address and headers, ``c`` has
neither and must keep asking the public host of its provider.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from itertools import product
from pathlib import Path

import pytest

pytestmark = pytest.mark.contract

RUNNER = Path(__file__).with_name("server_of_many.py")
HOST = "api.openai.com"
KBS = {
    "a": {
        "config": "{model: openai/model-a, extra_headers: {X-Kb: a}, timeout: 41}",
        "env": ["LLM_API_KEY=fake-key-a", "OPENAI_API_BASE={a}/v1"],
    },
    "b": {
        "config": "{model: openai/model-b, extra_headers: {X-Kb: b}, parallel_tool_calls: true}",
        "env": ["LLM_API_KEY=fake-key-b", "OPENAI_API_BASE={b}/v1"],
    },
    "c": {"config": "{model: openai/model-c}", "env": ["LLM_API_KEY=fake-key-c"]},
}
# ``gateway_api_base`` in the config of two of them (#423); ``b`` has an address to ignore too.
GATEWAYS = {
    "a": {
        "config": "{model: openai/local/model-a, gateway_api_base: '{a}/v1', "
        "extra_headers: {X-Kb: a}}",
        "env": ["LLM_API_KEY=fake-key-a"],
    },
    "b": {
        "config": "{model: anthropic/model-b, gateway_api_base: '{b}/v1', "
        "extra_headers: {X-Kb: b}}",
        "env": ["LLM_API_KEY=fake-key-b", "OPENAI_API_BASE={a}/v1"],
    },
    "c": KBS["c"],
}
SETUPS = {"env": KBS, "gateway": GATEWAYS}
# ``add`` comes first: lint and recompile need a document.
ACTIONS = [
    "add",
    "sync",
    "query",
    "query_stream",
    "chat",
    "chat_stream",
    "lint",
    "recompile",
    "watch",
    "add_long",
    "skill",
    "deck",
]


def run_server(tmp_path, kbs: dict, steps: list, shell: dict | None = None) -> list[dict]:
    """The report of every step, from a server with no model setting but those of *shell*."""
    drop = ("_API_KEY", "_API_BASE", "_BASE_URL", "_API_TOKEN", "_PROXY")
    env = {name: value for name, value in os.environ.items() if not name.upper().endswith(drop)}
    root = tmp_path / "server"
    root.mkdir()
    env.update(HOME=str(root), XDG_CONFIG_HOME=str(root / ".config"), PYTHONIOENCODING="utf-8")
    # A crash of the server names the line of every thread on stderr (#1188).
    env.update(PYTHONFAULTHANDLER="1")
    env.update(shell or {})
    command = [sys.executable, str(RUNNER), str(root), json.dumps({"kbs": kbs, "steps": steps})]
    done = subprocess.run(
        command, cwd=root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=600
    )
    reported = [line[:120] for line in done.stdout.splitlines() if line.startswith('{"step"')]
    assert done.returncode == 0, "\n".join(
        [f"exit code {done.returncode} after {len(reported)} reported steps", *reported]
        + [done.stderr]  # all of it: the thread that crashed is not always the last one
    )
    reports = [json.loads(line) for line in done.stdout.splitlines() if line.startswith('{"step"')]
    assert len(reports) == len(steps), done.stderr[-4000:]
    return reports


def _sent_name(kbs: dict, kb: str) -> str:
    """The model name the stub must receive."""
    return re.search(r"model: ([^,}]+)", kbs[kb]["config"]).group(1).removeprefix("openai/")


def _expected(kbs: dict, kb: str) -> dict:
    own = kb != "c"
    return {
        "stub": kb if own else "public",
        "host": None if own else HOST,
        "model": _sent_name(kbs, kb),
        "key": f"fake-key-{kb}",
        "header": kb if own else None,
    }


def _wrong(kbs: dict, report: dict) -> list:
    """What went to a wrong place in this step, or changed the process."""
    step = report["step"]
    pairs = step if isinstance(step[0], list) else [step]
    allowed = [_expected(kbs, kb) for _action, kb in pairs]
    wrong = [report["error"]] if report["error"] else []
    for request in report["requests"]:
        seen = {name: request[name] for name in allowed[0]}
        if seen not in allowed or not set(request["texts_of"]) <= {seen["model"][-1]}:
            wrong.append(request)
    asked = {request["model"] for request in report["requests"]}
    missing = {_sent_name(kbs, kb) for _action, kb in pairs} - asked
    return wrong + sorted(missing) + report["changed"]


@pytest.mark.parametrize("setup", SETUPS)
@pytest.mark.parametrize("order", ["forward", "backward"])
def test_every_rest_action_keeps_to_its_own_knowledge_base(tmp_path, order, setup):
    """No step changes the process, so no other order of steps can go wrong either."""
    steps = [[action, kb] for action, kb in product(ACTIONS, "abc")]
    if order == "backward":
        steps = [["add", kb] for kb in "cba"] + steps[::-1]
    reports = run_server(tmp_path, SETUPS[setup], steps)

    assert {str(r["step"]): wrong for r in reports if (wrong := _wrong(SETUPS[setup], r))} == {}


@pytest.mark.parametrize("setup", SETUPS)
def test_actions_that_run_at_once_keep_to_their_own_knowledge_base(tmp_path, setup):
    # One long PDF only: two at once can crash the PDF library, whatever the settings.
    at_once = [[a, kb] for a, kb in product(["sync", "query", "lint"], "abc")]
    at_once.append(["add_long", "c"])
    steps = [*(["add", kb] for kb in "abc"), at_once, at_once[::-1]]
    reports = run_server(tmp_path, SETUPS[setup], steps)

    assert {str(r["step"]): wrong for r in reports if (wrong := _wrong(SETUPS[setup], r))} == {}
