"""A failed request does not show the login of the address in its error (#950).

The command line runs as a process of its own. The address has a "/" in its password,
so the HTTP client of LiteLLM reads a part of the password as the port and names it.
Nothing is sent: the address cannot be read.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from test_llm_gateway_hosts import RUNNER, _make_kb, _pdf

from openkb.api import create_app

pytestmark = pytest.mark.contract

ADDRESS = "http://u:s3cretpw/zz9q@127.0.0.1:9"
# name: (config.yaml, .env of the knowledge base)
PLACES = {
    "proxy": ("model: openai/x\n", f"HTTPS_PROXY={ADDRESS}\n"),
    "OPENAI_API_BASE": ("model: openai/x\n", f"OPENAI_API_BASE={ADDRESS}/v1\n"),
    "OLLAMA_API_BASE": ("model: ollama/x\n", f"OLLAMA_API_BASE={ADDRESS}\n"),
    "litellm block": (f"model: openai/x\nlitellm:\n  api_base: {ADDRESS}/v1\n", ""),
    "gateway": (f"model: x\ngateway_api_base: {ADDRESS}/v1\n", ""),
}
FAST = "from openkb.agent import retry_policy\nretry_policy.backoff_seconds = lambda attempt: 0\n"


DROP = ("_API_KEY", "_API_BASE", "_BASE_URL", "_API_TOKEN", "_PROXY")
WEB = "from openkb.api import main; main()"
# A document in PageIndex Cloud is removed over REST, by a server in the folder with the ".env".
REMOVE = """
import json, pathlib, sys
from fastapi.testclient import TestClient
from openkb import api
api._resolve_kb = lambda name: pathlib.Path(sys.argv[1])
client = TestClient(api.create_app(), base_url="http://localhost")
answer = client.post("/api/v1/remove", json={"kb": "k", "identifier": "long.pdf", "stream": False})
print(answer.status_code, answer.text)
"""


def _run(args: list[str], cwd, **variables: str) -> subprocess.CompletedProcess[str]:
    """One process of its own, with *variables* in the environment of the shell."""
    env = {k: v for k, v in os.environ.items() if not k.upper().endswith(DROP)}
    env.update(LLM_API_KEY="fake-key-0000", PYTHONIOENCODING="utf-8", **variables)
    return subprocess.run(
        [sys.executable, *args],
        env=env,
        cwd=cwd,
        input="What restarts?\n/exit\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def _clean(text: str) -> bool:
    return "s3cretpw" not in text and "zz9q" not in text


@pytest.mark.parametrize("place", PLACES)
def test_no_command_and_no_file_shows_the_login(tmp_path, place):
    config, env_file = PLACES[place]
    kb = _make_kb(tmp_path, config)
    (kb / ".env").write_text(env_file)
    _pdf(kb / "long.pdf", 25)
    (kb / "wiki" / "concepts" / "restart.md").write_text(
        "# Restart\n\nEvery night.\n"
    )  # for the skill
    commands = [
        ["-v", "add", str(kb / "notes.md")],
        ["-v", "add", str(kb / "long.pdf")],
        ["query", "What restarts?"],
        ["skill", "new", "steps", "Explain the restart"],
        ["chat"],
    ]
    asked = tmp_path / "asked.txt"
    # A process for each command: an error of the settings ends it.
    for command in commands:
        done = _run(["-c", FAST + RUNNER, str(asked), json.dumps([command])], kb)
        output = done.stdout + done.stderr
        assert "error" in output.lower(), output  # it did fail
        assert _clean(output), output
    for path in kb.rglob("*"):
        if path.is_file() and path.name not in (".env", "config.yaml"):
            assert _clean(path.read_bytes().decode("latin-1")), path


def test_the_server_log_and_the_answer_are_clean(tmp_path, monkeypatch, caplog):
    """The address is only in the ``.env`` of the knowledge base, not in the server's."""
    config, env_file = PLACES["OPENAI_API_BASE"]
    kb = _make_kb(tmp_path, config)
    (kb / ".env").write_text(f"LLM_API_KEY=fake-key-0000\n{env_file}")
    for name in list(os.environ):
        if name.upper().endswith(("_API_BASE", "_BASE_URL", "_API_TOKEN", "_PROXY")):
            monkeypatch.delenv(name)
    monkeypatch.setattr("openkb.api._resolve_kb", lambda name: kb)
    monkeypatch.setattr("openkb.agent.retry_policy.backoff_seconds", lambda attempt: 0)
    factory = logging.getLogRecordFactory()
    try:
        client = TestClient(create_app(), base_url="http://localhost")
        with caplog.at_level(logging.DEBUG, logger="openkb"):
            question = {"kb": "k", "question": "What restarts?", "stream": False}
            response = client.post("/api/v1/query", json=question)
    finally:
        logging.setLogRecordFactory(factory)
    assert response.status_code == 500 and _clean(response.text)
    assert "Invalid port: '***'" in caplog.text and _clean(caplog.text)


