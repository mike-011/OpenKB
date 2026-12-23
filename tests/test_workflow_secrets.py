"""Secret-surface guards for the notification workflows (#249, #389).

What ``OPENKB_COMMON_PAT`` must be able to do -- and nothing more:

* READ the project board (``read:project``): the watcher's GraphQL snapshot;
* READ AND WRITE the contents of the private state repository:
  ``scripts/state_repo.py`` restores the delivery state with a ``GET`` and
  saves it with a ``PUT`` on every tick. For a classic PAT that is the
  ``repo`` scope. Narrowing the token to ``read:project`` alone breaks the
  state restore/save steps and with them every status-change alert;
* no package, workflow or admin scopes.

It is a single-purpose token, NOT a read-only one. Invariants pinned here:

* the token is injected into exactly ONE workflow -- the board watcher
  (``board-watch.yml``), which only the schedule/owner dispatches;
* never into ``telegram-task-notify.yml``: its ``issues: [opened]`` job runs
  code from the default branch and is triggerable by anyone on the internet,
  so a token that can write the state repository must not ride along (least
  privilege);
* the watcher steps that restore and save the state DO receive it, and the
  save path really writes with it;
* the docs contract: ``docs/task-events-notify.md`` names both the board
  read and the state-repository write, and claims no package scopes; no
  notification file describes the token as read-only.
"""

import importlib.util
import re
from datetime import datetime, timezone
from pathlib import Path

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[1]
_WORKFLOWS_DIR = _REPO_ROOT / ".github" / "workflows"
_DOC = _REPO_ROOT / "docs" / "task-events-notify.md"
# Built from fragments on purpose: literal secret-looking names can be
# silently mangled in agent tool transcripts (byte-check after editing).
_BOARD_TOKEN_ENV = "OPENKB" + "_COMMON_PAT"
_BOARD_TOKEN_SECRET = "${{ secrets." + _BOARD_TOKEN_ENV + " }}"

# Wordings that describe the token as unable to write ("not a read-only
# token" is the correction itself and does not count).
_READ_ONLY_TOKEN_RE = re.compile(
    r"(?<!not a )read-only\s+(board\s+)?token|token[^.\n]{0,80}never\s+writes|never\s+writes\)",
    re.IGNORECASE,
)
# Every file that documents the token for a maintainer.
_TOKEN_DOCUMENTATION = (
    Path(__file__).resolve(),
    _WORKFLOWS_DIR / "board-watch.yml",
    _WORKFLOWS_DIR / "telegram-task-notify.yml",
    _REPO_ROOT / "scripts" / "state_repo.py",
    _REPO_ROOT / "scripts" / "task_events.py",
    _DOC,
)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _state_repo_module():
    spec = importlib.util.spec_from_file_location(
        "state_repo_for_secrets", _REPO_ROOT / "scripts" / "state_repo.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _watcher_steps() -> list[dict]:
    data = yaml.safe_load(_text(_WORKFLOWS_DIR / "board-watch.yml"))
    return [step for job in data["jobs"].values() for step in job.get("steps", [])]


def test_issues_notify_workflow_does_not_inject_the_board_token():
    """Anyone can open an issue -- that job must not receive a board token."""
    assert _BOARD_TOKEN_ENV not in _text(_WORKFLOWS_DIR / "telegram-task-notify.yml")


def test_board_token_is_confined_to_the_watcher_workflow():
    """Exactly one workflow carries the board token: board-watch.yml."""
    carriers = sorted(
        path.name for path in _WORKFLOWS_DIR.glob("*.yml") if _BOARD_TOKEN_ENV in _text(path)
    )
    assert carriers == ["board-watch.yml"]


def test_docs_spec_the_board_token_board_read_plus_state_repository_write():
    """The docs name both abilities the token needs and no package scopes."""
    doc = " ".join(_text(_DOC).split())
    assert "read:project" in doc
    assert "read/write `contents` on the private state repository" in doc
    assert "write:packages" not in doc
    assert "delete:packages" not in doc


def test_state_restore_and_save_steps_receive_the_board_token():
    """The real requirement: both state steps authenticate with the token."""
    by_mode = {
        mode: [s for s in _watcher_steps() if f"state_repo.py {mode}" in str(s.get("run", ""))]
        for mode in ("restore", "save")
    }
    for mode, steps in by_mode.items():
        assert len(steps) == 1, f"exactly one `state_repo.py {mode}` step expected"
        assert steps[0].get("env", {}).get(_BOARD_TOKEN_ENV) == _BOARD_TOKEN_SECRET, mode


def test_state_save_writes_with_the_board_token(tmp_path, monkeypatch):
    """``save`` issues a PUT carrying the token: a read-only token cannot work."""
    sr = _state_repo_module()
    calls: list[tuple[str, str, str]] = []

    def fake_api(token, method, path, payload=None):
        calls.append((token, method, path))
        return (200, {}) if path.endswith("/example-state") or method == "PUT" else (404, {})

    monkeypatch.setattr(sr, "_api", fake_api)
    local = tmp_path / "state.json"
    local.write_text("{}", encoding="utf-8")
    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    sr.save("board-token", "example-org/example-state", "s/state.json", local, now)
    puts = [call for call in calls if call[1] == "PUT"]
    assert puts == [
        ("board-token", "PUT", "/repos/example-org/example-state/contents/s/state.json")
    ]


def test_token_documentation_names_the_write_requirement():
    """This module, the state script and the docs all say the token writes."""
    assert "READ AND WRITE the contents of the private state repository" in (__doc__ or "")
    state_doc = _state_repo_module().__doc__ or ""
    assert "read AND write" in state_doc
    assert "read:project" in state_doc


def test_no_documentation_calls_the_board_token_read_only():
    """Following a "read-only token" spec breaks state restore/save (#389)."""
    offenders = []
    for path in _TOKEN_DOCUMENTATION:
        text = _text(path)
        if path == Path(__file__).resolve():
            text = text.split('"""', 2)[1]  # the module docstring, not this test's regex
        if _READ_ONLY_TOKEN_RE.search(text):
            offenders.append(path.name)
    assert offenders == []


def test_state_repo_docstring_describes_the_per_message_save_contract():
    """save runs after a failed notify step too -- progress is per message."""
    state_doc = _state_repo_module().__doc__ or ""
    assert "Runs only on success" not in " ".join(state_doc.split())
    assert "re-delivers its batch" not in " ".join(state_doc.split())
    assert "per delivered message" in " ".join(state_doc.split())
    save_steps = [s for s in _watcher_steps() if "state_repo.py save" in str(s.get("run", ""))]
    assert "!cancelled()" in str(save_steps[0].get("if", ""))
    assert "success()" not in str(save_steps[0].get("if", ""))
