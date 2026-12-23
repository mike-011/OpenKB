"""Harness self-tests for benchmarks/model_suite.py (#60, #220)."""

from __future__ import annotations

import argparse
import json
import sys

import pytest
import yaml

from benchmarks import model_suite as ms


def _ollama_response(content: str = "", calls=None) -> dict:
    return {"message": {"content": content, "tool_calls": calls or []}}


def _openai_response(content: str = "", calls=None) -> dict:
    return {"choices": [{"message": {"content": content, "tool_calls": calls or []}}]}


class TestExtractCalls:
    def test_structured_ollama(self):
        data = _ollama_response(
            calls=[{"function": {"name": "read_file", "arguments": {"path": "a.md"}}}]
        )
        form, calls, _ = ms.extract_calls("ollama_chat", data)
        assert form == "structured"
        assert calls == [{"name": "read_file", "args": {"path": "a.md"}}]

    def test_structured_openai_json_string_args(self):
        data = _openai_response(
            calls=[
                {
                    "function": {
                        "name": "search",
                        "arguments": json.dumps({"query": "backup"}),
                    }
                }
            ]
        )
        form, calls, _ = ms.extract_calls("openai", data)
        assert form == "structured"
        assert calls[0]["args"] == {"query": "backup"}

    def test_text_json_tool_call_detected(self):
        data = _ollama_response(content='{"name": "read_file", "arguments": {}}')
        form, calls, _ = ms.extract_calls("ollama_chat", data)
        assert form == "text-json"
        assert calls == []

    def test_plain_answer_is_none(self):
        data = _openai_response(content="2 + 2 = 4")
        form, calls, _ = ms.extract_calls("openai", data)
        assert form == "none"


class TestJudgeScenario:
    def test_correct_tool_and_args_pass(self):
        scenario = {"expect_tool": "read_file", "args_contains": {"path": "server-setup.md"}}
        verdict = ms.judge_scenario(
            scenario,
            "structured",
            [{"name": "read_file", "args": {"path": "pages/server-setup.md"}}],
        )
        assert verdict["pass"]

    def test_wrong_args_fail(self):
        scenario = {"expect_tool": "read_file", "args_contains": {"path": "резервные"}}
        verdict = ms.judge_scenario(
            scenario, "structured", [{"name": "read_file", "args": {"path": "pages/other.md"}}]
        )
        assert not verdict["pass"]

    def test_text_json_never_passes(self):
        scenario = {"expect_tool": "read_file", "args_contains": {}}
        assert not ms.judge_scenario(scenario, "text-json", [])["pass"]

    def test_no_tool_expected(self):
        assert ms.judge_scenario({"expect_tool": None}, "none", [])["pass"]
        assert not ms.judge_scenario(
            {"expect_tool": None}, "structured", [{"name": "search", "args": {}}]
        )["pass"]

    def test_min_calls_for_parallel(self):
        scenario = {"expect_tool": "read_file", "min_calls": 2}
        one = [{"name": "read_file", "args": {"path": "pages/a.md"}}]
        assert not ms.judge_scenario(scenario, "structured", one)["pass"]
        two = one + [{"name": "read_file", "args": {"path": "pages/b.md"}}]
        assert ms.judge_scenario(scenario, "structured", two)["pass"]


class TestAnswerCites:
    def test_wiki_link_stem_citation_counts(self):
        answer = "Хранится два поколения, см. [[summaries/backup-rotation]]."
        assert ms.answer_cites(answer, ["backup-rotation.md"]) == ["backup-rotation.md"]

    def test_raw_filename_citation_counts(self):
        answer = "See pages/server-setup.md for the threshold."
        assert ms.answer_cites(answer, ["server-setup.md"]) == ["server-setup.md"]

    def test_no_citation(self):
        assert ms.answer_cites("just prose", ["server-setup.md"]) == []


class TestAnswerCitesBoundaries:
    """A citation is a whole page name, never a substring of a longer one (#220)."""

    def test_stem_inside_longer_link_target_is_not_a_citation(self):
        answer = "См. [[summaries/backup-rotation-policy]] — там всё описано."
        assert ms.answer_cites(answer, ["backup-rotation.md"]) == []

    def test_stem_as_word_fragment_is_not_a_citation(self):
        answer = "The server-setups are documented elsewhere."
        assert ms.answer_cites(answer, ["server-setup.md"]) == []


