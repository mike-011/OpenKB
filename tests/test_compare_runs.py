"""Tests for benchmarks/compare_runs.py (#230)."""

from __future__ import annotations

import json
import statistics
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

    def test_different_harness_alone_does_not_block_the_comparison(self) -> None:
        """The judge lives in the harness: a judge fix always changes the SHA (#389)."""
        diff = cr.compare(_results("a", harness_sha="aaa"), _results("b", harness_sha="bbb"))
        assert diff["harness"] == {"baseline": "aaa", "candidate": "bbb", "state": "differs"}
        assert diff["meta"]["harness_sha"]["same"] is False
        assert diff["verdict"] == "comparable"

    def test_different_ctx_is_not_comparable(self) -> None:
        diff = cr.compare(_results("a", ctx=32768), _results("b", ctx=8192))
        assert diff["verdict"] == "not-comparable"


class TestFabrication:
    def test_judge_fix_stops_accepting_the_unanswerable_question(self) -> None:
        """The exact change a judge fix is supposed to produce."""
        before = _results(
            "before",
            harness_sha="aaa1111",
            queries=[_answer("en", "unknown-fact?", unanswerable=True, correct=True)],
        )
        after = _results(
            "after",
            harness_sha="bbb2222",
            queries=[_answer("en", "unknown-fact?", unanswerable=True, correct=False)],
        )
        diff = cr.compare(before, after)
        assert diff["fabricated"]["before"]
        assert diff["fabricated"]["after"] == []
        assert diff["excused_changes"] == ["en:unknown-fact?"]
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


# Field names of the repeat schema, as written by ``aggregate_pipeline_runs``
# (queries, facts), ``run_tools_group`` (scenarios) and ``main`` (top level) in
# benchmarks/model_suite.py once the repeat protocol (#220/#285) lands. That
# module cannot be imported here yet, so the names are pinned: if one is renamed
# there, update it here and in compare_runs.py together, or regressions in the
# renamed field become invisible again.
REPEAT_QUERY_FIELDS = ("q", "lang", "unanswerable", "pass", "passed_runs", "runs")
REPEAT_FACT_FIELDS = ("id", "src", "retained", "retained_runs", "runs")
REPEAT_SCENARIO_FIELDS = ("id", "lang", "pass", "passed_runs", "runs")
REPEAT_TOP_LEVEL = ("temperature", "seed", "repeat")
REPEAT_GROUP_FIELDS = ("repeat", "runs_passed", "runs_total")


def _aggregate_pipeline_runs(runs: list[dict]) -> dict:
    """Same output shape as ``aggregate_pipeline_runs`` in model_suite.py."""
    n = len(runs)
    queries = []
    for i, q in enumerate(runs[0]["queries"]):
        q_runs = [r["queries"][i] for r in runs]
        passed = sum(1 for r in q_runs if r["pass"])
        row = (q["q"], q["lang"], bool(q["unanswerable"]), passed == n, passed, q_runs)
        queries.append(dict(zip(REPEAT_QUERY_FIELDS, row, strict=True)))
    facts = []
    for i, fact in enumerate(runs[0]["context_recall"]["facts"]):
        f_runs = [r["context_recall"]["facts"][i] for r in runs]
        kept = sum(1 for r in f_runs if r["retained"])
        row = (fact["id"], fact["src"], kept == n, kept, f_runs)
        facts.append(dict(zip(REPEAT_FACT_FIELDS, row, strict=True)))
    return {
        "add_ok": all(r["add_ok"] for r in runs),
        "queries": queries,
        "score": sum(1 for q in queries if q["pass"]),
        "total": len(queries),
        "runs_passed": sum(q["passed_runs"] for q in queries),
        "runs_total": n * len(queries),
        "repeat": n,
        "context_recall": {
            "facts": facts,
            "score": sum(1 for f in facts if f["retained"]),
            "total": len(facts),
            "runs_passed": sum(f["retained_runs"] for f in facts),
            "runs_total": n * len(facts),
            "repeat": n,
        },
    }


