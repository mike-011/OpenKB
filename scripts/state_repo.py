"""Persist the board-watch state file in a PRIVATE state repository (#228).

Why not ``actions/cache``: cache entries created on ``main`` are restorable by
pull request workflows, and the state file carries every board item's title
and URL -- the full board walked out through any pull request (review #162,
part 2, finding #250). The state repository is private, so the snapshot is
readable only with ``OPENKB_COMMON_PAT``, which never leaves the watcher job.

Two subcommands, called from ``.github/workflows/board-watch.yml``:

- ``restore`` -- copy the state file from the state repository's default
  branch into the workspace. No file there = a BASELINE run: silent state
  initialization, no notifications of any kind.
- ``save`` -- push the workspace file back with a ``PUT`` (create or update;
  the blob ``sha`` of the current file rides along on updates). Runs whenever
  the job produced a state file and this is not a dry run -- INCLUDING after
  a failed notify step (the workflow step's ``if``: not cancelled, not a dry
  run, state file present). ``scripts/task_events.py`` advances the file per
  delivered message (#204): a message is recorded only after Telegram
  confirmed it, so a run that fails on message k saves 1..k-1 as delivered
  and the next tick resumes at k -- nothing is dropped and nothing already
  confirmed is sent again. If the save itself fails, the next tick re-sends
  what this one delivered (a duplicate, never a loss).

A missing or unreachable state repository fails LOUDLY with the one-command
fix: a silent fallback would turn every tick into a baseline run and lose
moves without a trace.

Token: ``OPENKB_COMMON_PAT`` must be able to read AND write the contents of
the state repository (``restore`` reads, ``save`` writes) -- for a classic
PAT that is the ``repo`` scope, next to the ``read:project`` the watcher
needs for the board. It is NOT a read-only token: narrowed to
``read:project`` alone, both subcommands fail and every status-change alert
stops. No package, workflow or admin scopes are needed.

Env: ``OPENKB_COMMON_PAT`` (required, see above),
``STATE_REPOSITORY`` (default ``mike-011/openkb-board-state`` -- the owner's
private state repository), ``STATE_PATH`` (default
``board-state/state.json`` -- the same relative path in the workspace AND in
the state repository).

The JSON shape inside the file is owned by ``scripts/task_events.py``; this
script moves opaque bytes and prints no state content. Tests:
``tests/test_state_repo.py``.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

GITHUB_API = "https://api.github.com"

# The owner's private state repository (same identifier class as
# scripts/task_events.py's watched owner/repository constants).
DEFAULT_STATE_REPOSITORY = "mike-011/openkb-board-state"
DEFAULT_STATE_PATH = "board-state/state.json"


# --- pure helpers -----------------------------------------------------------


def encode_content(data: bytes) -> str:
    """File bytes -> the contents API's base64 ``content`` field."""
    return base64.b64encode(data).decode("ascii")


def decode_content(text: str) -> bytes:
    """The contents API's ``content`` field -> file bytes.

    The API wraps base64 at 60 columns with newlines; whitespace is dropped
    before decoding so the round-trip is exact.
    """
    return base64.b64decode("".join(str(text).split()))


def parse_contents(body: object) -> tuple[bytes | None, str | None]:
    """``(file bytes, blob sha)`` from a contents-API 200 response body.

    ``(None, None)`` when the body carries no usable ``content`` -- the
    caller then treats the file as absent.
    """
    if not isinstance(body, Mapping):
        return None, None
    raw = body.get("content")
    data = decode_content(str(raw)) if raw else None
    sha = body.get("sha")
    return data, str(sha) if sha else None


def missing_repository_error(repository: str) -> str:
    """The loud, actionable error for a missing/unreachable state repository."""
    return (
        f"board state repository {repository} is missing or unreachable with "
        f"OPENKB_COMMON_PAT. Create it (one command, owner) and keep it PRIVATE "
        f"-- it holds the board snapshot:\n"
        f"  gh repo create {repository} --private\n"
        f"If it already exists, grant the token read/write access to it."
    )


def commit_message(now: datetime) -> str:
    """State-repo commit message: a timestamp only, never state content."""
    stamp = now.astimezone(timezone.utc).isoformat()
    return f"board-watch: state snapshot {stamp}"