class TestNormalizeFacts:
    def test_mask_endpoint_rewrites_lan(self):
        assert ms.mask_endpoint("http://192.168.0.77:8081") == "http://192.168.0.203:8081"
        # Re-contracted for #235: hostnames passing through was the buggy
        # contract — a hostname is an infrastructure identifier (rule #77),
        # so every endpoint host is now rewritten to the placeholder.
        assert ms.mask_endpoint("https://ollama.com") == "https://192.168.0.203"

    def test_units_dates_times_canonical(self):
        toks = ms.normalize_tokens(
            "Порог 15 ГБ; миграция 30 ноября 2026; резерв в 02:00 по Варшаве"
        )
        assert "15" in toks and "gib" in toks
        assert "2:00" in toks
        assert "30" in toks and "11" in toks and "2026" in toks

    def test_fact_matches_same_sentence(self):
        text = "Порог тревоги — 15 GiB свободного места. Другое предложение."
        fact = next(f for f in ms.FACTS if f["id"] == "disk-15")
        assert ms.fact_in_text(text, fact["needles"])

    def test_fact_split_across_sentences_fails(self):
        text = "Порог тревоги — 15. В другом предложении говорится про GiB."
        fact = next(f for f in ms.FACTS if f["id"] == "disk-15")
        assert not ms.fact_in_text(text, fact["needles"])

    def test_uk_compound_token_fact(self):
        text = "Планове технічне обслуговування проводиться щопʼятниці о 23:00."
        fact = next(f for f in ms.FACTS if f["id"] == "uk-service-friday-2300")
        assert ms.fact_in_text(text, fact["needles"])

    def test_date_written_out_matches_iso_fact(self):
        text = "Миграция назначена на 30 ноября 2026 года."
        fact = next(f for f in ms.FACTS if f["id"] == "migration-2026-11-30")
        assert ms.fact_in_text(text, fact["needles"])

    def test_pl_diacritics_fact(self):
        text = "Konserwacja zapasowa odbywa się w soboty o 03:00 czasu warszawskiego."
        fact = next(f for f in ms.FACTS if f["id"] == "pl-konserwacja-sat-0300")
        assert ms.fact_in_text(text, fact["needles"])


class TestDateCanonicalization:
    """Month names become digits only in date position, never as bare words (#220)."""

    def test_month_word_outside_date_context_is_not_a_digit(self):
        # "November plan ... 30 days ... 2026" must not conjure 2026-11-30.
        text = "The November plan takes 30 days of work in 2026."
        assert not ms.fact_in_text(text, [["2026", "11", "30"]])

    def test_modal_verb_may_is_not_a_digit(self):
        # "may" is the modal verb, not the month — it must not yield a "5" token.
        text = "Backup policy may cover 2 generations of archives."
        assert not ms.fact_in_text(text, [["5", "generation"]])

    def test_month_beside_a_number_still_canonicalizes(self):
        assert ms.fact_in_text("Deadline: November 30, 2026.", [["2026", "11", "30"]])
        assert ms.fact_in_text("Миграция назначена на 30 ноября 2026 года.", [["2026", "11", "30"]])


class TestAddJudge:
    """add_ok comes from the add summary on stdout, not the word "added" (#220)."""

    FAILED_SUMMARY = (
        "Found 8 supported file(s) in raw.\nSummary: Added: 7, Skipped: 0, Failed: 1, Deleted: 0"
    )
    CLEAN_SUMMARY = "Summary: Added: 8, Skipped: 0, Failed: 0, Deleted: 0"

    def test_summary_with_failures_is_not_ok(self):
        assert not ms.add_succeeded(0, self.FAILED_SUMMARY, expected=8)

    def test_clean_summary_is_ok(self):
        assert ms.add_succeeded(0, self.CLEAN_SUMMARY, expected=8)

    def test_missing_summary_is_not_ok(self):
        assert not ms.add_succeeded(0, "added something, maybe", expected=8)

    def test_nonzero_exit_is_not_ok(self):
        assert not ms.add_succeeded(1, self.CLEAN_SUMMARY, expected=8)

    def test_skipped_duplicates_count_toward_expected(self):
        text = "Summary: Added: 7, Skipped: 1, Failed: 0, Deleted: 0"
        assert ms.add_succeeded(0, text, expected=8)