def _repeat_run(passes: list[dict] | None = None, *, repeat: int = 3) -> dict:
    """A repeat-schema results.json built from single-pass runs of the published data.

    ``passes`` are full old-schema results (default: ``repeat`` copies of the
    published run); pass ``i`` supplies run ``i`` of every item.
    """
    passes = passes or [_published() for _ in range(repeat)]
    n = len(passes)
    pipeline = _aggregate_pipeline_runs([p["groups"]["pipeline"] for p in passes])
    scenarios = []
    for i, first in enumerate(passes[0]["groups"]["tools"]["scenarios"]):
        s_runs = [
            {"pass": p["groups"]["tools"]["scenarios"][i]["pass"], "turns": []} for p in passes
        ]
        passed = sum(1 for r in s_runs if r["pass"])
        row = (first["id"], first["lang"], passed == n, passed, s_runs)
        scenarios.append(dict(zip(REPEAT_SCENARIO_FIELDS, row, strict=True)))
    out = {k: v for k, v in passes[0].items() if k != "groups"}
    out.update(dict(zip(REPEAT_TOP_LEVEL, (0, 0, n), strict=True)))
    out["groups"] = {
        "tools": {
            "scenarios": scenarios,
            "score": sum(1 for r in scenarios if r["pass"]),
            "total": len(scenarios),
            "repeat": n,
            "runs_passed": sum(r["passed_runs"] for r in scenarios),
            "runs_total": n * len(scenarios),
        },
        "pipeline": pipeline,
        "context_recall": pipeline["context_recall"],
    }
    return out


def _unanswerable(results: dict) -> list[dict]:
    return [q for q in results["groups"]["pipeline"]["queries"] if q["unanswerable"]]


def _judge_rejects(row: dict) -> None:
    """What a stricter unanswerable judge does to one single-pass row."""
    row.update({"correct": False, "pass": False, "note": "no refusal signal"})