# --- flows (network via _api; unit-tested with a stub) -----------------------


def _require_repository(token: str, repository: str) -> None:
    """Fail loudly unless the state repository is reachable with this token."""
    status, _body = _api(token, "GET", f"/repos/{repository}")
    if status != 200:
        raise SystemExit(missing_repository_error(repository))


def restore(token: str, repository: str, repo_path: str, local_path: str | Path) -> str:
    """Copy the state file from the state repository into the workspace.

    Returns ``"restored"`` or ``"baseline"`` (no file there -- the caller
    stays silent and just records the board). Raises ``SystemExit`` loudly
    on anything unexpected. Prints one summary line, never state content.
    """
    _require_repository(token, repository)
    status, body = _api(token, "GET", f"/repos/{repository}/contents/{repo_path}")
    if status == 404:
        print(f"board state: none in {repository}:{repo_path} -- silent baseline run")
        return "baseline"
    if status != 200:
        raise SystemExit(f"board state fetch failed: HTTP {status}")
    data, _sha = parse_contents(body)
    if data is None:
        raise SystemExit(f"board state fetch failed: no usable content in {repository}:{repo_path}")
    local = Path(local_path)
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(data)
    print(f"board state: restored {len(data)} bytes from {repository}:{repo_path}")
    return "restored"


def save(
    token: str,
    repository: str,
    repo_path: str,
    local_path: str | Path,
    now: datetime,
) -> str:
    """Push the workspace state file back (create or update).

    Returns ``"created"`` or ``"updated"``; the update carries the current
    blob ``sha`` so the contents API replaces exactly the file we read.
    Raises ``SystemExit`` loudly on anything unexpected.
    """
    _require_repository(token, repository)
    local = Path(local_path)
    if not local.exists():
        raise SystemExit(f"board state file {local} is missing -- nothing to save")
    status, body = _api(token, "GET", f"/repos/{repository}/contents/{repo_path}")
    sha: str | None = None
    if status == 200:
        _data, sha = parse_contents(body)
    elif status != 404:
        raise SystemExit(f"board state fetch failed: HTTP {status}")
    data = local.read_bytes()
    payload: dict = {"message": commit_message(now), "content": encode_content(data)}
    if sha:
        payload["sha"] = sha
    status, _body = _api(token, "PUT", f"/repos/{repository}/contents/{repo_path}", payload)
    if status not in (200, 201):
        raise SystemExit(f"board state push failed: HTTP {status}")
    result = "updated" if sha else "created"
    print(f"board state: {result} {repository}:{repo_path} ({len(data)} bytes)")
    return result


# --- network (never called by the unit tests) -------------------------------


def _api(token: str, method: str, path: str, payload: Mapping | None = None) -> tuple[int, object]:
    """GitHub REST call; ``(status, parsed body)``. The token travels ONLY in
    the Authorization header and is never printed; error output shows the
    status code and response body (which carry no secrets).
    """
    request = urllib.request.Request(
        f"{GITHUB_API}{path}",
        data=json.dumps(dict(payload)).encode("utf-8") if payload is not None else None,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/vnd.github+json",
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.loads(response.read().decode("utf-8") or "{}")
            return response.status, body
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8", errors="replace") or "{}")
        except ValueError:
            body = {}
        return exc.code, body
    except urllib.error.URLError as exc:
        raise SystemExit(f"GitHub API unreachable: {exc.reason}") from None


# --- entry point ------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Persist the board-watch state file in a private state repository (#228)"
    )
    parser.add_argument("mode", choices=["restore", "save"])
    args = parser.parse_args(argv)

    env = os.environ
    token = env.get("OPENKB_COMMON_PAT", "").strip()
    if not token:
        raise SystemExit("OPENKB_COMMON_PAT is not set (repository secret)")
    repository = env.get("STATE_REPOSITORY", "").strip() or DEFAULT_STATE_REPOSITORY
    path = env.get("STATE_PATH", "").strip() or DEFAULT_STATE_PATH

    if args.mode == "restore":
        restore(token, repository, path, path)
    else:
        save(token, repository, path, path, datetime.now(timezone.utc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