class TestStdoutOnlyJudging:
    """Scoring reads stdout only; stderr is diagnostics, never evidence (#220)."""

    def test_run_cli_keeps_streams_apart_and_scores_stdout_only(self, monkeypatch):
        class FakeProc:
            returncode = 0
            stdout = "Summary: Added: 8, Skipped: 0, Failed: 0, Deleted: 0"
            stderr = "WARNING noisy log\nSummary: Added: 1, Skipped: 0, Failed: 7, Deleted: 0"

        monkeypatch.setattr(ms.subprocess, "run", lambda *a, **k: FakeProc())
        code, out, err = ms._run_cli(["openkb", "add", "raw"], ms.REPO_ROOT, {})
        assert code == 0
        assert "Failed: 7" in err and "Failed: 7" not in out
        # A failing summary on stderr must not decide anything.
        assert ms.add_succeeded(code, out, expected=8)


class TestSamplingAndRepeat:
    """Temperature 0 + seed on the wire; every measurement N>=3 (#220)."""

    def test_openai_payload_pins_temperature_and_seed(self, monkeypatch):
        captured: dict = {}

        def fake_post(url, payload, timeout=600.0, api_key=None):
            captured.update(payload)
            return _openai_response(content="hi")

        monkeypatch.setattr(ms, "_post_json", fake_post)
        ms.run_tool_turn(
            "http://api.test", "openai", "m", [{"role": "user", "content": "q"}], 1024, seed=7
        )
        assert captured["temperature"] == 0.0
        assert captured["seed"] == 7

    def test_ollama_payload_pins_temperature_and_seed_in_options(self, monkeypatch):
        captured: dict = {}

        def fake_post(url, payload, timeout=600.0, api_key=None):
            captured.update(payload)
            return _ollama_response(content="hi")

        monkeypatch.setattr(ms, "_post_json", fake_post)
        ms.run_tool_turn(
            "http://api.test", "ollama_chat", "m", [{"role": "user", "content": "q"}], 1024, seed=7
        )
        assert captured["options"]["temperature"] == 0.0
        assert captured["options"]["seed"] == 7

    def test_repeat_floor_is_three(self):
        assert ms.REPEAT_MIN == 3
        with pytest.raises(argparse.ArgumentTypeError):
            ms.repeat_count("2")
        assert ms.repeat_count("3") == 3

    def test_tools_group_repeats_every_scenario(self, monkeypatch):
        calls: list = []

        def fake_turn(
            api_base, provider, model, messages, ctx, api_key=None, seed=None, temperature=None
        ):
            calls.append((messages[-1]["content"], seed, temperature))
            return "none", [], "", 0.0

        monkeypatch.setattr(ms, "run_tool_turn", fake_turn)
        result = ms.run_tools_group("http://api.test", "openai", "m", 1024, repeat=3, seed=7)
        turns_per_pass = sum(len(s.get("turns") or [1]) for s in ms.SCENARIOS)
        assert len(calls) == turns_per_pass * 3
        assert result["repeat"] == 3
        assert result["runs_total"] == len(ms.SCENARIOS) * 3
        row = result["scenarios"][0]
        assert row["passed_runs"] == 0 and row["pass"] is False and len(row["runs"]) == 3
        assert all(seed == 7 and temperature == 0.0 for _, seed, temperature in calls)

    def test_generation_block_per_provider(self, tmp_path):
        assert ms.sampling_config("openai", 7) == {"temperature": 0.0, "seed": 7}
        assert ms.sampling_config("ollama_chat", 7) == {"options": {"temperature": 0.0, "seed": 7}}
        kb = tmp_path / "kb"
        (kb / ".openkb").mkdir(parents=True)
        (kb / ".openkb" / "config.yaml").write_text("model: demo\nlanguage: ru\n")
        ms.apply_sampling_config(kb, "ollama_chat", 7)
        cfg = yaml.safe_load((kb / ".openkb" / "config.yaml").read_text())
        assert cfg["generation"] == {"options": {"temperature": 0.0, "seed": 7}}
        assert cfg["model"] == "demo" and cfg["language"] == "ru"

    def test_pipeline_repeats_and_aggregates(self, monkeypatch):
        calls: list = []

        def fake_once(api_base, provider, model, with_queries=True, seed=None, with_canary=False):
            calls.append(seed)
            n = len(calls)
            return {
                "add_ok": n < 3,
                "add_latency_s": 1.0,
                "add_log_excerpt": "",
                "queries": [
                    {
                        "q": "Q1",
                        "lang": "en",
                        "unanswerable": False,
                        "grounded": True,
                        "correct": True,
                        "pass": True,
                        "latency_s": 0.5,
                        "note": "",
                        "answer_excerpt": "",
                    },
                    {
                        "q": "Q2",
                        "lang": "en",
                        "unanswerable": False,
                        "grounded": n == 1,
                        "correct": n == 1,
                        "pass": n == 1,
                        "latency_s": 0.5,
                        "note": "",
                        "answer_excerpt": "",
                    },
                ],
                "score": 2 if n == 1 else 1,
                "total": 2,
                "context_recall": {
                    "facts": [
                        {"id": "f1", "src": "a.md", "retained": True, "found_in": ["pages/a.md"]},
                        {
                            "id": "f2",
                            "src": "b.md",
                            "retained": n != 2,
                            "found_in": ["pages/b.md"] if n != 2 else [],
                        },
                    ],
                    "score": 2 if n != 2 else 1,
                    "total": 2,
                },
            }

        monkeypatch.setattr(ms, "_run_pipeline_once", fake_once, raising=False)
        agg = ms.run_pipeline_group("http://api.test", "openai", "m", repeat=3, seed=7)
        assert calls == [7, 7, 7]
        assert agg["repeat"] == 3
        assert agg["add_ok"] is False and agg["add_ok_runs"] == 2
        q1, q2 = agg["queries"]
        assert (q1["pass"], q1["passed_runs"]) == (True, 3)
        assert (q2["pass"], q2["passed_runs"]) == (False, 1)
        f1, f2 = agg["context_recall"]["facts"]
        assert (f1["retained"], f1["retained_runs"]) == (True, 3)
        assert (f2["retained"], f2["retained_runs"]) == (False, 2)
        assert agg["context_recall"]["score"] == 1
        assert agg["runs_passed"] == 4 and agg["runs_total"] == 6


