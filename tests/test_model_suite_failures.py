"""One bad answer or a dead server costs one item, not the run (#774).

A small HTTP server on 127.0.0.1 stands in for the model, and a function stands
in for the ``openkb`` command. No model is run.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from benchmarks import model_suite as ms

DEAD = "http://127.0.0.1:9"
DOWN = "[ERROR] Query failed: litellm.InternalServerError: Connection error."
ADDED = f"Summary: Added: {len(ms.FIXTURES)}, Skipped: 0, Failed: 0, Deleted: 0"


def _call(name: str, arguments) -> dict:
    return {"function": {"name": name, "arguments": arguments}}


def _answer(*calls: dict, content: str = "") -> dict:
    return {"choices": [{"message": {"content": content, "tool_calls": list(calls)}}]}


GOOD = _answer(content="4")


@pytest.fixture
def model():
    """``answers`` maps the number of a request to its answer; an int is an HTTP error."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            server.asked += 1
            answer = server.answers.get(server.asked, GOOD)
            body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
            self.send_response(answer if isinstance(answer, int) else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.asked, server.answers = 0, {}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.base = f"http://127.0.0.1:{server.server_port}"
    yield server
    server.shutdown()
    server.server_close()


def _main(monkeypatch, tmp_path, base: str, groups: str) -> dict:
    argv = f"suite --model m --provider openai --api-base {base} --groups {groups} --label x"
    monkeypatch.setattr(sys, "argv", [*argv.split(), "--out", str(tmp_path)])
    monkeypatch.setattr(ms, "RETRY_PAUSES", ())  # retries: tests/test_model_suite_slices.py
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))  # a stopped run keeps its folder
    ms.main()
    return _stored(tmp_path)


def _stored(tmp_path) -> dict:
    results = json.loads((tmp_path / "x" / "results.json").read_text(encoding="utf-8"))
    results["report"] = (tmp_path / "x" / "report.md").read_text(encoding="utf-8")
    return results


BROKEN = {
    "cut-off arguments": _answer(_call("read_file", '{"path": "pages/x')),
    "arguments are a list": _answer(_call("read_file", '["pages/server-setup.md"]')),
    "a call that is no object": {"choices": [{"message": {"tool_calls": ["read_file"]}}]},
    "HTTP 500": 500,
    "not JSON": b"<html>",
    "an error with status 200": {"error": {"message": "model not found"}},
    "no message": {"choices": []},
}


@pytest.mark.parametrize("kind", BROKEN)
def test_a_broken_answer_fails_its_scenario_and_the_run_goes_on(monkeypatch, tmp_path, model, kind):
    model.answers = {2: BROKEN[kind]}
    results = _main(monkeypatch, tmp_path, model.base, "tools")
    first, *others = results["groups"]["tools"]["scenarios"]
    assert first["passed_runs"] == 0 and first["runs"][1]["turns"][0]["reason"]
    assert len(others) == len(ms.SCENARIOS) - 1
    assert {r["id"] for r in others if r["pass"]} == {"t07-no-tool", "t14-pl-no-tool"}
    assert first["id"] in results["report"]


def test_a_dead_server_passes_no_scenario(monkeypatch, tmp_path):
    results = _main(monkeypatch, tmp_path, DEAD, "tools")
    tools = results["groups"]["tools"]
    assert (tools["score"], tools["runs_passed"]) == (0, 0)
    assert tools["errors"] == tools["runs_total"] == 3 * len(ms.SCENARIOS)
    assert f"errors: {tools['errors']}" in results["report"]


def test_an_error_answer_with_status_200_is_not_a_right_answer_without_tools(model):
    model.answers = dict.fromkeys(range(1, 4), BROKEN["an error with status 200"])
    scenario = next(s for s in ms.SCENARIOS if s["id"] == "t07-no-tool")
    row = ms._run_tools_scenario(scenario, model.base, "openai", "m", 1024, None, 0)
    assert row["pass"] is False
    assert "model not found" in row["turns"][0]["reason"]


@pytest.mark.parametrize("groups", ["tool", "tools,canarry", ",", "context_recall"])
def test_an_unknown_group_is_refused(monkeypatch, tmp_path, capsys, groups):
    with pytest.raises(SystemExit) as stopped:
        _main(monkeypatch, tmp_path, DEAD, groups)
    assert stopped.value.code not in (0, None)
    assert "context-recall" in capsys.readouterr().err
    assert not (tmp_path / "x").exists()


VLAN, ONBOARDING = "pages/network-vlan.md", "pages/onboarding.md"


