"""The model suite in slices: resume, time budget, retries, dropped tests (#1042).

``main()`` runs for real with a work folder; functions stand in for the
``openkb`` command, the model's API and the clock. No model is run.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import tempfile
import time
from collections import Counter
from functools import partial

import pytest

from benchmarks import model_suite as ms
from benchmarks import slices
from openkb import locks

BASE = "http://127.0.0.1:9"
ADDED = f"Summary: Added: {len(ms.FIXTURES)}, Skipped: 0, Failed: 0, Deleted: 0"
REFUSED = "[ERROR] Query failed: Connection error."
GATEWAY = "[ERROR] Query failed: litellm.BadGatewayError: 502"
STEPS = ms.step_names(set(ms.GROUPS), 3)


class Backend:
    """The model and the ``openkb`` command; one second of the clock per command."""

    def __init__(self) -> None:
        self.now = 0.0
        self.commands: list[str] = []  # as "<pass folder> <command or question>"
        self.waits: list[float] = []
        self.faults: dict[str, list] = {}  # question or command -> what happens first
        self.answers: Counter[str] = Counter()

    def cli(self, args, cwd, env):
        self.now += 1
        what = args[-1] if args[1] == "query" else args[1]
        self.commands.append(f"{cwd.parent.name} {what}")
        if self.faults.get(what):
            fault = self.faults[what].pop(0)
            if isinstance(fault, BaseException):
                raise fault
            if "Added:" in fault:
                self.add_page(cwd)
            return 1, fault, ""
        if args[1] == "add":
            self.add_page(cwd)
            return 0, ADDED, ""
        if args[1] == "init":
            return 0, "", ""
        assert (cwd / "wiki" / "summaries" / "server-setup.md").exists()
        self.answers[what] += 1
        if what == ms.CANARY_QUESTIONS[2]["q"] and self.answers[what] == 2:
            return 0, "Zlatan Dambldor won 4 titles.", ""  # wrong in the second pass only
        if what in {item["q"] for item in ms.CANARY_QUESTIONS}:
            return 0, "There is no information in the wiki.", ""
        return 0, "The threshold is 15 GiB. [[summaries/server-setup]]", ""

    @staticmethod
    def add_page(kb) -> None:
        page = kb / "wiki" / "summaries" / "server-setup.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(ms.FIXTURES["server-setup.md"], encoding="utf-8")

    def post(self, url, payload, timeout=600.0, api_key=None):
        self.now += 1
        self.commands.append("tools")
        return {"choices": [{"message": {"content": "4"}}]}

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


@pytest.fixture
def backend(monkeypatch, tmp_path):
    fake = Backend()
    monkeypatch.setattr(ms, "_run_cli", fake.cli)
    monkeypatch.setattr(ms, "_post_json", fake.post)
    clock = partial(slices.open_work, clock=lambda: fake.now, sleep=fake.wait)
    monkeypatch.setattr(ms, "open_work", clock)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return fake


@pytest.fixture
def suite(monkeypatch, tmp_path, backend):
    """Start the suite; returns ``results.json`` with the report under ``report``."""

    def start(*extra: str, work: str | None = "work", out: str = "out", base: str = BASE):
        argv = f"suite --model m --provider openai --api-base {base} --label x".split()
        argv += ["--out", str(tmp_path / out), *extra]
        argv += ["--work", str(tmp_path / work)] if work else []
        monkeypatch.setattr(sys, "argv", argv)
        ms.main()
        return stored(out)

    def stored(out: str = "out"):
        folder = tmp_path / out / "x"
        results = json.loads((folder / "results.json").read_text(encoding="utf-8"))
        return results | {"report": (folder / "report.md").read_text(encoding="utf-8")}

    start.stored = stored
    return start


def _without_times(value):
    if isinstance(value, dict):
        return {
            k: _without_times(v)
            for k, v in value.items()
            if k not in ("latency_s", "add_latency_s", "started_utc", "finished_utc", "report")
        }
    return [_without_times(v) for v in value] if isinstance(value, list) else value


def test_slices_add_up_to_the_results_of_one_run(suite, backend):
    whole = suite(work=None, out="whole")
    commands, backend.commands = backend.commands, []
    backend.answers.clear()
    starts = 0
    while "stopped" in (sliced := suite("--max-seconds", "20")):
        starts += 1
        assert "not complete" in sliced["report"]
        for name, group in sliced["groups"].items():  # never a score over a part of the passes
            expected = whole["groups"][name]
            if name == "pipeline" and "canary" not in sliced["groups"]:
                expected = {k: v for k, v in expected.items() if k != "canary"}
            assert _without_times(group) == _without_times(expected)
    assert starts > 5
    assert _without_times(sliced) == _without_times(whole)
    assert whole["groups"]["canary"]["questions"][2]["passed_runs"] == 2
    assert [c.split(" ", 1)[1:] for c in backend.commands] == [
        c.split(" ", 1)[1:] for c in commands
    ]


def test_the_step_that_reaches_the_budget_is_finished_and_the_next_not_started(suite, backend):
    results = suite("--max-seconds", "3", "--only", "canary/1")
    first = ms.CANARY_QUESTIONS[0]["q"]
    assert backend.commands == ["pass-1 init", "pass-1 add", f"pass-1 {first}"]
    assert "time budget of 3 s" in results["stopped"]
    assert f"4 of {len(STEPS)} steps are done" in results["stopped"]


def test_a_killed_question_is_asked_again_and_nothing_else(suite, backend, tmp_path):
    question = ms.PIPELINE_QUESTIONS[4]["q"]
    backend.faults[question] = [KeyboardInterrupt()]
    with pytest.raises(SystemExit) as stopped:
        suite("--groups", "pipeline")
    assert stopped.value.code not in (0, None)
    assert "interrupted" in suite.stored()["stopped"]
    results = suite("--groups", "pipeline")
    assert "stopped" not in results
    counted = Counter(backend.commands)
    assert counted.pop(f"pass-1 {question}") == 2
    assert set(counted.values()) == {1}


def test_a_killed_add_goes_on_in_the_same_knowledge_base(suite, backend):
    backend.faults["add"] = [KeyboardInterrupt()]
    with pytest.raises(SystemExit):
        suite("--groups", "context-recall")
    results = suite("--groups", "context-recall")
    assert backend.commands[:3] == ["pass-1 init", "pass-1 add", "pass-1 add"]
    assert results["interrupted_adds"] == ["pipeline/1/add"]
    assert "covers only the last part" in results["report"]


def test_a_killed_init_starts_with_an_empty_folder(suite, backend, tmp_path):
    backend.faults["init"] = [KeyboardInterrupt()]
    with pytest.raises(SystemExit):
        suite("--groups", "context-recall")
    half = tmp_path / "work" / "pass-1" / "kb" / ".openkb"
    half.mkdir()
    suite("--groups", "context-recall")
    assert not half.exists()


@pytest.mark.parametrize(
    ("extra", "key"),
    [
        (["--model", "other"], "model"),
        (["--api-base", "http://127.0.0.1:10"], "api_base"),
        (["--seed", "1"], "seed"),
        (["--repeat", "4"], "repeat"),
        (["--groups", "tools"], "groups"),
        ([], "code"),
    ],
)
def test_results_of_another_run_are_refused(suite, backend, monkeypatch, extra, key):
    suite("--only", "tools/1")
    before = list(backend.commands)
    if key == "code":
        monkeypatch.setattr(ms, "code_fingerprint", lambda root: "another version")
    with pytest.raises(SystemExit, match=f"never mixed:\n  {key}:"):
        suite(*extra)
    assert backend.commands == before


def test_the_fingerprint_follows_the_code_of_the_suite_and_of_openkb(tmp_path):
    seen = {slices.code_fingerprint(tmp_path)}
    for name in ("benchmarks/canary.py", "openkb/prompts/a.md", "uv.lock"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x", encoding="utf-8")
        seen.add(slices.code_fingerprint(tmp_path))
    assert len(seen) == 4
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    assert slices.code_fingerprint(tmp_path) in seen


@pytest.mark.parametrize("content", ['{"version": 1, "ro', "[]", None])
def test_a_folder_without_a_usable_state_is_refused_and_not_changed(suite, tmp_path, content):
    work = tmp_path / "work"
    (work / "pass-1").mkdir(parents=True)
    (work / "pass-1" / "note.txt").write_text("mine", encoding="utf-8")
    if content is not None:
        (work / "state.json").write_text(content, encoding="utf-8")
    with pytest.raises(SystemExit, match="another --work folder"):
        suite()
    assert (work / "pass-1" / "note.txt").read_text(encoding="utf-8") == "mine"


def test_a_second_run_in_the_same_folder_is_refused(suite, backend, tmp_path):
    with slices.open_work(tmp_path / "work", {}):
        with pytest.raises(SystemExit, match="in use by another run"):
            suite()
    assert backend.commands == []


def test_a_knowledge_base_that_is_gone_stops_the_run_and_keeps_the_results(suite, tmp_path):
    suite("--only", "tools,pipeline/1/add")
    (tmp_path / "work" / "pass-1" / "kb").rename(tmp_path / "moved")
    with pytest.raises(SystemExit, match="knowledge base of pass 1 is gone"):
        suite()
    assert set(suite.stored()["groups"]) == {"tools"}


# --- transient errors


def _first_question(results) -> dict:
    return results["groups"]["pipeline"]["queries"][0]["runs"][0]


def test_an_answer_after_a_retry_counts_and_the_report_says_so(suite, backend):
    question = ms.PIPELINE_QUESTIONS[0]["q"]
    backend.faults[question] = [GATEWAY, REFUSED]
    results = suite("--groups", "pipeline")
    assert backend.waits == list(slices.RETRY_PAUSES)
    assert _first_question(results)["error"] is None
    entry = results["retries"]["pipeline/1/en-disk-15"]
    assert entry["answered"] is True and len(entry["errors"]) == 2
    assert "1 of them got an answer" in results["report"]


def test_an_error_that_stays_is_stored_and_costs_the_pauses_once_in_a_pass(suite, backend):
    for item in ms.PIPELINE_QUESTIONS:
        backend.faults[item["q"]] = [GATEWAY] * 99
    results = suite("--groups", "pipeline")
    pipeline = results["groups"]["pipeline"]
    assert pipeline["errors"] == pipeline["runs_total"]
    # Again in the next pass only because its `add` got an answer in between.
    assert backend.waits == list(slices.RETRY_PAUSES) * 3
    assert list(results["retries"]) == [f"pipeline/{n}/en-disk-15" for n in (1, 2, 3)]
    assert "0 of them got an answer" in results["report"]


def test_a_dead_server_costs_the_pauses_once(suite, backend):
    for item in ms.PIPELINE_QUESTIONS:
        backend.faults[item["q"]] = [REFUSED] * 99
    results = suite("--groups", "pipeline", work=None)
    assert results["groups"]["pipeline"]["runs_passed"] == 0
    # Again in the next pass only because its `add` got an answer in between.
    assert backend.waits == list(slices.RETRY_PAUSES) * 3


def test_an_add_that_failed_for_a_moment_is_done_again(suite, backend):
    failed = f"[ERROR] Compilation failed: Bad Gateway\n{ADDED.replace('Failed: 0', 'Failed: 1')}"
    backend.faults["add"] = [failed]
    results = suite("--groups", "context-recall")
    assert results["groups"]["context_recall"]["errors"] == 0
    assert results["retries"]["pipeline/1/add"]["answered"] is True


def test_without_a_server_the_run_stops_and_the_step_stays_open(suite, backend):
    question = ms.PIPELINE_QUESTIONS[0]["q"]
    backend.faults[question] = [REFUSED] * 3
    with pytest.raises(SystemExit, match="cannot be reached"):
        suite("--groups", "pipeline")
    assert backend.commands == ["pass-1 init", "pass-1 add", *[f"pass-1 {question}"] * 3]
    results = suite("--groups", "pipeline")
    assert results["groups"]["pipeline"]["errors"] == 0


def test_a_step_that_never_reaches_the_server_does_not_block_the_run_for_ever(suite, backend):
    backend.faults[ms.PIPELINE_QUESTIONS[0]["q"]] = [REFUSED] * 6
    with pytest.raises(SystemExit):
        suite("--groups", "pipeline")
    results = suite("--groups", "pipeline")
    assert results["groups"]["pipeline"]["errors"] == 1
    assert len(results["retries"]["pipeline/1/en-disk-15"]["errors"]) == 6


def test_attempts_are_counted_over_all_starts(suite, backend):
    step = "pipeline/1/en-disk-15"
    backend.faults[ms.PIPELINE_QUESTIONS[0]["q"]] = [GATEWAY] * 99
    assert "retries" not in suite("--only", step, "--max-seconds", "3")  # ends after one attempt
    assert "retries" not in suite("--only", step, "--max-seconds", "1")
    results = suite("--only", step, "--max-seconds", "1")
    assert len(results["retries"][step]["errors"]) == 3
    assert backend.waits == []


@pytest.mark.parametrize(
    ("text", "again"),
    [
        ("URLError: <urlopen error [Errno 111] Connection refused>", True),
        ("HTTPError: HTTP Error 502: Bad Gateway", True),
        ("litellm.ServiceUnavailableError: x", True),
        ("Error code: 504 - {}", True),
        ("TimeoutError: timed out", True),
        ("litellm.Timeout: APITimeoutError - Request timed out.", True),
        ("exit=124 timed out after 3600 s", False),  # the limit of the suite itself
        ("HTTPError: HTTP Error 500: Internal Server Error", False),
        ("Max turns (50) exceeded", False),
        ("ValueError: no message in the answer: 502 tokens", False),
    ],
)
def test_which_errors_are_tried_again(text, again):
    assert bool(slices.TRANSIENT_RE.search(text)) is again


HALF = f"[ERROR] Compilation failed: Bad Gateway\n{ADDED.replace('Failed: 0', 'Failed: 7')}"
SLOW = f"[ERROR] Compilation failed: Request timed out\n{ADDED.replace('Failed: 0', 'Failed: 1')}"


@pytest.mark.parametrize("fault", [HALF, REFUSED])
def test_no_question_is_asked_after_an_add_without_a_server(suite, backend, fault):
    """However many starts meet the outage, a healthy server gets the add done (#1044)."""
    backend.faults["add"] = [fault] * 9
    for _ in range(3):
        with pytest.raises(SystemExit, match="the model server .*pipeline/1/add"):
            suite("--groups", "pipeline")
        results = suite.stored()
        assert results["groups"] == {} and "not complete" in results["report"]
    assert set(backend.commands) == {"pass-1 init", "pass-1 add"}
    results = suite("--groups", "pipeline")
    assert results["groups"]["pipeline"]["errors"] == 0
    assert len(results["retries"]["pipeline/1/add"]["errors"]) == 9
    assert results["interrupted_adds"] == ["pipeline/1/add"]  # the time is of the last part


def test_without_a_work_folder_such_a_run_can_go_on_too(suite, backend, tmp_path, capsys):
    backend.faults["add"] = [REFUSED] * 3
    with pytest.raises(SystemExit, match="cannot be reached"):
        suite("--groups", "pipeline", work=None)
    folder = capsys.readouterr().out.split("--work ")[1].split()[0]
    assert "stopped" not in suite("--groups", "pipeline", work=folder)


def test_a_model_that_is_too_slow_for_a_document_still_gets_a_result(suite, backend):
    backend.faults["add"] = [SLOW] * 3
    results = suite("--groups", "pipeline")
    assert results["groups"]["pipeline"]["add_ok_runs"] == 2
    assert "stopped" not in results


@pytest.mark.parametrize("faults", [[REFUSED] * 3 + [SLOW], [HALF, HALF, SLOW], [SLOW, HALF, HALF]])
def test_an_outage_uses_up_no_attempt_of_an_add(suite, backend, faults):
    backend.faults["add"] = list(faults)
    with pytest.raises(SystemExit):
        suite("--groups", "pipeline")
    results = suite("--groups", "pipeline")
    assert results["groups"]["pipeline"]["add_ok_runs"] == 3
    assert results["retries"]["pipeline/1/add"].keys() == {"errors", "answered"}


def test_an_outage_that_only_the_log_names_is_seen(tmp_path, monkeypatch):
    """A document can be half written with a warning, next to one with another error."""
    out = "[ERROR] onboarding.md: HTTP 400\n[WARN] 3 pages planned but only 0 written\n"
    log = "x\nlitellm.APIError: Server disconnected\ny\n"
    monkeypatch.setattr(ms, "_run_cli", lambda *_: (1, out + HALF.split("\n")[1], log))
    error = ms._add_fixtures(tmp_path, {})[1]
    assert "HTTP 400" in error and slices.OUTAGE_RE.search(error)


def test_redo_errors_opens_the_steps_with_an_error_and_no_other(suite, backend, capsys):
    question, step = ms.PIPELINE_QUESTIONS[0]["q"], "pipeline/1/en-disk-15"
    backend.faults[question] = [GATEWAY] * 3
    before = suite("--groups", "pipeline")
    assert before["groups"]["pipeline"]["errors"] == 1
    backend.commands.clear()
    capsys.readouterr()
    assert suite("--groups", "pipeline", "--redo-errors", "--only", "pipeline/2") == before
    assert "open again: nothing" in capsys.readouterr().out
    assert suite("--groups", "pipeline", "--redo-errors") == before  # no step, no report
    assert f"open again: {step}\n" in capsys.readouterr().out
    assert backend.commands == []
    backend.faults[question] = [GATEWAY]  # the count of attempts begins anew
    results = suite("--groups", "pipeline")
    assert backend.commands == [f"pass-1 {question}"] * 2
    assert results["groups"]["pipeline"]["errors"] == 0
    assert len(results["retries"][step]["errors"]) == 4 and results["retries"][step]["answered"]


def test_redo_errors_opens_the_questions_that_build_on_an_add(suite, backend):
    """A question that fails now is no longer counted as answered."""
    item = ms.PIPELINE_QUESTIONS[1]
    question, step = item["q"], ms._question_name(1, item)
    backend.faults["add"] = [SLOW] * 3
    backend.faults[question] = [GATEWAY]
    whole = suite()
    assert whole["groups"]["pipeline"]["add_ok_runs"] == 2 and whole["retries"][step]["answered"]
    suite("--redo-errors")
    backend.commands.clear()
    backend.faults[question] = [GATEWAY] * 3
    results = suite()
    assert results["groups"]["pipeline"]["add_ok_runs"] == 3
    assert backend.commands[0] == "pass-1 add"
    assert len(backend.commands) == 3 + len(ms.PIPELINE_QUESTIONS) + len(ms.CANARY_QUESTIONS)
    assert all(command.startswith("pass-1 ") for command in backend.commands)
    assert results["retries"][step]["answered"] is False
    suite("--redo-errors")
    assert suite()["groups"]["pipeline"]["errors"] == 0


def test_redo_errors_does_not_hide_a_changed_or_missing_knowledge_base(suite, backend, tmp_path):
    backend.faults["add"] = [SLOW] * 3
    suite("--groups", "pipeline")
    kb, state = tmp_path / "work" / "pass-1" / "kb", tmp_path / "work" / "state.json"
    before = json.loads(state.read_text(encoding="utf-8"))["rows"]
    kb.rename(tmp_path / "moved")
    with pytest.raises(SystemExit, match="pass 1 is gone: nothing is changed"):
        suite("--groups", "pipeline", "--redo-errors")
    assert json.loads(state.read_text(encoding="utf-8"))["rows"] == before
    (tmp_path / "moved").rename(kb)
    suite("--groups", "pipeline", "--redo-errors")
    (kb / "wiki" / "summaries" / "server-setup.md").unlink()
    with pytest.raises(SystemExit, match="pass 1 was changed"):
        suite("--groups", "pipeline")


def test_redo_errors_needs_the_folder_of_the_run(suite, backend, capsys):
    with pytest.raises(SystemExit):
        suite("--redo-errors", work=None)
    assert "--redo-errors needs the --work folder" in capsys.readouterr().err
    assert backend.commands == []


# --- the folder of the run


@pytest.mark.parametrize("change", ["edited", "emptied"])
def test_a_knowledge_base_changed_between_two_slices_stops_the_run(
    suite, backend, tmp_path, change
):
    suite("--only", "pipeline/1/add")
    wiki = tmp_path / "work" / "pass-1" / "kb" / "wiki"
    (wiki / "log.md").write_text("a question", encoding="utf-8")  # `openkb query` does it
    suite("--only", "pipeline/1/en-disk-15")
    page = wiki / "summaries" / "server-setup.md"
    page.write_text("other", encoding="utf-8") if change == "edited" else page.unlink()
    backend.commands.clear()
    with pytest.raises(SystemExit, match="pass 1 was changed after `add`"):
        suite()
    assert not any(command.startswith("pass-") for command in backend.commands)


@pytest.mark.parametrize(
    "damage",
    [
        {"rows": None},
        {"rows": []},
        {"retries": 3},
        {"bases": ""},
        {"rows": {"a/1/b": 3}},
        {"retries": {"a/1/b": {}}},
    ],
)
def test_a_damaged_state_gives_a_message(suite, backend, tmp_path, damage):
    suite("--only", "tools")
    path = tmp_path / "work" / "state.json"
    state = json.loads(path.read_text(encoding="utf-8")) | damage
    path.write_text(json.dumps({k: v for k, v in state.items() if v is not None}), encoding="utf-8")
    with pytest.raises(SystemExit, match="cannot be read"):
        suite()


def test_the_stored_state_holds_no_address(suite, backend, tmp_path):
    question = ms.PIPELINE_QUESTIONS[0]["q"]
    address = "http://192.168.0.58:11434"
    backend.faults[question] = [f"[ERROR] {address} Bad Gateway"] * 3
    suite("--groups", "pipeline", base=address)
    text = (tmp_path / "work" / "state.json").read_text(encoding="utf-8")
    assert "Bad Gateway" in text and "192.168.0.58" not in text


def test_a_failed_write_keeps_the_last_state(suite, backend, tmp_path, monkeypatch):
    suite("--only", "tools")
    path = tmp_path / "work" / "state.json"
    before = path.read_bytes()

    real = locks._replace_with_retry

    def full(source, target):
        if target.name == "state.json":
            raise OSError("No space left on device")
        real(source, target)

    monkeypatch.setattr(locks, "_replace_with_retry", full)
    with pytest.raises(OSError, match="No space"):
        suite()
    assert path.read_bytes() == before


def test_sigterm_ends_a_slice_as_ctrl_c_does(suite, backend, monkeypatch):
    before = signal.getsignal(signal.SIGTERM)

    def killed(*_args, **_kwargs):
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)

    with monkeypatch.context() as patch:
        patch.setattr(ms, "_run_cli", killed)
        with pytest.raises(SystemExit, match="it was interrupted"):
            suite("--groups", "tools,pipeline")
    assert set(suite.stored()["groups"]) == {"tools"}
    assert signal.getsignal(signal.SIGTERM) is before