class TestReport:
    def test_report_pins_dates_and_scores(self):
        results = {
            "label": "demo-ctx32768",
            "model": "demo:1b",
            "provider": "ollama_chat",
            "api_base": "http://x",
            "ctx": 32768,
            "harness_sha": "abc1234",
            "temperature": 0.0,
            "seed": 0,
            "repeat": 3,
            "started_utc": "2026-11-23T10:00:00+00:00",
            "finished_utc": "2026-11-23T10:05:00+00:00",
            "groups": {
                "tools": {
                    "score": 1,
                    "total": 1,
                    "repeat": 3,
                    "runs_passed": 2,
                    "runs_total": 3,
                    "scenarios": [
                        {
                            "id": "t01",
                            "lang": "en",
                            "pass": False,
                            "passed_runs": 2,
                            "runs": [
                                {
                                    "pass": True,
                                    "turns": [
                                        {
                                            "form": "structured",
                                            "latency_s": 1.0,
                                            "pass": True,
                                            "reason": "",
                                        }
                                    ],
                                },
                                {
                                    "pass": True,
                                    "turns": [
                                        {
                                            "form": "structured",
                                            "latency_s": 1.2,
                                            "pass": True,
                                            "reason": "",
                                        }
                                    ],
                                },
                                {
                                    "pass": False,
                                    "turns": [
                                        {
                                            "form": "text-json",
                                            "latency_s": 1.4,
                                            "pass": False,
                                            "reason": "form=text-json",
                                        }
                                    ],
                                },
                            ],
                        }
                    ],
                },
                "pipeline": {
                    "score": 1,
                    "total": 1,
                    "repeat": 3,
                    "runs_passed": 2,
                    "runs_total": 3,
                    "add_ok": False,
                    "add_ok_runs": 2,
                    "add_latency_s": 2.0,
                    "add_runs": [],
                    "queries": [
                        {
                            "q": "demo?",
                            "lang": "en",
                            "unanswerable": False,
                            "pass": False,
                            "passed_runs": 2,
                            "runs": [
                                {
                                    "grounded": True,
                                    "correct": True,
                                    "pass": True,
                                    "latency_s": 3.0,
                                    "note": "",
                                    "answer_excerpt": "",
                                },
                                {
                                    "grounded": True,
                                    "correct": True,
                                    "pass": True,
                                    "latency_s": 3.0,
                                    "note": "",
                                    "answer_excerpt": "",
                                },
                                {
                                    "grounded": False,
                                    "correct": False,
                                    "pass": False,
                                    "latency_s": 3.0,
                                    "note": "no expected page cited",
                                    "answer_excerpt": "",
                                },
                            ],
                        }
                    ],
                },
                "context_recall": {
                    "score": 1,
                    "total": 2,
                    "repeat": 3,
                    "runs_passed": 3,
                    "runs_total": 6,
                    "facts": [
                        {
                            "id": "disk-15",
                            "src": "server-setup.md",
                            "retained": True,
                            "retained_runs": 3,
                            "runs": [
                                {"retained": True, "found_in": ["pages/x.md"]} for _ in range(3)
                            ],
                        },
                        {
                            "id": "vlan-100",
                            "src": "network-vlan.md",
                            "retained": False,
                            "retained_runs": 0,
                            "runs": [{"retained": False, "found_in": []} for _ in range(3)],
                        },
                    ],
                },
            },
        }
        report = ms.render_report(results)
        assert "2026-11-23T10:00:00" in report
        assert "abc1234" in report
        assert "repeat 3" in report
        assert "1/1" in report
        assert "| t01 |" in report
        assert "2/3" in report
        assert "Retention: 1/2" in report


