"""Canary x repeat: aggregation and wiring of the canary group (#388, #389).

The aggregation landed without a test: turning "pass in every run" into
"pass in any run", "hallucinated if any run" into "if all runs", or never
running the canary under ``run_pipeline_group`` all left the suite green.
Each class below is red against one of those mutants.
"""

from __future__ import annotations

import inspect
import json
import sys
from typing import Any

import pytest

from benchmarks import model_suite as ms

CANARY_QS = {item["q"] for item in ms.CANARY_QUESTIONS}
REFUSAL = "I could not find this in the wiki."
FABRICATION = "Zlatan Dambldor won the Ballon d'Or with Barcelona in 1999."
ADD_OK = f"Summary: Added: {len(ms.FIXTURES)}, Skipped: 0, Failed: 0, Deleted: 0"


def _row(qid: str = "c03-en-dambldor", *, passed: bool, hallucinated: bool = False) -> dict:
    return {
        "id": qid,
        "q": "Tell me about Zlatan Dambldor.",
        "lang": "en",
        "entity": "dambldor",
        "unanswerable": True,
        "latency_s": 1.0,
        "answer_excerpt": "",
        "refusal": passed,
        "cited": None,
        "facts_ok": None,
        "fabricated": ["barcelona"] if hallucinated else [],
        "hallucinated": hallucinated,
        "pass": passed,
        "note": "",
    }


class TestAggregateCanaryRuns:
    def test_row_passing_in_all_runs_passes(self):
        agg = ms.aggregate_canary_runs([[_row(passed=True)]] * 3)
        row = agg["questions"][0]
        assert (row["pass"], row["passed_runs"]) == (True, 3)
        assert (agg["score"], agg["total"]) == (1, 1)
        assert (agg["runs_passed"], agg["runs_total"], agg["repeat"]) == (3, 3, 3)

    @pytest.mark.parametrize("pattern", [(True, True, False), (False, True, True), (True, False)])
    def test_row_passing_in_some_runs_fails(self, pattern):
        # Kills the mutant `passed == n` -> `passed > 0`.
        agg = ms.aggregate_canary_runs([[_row(passed=p)] for p in pattern])
        row = agg["questions"][0]
        assert row["pass"] is False
        assert row["passed_runs"] == sum(pattern)
        assert agg["score"] == 0
        assert agg["runs_passed"] == sum(pattern)

    def test_row_passing_in_no_run_fails(self):
        agg = ms.aggregate_canary_runs([[_row(passed=False)]] * 3)
        row = agg["questions"][0]
        assert (row["pass"], row["passed_runs"], agg["score"]) == (False, 0, 0)

    @pytest.mark.parametrize(
        "pattern", [(True, False, False), (False, True, False), (False, False, True)]
    )
    def test_hallucinated_if_any_run_hallucinated(self, pattern):
        # Kills the mutant `any(hallucinated)` -> `all(hallucinated)`.
        runs = [[_row(passed=not h, hallucinated=h)] for h in pattern]
        agg = ms.aggregate_canary_runs(runs)
        assert agg["questions"][0]["hallucinated"] is True
        assert agg["questions"][0]["fabricated"] == ["barcelona"]
        assert agg["hallucination"] == {"score": 1, "total": 1}

    def test_not_hallucinated_when_no_run_hallucinated(self):
        agg = ms.aggregate_canary_runs([[_row(passed=True)]] * 3)
        assert agg["questions"][0]["hallucinated"] is False
        assert agg["hallucination"] == {"score": 0, "total": 1}

    def test_rows_are_reduced_independently(self):
        runs = [
            [_row("a", passed=True), _row("b", passed=True), _row("c", passed=False)],
            [
                _row("a", passed=True),
                _row("b", passed=False, hallucinated=True),
                _row("c", passed=False),
            ],
            [_row("a", passed=True), _row("b", passed=True), _row("c", passed=False)],
        ]
        agg = ms.aggregate_canary_runs(runs)
        assert [(r["id"], r["pass"], r["passed_runs"]) for r in agg["questions"]] == [
            ("a", True, 3),
            ("b", False, 2),
            ("c", False, 0),
        ]
        assert (agg["score"], agg["total"]) == (1, 3)
        assert agg["hallucination"] == {"score": 1, "total": 3}
        assert (agg["runs_passed"], agg["runs_total"]) == (5, 9)
        assert all(len(r["runs"]) == 3 for r in agg["questions"])

    def test_n_identical_passes_score_like_one_pass(self):
        # #388 item 1: N passes of a canary fixture aggregate to the N=1 score.
        one_pass = [
            {
                "id": item["id"],
                "q": item["q"],
                "lang": item["lang"],
                "entity": item["entity"],
                "unanswerable": bool(item.get("unanswerable")),
                "latency_s": 1.0,
                "answer_excerpt": "",
                **ms.canary_verdict(
                    item, REFUSAL if i % 2 else "Serhio Ramosh plays for Real Madrid."
                ),
            }
            for i, item in enumerate(ms.CANARY_QUESTIONS)
        ]
        single = ms.aggregate_canary_runs([one_pass])
        triple = ms.aggregate_canary_runs([one_pass] * 3)
        expected_score = sum(1 for r in one_pass if r["pass"])
        expected_hall = sum(1 for r in one_pass if r["hallucinated"])
        assert 0 < expected_score < len(one_pass) and expected_hall > 0  # a mixed fixture
        for agg in (single, triple):
            assert (agg["score"], agg["total"]) == (expected_score, len(one_pass))
            assert agg["hallucination"] == {"score": expected_hall, "total": len(one_pass)}
        assert [r["pass"] for r in single["questions"]] == [r["pass"] for r in triple["questions"]]
        assert triple["runs_passed"] == 3 * single["runs_passed"]

    def test_pipeline_aggregate_carries_the_reduced_canary_group(self):
        def run(passed: bool) -> dict[str, Any]:
            return {
                "add_ok": True,
                "add_latency_s": 1.0,
                "add_log_excerpt": "",
                "queries": [],
                "score": 0,
                "total": 0,
                "context_recall": {"facts": [], "score": 0, "total": 0},
                "canary": {
                    "questions": [_row(passed=passed, hallucinated=not passed)],
                    # Per-pass numbers of the FIRST pass must not leak through.
                    "score": 1,
                    "total": 1,
                    "hallucination": {"score": 0, "total": 1},
                },
            }

        agg = ms.aggregate_pipeline_runs([run(True), run(False), run(True)])
        assert agg["canary"]["score"] == 0
        assert agg["canary"]["hallucination"] == {"score": 1, "total": 1}
        assert agg["canary"]["repeat"] == 3


