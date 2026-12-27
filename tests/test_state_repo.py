"""Regression tests for the board-watch state store (#228, review #162 part 2).

The board-watch state (a JSON snapshot of the owner's Projects v2 board plus
the last idle-warning timestamp) used to be persisted with ``actions/cache``
inside ``.github/workflows/board-watch.yml``. Cache entries created on
``main`` are restorable by pull request workflows, and the snapshot carries
every board item's title and URL -- so the full board walked out through any
pull request (review #162, part 2, finding #250).

State now lives in a PRIVATE state repository and travels through
``scripts/state_repo.py``. Three layers are pinned here:

1. pure helpers -- base64 round-trip (the contents API wraps base64 at 60
   columns), contents payload parsing, the loud missing-repository error,
   the timestamp-only commit message;
2. the restore/save flows against a stubbed GitHub API -- silent baseline on
   first run, create vs. update (blob ``sha``), fail loudly on any surprise
   and never echo state content;
3. the workflow shape -- no ``actions/cache`` anywhere, restore/save run
   through the state-repo script, save delivery progress and never on dry runs.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

_WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "board-watch.yml"

_STATE_BYTES = b'{"version": 1, "items": {}, "idle_warning_at": null}'


class _FakeApi:
    """Stand-in for ``state_repo._api``: queued ``(status, body)`` answers."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def __call__(self, token, method, path, payload=None):
        self.calls.append({"token": token, "method": method, "path": path, "payload": payload})
        assert self._responses, f"unexpected API call: {method} {path}"
        return self._responses.pop(0)


def _wrapped_base64(data: bytes) -> str:
    """The contents API's shape: base64 wrapped at 60 columns, trailing LF."""
    raw = base64.b64encode(data).decode("ascii")
    return "\n".join(raw[i : i + 60] for i in range(0, len(raw), 60)) + "\n"


def _local(tmp_path: Path) -> Path:
    return tmp_path / "board-state" / "state.json"


# --- pure helpers -----------------------------------------------------------


def test_encode_decode_round_trip():
    from scripts import state_repo

    assert state_repo.decode_content(state_repo.encode_content(_STATE_BYTES)) == _STATE_BYTES


def test_decode_content_tolerates_api_line_wraps():
    from scripts import state_repo

    assert state_repo.decode_content(_wrapped_base64(_STATE_BYTES)) == _STATE_BYTES


def test_parse_contents_reads_bytes_and_blob_sha():
    from scripts import state_repo

    body = {"content": _wrapped_base64(_STATE_BYTES), "sha": "abc123", "name": "state.json"}
    assert state_repo.parse_contents(body) == (_STATE_BYTES, "abc123")


def test_missing_repository_error_names_the_one_line_fix():
    from scripts import state_repo

    message = state_repo.missing_repository_error("example-org/example-state")
    assert "example-org/example-state" in message
    assert "gh repo create example-org/example-state --private" in message


def test_commit_message_carries_only_a_timestamp():
    from scripts import state_repo

    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    assert state_repo.commit_message(now) == "board-watch: state snapshot 2026-12-14T12:00:00+00:00"


# --- restore / save flows (stubbed GitHub API) ------------------------------


def test_restore_writes_the_state_file(tmp_path, monkeypatch):
    from scripts import state_repo

    api = _FakeApi([(200, {}), (200, {"content": _wrapped_base64(_STATE_BYTES), "sha": "abc123"})])
    monkeypatch.setattr(state_repo, "_api", api, raising=False)

    result = state_repo.restore(
        "token", "example-org/example-state", "board-state/state.json", _local(tmp_path)
    )

    assert result == "restored"
    assert _local(tmp_path).read_bytes() == _STATE_BYTES
    assert (
        api.calls[1]["path"] == "/repos/example-org/example-state/contents/board-state/state.json"
    )


def test_restore_without_file_is_a_silent_baseline(tmp_path, monkeypatch):
    from scripts import state_repo

    api = _FakeApi([(200, {}), (404, {"message": "Not Found"})])
    monkeypatch.setattr(state_repo, "_api", api, raising=False)

    result = state_repo.restore(
        "token", "example-org/example-state", "board-state/state.json", _local(tmp_path)
    )

    assert result == "baseline"
    assert not _local(tmp_path).exists()


def test_restore_fails_loud_when_the_state_repository_is_missing(tmp_path, monkeypatch):
    from scripts import state_repo

    monkeypatch.setattr(
        state_repo, "_api", _FakeApi([(404, {"message": "Not Found"})]), raising=False
    )

    with pytest.raises(SystemExit, match="gh repo create"):
        state_repo.restore(
            "token", "example-org/example-state", "board-state/state.json", _local(tmp_path)
        )
    assert not _local(tmp_path).exists()