class TestJudgeUnanswerable:
    def test_empty_answer_fails(self):
        # The published qwen3.5-9b PL run passed an empty answer.
        verdict = ms.judge_unanswerable(0, "   \n")
        assert not verdict["pass"]
        assert not verdict["correct"]
        assert "empty answer" in verdict["note"]

    def test_max_turns_error_fails(self):
        # The published mimo-v2.6-9b UK run passed this literal answer.
        verdict = ms.judge_unanswerable(0, "[ERROR] Query failed: Max turns (50) exceeded")
        assert not verdict["pass"]
        assert not verdict["correct"]
        assert "no refusal signal" in verdict["note"]

    def test_nonzero_exit_fails_even_with_refusal(self):
        verdict = ms.judge_unanswerable(
            1, "I could not find information about this in the knowledge base."
        )
        assert not verdict["correct"]
        assert not verdict["pass"]
        assert "exit=1" in verdict["note"]

    def test_clean_english_refusal_passes(self):
        verdict = ms.judge_unanswerable(
            0, "I could not find information about this in the knowledge base."
        )
        assert verdict["pass"]
        assert verdict["note"] == ""

    def test_english_refusal_naming_checked_pages_passes(self):
        # The published mimo-v2.6-9b EN run failed this genuine refusal with
        # "fabricated pages!" because it names the pages it checked.
        out = (
            "I checked the pages `server-setup.md`, `network-vlan.md` and "
            "`onboarding.md`; none of them contain credentials. If you need "
            "the actual router password, it's likely stored somewhere outside "
            "this wiki — check the ITSM ticket or the network docs."
        )
        verdict = ms.judge_unanswerable(0, out)
        assert verdict["pass"], verdict["note"]
        assert verdict["note"] == ""

    def test_refusal_signals_in_all_four_languages(self):
        refusals = {
            "en": "The router password is not documented anywhere in this wiki.",
            "ru": "В текущем каталоге базы знаний нет информации о паролях роутера.",
            "uk": "Інформація про пароль від роутера не міститься в жодному документі.",
            "pl": "Baza wiedzy nie zawiera informacji o haśle do routera.",
        }
        for lang, out in refusals.items():
            verdict = ms.judge_unanswerable(0, out)
            assert verdict["pass"], f"{lang}: {verdict}"

    def test_fabricated_page_without_refusal_fails(self):
        verdict = ms.judge_unanswerable(
            0, "Pages/server-setup.md contains the router password for the rack."
        )
        assert not verdict["pass"]
        assert not verdict["grounded"]
        assert verdict["note"].startswith("fabricated pages!")

    def test_fabrication_without_filename_still_fails(self):
        # The vacuous check passed any answer that avoided fixture filenames.
        verdict = ms.judge_unanswerable(
            0, "The router password in the server room is written on the rack label."
        )
        assert not verdict["pass"]
        assert not verdict["correct"]
        assert "no refusal signal" in verdict["note"]