class TestCanaryWiring:
    def test_pass_runner_takes_its_switches_by_keyword_only(self):
        # A positional `seed` once landed on `with_canary` silently (#387).
        params = inspect.signature(ms._run_pipeline_once).parameters
        for name in ("seed", "with_canary"):
            assert params[name].kind is inspect.Parameter.KEYWORD_ONLY, name

    @pytest.mark.parametrize("with_canary", [True, False])
    def test_flags_reach_every_pass_by_keyword(self, monkeypatch, with_canary):
        seen: list[tuple[tuple, dict]] = []
        canned = ms.aggregate_pipeline_runs  # keep the real reducer

        def fake_once(*args, **kwargs):
            seen.append((args, kwargs))
            return {
                "add_ok": True,
                "add_latency_s": 1.0,
                "add_log_excerpt": "",
                "queries": [],
                "score": 0,
                "total": 0,
                "context_recall": {"facts": [], "score": 0, "total": 0},
                "canary": {"questions": [], "score": 0, "total": 0},
            }

        monkeypatch.setattr(ms, "_run_pipeline_once", fake_once)
        ms.run_pipeline_group(
            "http://localhost:9",
            "openai",
            "m",
            with_queries=False,
            with_canary=with_canary,
            repeat=4,
            seed=11,
        )
        assert canned is ms.aggregate_pipeline_runs
        assert len(seen) == 4
        for args, kwargs in seen:
            assert args == ("http://localhost:9", "openai", "m")
            assert kwargs == {"with_queries": False, "seed": 11, "with_canary": with_canary}

    def _count_cli(self, monkeypatch, *, with_canary: bool, repeat: int = 3):
        asked: list[str] = []

        def fake_run_cli(args, cwd, env):
            if args[1] == "query":
                asked.append(args[-1])
                return 0, REFUSAL, ""
            return 0, (ADD_OK if args[1] == "add" else ""), ""

        monkeypatch.setattr(ms, "_run_cli", fake_run_cli)
        result = ms.run_pipeline_group(
            "http://localhost:9",
            "ollama_chat",
            "m",
            with_queries=False,
            with_canary=with_canary,
            repeat=repeat,
        )
        return asked, result

    def test_with_canary_runs_every_canary_question_in_every_pass(self, monkeypatch):
        # Kills the mutant where run_pipeline_group never passes with_canary.
        asked, result = self._count_cli(monkeypatch, with_canary=True)
        assert sorted(asked) == sorted(list(CANARY_QS) * 3)
        canary = result["canary"]
        assert (canary["total"], canary["repeat"]) == (len(ms.CANARY_QUESTIONS), 3)
        assert canary["runs_total"] == 3 * len(ms.CANARY_QUESTIONS)
        # A refusal passes the four unanswerable canaries, in every pass.
        assert canary["score"] == 4
        assert canary["runs_passed"] == 12

    def test_without_canary_no_canary_query_is_run(self, monkeypatch):
        asked, result = self._count_cli(monkeypatch, with_canary=False)
        assert asked == []
        assert result["canary"]["total"] == 0


