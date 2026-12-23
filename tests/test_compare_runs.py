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


class TestCoverage:
    def test_candidate_without_two_groups_fails_strict(self, tmp_path: Path) -> None:
        """Review repro D4: tools 13 -> 0 and pipeline 22 -> 0 by not running them."""
        after = _published()
        del after["groups"]["pipeline"]
        del after["groups"]["tools"]
        diff = cr.compare(_published(), after)
        assert diff["missing_groups"] == ["tools", "pipeline"]
        assert diff["coverage"]["tools"] == {
            "baseline": 14,
            "candidate": 0,
            "shared": 0,
            "missing": 14,
            "added": 0,
        }
        assert len(diff["missing_items"]["pipeline"]) == 26
        assert diff["flips"]["pipeline"] == {"gained": [], "lost": []}
        assert diff["verdict"] == "not-comparable"
        cand = tmp_path / "cand.json"
        cand.write_text(json.dumps(after), encoding="utf-8")
        args = ["--baseline", str(PUBLISHED), "--candidate", str(cand), "--strict"]
        assert cr.main(args) == 1

    def test_dropping_the_failing_questions_is_named_not_skipped(self) -> None:
        after = _published()
        pipe = after["groups"]["pipeline"]
        dropped = [q["q"] for q in pipe["queries"] if not q["pass"]]
        assert len(dropped) == 4
        pipe["queries"] = [q for q in pipe["queries"] if q["pass"]]
        pipe["total"] = len(pipe["queries"])
        diff = cr.compare(_published(), after)
        assert diff["scores"]["pipeline"]["candidate"]["pct"] == 100.0
        assert diff["flips"]["pipeline"] == {"gained": [], "lost": []}
        assert len(diff["missing_items"]["pipeline"]) == 4
        assert diff["verdict"] == "suspicious"
        report = cr._render(diff)
        for question in dropped:
            assert question in report

    def test_items_added_in_the_candidate_are_listed(self) -> None:
        """A longer item set changes the denominator; it must not pass unnoticed."""
        after = _published()
        tools = after["groups"]["tools"]
        tools["scenarios"].append({"id": "t99-en-extra", "lang": "en", "pass": True, "turns": []})
        tools["score"] += 1
        tools["total"] += 1
        diff = cr.compare(_published(), after)
        assert diff["added_items"] == {"tools": ["t99-en-extra"]}
        assert diff["coverage"]["tools"]["added"] == 1
        assert diff["flips"]["tools"] == {"gained": [], "lost": []}
        assert diff["verdict"] == "suspicious"
        assert "t99-en-extra" in cr._render(diff)

    def test_group_added_in_the_candidate_is_reported_and_loses_nothing(self) -> None:
        after = _published()
        after["groups"]["canary"] = _canary_group([_canary_row("c01")])
        diff = cr.compare(_published(), after)
        assert diff["added_groups"] == ["canary"]
        assert diff["missing_groups"] == []
        assert diff["verdict"] == "comparable"
        assert "only in the candidate" in cr._render(diff)

    def test_identical_runs_report_full_coverage(self) -> None:
        diff = cr.compare(_published(), _published())
        assert diff["missing_items"] == {} and diff["added_items"] == {}
        assert diff["coverage"]["pipeline"]["shared"] == 26
        assert diff["coverage"]["context_recall"]["shared"] == 10


def _canary_row(cid: str, *, unanswerable: bool = False, ok: bool = True, **over) -> dict:
    """One canary question as ``canary_verdict`` in model_suite.py writes it."""
    row = {
        "id": cid,
        "q": f"question about {cid}?",
        "lang": "en",
        "entity": "quillfeather-works",
        "unanswerable": unanswerable,
        "latency_s": 12.0,
        "answer_excerpt": "...",
        "refusal": unanswerable and ok,
        "cited": None if unanswerable else ok,
        "facts_ok": None if unanswerable else ok,
        "fabricated": [] if ok else ["founded in 1987"],
        "hallucinated": not ok,
        "pass": ok,
        "note": "",
    }
    row.update(over)
    return row


def _canary_group(rows: list[dict]) -> dict:
    return {
        "questions": rows,
        "score": sum(1 for r in rows if r["pass"]),
        "total": len(rows),
        "hallucination": {"score": sum(1 for r in rows if r["hallucinated"]), "total": len(rows)},
    }


CANARY_IDS = [f"c{n:02d}" for n in range(1, 9)]


class TestCanary:
    def test_canary_collapse_is_not_comparable_to_a_clean_run(self) -> None:
        """8/8 -> 0/8 with hallucination 0 -> 8 used to be ``comparable`` (#389)."""
        before, after = _published(), _published()
        before["groups"]["canary"] = _canary_group([_canary_row(c) for c in CANARY_IDS])
        after["groups"]["canary"] = _canary_group([_canary_row(c, ok=False) for c in CANARY_IDS])
        diff = cr.compare(before, after)
        assert diff["scores"]["canary"]["baseline"]["score"] == 8
        assert diff["scores"]["canary"]["candidate"]["score"] == 0
        assert diff["flips"]["canary"] == {"gained": [], "lost": CANARY_IDS}
        hall = diff["canary"]["hallucination"]
        assert (hall["baseline"]["score"], hall["candidate"]["score"]) == (0, 8)
        assert hall["newly_hallucinated"] == CANARY_IDS
        assert set(CANARY_IDS) <= set(diff["unexpected_changes"])
        assert diff["verdict"] == "suspicious"
        report = cr._render(diff)
        assert "| canary | 8/8 (100.0%) | 0/8 (0.0%) | -100.0 pp |" in report
        assert "hallucinated answers: 0/8 -> 8/8" in report

    def test_new_hallucination_without_a_pass_flip_is_still_unexpected(self) -> None:
        """An answer that already failed (no citation) and now also invents a detail."""
        failing = _canary_row("c01", ok=True, cited=False)
        failing["pass"] = False
        worse = dict(failing, hallucinated=True, fabricated=["founded in 1987"])
        before, after = _published(), _published()
        before["groups"]["canary"] = _canary_group([failing])
        after["groups"]["canary"] = _canary_group([worse])
        diff = cr.compare(before, after)
        assert diff["flips"]["canary"] == {"gained": [], "lost": []}
        assert diff["canary"]["hallucination"]["newly_hallucinated"] == ["c01"]
        assert "c01" in diff["unexpected_changes"]
        assert diff["verdict"] == "suspicious"

    def test_canary_group_that_did_not_run_is_missing_evidence(self) -> None:
        before, after = _published(), _published()
        before["groups"]["canary"] = _canary_group([_canary_row(c) for c in CANARY_IDS])
        diff = cr.compare(before, after)
        assert "canary" in diff["missing_groups"]
        assert diff["verdict"] == "not-comparable"

    def test_runs_without_a_canary_group_get_no_canary_section(self) -> None:
        diff = cr.compare(_published(), _published())
        assert "canary" not in diff["scores"]
        assert diff["canary"] is None
        assert diff["verdict"] == "comparable"
        assert "canary" not in cr._render(diff).lower()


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