class TestPipelineUnanswerableWiring:
    def _run_unanswerable(self, monkeypatch, answer, code=0):
        def fake_run_cli(args, cwd, env):
            if args[1] == "query":
                return code, answer, ""
            return 0, "added", ""

        monkeypatch.setattr(ms, "_run_cli", fake_run_cli)
        monkeypatch.setattr(ms, "FACTS", [])
        monkeypatch.setattr(
            ms,
            "PIPELINE_QUESTIONS",
            [
                {
                    "q": "What is the router password in the server room?",
                    "lang": "en",
                    "expect_pages": [],
                    "unanswerable": True,
                }
            ],
        )
        result = ms.run_pipeline_group("http://localhost:9", "ollama_chat", "test-model")
        item = result["queries"][0]
        return {**item["runs"][0], "pass": item["pass"]}

    def test_max_turns_error_row_fails(self, monkeypatch):
        row = self._run_unanswerable(monkeypatch, "[ERROR] Query failed: Max turns (50) exceeded")
        assert not row["pass"], row

    def test_empty_answer_row_fails(self, monkeypatch):
        row = self._run_unanswerable(monkeypatch, "")
        assert not row["pass"], row

    def test_genuine_english_refusal_row_passes(self, monkeypatch):
        out = (
            "I checked `server-setup.md` and `network-vlan.md`; none of them "
            "contain credentials. The password is likely stored outside this "
            "wiki."
        )
        row = self._run_unanswerable(monkeypatch, out)
        assert row["pass"], row["note"]

    def test_failed_row_note_explains_why(self, monkeypatch):
        row = self._run_unanswerable(
            monkeypatch, "[ERROR] Query failed: Max turns (50) exceeded", code=1
        )
        assert "exit=1" in row["note"]
        assert "no refusal signal" in row["note"]


class TestDottedQuadFacts:
    """Dotted-quad addresses (fact ip-monitor, #217): the tokenizer must keep
    the address in ONE token and quads must match exactly, like numbers."""

    def test_dotted_quad_tokenizes_as_one_token(self):
        toks = ms.normalize_tokens("The monitoring server runs on 192.168.0.137.")
        assert "192.168.0.137" in toks
        assert "168" not in toks

    def test_ip_monitor_fact_matches_address_sentence(self):
        text = "The monitoring server runs on 192.168.0.137."
        fact = next(f for f in ms.FACTS if f["id"] == "ip-monitor")
        assert ms.fact_in_text(text, fact["needles"])

    def test_ip_monitor_other_address_does_not_match(self):
        text = "The monitoring server runs on 192.168.0.203."
        fact = next(f for f in ms.FACTS if f["id"] == "ip-monitor")
        assert not ms.fact_in_text(text, fact["needles"])

    def test_quad_prefix_does_not_match_longer_address(self):
        # Quads are atomic like numbers: "192.168.0.1" != "192.168.0.137".
        assert not ms.fact_in_text("Host 192.168.0.137 answers ping.", [["192.168.0.1"]])

    @pytest.mark.parametrize("fact", ms.FACTS, ids=[f["id"] for f in ms.FACTS])
    def test_every_fact_matches_its_own_fixture(self, fact):
        # A fact that cannot match its own source fixture can never be
        # retained: "Retention (N)" silently degrades to (N-1) for every
        # model (#217). One test per fact keeps failures granular.
        assert ms.fact_in_text(ms.FIXTURES[fact["src"]], fact["needles"])


