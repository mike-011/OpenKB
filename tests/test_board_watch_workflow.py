"""Workflow-hardening checks for ``.github/workflows/board-watch.yml`` (#253).

The board watcher's ``chain`` job dispatches its successor with the default
``GITHUB_TOKEN``; every checkout in the workflow must therefore drop the
persisted credentials (``persist-credentials: false``) so no token lingers in
``.git/config`` after the checkout step -- the rule every other checkout in
``.github/workflows/`` already follows.
"""

from __future__ import annotations

from pathlib import Path

import yaml

_WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "board-watch.yml"


def test_every_checkout_persists_no_credentials():
    doc = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    checkouts = [
        step
        for job in doc["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert len(checkouts) >= 2, "watch and chain jobs must both check out"
    for step in checkouts:
        with_block = step.get("with") or {}
        assert with_block.get("persist-credentials") is False, step