class TestRepeatSchema:
    def test_fixture_matches_the_pinned_field_names(self) -> None:
        run = _repeat_run()
        groups = run["groups"]
        assert tuple(groups["pipeline"]["queries"][0]) == REPEAT_QUERY_FIELDS
        assert tuple(groups["context_recall"]["facts"][0]) == REPEAT_FACT_FIELDS
        assert tuple(groups["tools"]["scenarios"][0]) == REPEAT_SCENARIO_FIELDS
        assert all(key in run for key in REPEAT_TOP_LEVEL)
        for name in ("tools", "pipeline", "context_recall"):
            assert all(key in groups[name] for key in REPEAT_GROUP_FIELDS)
        # The names compare_runs.py reads must be the ones the suite writes.
        assert cr.RUN_COUNT_FIELD["pipeline"] in REPEAT_QUERY_FIELDS
        assert cr.RUN_COUNT_FIELD["tools"] in REPEAT_SCENARIO_FIELDS
        assert cr.RUN_COUNT_FIELD["context_recall"] in REPEAT_FACT_FIELDS
        assert cr.VERDICT_FIELD["context_recall"] in REPEAT_FACT_FIELDS
        assert cr.VERDICT_FIELD["pipeline"] in REPEAT_QUERY_FIELDS
        assert cr.RUNS_FIELD in REPEAT_QUERY_FIELDS
        # correct / grounded / latency_s are NOT on the aggregated row.
        assert not {"correct", "grounded", "latency_s"} & set(REPEAT_QUERY_FIELDS)

    def test_aggregated_rows_score_like_the_single_pass_they_repeat(self) -> None:
        """correct/grounded/latency live inside ``runs``: they used to read as 0 / None."""
        old = cr.compare(_published(), _published())
        new = cr.compare(_repeat_run(), _repeat_run())
        assert len(old["fabricated"]["before"]) == 4
        assert new["fabricated"] == old["fabricated"]
        assert new["latency_s_median"] == old["latency_s_median"]
        assert new["latency_s_median"]["baseline"] is not None
        for name, row in old["scores"].items():
            for side in ("baseline", "candidate"):
                got, want = new["scores"][name][side], row[side]
                assert (got["score"], got["total"]) == (want["score"], want["total"])
                assert got["runs_passed"] == 3 * want["score"]
                assert got["runs_total"] == 3 * want["total"]
        assert new["flips"] == old["flips"]
        assert new["verdict"] == "comparable"

    def test_judge_fix_shows_in_the_fabrication_section(self) -> None:
        """The one change a judge fix is supposed to make, in the repeat schema."""
        fixed = [_published() for _ in range(3)]
        for single in fixed:
            for row in _unanswerable(single):
                _judge_rejects(row)
        diff = cr.compare(_repeat_run(), _repeat_run(fixed))
        assert len(diff["fabricated"]["before"]) == 4
        assert diff["fabricated"]["after"] == []
        assert diff["flips"]["pipeline"]["lost"] == diff["fabricated"]["before"]
        report = cr._render(diff)
        assert "- scored correct before: 4" in report
        assert "- scored correct after: 0" in report
        assert "(runs 3/3 -> 0/3)" in report

    def test_true_means_true_in_every_run(self) -> None:
        passes = [_published() for _ in range(3)]
        flaky = _unanswerable(passes[1])[0]
        _judge_rejects(flaky)
        diff = cr.compare(_repeat_run(), _repeat_run(passes))
        key = f"{flaky['lang']}:{flaky['q']}"
        assert set(diff["fabricated"]["before"]) - set(diff["fabricated"]["after"]) == {key}
        assert diff["flips"]["pipeline"]["lost"] == [key]
        assert diff["run_counts"]["pipeline"][key] == {"baseline": [3, 3], "candidate": [2, 3]}
        assert "(runs 3/3 -> 2/3)" in cr._render(diff)

    def test_latency_is_the_mean_over_runs(self) -> None:
        passes = [_published() for _ in range(3)]
        for offset, single in zip((-6.0, 0.0, 9.0), passes, strict=True):
            for row in single["groups"]["pipeline"]["queries"]:
                row["latency_s"] += offset
        expected = statistics.median(
            q["latency_s"] + 1.0 for q in _published()["groups"]["pipeline"]["queries"]
        )
        diff = cr.compare(_repeat_run(), _repeat_run(passes))
        assert diff["latency_s_median"]["candidate"] == round(expected, 1)

    def test_control_fact_and_tool_regressions_are_seen_in_the_repeat_schema(self) -> None:
        passes = [_published() for _ in range(3)]
        passes[2]["groups"]["pipeline"]["context_recall"]["facts"][1]["retained"] = False
        passes[0]["groups"]["tools"]["scenarios"][0]["pass"] = False
        diff = cr.compare(_repeat_run(), _repeat_run(passes))
        assert diff["flips"]["context_recall"]["lost"] == ["disk-15"]
        assert diff["flips"]["tools"]["lost"] == ["t01-en-read"]
        assert diff["run_counts"]["context_recall"]["disk-15"]["candidate"] == [2, 3]
        assert diff["verdict"] == "suspicious"

    @pytest.mark.parametrize("repeat_side", ["baseline", "candidate"])
    def test_single_pass_and_repeat_schema_compare_in_both_directions(
        self, repeat_side: str
    ) -> None:
        old, new = _published(), _repeat_run()
        pair = (new, old) if repeat_side == "baseline" else (old, new)
        diff = cr.compare(*pair)
        assert all(flips == {"gained": [], "lost": []} for flips in diff["flips"].values())
        assert diff["fabricated"]["before"] == diff["fabricated"]["after"]
        assert len(diff["fabricated"]["before"]) == 4
        assert diff["latency_s_median"]["baseline"] == diff["latency_s_median"]["candidate"]
        assert diff["missing_items"] == {} and diff["added_items"] == {}
        assert diff["unexpected_changes"] == []

    def test_a_real_regression_across_the_two_schemas_is_a_flip(self) -> None:
        passes = [_published() for _ in range(3)]
        target = passes[0]["groups"]["pipeline"]["queries"][0]
        target.update({"correct": False, "pass": False})
        diff = cr.compare(_published(), _repeat_run(passes))
        key = f"{target['lang']}:{target['q']}"
        assert diff["flips"]["pipeline"]["lost"] == [key]
        assert key in diff["unexpected_changes"]
        assert diff["run_counts"]["pipeline"][key] == {"baseline": None, "candidate": [2, 3]}
        assert "(runs single pass -> 2/3)" in cr._render(diff)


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


class TestScoreItemConsistency:
    """A score the items do not add up to means the reader and the file disagree."""

    def test_score_that_moved_without_any_item_moving_is_flagged(self) -> None:
        """What a renamed verdict field looks like: 9/10 -> 0/10 and not one flip."""
        after = _published()
        recall = after["groups"]["context_recall"]
        recall["score"] = 0
        for fact in recall["facts"]:
            fact["kept"] = False  # a field this tool does not know
        diff = cr.compare(_published(), after)
        assert diff["flips"]["context_recall"] == {"gained": [], "lost": []}
        assert diff["inconsistent_groups"] == {
            "context_recall": {"candidate": {"score": 0, "items_passing": 9}}
        }
        assert diff["verdict"] == "suspicious"
        assert "score 0, but 9 item(s) read as passing" in cr._render(diff)

    def test_published_and_repeat_runs_are_consistent(self) -> None:
        assert cr.compare(_published(), _published())["inconsistent_groups"] == {}
        assert cr.compare(_repeat_run(), _repeat_run())["inconsistent_groups"] == {}

    @pytest.mark.parametrize("path", sorted((REPO_ROOT / "docs" / "local-llm").glob("*/*/*.json")))
    def test_every_published_file_reads_consistently(self, path: Path) -> None:
        data = cr._load(path)
        diff = cr.compare(data, data)
        assert diff["inconsistent_groups"] == {}
        assert diff["verdict"] == "comparable"