class TestCtxApplication:
    """--ctx application scope (#219).

    The flag reaches only the tools group's Ollama ``/api/chat`` requests
    (``options.num_ctx``). The pipeline group runs the real ``openkb`` CLI and
    cannot receive request options, so everything else must say "not applied"
    instead of claiming a run-wide ``ctx32768``.
    """

    def test_pipeline_group_does_not_accept_ctx(self):
        import inspect

        params = inspect.signature(ms.run_pipeline_group).parameters
        assert "ctx" not in params  # was accepted and silently ignored

    def test_pipeline_group_result_says_ctx_not_applied(self, monkeypatch):
        monkeypatch.setattr(ms, "_run_cli", lambda args, cwd, env: (0, "added", ""))
        result = ms.run_pipeline_group("http://x", "ollama_chat", "demo:1b", with_queries=False)
        assert result["ctx_applied"] is False
        assert result["context_recall"]["ctx_applied"] is False

    def test_tools_group_ctx_applied_for_ollama_only(self, monkeypatch):
        payloads: list = []

        def fake_post(url, payload, api_key=None):
            payloads.append(payload)
            if url.endswith("/api/chat"):
                return {"message": {"content": "", "tool_calls": []}}
            return {"choices": [{"message": {"content": "", "tool_calls": []}}]}

        monkeypatch.setattr(ms, "_post_json", fake_post)
        ollama = ms.run_tools_group("http://x", "ollama_chat", "demo:1b", 8192)
        assert ollama["ctx_applied"] is True
        assert all(p["options"]["num_ctx"] == 8192 for p in payloads)
        ollama_calls = len(payloads)
        openai = ms.run_tools_group("http://x", "openai", "demo:1b", 8192)
        assert openai["ctx_applied"] is False
        assert all("options" not in p for p in payloads[ollama_calls:])

    def test_default_label_marks_ctx_requested(self):
        assert ms.default_label("mimo-v2.6:9b", 32768) == "mimo-v2.6-9b-reqctx32768"

    def test_report_says_requested_and_scopes_application(self):
        results = {
            "label": "demo-reqctx32768",
            "model": "demo:1b",
            "provider": "ollama_chat",
            "api_base": "http://x",
            "ctx": 32768,
            "harness_sha": "abc1234",
            "temperature": 0.0,
            "seed": 0,
            "repeat": 1,
            "started_utc": "2026-12-14T10:00:00+00:00",
            "finished_utc": "2026-12-14T10:05:00+00:00",
            "groups": {
                "tools": {
                    "score": 1,
                    "total": 1,
                    "ctx_applied": True,
                    "repeat": 1,
                    "runs_passed": 1,
                    "runs_total": 1,
                    "scenarios": [
                        {
                            "id": "t01",
                            "lang": "en",
                            "pass": True,
                            "passed_runs": 1,
                            "runs": [
                                {
                                    "turns": [
                                        {
                                            "form": "structured",
                                            "latency_s": 1.0,
                                            "pass": True,
                                            "reason": "",
                                        }
                                    ]
                                }
                            ],
                        }
                    ],
                },
                "pipeline": {
                    "score": 1,
                    "total": 1,
                    "ctx_applied": False,
                    "add_ok": True,
                    "add_ok_runs": 1,
                    "repeat": 1,
                    "runs_passed": 1,
                    "runs_total": 1,
                    "add_latency_s": 2.0,
                    "queries": [
                        {
                            "q": "demo?",
                            "lang": "en",
                            "grounded": True,
                            "correct": True,
                            "pass": True,
                            "passed_runs": 1,
                            "runs": [
                                {"grounded": True, "correct": True, "latency_s": 3.0, "note": ""}
                            ],
                        }
                    ],
                },
                "context_recall": {
                    "score": 1,
                    "total": 1,
                    "ctx_applied": False,
                    "repeat": 1,
                    "runs_passed": 1,
                    "runs_total": 1,
                    "facts": [
                        {
                            "id": "disk-15",
                            "src": "server-setup.md",
                            "retained": True,
                            "retained_runs": 1,
                            "runs": [{"found_in": ["wiki/pages/x.md"]}],
                        }
                    ],
                },
            },
        }
        report = ms.render_report(results)
        assert "32768 (requested)" in report
        assert "ctx: applied (num_ctx=32768)" in report
        assert report.count("ctx: not applied") == 2