@pytest.mark.parametrize(
    "args", [["-m", "openkb", "--help"], ["-m", "openkb", "query", "x"], ["-c", WEB, "--help"]]
)
def test_a_proxy_of_the_shell_is_not_shown(tmp_path, args):
    """The program ends while it is imported: the libraries read the variable there."""
    done = _run(args, tmp_path, HTTPS_PROXY=ADDRESS)
    assert done.returncode == 1 and "Invalid port: '***'" in done.stderr, done.stderr
    assert _clean(done.stdout + done.stderr)


@pytest.mark.parametrize("own_questions", [False, True])
@pytest.mark.parametrize("place", ["shell", "proxy", "OPENAI_API_BASE"])
def test_skill_eval_does_not_show_the_login(tmp_path, place, own_questions):
    """With own questions the graders fail, each for itself, else the first request does."""
    kb = _make_kb(tmp_path, "model: openai/x\n")
    (kb / ".env").write_text(PLACES.get(place, ("", ""))[1])
    skill = kb / "output" / "skills" / "steps"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: steps\ndescription: Restarts.\n---\n\n# Steps\n")
    questions = kb / "questions.json"
    questions.write_text(json.dumps({"should_trigger": ["What restarts?"], "should_not": ["Hi"]}))
    extra = ["--eval-set", str(questions)] if own_questions else []
    shell = {"OPENAI_API_BASE": f"{ADDRESS}/v1"} if place == "shell" else {}
    done = _run(["-m", "openkb", "skill", "eval", "steps", *extra], kb, **shell)
    output = done.stdout + done.stderr
    assert done.returncode == 1 and "***" in output, output
    assert _clean(output) and "Traceback" not in output, output


def test_an_address_that_is_not_utf8_leaves_the_error_readable(tmp_path):
    kb = _make_kb(tmp_path, "model: openai/x\n")
    asked = str(tmp_path / "asked.txt")
    command = json.dumps([["query", "What restarts?"]])
    address = "http://u:p\udce4ssw@127.0.0.1:9/v1"
    done = _run(["-c", FAST + RUNNER, asked, command], kb, OPENAI_API_BASE=address)
    assert "[ERROR] Query failed" in done.stdout, done.stdout + done.stderr
    assert "Traceback" not in done.stderr and "ssw" not in done.stdout + done.stderr


def test_the_warning_about_a_cloud_document_is_clean(tmp_path):
    kb = _make_kb(tmp_path, "model: openai/x\n")
    (kb / ".env").write_text(f"{PLACES['proxy'][1]}PAGEINDEX_API_KEY=fake-key-0000\n")
    entry = {"name": "long.pdf", "type": "long_pdf", "doc_id": "cloud-123", "pageindex": "cloud"}
    (kb / ".openkb" / "hashes.json").write_text(json.dumps({"a" * 64: entry}))
    done = _run(["-c", REMOVE, str(kb)], kb)
    output = done.stdout + done.stderr
    assert "cloud-123 is no longer used but could not be deleted" in output, output
    assert "***" in output and _clean(output), output
