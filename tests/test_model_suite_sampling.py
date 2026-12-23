"""The report states per group where temperature/seed were applied (#389)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from benchmarks import model_suite as ms

README = Path(ms.__file__).resolve().parent / "README.md"


def _query_row() -> dict[str, Any]:
    return {
        "q": "Q1",
        "lang": "en",
        "unanswerable": False,
        "grounded": True,
        "correct": True,
        "pass": True,
        "latency_s": 0.5,
        "note": "",
        "answer_excerpt": "",
    }


def _canary_row() -> dict[str, Any]:
    return {
        "id": "c01-en-ramosh",
        "q": "What does the wiki say about Serhio Ramosh?",
        "lang": "en",
        "entity": "ramosh",
        "unanswerable": False,
        "latency_s": 0.5,
        "answer_excerpt": "",
        "refusal": False,
        "cited": True,
        "facts_ok": True,
        "fabricated": [],
        "hallucinated": False,
        "pass": True,
        "note": "",
    }


def _pipeline_run() -> dict[str, Any]:
    return {
        "add_ok": True,
        "add_latency_s": 1.0,
        "add_log_excerpt": "",
        "add_err_excerpt": "",
        "queries": [_query_row()],
        "score": 1,
        "total": 1,
        "context_recall": {
            "facts": [{"id": "f1", "src": "a.md", "retained": True, "found_in": ["wiki/a.md"]}],
            "score": 1,
            "total": 1,
        },
        "canary": {"questions": [_canary_row()], "score": 1, "total": 1},
    }


def _tools_group(monkeypatch) -> dict[str, Any]:
    monkeypatch.setattr(ms, "run_tool_turn", lambda *a, **k: ("none", [], "", 0.0))
    return ms.run_tools_group("http://localhost:9", "openai", "m", 1024, repeat=3, seed=7)


def _results(groups: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "label": "demo-reqctx32768",
        "model": "demo:1b",
        "provider": "ollama_chat",
        "api_base": "http://192.168.0.203:11434",
        "ctx": 32768,
        "harness_sha": "abc1234",
        "started_utc": "2026-12-14T10:00:00+00:00",
        "finished_utc": "2026-12-14T10:05:00+00:00",
        "groups": groups,
        **extra,
    }


def _section(report: str, heading: str) -> str:
    start = report.index(heading)
    end = report.find("\n## ", start + 1)
    return report[start:] if end == -1 else report[start:end]


class TestSamplingScopeRecorded:
    def test_tools_group_records_pins_on_every_request(self, monkeypatch):
        assert _tools_group(monkeypatch)["sampling_applied"] == ms.SAMPLING_EVERY_REQUEST

    def test_pipeline_groups_record_where_the_pins_reach(self):
        agg = ms.aggregate_pipeline_runs([_pipeline_run()] * 3)
        assert agg["sampling_applied"] == ms.SAMPLING_QUERY_ONLY
        assert agg["canary"]["sampling_applied"] == ms.SAMPLING_QUERY_ONLY
        assert agg["context_recall"]["sampling_applied"] == ms.SAMPLING_NOT_APPLIED

    def test_the_three_scopes_are_distinct_values(self):
        scopes = {ms.SAMPLING_EVERY_REQUEST, ms.SAMPLING_QUERY_ONLY, ms.SAMPLING_NOT_APPLIED}
        assert len(scopes) == 3


class TestSamplingScopeRendered:
    def _report(self, monkeypatch) -> str:
        agg = ms.aggregate_pipeline_runs([_pipeline_run()] * 3)
        groups = {
            "tools": _tools_group(monkeypatch),
            "pipeline": agg,
            "context_recall": agg["context_recall"],
            "canary": agg["canary"],
        }
        return ms.render_report(_results(groups, temperature=0.0, seed=7, repeat=3))

    def test_header_keeps_repeat_global_and_scopes_the_pins(self, monkeypatch):
        header = self._report(monkeypatch).split("\n## ")[0]
        line = next(ln for ln in header.splitlines() if ln.startswith("- Sampling:"))
        assert "temperature 0.0 · seed 7" in line
        assert "repeat 3 (every item scored 3 times)" in line
        assert "per group" in line and "not run-wide" in line

    def test_tools_section_says_every_request(self, monkeypatch):
        section = _section(self._report(monkeypatch), "## Group: tool-call structure")
        assert "- sampling: temperature 0.0 · seed 7 sent on every request" in section

    def test_pipeline_and_canary_sections_say_query_step_not_add(self, monkeypatch):
        report = self._report(monkeypatch)
        for heading in ("## Group: OpenKB pipeline", "## Group: hallucination canaries"):
            line = next(
                ln for ln in _section(report, heading).splitlines() if ln.startswith("- sampling:")
            )
            assert "temperature 0.0 · seed 7 sent on the query step only" in line
            assert "not sent to `openkb add`" in line

    def test_context_recall_section_says_not_applied(self, monkeypatch):
        section = _section(self._report(monkeypatch), "## Group: context recall")
        line = next(ln for ln in section.splitlines() if ln.startswith("- sampling:"))
        assert line.startswith("- sampling: not applied")
        assert "openkb add" in line
        assert "temperature 0.0" not in line

    def test_every_group_has_exactly_one_sampling_line(self, monkeypatch):
        assert self._report(monkeypatch).count("\n- sampling: ") == 4


class TestSamplingNotRecorded:
    def test_results_without_sampling_keys_say_not_recorded(self, monkeypatch):
        agg = ms.aggregate_pipeline_runs([_pipeline_run()] * 3)
        report = ms.render_report(_results({"pipeline": agg}))
        header = report.split("\n## ")[0]
        assert "- Sampling: not recorded" in header
        assert "- sampling: not recorded" in _section(report, "## Group: OpenKB pipeline")
        assert "temperature" not in report

    def test_group_without_scope_key_says_not_recorded(self):
        # A results.json written before the scope was recorded (#389).
        agg = ms.aggregate_pipeline_runs([_pipeline_run()] * 3)
        del agg["sampling_applied"]
        report = ms.render_report(_results({"pipeline": agg}, temperature=0.0, seed=7, repeat=3))
        section = _section(report, "## Group: OpenKB pipeline")
        assert "- sampling: not recorded" in section
        assert "sent on" not in section


class TestSamplingWording:
    """Docs say what is and is not applied, not that options "cannot" be sent."""

    def test_no_claim_that_cli_calls_cannot_receive_request_options(self):
        for text in (ms.__doc__ or "", README.read_text(encoding="utf-8")):
            flat = " ".join(text.split())
            assert "cannot receive request options" not in flat

    def test_docs_name_the_query_step_and_the_unpinned_add(self):
        for text in (ms.__doc__ or "", README.read_text(encoding="utf-8")):
            flat = " ".join(text.split())
            assert "query step" in flat
            assert "not sent to `openkb add`" in flat or "not sent to ``openkb add``" in flat
