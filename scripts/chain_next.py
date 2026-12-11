"""Decide whether board-watch should dispatch its successor run (#122).

Exit code 0 = dispatch the next run, 1 = skip (another chain is already
rolling). Reads the JSON rows of recent board-watch runs from stdin
(list of {"databaseId": int, "status": str}).
"""

from __future__ import annotations

import json
import os
import sys

ACTIVE_STATUSES = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})


def should_dispatch(rows: list[dict], self_id: int) -> bool:
    """True when no OTHER run is still going to execute work."""
    for row in rows:
        if row.get("databaseId") == self_id:
            continue
        if row.get("status") in ACTIVE_STATUSES:
            return False
    return True


def main() -> int:
    rows = json.load(sys.stdin)
    self_id = int(os.environ.get("GITHUB_RUN_ID", "0"))
    dispatch = should_dispatch(rows, self_id)
    print(f"chain_next: dispatch={dispatch} (self={self_id}, rows={len(rows)})")
    return 0 if dispatch else 1


if __name__ == "__main__":
    sys.exit(main())