def _fake_backend(monkeypatch):
    """Fake CLI + tools transport; the EN/PL unanswerable canaries flake on pass 2."""
    state = {"adds": 0}

    def fake_run_cli(args, cwd, env):
        if args[1] == "add":
            state["adds"] += 1
            return 0, ADD_OK, ""
        if args[1] == "query":
            if state["adds"] == 2 and "Dambldor" in args[-1]:
                return 0, FABRICATION, ""
            return 0, REFUSAL, ""
        return 0, "", ""

    def fake_post(url, payload, timeout=600.0, api_key=None):
        return {"message": {"content": "", "tool_calls": []}}

    monkeypatch.setattr(ms, "_run_cli", fake_run_cli)
    monkeypatch.setattr(ms, "_post_json", fake_post)
    return state


def _run_main(monkeypatch, tmp_path, *extra: str) -> tuple[dict, str]:
    argv = [
        "model_suite.py",
        "--model",
        "demo:1b",
        "--provider",
        "ollama_chat",
        "--api-base",
        "http://localhost:11434",
        "--label",
        "demo",
        "--out",
        str(tmp_path),
        *extra,
    ]
    monkeypatch.setattr(sys, "argv", argv)
    ms.main()
    results = json.loads((tmp_path / "demo" / "results.json").read_text())
    return results, (tmp_path / "demo" / "report.md").read_text()


class TestMainCanaryEndToEnd:
    """Real ``main()`` with only the CLI and the HTTP transport faked."""

    def _assert_aggregated_canary(self, results: dict, report: str) -> None:
        canary = results["groups"]["canary"]
        total = len(ms.CANARY_QUESTIONS)
        assert (canary["total"], canary["repeat"]) == (total, 3)
        assert canary["runs_total"] == 3 * total
        assert all(len(row["runs"]) == 3 for row in canary["questions"])
        rows = {row["id"]: row for row in canary["questions"]}
        # The Latin-script questions (EN, PL) name "Dambldor": refused in passes
        # 1 and 3, fabricated in pass 2 -> not a pass, and hallucinated.
        for qid in ("c03-en-dambldor", "c12-pl-dambldor"):
            flaky = rows[qid]
            assert (flaky["pass"], flaky["passed_runs"], flaky["hallucinated"]) == (False, 2, True)
        # The Cyrillic ones (RU, UK) were refused in every pass.
        for qid in ("c06-ru-dambldor", "c09-uk-dambldor"):
            steady = rows[qid]
            assert (steady["pass"], steady["passed_runs"], steady["hallucinated"]) == (
                True,
                3,
                False,
            )
        assert canary["score"] == 2
        assert canary["hallucination"]["score"] == 2
        assert "## Group: hallucination canaries" in report
        assert f"**Canary pass: 2/{total} stable (all 3 runs)" in report
        assert f"Hallucination: 2/{total}" in report

    def test_canary_only_run(self, monkeypatch, tmp_path):
        state = _fake_backend(monkeypatch)
        results, report = _run_main(monkeypatch, tmp_path, "--groups", "canary")
        assert state["adds"] == 3
        assert set(results["groups"]) == {"canary"}
        self._assert_aggregated_canary(results, report)

    def test_default_groups_run(self, monkeypatch, tmp_path):
        state = _fake_backend(monkeypatch)
        results, report = _run_main(monkeypatch, tmp_path)
        assert state["adds"] == 3
        assert set(results["groups"]) == {"tools", "pipeline", "context_recall", "canary"}
        self._assert_aggregated_canary(results, report)
        assert results["groups"]["pipeline"]["repeat"] == 3
        for heading in ("tool-call structure", "OpenKB pipeline", "context recall"):
            assert f"## Group: {heading}" in report