# --- parts of a run


def test_a_single_question_is_done_with_what_it_builds_on(suite, backend):
    results = suite("--only", "pipeline/2/uk-vlan-100")
    question = next(
        q["q"] for q in ms.PIPELINE_QUESTIONS if ms._question_name(2, q) == "pipeline/2/uk-vlan-100"
    )
    assert backend.commands == ["pass-2 init", "pass-2 add", f"pass-2 {question}"]
    assert results["groups"] == {} and "not complete" in results["report"]


def test_a_group_done_alone_is_published_alone(suite):
    results = suite("--only", "canary")
    assert set(results["groups"]) == {"context_recall", "canary"}
    assert results["groups"]["canary"]["repeat"] == 3
    assert "stopped" in results


def test_a_dropped_test_leaves_the_aggregate_and_nothing_else_changes(suite, backend):
    suite("--only", "tools,pipeline/1")
    before = len(backend.commands)
    results = suite("--drop", "pipeline/en-disk-15,tools/t06-list")
    assert not any(ms.PIPELINE_QUESTIONS[0]["q"] in c for c in backend.commands[before:])
    assert not any(
        c.startswith(("tools", "pass-1 init", "pass-1 add")) for c in backend.commands[before:]
    )
    pipeline, tools = results["groups"]["pipeline"], results["groups"]["tools"]
    assert pipeline["total"] == len(ms.PIPELINE_QUESTIONS) - 1
    assert "t06-list" not in {row["id"] for row in tools["scenarios"]}
    assert tools["total"] == len(ms.SCENARIOS) - 1
    assert "stopped" not in results
    assert "Tests left out of this run" in results["report"]
    assert suite()["dropped"] == ["pipeline/en-disk-15", "tools/t06-list"]