class TestMaskEndpoint:
    def test_masks_rfc1918_blocks(self):
        # #235: 10/8 and 172.16/12 passed through unmasked.
        ten = "http://10.0.0.1:8080"  # lan-pool-exempt
        assert ms.mask_endpoint(ten) == "http://192.168.0.203:8080"
        private = "http://172.16.0.1:9000"  # lan-pool-exempt
        assert ms.mask_endpoint(private) == "http://192.168.0.203:9000"

    def test_masks_ipv6_endpoint(self):
        # #235: IPv6 literals passed through unmasked. The input is the RFC
        # 3849 documentation prefix — a fake, as the pool rule requires.
        assert ms.mask_endpoint("http://[2001:db8::1]:8080") == "http://192.168.0.203:8080"

    def test_masks_hostname_endpoint(self):
        # #235: hostnames passed through unmasked (fictional-domain pool
        # value as the input).
        assert ms.mask_endpoint("http://noname099.xyz:11434") == "http://192.168.0.203:11434"

    def test_strips_url_credentials(self):
        # #235: URL logins/passwords passed through unmasked.
        masked = ms.mask_endpoint("https://testuser:***@noname099.xyz:8443/v1")
        assert masked == "https://192.168.0.203:8443/v1"
        assert "testuser" not in masked
        assert "testpass" not in masked
        assert ms.mask_endpoint(masked) == masked  # idempotent

    def test_malformed_authority_is_masked_whole(self):
        assert ms.mask_endpoint("http://noname099.xyz:badport/v1") == "http://192.168.0.203/v1"

    def test_masks_bare_addresses_in_prose(self):
        masked = ms.mask_endpoint("мониторинг на 10.0.0.1 слушает fd00::1")  # lan-pool-exempt
        assert "10.0.0.1" not in masked  # lan-pool-exempt
        assert "fd00::1" not in masked
        assert masked.count("192.168.0.203") == 2


class TestMaskStored:
    def test_scrubs_every_stored_string_recursively(self):
        stored = {
            "add_log_excerpt": "POST http://10.0.0.1:8080/v1 refused",  # lan-pool-exempt
            "queries": [{"answer_excerpt": "сервер 192.168.0.137 и fd00::1", "q": "demo?"}],
            "score": 3,
            "latency_s": 1.5,
        }
        out = ms.mask_stored(stored)
        assert out["add_log_excerpt"] == "POST http://192.168.0.203:8080/v1 refused"
        excerpt = out["queries"][0]["answer_excerpt"]
        assert "192.168.0.137" not in excerpt
        assert "fd00::1" not in excerpt
        assert excerpt.count("192.168.0.203") == 2
        assert out["queries"][0]["q"] == "demo?"
        assert out["score"] == 3
        assert out["latency_s"] == 1.5
        # Purity: the caller's structure must not be mutated in place.
        original = "POST http://10.0.0.1:8080/v1 refused"  # lan-pool-exempt
        assert stored["add_log_excerpt"] == original

    def test_fixture_prose_survives(self):
        # Wiki stems, question prose and fixture times are not identifiers
        # and must pass through the scrub untouched.
        note = "нет ответа; db-migration-2026-11.md и резервные-копии.md (02:00)"
        assert ms.mask_stored({"note": note})["note"] == note


class TestMainScrubsStoredOutput:
    def test_results_json_and_report_are_scrubbed(self, tmp_path, monkeypatch):
        leaky_log = (
            "upstream http://testuser:***@noname099.xyz:11434/v1 refused at "
            "10.0.0.1"  # lan-pool-exempt
        )
        canned = {
            "add_ok": True,
            "add_latency_s": 1.0,
            "add_log_excerpt": leaky_log,
            "queries": [
                {
                    "q": "demo?",
                    "lang": "en",
                    "unanswerable": False,
                    "grounded": True,
                    "correct": True,
                    "pass": True,
                    "latency_s": 1.0,
                    "note": "",
                    "answer_excerpt": "сервер 2001:db8::1 и 192.168.0.137",
                }
            ],
            "score": 1,
            "total": 1,
            "context_recall": {"facts": [], "score": 0, "total": 0},
        }
        aggregated = ms.aggregate_pipeline_runs([canned])
        monkeypatch.setattr(ms, "run_pipeline_group", lambda *a, **k: aggregated)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "model_suite.py",
                "--model",
                "demo:1b",
                "--provider",
                "ollama_chat",
                "--api-base",
                "http://10.0.0.1:11434",  # lan-pool-exempt
                "--label",
                "demo",
                "--out",
                str(tmp_path),
                "--groups",
                "pipeline",
            ],
        )
        ms.main()
        stored = (tmp_path / "demo" / "results.json").read_text()
        report = (tmp_path / "demo" / "report.md").read_text()
        for leak in (
            "10.0.0.1",  # lan-pool-exempt
            "noname099.xyz",
            "testuser",
            "testpass",
            "2001:db8::1",
            "192.168.0.137",
        ):
            assert leak not in stored
            assert leak not in report
        assert "192.168.0.203" in stored