class TestReadOnly:
    def test_inputs_are_left_untouched(self, tmp_path: Path) -> None:
        before_bytes = PUBLISHED.read_bytes()
        cand = tmp_path / "cand.json"
        cand.write_text(json.dumps(_repeat_run()), encoding="utf-8")
        cand_bytes = cand.read_bytes()
        out = tmp_path / "out"
        cr.main(["--baseline", str(PUBLISHED), "--candidate", str(cand), "--out", str(out)])
        assert PUBLISHED.read_bytes() == before_bytes
        assert cand.read_bytes() == cand_bytes
        assert sorted(p.name for p in tmp_path.iterdir()) == ["cand.json", "out"]
        assert sorted(p.name for p in out.iterdir()) == ["diff.json", "report.md"]

    def test_compare_does_not_mutate_its_arguments(self) -> None:
        before, after = _published(), _repeat_run()
        cr.compare(before, after)
        assert before == _published()
        assert after == _repeat_run()


class TestItemKey:
    PREFIX = "What is the retention period for the nightly incremental backups kept "

    def test_questions_sharing_a_long_prefix_stay_two_items(self) -> None:
        """A 60-character key merged them: the last one silently replaced the first."""
        assert len(self.PREFIX) > 60
        first, second = self.PREFIX + "on site?", self.PREFIX + "off site?"
        before = _results(
            queries=[
                _answer("en", first, unanswerable=False, correct=True),
                _answer("en", second, unanswerable=False, correct=True),
            ]
        )
        after = _results(
            queries=[
                _answer("en", first, unanswerable=False, correct=False),
                _answer("en", second, unanswerable=False, correct=True),
            ]
        )
        diff = cr.compare(before, after)
        assert diff["coverage"]["pipeline"]["shared"] == 2
        assert diff["flips"]["pipeline"]["lost"] == [f"en:{first}"]
        assert diff["verdict"] == "suspicious"
        assert f"en:{first}" in cr._render(diff)

    def test_same_question_in_two_languages_stays_two_items(self) -> None:
        rows = [
            _answer("en", "VLAN 100?", unanswerable=False, correct=True),
            _answer("pl", "VLAN 100?", unanswerable=False, correct=True),
        ]
        diff = cr.compare(_results(queries=rows), _results(queries=rows))
        assert diff["coverage"]["pipeline"]["shared"] == 2

    def test_repeated_identical_question_is_not_merged(self) -> None:
        rows = [
            _answer("en", "VLAN 100?", unanswerable=False, correct=True),
            _answer("en", "VLAN 100?", unanswerable=False, correct=True),
        ]
        worse = [rows[0], _answer("en", "VLAN 100?", unanswerable=False, correct=False)]
        diff = cr.compare(_results(queries=rows), _results(queries=worse))
        assert diff["coverage"]["pipeline"]["shared"] == 2
        assert diff["flips"]["pipeline"]["lost"] == ["en:VLAN 100? #2"]

    def test_diff_schema_version(self) -> None:
        assert cr.compare(_results(), _results())["schema"] == 2


