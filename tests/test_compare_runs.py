"""Tests for benchmarks/compare_runs.py (#230)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmarks import compare_runs as cr

REPO_ROOT = Path(__file__).resolve().parent.parent
PUBLISHED = REPO_ROOT / "docs" / "local-llm" / "ollama" / "qwen3-14b-ctx32768" / "results.json"


def _published() -> dict:
    """A fresh copy of a real published run (the schema on ``dev``)."""
    return json.loads(PUBLISHED.read_text(encoding="utf-8"))


def _results(
    label: str = "candidate",
    *,
    harness_sha: str = "abc1234",
    model: str = "qwen3:14b",
    ctx: int = 32768,
    tools=(("t01", True), ("t02", True)),
    queries=(),
    facts=(("f1", True),),
) -> dict:
    return {
        "label": label,
        "model": model,
        "provider": "ollama_chat",
        "api_base": "http://127.0.0.1:11434",
        "ctx": ctx,
        "harness_sha": harness_sha,
        "groups": {
            "tools": {
                "scenarios": [{"id": i, "lang": "en", "pass": p} for i, p in tools],
                "score": sum(1 for _, p in tools if p),
                "total": len(tools),
            },
            "pipeline": {
                "queries": list(queries),
                "score": sum(1 for q in queries if q.get("pass")),
                "total": len(queries),
            },
            "context_recall": {
                "facts": [{"id": i, "src": "doc.md", "retained": p} for i, p in facts],
                "score": sum(1 for _, p in facts if p),
                "total": len(facts),
            },
        },
    }


def _answer(
    lang: str, text: str, *, unanswerable: bool, correct: bool, latency: float = 10.0
) -> dict:
    return {
        "q": text,
        "lang": lang,
        "unanswerable": unanswerable,
        "grounded": False,
        "correct": correct,
        "pass": correct,
        "latency_s": latency,
    }


class TestVerdict:
    def test_identical_runs_are_comparable(self) -> None:
        a = _results("a")
        diff = cr.compare(a, _results("b"))
        assert diff["verdict"] == "comparable"
        assert diff["unexpected_changes"] == []

    def test_different_harness_is_not_comparable(self) -> None:
        diff = cr.compare(_results("a", harness_sha="aaa"), _results("b", harness_sha="bbb"))
        assert diff["verdict"] == "not-comparable"

    def test_different_ctx_is_not_comparable(self) -> None:
        diff = cr.compare(_results("a", ctx=32768), _results("b", ctx=8192))
        assert diff["verdict"] == "not-comparable"


class TestFabrication:
    def test_judge_fix_stops_accepting_the_unanswerable_question(self) -> None:
        """The exact change a judge fix is supposed to produce."""
        before = _results(
            "before",
            queries=[_answer("en", "unknown-fact?", unanswerable=True, correct=True)],
        )
        after = _results(
            "after",
            queries=[_answer("en", "unknown-fact?", unanswerable=True, correct=False)],
        )
        diff = cr.compare(before, after)
        assert diff["fabricated"]["before"]
        assert diff["fabricated"]["after"] == []
        assert diff["verdict"] == "comparable"
        assert diff["scores"]["pipeline"]["delta_points"] == -100.0

    def test_flip_in_an_answerable_question_is_suspicious(self) -> None:
        before = _results(
            "before", queries=[_answer("en", "threshold?", unanswerable=False, correct=True)]
        )
        after = _results(
            "after", queries=[_answer("en", "threshold?", unanswerable=False, correct=False)]
        )
        diff = cr.compare(before, after)
        assert diff["verdict"] == "suspicious"
        assert any("threshold" in item for item in diff["unexpected_changes"])


class TestFlips:
    def test_tool_scenario_regression_is_reported(self) -> None:
        before = _results("before", tools=(("t01", True), ("t02", True)))
        after = _results("after", tools=(("t01", True), ("t02", False)))
        diff = cr.compare(before, after)
        assert diff["flips"]["tools"]["lost"] == ["t02"]
        assert "t02" in diff["unexpected_changes"]

    def test_missing_item_is_not_a_flip_but_it_is_a_hole(self) -> None:
        """A shorter eval set is not a flip — and must not pass as comparable."""
        before = _results("before", facts=(("f1", True), ("f2", True)))
        after = _results("after", facts=(("f1", True),))
        diff = cr.compare(before, after)
        assert diff["flips"]["context_recall"]["lost"] == []
        assert diff["missing_items"]["context_recall"] == ["f2"]
        assert diff["verdict"] == "suspicious"

    def test_missing_group_is_not_comparable(self) -> None:
        before = _results("before")
        after = _results("after")
        after["groups"]["context_recall"] = {"facts": [], "score": 0, "total": 0}
        diff = cr.compare(before, after)
        assert "context_recall" in diff["missing_groups"]
        assert diff["verdict"] == "not-comparable"


class TestControlFacts:
    def test_published_run_losing_every_retained_fact_is_flagged(self) -> None:
        """The suite writes ``retained``; a reader of another field sees no flip (#389)."""
        before, after = _published(), _published()
        facts = after["groups"]["context_recall"]["facts"]
        kept = sorted(f["id"] for f in facts if f["retained"])
        assert len(kept) == 9
        for fact in facts:
            fact["retained"] = False
            fact["found_in"] = []
        after["groups"]["context_recall"]["score"] = 0
        diff = cr.compare(before, after)
        assert diff["flips"]["context_recall"]["lost"] == kept
        assert set(kept) <= set(diff["unexpected_changes"])
        assert diff["verdict"] == "suspicious"

    def test_regained_fact_is_a_gain(self) -> None:
        before, after = _published(), _published()
        lost = [f for f in after["groups"]["context_recall"]["facts"] if not f["retained"]]
        assert [f["id"] for f in lost] == ["ip-monitor"]
        lost[0]["retained"] = True
        diff = cr.compare(before, after)
        assert diff["flips"]["context_recall"] == {"gained": ["ip-monitor"], "lost": []}


class TestCli:
    def test_writes_diff_and_report(self, tmp_path: Path) -> None:
        base = tmp_path / "base.json"
        cand = tmp_path / "cand.json"
        base.write_text(json.dumps(_results("before")), encoding="utf-8")
        cand.write_text(json.dumps(_results("after")), encoding="utf-8")
        out = tmp_path / "out"
        assert cr.main(["--baseline", str(base), "--candidate", str(cand), "--out", str(out)]) == 0
        assert (out / "diff.json").exists()
        assert "Verdict" in (out / "report.md").read_text(encoding="utf-8")

    def test_strict_exits_nonzero_on_suspicious(self, tmp_path: Path) -> None:
        base = tmp_path / "base.json"
        cand = tmp_path / "cand.json"
        base.write_text(json.dumps(_results("before", tools=(("t01", True),))), encoding="utf-8")
        cand.write_text(json.dumps(_results("after", tools=(("t01", False),))), encoding="utf-8")
        assert cr.main(["--baseline", str(base), "--candidate", str(cand), "--strict"]) == 1

    def test_rejects_a_json_without_groups(self, tmp_path: Path) -> None:
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps({"label": "x"}), encoding="utf-8")
        with pytest.raises(SystemExit):
            cr._load(bad)