@pytest.mark.parametrize(
    ("paths", "passes"),
    [
        ([VLAN, ONBOARDING], True),
        ([ONBOARDING, VLAN, "pages/index.md"], True),
        ([VLAN], False),
        (["pages/whatever.md"], False),
        ([VLAN, VLAN], False),
        ([VLAN, "pages/other.md"], False),
        ([f"{VLAN} {ONBOARDING}"], False),
    ],
)
def test_parallel_reads_need_both_files_in_one_answer(paths, passes):
    scenario = next(s for s in ms.SCENARIOS if s["id"] == "t10-parallel")
    calls = [{"name": "read_file", "args": {"path": p}} for p in paths]
    assert ms.judge_scenario(scenario, "structured", calls)["pass"] is passes


def _cli(monkeypatch, query, add=(0, ADDED, "")):
    """Stand-in for the command; *query* answers every question."""

    def run(args, cwd, env):
        return {"add": add, "query": query}.get(args[1], (0, "", ""))

    monkeypatch.setattr(ms, "_run_cli", run)


# `openkb query` ends with 0 after an error today, and with 1 after #629.
@pytest.mark.parametrize("query", [(0, DOWN, ""), (1, "", "Connection error."), (1, DOWN, "")])
def test_a_failed_command_is_an_error_and_not_a_hallucination(monkeypatch, tmp_path, query):
    _cli(monkeypatch, query, add=(1, "", "Connection error."))
    results = _main(monkeypatch, tmp_path, DEAD, "pipeline,context-recall,canary")
    pipeline, canary = results["groups"]["pipeline"], results["groups"]["canary"]
    assert canary["hallucination"] == {"score": 0, "total": 0}
    assert canary["score"] == canary["runs_passed"] == 0
    assert canary["errors"] == 3 * len(ms.CANARY_QUESTIONS)
    assert not any(row["hallucinated"] or row["fabricated"] for row in canary["questions"])
    assert pipeline["score"] == pipeline["runs_passed"] == 0
    assert pipeline["errors"] == 3 * len(ms.PIPELINE_QUESTIONS)
    assert results["groups"]["context_recall"]["errors"] == 3
    report = results["report"]
    assert f"errors: {canary['errors']}" in report and f"errors: {pipeline['errors']}" in report
    assert "Hallucination: 0/0" in report and "Connection error" in report


def test_an_error_text_that_reads_like_a_refusal_does_not_pass(monkeypatch):
    # "not specified" is a refusal marker: the text of an error must not be judged.
    text = "[ERROR] Query failed: there is no information, the model is not specified"
    assert ms.has_refusal(text)
    _cli(monkeypatch, (0, text, ""))
    once = ms._run_pipeline_once(DEAD, "openai", "m", with_canary=True)
    assert once["score"] == 0 and once["canary"]["score"] == 0


def test_one_failed_question_leaves_the_other_runs_countable(monkeypatch):
    asked = []

    def run(args, cwd, env):
        if args[1] != "query":
            return 0, ADDED, ""
        asked.append(args[-1])
        return (0, DOWN, "") if len(asked) == 1 else (0, "Sergio Ramos won 4 titles.", "")

    monkeypatch.setattr(ms, "_run_cli", run)
    canary = ms.run_pipeline_group(DEAD, "openai", "m", with_queries=False, with_canary=True)[
        "canary"
    ]
    total = len(ms.CANARY_QUESTIONS)
    assert canary["errors"] == 1
    assert canary["hallucination"] == {"score": total, "total": total}


def test_a_command_that_never_ends_is_an_error(monkeypatch, tmp_path):
    def run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"], output=b"half")

    monkeypatch.setattr(ms.subprocess, "run", run)
    code, out, err = ms._run_cli(["openkb", "query", "x"], tmp_path, {})
    assert code != 0 and out == "half" and "timed out" in err


def test_finished_groups_are_saved_when_the_run_stops(monkeypatch, tmp_path, model):
    def broken(*args, **kwargs):
        raise RuntimeError("openkb init failed: no space left")

    monkeypatch.setattr(ms, "run_pipeline_group", broken)
    with pytest.raises(SystemExit) as stopped:
        _main(monkeypatch, tmp_path, model.base, "tools,pipeline")
    assert "no space left" in str(stopped.value)
    results = _stored(tmp_path)
    assert results["groups"]["tools"]["total"] == len(ms.SCENARIOS)
    assert "no space left" in results["stopped"]
    assert "not complete" in results["report"]