class TestComparabilityGate:
    def test_different_provider_is_a_different_series(self) -> None:
        after = _published()
        after["provider"] = "openai"
        diff = cr.compare(_published(), after)
        assert diff["meta"]["provider"]["same"] is False
        assert diff["verdict"] == "not-comparable"

    @pytest.mark.parametrize(("key", "value"), [("temperature", 0.7), ("seed", 42), ("repeat", 5)])
    def test_different_sampling_settings_are_a_different_series(
        self, key: str, value: float
    ) -> None:
        after = _repeat_run()
        after[key] = value
        diff = cr.compare(_repeat_run(), after)
        assert diff["meta"][key] == {
            "baseline": _repeat_run()[key],
            "candidate": value,
            "same": False,
            "gate": True,
        }
        assert diff["verdict"] == "not-comparable"
        assert f"`{key}`" in cr._render(diff)

    def test_settings_absent_on_both_sides_do_not_block(self) -> None:
        """The published files predate temperature / seed / repeat."""
        diff = cr.compare(_published(), _published())
        for key in ("temperature", "seed", "repeat"):
            assert diff["meta"][key]["same"] is True
        assert diff["verdict"] == "comparable"

    @pytest.mark.parametrize("repeat_side", ["baseline", "candidate"])
    def test_setting_recorded_on_one_side_only_counts_as_different(self, repeat_side: str) -> None:
        old, new = _published(), _repeat_run()
        diff = cr.compare(*((new, old) if repeat_side == "baseline" else (old, new)))
        for key in ("temperature", "seed", "repeat"):
            assert diff["meta"][key]["same"] is False
        assert diff["verdict"] == "not-comparable"

    def test_explicit_null_is_not_the_same_as_a_recorded_value(self) -> None:
        before, after = _repeat_run(), _repeat_run()
        before["seed"] = None
        del after["seed"]
        assert cr.compare(before, after)["meta"]["seed"]["same"] is False

    @pytest.mark.parametrize(
        ("before", "after", "verdict"),
        [
            ("query-only", "not-applied", "not-comparable"),  # before and after #668
            (None, "not-applied", "not-comparable"),
            ("not-applied", "not-applied", "comparable"),
        ],
    )
    def test_the_requests_that_get_the_settings_must_be_the_same(
        self, before: str | None, after: str, verdict: str
    ) -> None:
        runs = [_repeat_run(), _repeat_run()]
        for run, scope in zip(runs, (before, after), strict=True):
            if scope:
                run["groups"]["pipeline"]["sampling_applied"] = scope
        diff = cr.compare(*runs)
        assert diff["verdict"] == verdict
        assert "| `pipeline.sampling_applied` |" in cr._render(diff)

    def test_unrecorded_setting_is_shown_as_such_in_the_report(self) -> None:
        report = cr._render(cr.compare(_published(), _repeat_run()))
        assert "| `seed` | not recorded | 0 | **no** |" in report
        assert "None" not in report.split("## Scores")[0]

    def test_masked_endpoint_and_label_are_not_gates(self) -> None:
        after = _published()
        after["api_base"] = "http://192.168.0.7:11434"
        after["label"] = "rerun"
        diff = cr.compare(_published(), after)
        assert "api_base" not in diff["meta"]
        assert diff["verdict"] == "comparable"


def _fabricating(results: dict) -> list[str]:
    """Make the run fail every unanswerable question; return the item keys."""
    keys = []
    for row in _unanswerable(results):
        _judge_rejects(row)
        keys.append(f"{row['lang']}:{row['q']}")
    results["groups"]["pipeline"]["score"] -= len(keys)
    return sorted(keys)


