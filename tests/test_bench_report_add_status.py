"""A benchmark report says "add: ok" only when its stored log does (#873)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmarks.model_suite import parse_add_summary

_DOCS = Path(__file__).resolve().parent.parent / "docs" / "local-llm"
_REPORTS = sorted(path.parent for path in _DOCS.glob("*/*/results.json"))


def _summaries(value: object) -> list[dict[str, int]]:
    """Every ``openkb add`` summary that the stored logs of a run hold."""
    if isinstance(value, dict):
        found = []
        for key, item in value.items():
            if key == "add_log_excerpt":
                found += [summary] if (summary := parse_add_summary(str(item))) else []
            else:
                found += _summaries(item)
        return found
    if isinstance(value, list):
        return [summary for item in value for summary in _summaries(item)]
    return []


def test_there_are_reports_to_check():
    assert _REPORTS


@pytest.mark.parametrize("run", _REPORTS, ids=lambda run: run.name)
def test_add_status_matches_the_log(run):
    stored = json.loads((run / "results.json").read_text(encoding="utf-8"))
    report = (run / "report.md").read_text(encoding="utf-8").lower()
    failed = sum(summary["failed"] for summary in _summaries(stored))

    if failed:
        assert "add: ok" not in report
        assert "add: failed" in report
