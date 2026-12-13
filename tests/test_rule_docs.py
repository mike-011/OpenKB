"""Rule-document lint: the checks run on every merge result (#168, #185).

`ci.yml` used to trigger on push to `main` only, so a squash merge into the
protected `dev` left its result unchecked — 97642ca (#44) merged with a
failing test and da53e16 had to restore green afterwards. Review #162 filed
this as finding #185.

This test pins the trigger: both protected branches are in the push filter,
and every push run gets its own concurrency group, so the next merge cannot
cancel its predecessor's evidence.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]

# The branch filter of ci.yml's push trigger — where merge results land.
# (Comments may sit between `push:` and `branches:`.)
_PUSH_BRANCHES_RE = re.compile(r"push:\s*\n(?:\s*#[^\n]*\n)*\s*branches:\s*\[([^\]]*)\]")


def test_checks_run_on_the_merge_result() -> None:
    workflow = (_REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    push = _PUSH_BRANCHES_RE.search(workflow)
    assert push, "ci.yml must run the checks on push to the protected branches"
    for branch in ("main", "dev"):
        assert f'"{branch}"' in push.group(1), f"merge results on {branch} are never checked"
    # Each merge-result run must run to completion: push runs may not share
    # a concurrency group, or the next merge would cancel its predecessor's
    # evidence.
    assert "github.event_name == 'push' && github.run_id" in workflow