@pytest.mark.parametrize(
    "extra", [["--only", "pipeline/4"], ["--drop", "pipeline/add"], ["--drop", "tools"]]
)
def test_a_name_that_selects_nothing_is_refused(suite, backend, extra):
    with pytest.raises(SystemExit) as stopped:
        suite(*extra)
    assert extra[1] in str(stopped.value)
    assert backend.commands == []


def test_every_step_has_a_name_of_its_own():
    assert len(set(STEPS)) == len(STEPS)


def test_list_shows_the_state_of_every_step_and_does_none(suite, backend, capsys):
    suite("--only", "tools/1")
    before = list(backend.commands)
    capsys.readouterr()
    suite("--list")
    lines = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert [name for _, name in lines] == STEPS
    assert {name for kept, name in lines if kept == "done"} == {
        name for name in STEPS if name.startswith("tools/1/")
    }
    assert backend.commands == before


def test_without_a_work_folder_an_interrupted_run_can_go_on(suite, backend, tmp_path, capsys):
    backend.faults[ms.CANARY_QUESTIONS[0]["q"]] = [KeyboardInterrupt()]
    with pytest.raises(SystemExit):
        suite("--groups", "canary", work=None)
    (kept,) = tmp_path.glob("openkb-bench-*")
    assert f"--work {kept}" in capsys.readouterr().out
    assert "stopped" not in suite("--groups", "canary", work=kept.name)
    assert backend.commands.count("pass-1 add") == 1
    suite("--groups", "canary", work=None)
    assert list(tmp_path.glob("openkb-bench-*")) == [kept]