def test_restore_never_prints_state_content(tmp_path, monkeypatch, capsys):
    from scripts import state_repo

    secret_title = "SECRET-TITLE-MARKER"
    data = f'{{"title": "{secret_title}"}}'.encode()
    api = _FakeApi([(200, {}), (200, {"content": _wrapped_base64(data), "sha": "abc123"})])
    monkeypatch.setattr(state_repo, "_api", api, raising=False)

    state_repo.restore(
        "token", "example-org/example-state", "board-state/state.json", _local(tmp_path)
    )

    assert secret_title not in capsys.readouterr().out


def test_save_creates_the_file_when_absent(tmp_path, monkeypatch):
    from scripts import state_repo

    _local(tmp_path).parent.mkdir(parents=True)
    _local(tmp_path).write_bytes(_STATE_BYTES)
    api = _FakeApi([(200, {}), (404, {"message": "Not Found"}), (201, {"content": {}})])
    monkeypatch.setattr(state_repo, "_api", api, raising=False)

    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    result = state_repo.save(
        "token", "example-org/example-state", "board-state/state.json", _local(tmp_path), now
    )

    assert result == "created"
    contents = "/repos/example-org/example-state/contents/board-state/state.json"
    assert api.calls[1]["path"] == contents  # read where restore reads
    put = api.calls[2]
    assert put["method"] == "PUT"
    assert put["path"] == contents  # ... and write to the same place
    assert put["token"] == "token"  # it has to write, so a read-only token is not enough (#389)
    assert "sha" not in put["payload"]
    assert state_repo.decode_content(put["payload"]["content"]) == _STATE_BYTES


def test_save_updates_with_the_current_blob_sha(tmp_path, monkeypatch):
    from scripts import state_repo

    _local(tmp_path).parent.mkdir(parents=True)
    _local(tmp_path).write_bytes(_STATE_BYTES)
    api = _FakeApi(
        [(200, {}), (200, {"content": _wrapped_base64(b"old"), "sha": "abc123"}), (200, {})]
    )
    monkeypatch.setattr(state_repo, "_api", api, raising=False)

    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    result = state_repo.save(
        "token", "example-org/example-state", "board-state/state.json", _local(tmp_path), now
    )

    assert result == "updated"
    assert api.calls[2]["payload"]["sha"] == "abc123"


def test_save_fails_loud_when_the_push_is_rejected(tmp_path, monkeypatch):
    from scripts import state_repo

    _local(tmp_path).parent.mkdir(parents=True)
    _local(tmp_path).write_bytes(_STATE_BYTES)
    api = _FakeApi([(200, {}), (404, {"message": "Not Found"}), (422, {"message": "sha mismatch"})])
    monkeypatch.setattr(state_repo, "_api", api, raising=False)

    now = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
    with pytest.raises(SystemExit, match="push failed"):
        state_repo.save(
            "token", "example-org/example-state", "board-state/state.json", _local(tmp_path), now
        )


# --- workflow shape ---------------------------------------------------------


def _workflow():
    data = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _steps(data):
    for job in data["jobs"].values():
        yield from job.get("steps", [])


def test_state_is_not_stored_in_actions_cache():
    """The board snapshot must never sit in a PR-restorable cache (#250, #228)."""
    for step in _steps(_workflow()):
        uses = str(step.get("uses", ""))
        assert not uses.startswith("actions/cache"), f"state in actions/cache came back: {uses}"


def test_state_flows_through_the_state_repo_script():
    """Restore and save go through scripts/state_repo.py (#228)."""
    runs = [str(step.get("run", "")) for step in _steps(_workflow())]
    assert any("scripts/state_repo.py restore" in run for run in runs), "no state restore step"
    assert any("scripts/state_repo.py save" in run for run in runs), "no state save step"


def test_state_save_keeps_delivery_progress_and_skips_dry_runs():
    """At-least-once delivery (#228, #204): the state file advances only per
    delivered message, so it is saved after a failed notify step too -- never
    on cancelled runs, dry runs, or when no state file was produced."""
    for step in _steps(_workflow()):
        if "scripts/state_repo.py save" in str(step.get("run", "")):
            condition = str(step.get("if", ""))
            assert "!cancelled()" in condition, f"progress lost on failure: {condition!r}"
            assert "!inputs.dry_run" in condition, f"save step runs on dry runs: {condition!r}"
            assert "hashFiles('board-state/**') != ''" in condition, (
                f"save step runs without a state file: {condition!r}"
            )
            return
    raise AssertionError("no state save step found")
