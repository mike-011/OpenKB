"""What a dry run of the notification scripts prints (#250).

The Actions log is public and the project board is private. So a dry run in
GitHub Actions prints numbers and counts only; a local one prints the texts.
"""

from __future__ import annotations

import importlib.util
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]


def _load(path: str):
    spec = importlib.util.spec_from_file_location(Path(path).stem, _ROOT / path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


te = _load("scripts/task_events.py")
tn = _load(".github/scripts/telegram_notify.py")

COLORS = {"MARKER-old": "GREEN", "MARKER-new": "BLUE"}


def _board(status: str) -> dict:
    def item(number: int | None) -> dict:
        url = f"https://github.com/example-org/example-repo/issues/{number}?MARKER-url"
        return {"number": number, "title": "MARKER-title", "url": url, "status": status}

    return {"a": item(8), "b": item(7), "draft": item(None)}


def _no_network(*args, **kwargs):
    raise AssertionError("a dry run must not reach the network")


def _lookup_fails(*args):
    raise RuntimeError("MARKER-error")


def _watch(monkeypatch, tmp_path) -> int:
    state = tmp_path / "state.json"
    te.save_state(state, {"version": 1, "items": _board("MARKER-old"), "idle_warning_at": None})
    monkeypatch.setenv("STATE_PATH", str(state))
    monkeypatch.setattr(te, "fetch_board_items", lambda *args: (_board("MARKER-new"), COLORS))
    idle_since = date.today() - timedelta(days=50)
    monkeypatch.setattr(te, "fetch_repo_activity", lambda *args: idle_since)
    return te.main(["watch"])


def _new_issue(monkeypatch, tmp_path) -> int:
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("ISSUE_TITLE", "MARKER-title")
    monkeypatch.setenv("ISSUE_URL", "https://github.com/example-org/example-repo/MARKER-url")
    monkeypatch.setattr(te, "fetch_board_items", _lookup_fails)
    return te.main(["new-issue"])


def _ci_alert(monkeypatch, tmp_path) -> int:
    run = {
        "html_url": "https://github.com/example-org/example-repo/actions/MARKER-url",
        "run_number": 100,
        "head_sha": "abc123",
        "head_commit": {"message": "MARKER-title\n\nMARKER-body"},
    }
    monkeypatch.setattr(tn, "fetch_run", lambda *args: run)
    monkeypatch.setattr(tn, "fetch_pr_numbers", lambda *args: [3, 107])
    monkeypatch.setenv("DISPATCH_CONTEXT", "MARKER-context")
    return tn.main([])


# script run -> the numbers and counts its log must hold
RUNS = {
    "watch": (_watch, ["messages: 3", "moved items: #7, #8", "idle warnings: 1"]),
    "new-issue": (_new_issue, ["new issue: #7", "messages: 1"]),
    "ci-alert": (_ci_alert, ["run: #100", "PRs: #3, #107", "messages: 1"]),
}


@pytest.fixture
def dry_run_env(monkeypatch):
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_PROD_URL", "TELEGRAM_THREAD_ID", "TITLE"):
        monkeypatch.delenv(name, raising=False)
    env = {
        "DRY_RUN": "true",
        "TELEGRAM_CHAT_ID": "-1001234567890",
        "TELEGRAM_DEV_URL": "http://192.168.0.77:7566",
        "OPENKB_COMMON_PAT": "fake-pat",
        "GITHUB_TOKEN": "fake-token",
        "GITHUB_REPOSITORY": "example-org/example-repo",
        "BUILD_EVENT": "workflow_dispatch",
        "RUN_ID": "5",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(urllib.request, "urlopen", _no_network)


@pytest.mark.parametrize("name", RUNS)
def test_a_dry_run_in_github_actions_prints_numbers_and_no_text(
    dry_run_env, monkeypatch, tmp_path, capsys, name
):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    run, numbers = RUNS[name]
    assert run(monkeypatch, tmp_path) == 0
    printed = capsys.readouterr()
    log = printed.out + printed.err
    assert "MARKER" not in log
    for expected in numbers:
        assert expected in log


@pytest.mark.parametrize("name", RUNS)
def test_a_local_dry_run_prints_the_text(dry_run_env, monkeypatch, tmp_path, capsys, name):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    run, _numbers = RUNS[name]
    assert run(monkeypatch, tmp_path) == 0
    out = capsys.readouterr().out
    assert "MARKER-title" in out and "MARKER-url" in out
    assert '"parse_mode": "HTML"' in out  # the payload itself
