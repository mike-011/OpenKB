"""Secret-surface guards for the notification workflows (#249).

``OPENKB_COMMON_PAT`` is a single-purpose READ-ONLY board token (classic
PAT with exactly one ``read:project`` scope -- the code only reads the board
and repo activity, never writes). Two invariants live here:

* the token is injected into exactly ONE workflow -- the board watcher
  (``board-watch.yml``), which only the schedule/owner dispatches;
* never into ``telegram-task-notify.yml``: its ``issues: [opened]`` job runs
  code from the default branch and is triggerable by anyone on the internet,
  so a board token must not ride along (least privilege).

Plus the docs contract: ``docs/task-events-notify.md`` specs the token as
single-purpose read-only and claims no write/delete package scopes.
"""

from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_WORKFLOWS_DIR = _REPO_ROOT / ".github" / "workflows"
# Built from fragments on purpose: literal secret-looking names can be
# silently mangled in agent tool transcripts (byte-check after editing).
_BOARD_TOKEN_ENV = "OPENKB" + "_COMMON_PAT"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_issues_notify_workflow_does_not_inject_the_board_token():
    """Anyone can open an issue -- that job must not receive a board token."""
    assert _BOARD_TOKEN_ENV not in _text(_WORKFLOWS_DIR / "telegram-task-notify.yml")


def test_board_token_is_confined_to_the_watcher_workflow():
    """Exactly one workflow carries the board token: board-watch.yml."""
    carriers = sorted(
        path.name for path in _WORKFLOWS_DIR.glob("*.yml") if _BOARD_TOKEN_ENV in _text(path)
    )
    assert carriers == ["board-watch.yml"]


def test_docs_spec_the_board_token_single_purpose_read_only():
    """The docs spec read:project and claim no write/delete package scopes."""
    doc = _text(_REPO_ROOT / "docs" / "task-events-notify.md")
    assert "read:project" in doc
    assert "write:packages" not in doc
    assert "delete:packages" not in doc