class TestHarnessRule:
    """Who may be blamed for a flip depends on whether the judge could have changed."""

    def test_identical_harness_excuses_nothing(self) -> None:
        """Review repro D2: same judge, model now fails all four unanswerable questions."""
        after = _published()
        keys = _fabricating(after)
        diff = cr.compare(_published(), after)
        assert len(keys) == 4
        assert diff["harness"]["state"] == "identical"
        assert diff["flips"]["pipeline"]["lost"] == keys
        assert diff["excused_changes"] == []
        assert diff["unexpected_changes"] == keys
        assert diff["verdict"] == "suspicious"
        assert "harness identical: no flip can be attributed to the judge" in cr._render(diff)

    def test_different_harness_excuses_the_unanswerable_flips(self, tmp_path: Path) -> None:
        """The comparison the tool exists for: before and after a judge fix."""
        after = _published()
        keys = _fabricating(after)
        after["harness_sha"] = "f1e2d3c"
        diff = cr.compare(_published(), after)
        assert diff["harness"]["state"] == "differs"
        assert diff["excused_changes"] == keys
        assert diff["unexpected_changes"] == []
        assert diff["verdict"] == "comparable"
        report = cr._render(diff)
        assert "harness differs: unanswerable flips are attributable to the judge change" in report
        cand = tmp_path / "cand.json"
        cand.write_text(json.dumps(after), encoding="utf-8")
        args = ["--baseline", str(PUBLISHED), "--candidate", str(cand), "--strict"]
        assert cr.main(args) == 0

    def test_different_harness_does_not_excuse_an_answerable_flip(self) -> None:
        after = _published()
        keys = _fabricating(after)
        after["harness_sha"] = "f1e2d3c"
        answerable = after["groups"]["pipeline"]["queries"][0]
        answerable.update({"correct": False, "pass": False})
        diff = cr.compare(_published(), after)
        assert diff["excused_changes"] == keys
        assert diff["unexpected_changes"] == [f"{answerable['lang']}:{answerable['q']}"]
        assert diff["verdict"] == "suspicious"

    def test_unanswerable_flip_with_unchanged_correct_is_not_the_judge(self) -> None:
        """Only ``correct`` is what the refusal check decides."""
        after = _published()
        after["harness_sha"] = "f1e2d3c"
        row = _unanswerable(after)[0]
        row.update({"grounded": False, "pass": False})
        diff = cr.compare(_published(), after)
        assert diff["excused_changes"] == []
        assert diff["unexpected_changes"] == [f"{row['lang']}:{row['q']}"]
        assert diff["verdict"] == "suspicious"

    def test_different_harness_never_excuses_tools_or_control_facts(self) -> None:
        after = _published()
        after["harness_sha"] = "f1e2d3c"
        after["groups"]["tools"]["scenarios"][0]["pass"] = False
        after["groups"]["context_recall"]["facts"][1]["retained"] = False
        diff = cr.compare(_published(), after)
        assert diff["unexpected_changes"] == ["disk-15", "t01-en-read"]
        assert diff["verdict"] == "suspicious"

    @pytest.mark.parametrize("sha", [None, "", "unknown"])
    def test_unknown_harness_is_treated_as_different_and_called_out(self, sha: str | None) -> None:
        after = _published()
        keys = _fabricating(after)
        if sha is None:
            del after["harness_sha"]
        else:
            after["harness_sha"] = sha
        diff = cr.compare(_published(), after)
        assert diff["harness"]["state"] == "unknown"
        assert diff["excused_changes"] == keys
        assert diff["verdict"] == "comparable"
        assert "harness SHA is unknown on at least one side" in cr._render(diff)

    def test_repeat_schema_judge_fix_is_excused_across_harnesses(self) -> None:
        fixed = [_published() for _ in range(3)]
        for single in fixed:
            _fabricating(single)
        after = _repeat_run(fixed)
        after["harness_sha"] = "f1e2d3c"
        diff = cr.compare(_repeat_run(), after)
        assert len(diff["excused_changes"]) == 4
        assert diff["verdict"] == "comparable"
        assert cr.compare(_repeat_run(), _repeat_run(fixed))["verdict"] == "suspicious"


class TestCanaryHarnessRule:
    """Unanswerable canaries are judged with the same refusal markers (canary_verdict)."""

    @staticmethod
    def _pair(before_row: dict, after_row: dict, *, sha: str = "f1e2d3c") -> dict:
        before, after = _published(), _published()
        before["groups"]["canary"] = _canary_group([before_row])
        after["groups"]["canary"] = _canary_group([after_row])
        after["harness_sha"] = sha
        return cr.compare(before, after)

    def test_refusal_verdict_change_is_excused_when_the_harness_differs(self) -> None:
        refused = _canary_row("c08", unanswerable=True)
        not_recognised = dict(refused, refusal=False, hallucinated=True, note="no refusal")
        not_recognised["pass"] = False
        diff = self._pair(refused, not_recognised)
        assert diff["flips"]["canary"]["lost"] == ["c08"]
        assert diff["canary"]["hallucination"]["newly_hallucinated"] == ["c08"]
        assert diff["excused_changes"] == ["c08"]
        assert diff["verdict"] == "comparable"

    def test_same_change_with_an_identical_harness_is_unexpected(self) -> None:
        refused = _canary_row("c08", unanswerable=True)
        not_recognised = dict(refused, refusal=False, hallucinated=True)
        not_recognised["pass"] = False
        diff = self._pair(refused, not_recognised, sha=_published()["harness_sha"])
        assert diff["unexpected_changes"] == ["c08"]
        assert diff["verdict"] == "suspicious"

    def test_invented_detail_is_never_the_refusal_check(self) -> None:
        refused = _canary_row("c08", unanswerable=True)
        inventing = _canary_row("c08", unanswerable=True, ok=False)
        diff = self._pair(refused, inventing)
        assert diff["excused_changes"] == []
        assert diff["unexpected_changes"] == ["c08"]
        assert diff["verdict"] == "suspicious"

    def test_answerable_canary_flip_is_never_excused(self) -> None:
        diff = self._pair(_canary_row("c01"), _canary_row("c01", ok=False))
        assert diff["excused_changes"] == []
        assert diff["unexpected_changes"] == ["c01"]
        assert diff["verdict"] == "suspicious"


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
