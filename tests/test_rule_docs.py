"""Rule-document lint: the checks run on every merge result (#185).

`ci.yml` used to trigger on push to `main` only, so a squash merge into the
protected `dev` left its result unchecked — 97642ca (#44) merged with a
failing test and da53e16 had to restore green afterwards. Review #162 filed
this as finding #185.

This test pins the trigger: both protected branches are in the push filter,
and every push run gets its own concurrency group, so the next merge cannot
cancel its predecessor's evidence.

The workflow is parsed as YAML, so a reformatting that keeps the meaning (a
block list, other quoting, a folded scalar) does not fail the test.
"""

from __future__ import annotations

from pathlib import Path

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[1]


def test_checks_run_on_the_merge_result() -> None:
    text = (_REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    # PyYAML follows YAML 1.1, where a bare `on` key is the boolean True.
    push = workflow[True].get("push") or {}
    branches = push.get("branches", [])
    for branch in ("main", "dev"):
        assert branch in branches, f"merge results on {branch} are never checked"
    # Each merge-result run must run to completion: push runs may not share
    # a concurrency group, or the next merge would cancel its predecessor's
    # evidence.
    group = " ".join(workflow["concurrency"]["group"].split())
    assert "github.event_name == 'push' && github.run_id" in group
