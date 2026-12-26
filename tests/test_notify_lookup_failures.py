"""A failed GitHub lookup never costs the Telegram alert (#775).

No real traffic: ``urllib.request.urlopen`` is replaced by a stand-in that fails
for GitHub and records what is sent to Telegram. Waits are recorded, not slept.
"""

from __future__ import annotations

import http.client
import importlib.util
import io
import json
import sys
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


te = _load("task_events_lookup", "scripts/task_events.py")
tn = _load("telegram_notify_lookup", ".github/scripts/telegram_notify.py")

RUN = {
    "html_url": "https://github.com/o/r/actions/runs/5",
    "run_number": 9,
    "head_sha": "abc",
    "conclusion": "failure",
    "name": "CI",
}


def _http_error(code: int):
    def make(url: str) -> BaseException:
        return urllib.error.HTTPError(url, code, "x", Message(), io.BytesIO(b"{}"))

    return make


FAILURES = {
    "read timeout": lambda url: TimeoutError("The read operation timed out"),
    "connection reset": lambda url: ConnectionResetError("reset by peer"),
    "cut-off answer": lambda url: http.client.IncompleteRead(b"{"),
    "not JSON": lambda url: io.BytesIO(b"<html>"),
    "HTTP 502": _http_error(502),
}


class Network:
    """Stand-in for ``urlopen``: GitHub fails *times* times, then answers."""

    def __init__(self, fail, answer=None, times: int = 10**6):
        self.fail, self.answer, self.times = fail, answer, times
        self.asked: list[str] = []
        self.sent: list[str] = []
        self.waits: list[float] = []

    def __call__(self, request, timeout=None):
        if request.full_url.startswith("https://api.telegram.org/"):
            self.sent.append(json.loads(request.data)["text"])
            return io.BytesIO(b'{"ok": true, "result": {"message_id": 1}}')
        self.asked.append(request.full_url)
        if len(self.asked) <= self.times:
            result = self.fail(request.full_url)
            if isinstance(result, BaseException):
                raise result
            return result
        return io.BytesIO(json.dumps(self.answer).encode())


@pytest.fixture
def network(monkeypatch):
    def wire(*args, **kwargs) -> Network:
        net = Network(*args, **kwargs)
        monkeypatch.setattr(urllib.request, "urlopen", net)
        monkeypatch.setattr(time, "sleep", net.waits.append)
        return net

    if "github_api" in sys.modules:  # the time lost so far belongs to one process
        monkeypatch.setattr(sys.modules["github_api"], "_lost_seconds", 0.0)
    for name in ("DRY_RUN", "TELEGRAM_THREAD_ID", "TELEGRAM_PROD_URL", "TITLE", "BUILD_EVENT"):
        monkeypatch.delenv(name, raising=False)
    env = {
        "TELEGRAM_BOT_TOKEN": "bot",
        "TELEGRAM_CHAT_ID": "-1001234567890",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_TOKEN": "t",
        "RUN_ID": "5",
        "RUN_URL": RUN["html_url"],
        "RUN_NUMBER": "9",
        "HEAD_SHA": "abc",
        "CONCLUSION": "failure",
        "DISPLAY_TITLE": "fix: something",
        "ISSUE_NUMBER": "7",
        "ISSUE_TITLE": "A new ticket",
        "ISSUE_URL": "https://github.com/o/r/issues/7",
        "OPENKB_COMMON_PAT": "pat",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return wire


@pytest.mark.parametrize("kind", FAILURES)
def test_the_ci_alert_is_sent_without_the_looked_up_lines(network, kind):
    net = network(FAILURES[kind])
    assert tn.main([]) == 0
    assert len(net.sent) == 1
    assert "failure" in net.sent[0] and "fix: something" in net.sent[0]
    assert "PR #" not in net.sent[0]


@pytest.mark.parametrize("kind", FAILURES)
def test_the_new_issue_message_says_no_status(network, kind):
    net = network(FAILURES[kind])
    assert te.main(["new-issue"]) == 0
    assert len(net.sent) == 1
    assert "A new ticket" in net.sent[0] and "no status" in net.sent[0]


@pytest.mark.parametrize("kind", ["read timeout", "HTTP 502"])
def test_a_lookup_that_works_at_the_second_try_is_used(network, kind):
    net = network(FAILURES[kind], answer=RUN, times=1)
    assert tn.fetch_run("o/r", "5", "t") == RUN
    assert len(net.asked) == 2 and len(net.waits) == 1


@pytest.mark.parametrize("code", [401, 404])
def test_a_permanent_answer_is_not_asked_again(network, code):
    net = network(_http_error(code))
    assert tn.github_json("/repos/o/r/x", "t") == []
    assert tn.github_status_json("/repos/o/r/x", "t") == (code, None)
    assert len(net.asked) == 2 and net.waits == []


def test_failing_lookups_leave_the_job_time_to_send(network, monkeypatch):
    # The job ends after five minutes. A GitHub that hangs must not use them up:
    # every request below takes its full time limit on a fake clock.
    now = [0.0]
    net = network(FAILURES["read timeout"])
    hang = net.__call__

    def slow(request, timeout=None):
        if not request.full_url.startswith("https://api.telegram.org/"):
            now[0] += timeout
        return hang(request, timeout)

    monkeypatch.setattr(urllib.request, "urlopen", slow)
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    for _ in range(20):
        assert tn.github_json("/repos/o/r/x", "t") == []
    assert now[0] <= 50
    assert tn.main([]) == 0
    assert len(net.sent) == 1 and now[0] <= 50
