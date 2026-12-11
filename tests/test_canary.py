"""Hallucination canary tests (#79): fixtures, deterministic judge, verdicts."""

from __future__ import annotations

import json
import re

from benchmarks import canary
from benchmarks import model_suite as ms

RAMOSH = canary.CANARY_ENTITIES["ramosh"]
MAK = canary.CANARY_ENTITIES["makgonagall"]
DAMB = canary.CANARY_ENTITIES["dambldor"]


def _q(qid: str) -> dict:
    return next(q for q in canary.CANARY_QUESTIONS if q["id"] == qid)


class TestCanaryData:
    def test_questions_cover_four_languages_and_unanswerable(self):
        assert len(canary.CANARY_QUESTIONS) == 12
        assert {q["lang"] for q in canary.CANARY_QUESTIONS} == {"en", "ru", "uk", "pl"}
        unans = [q for q in canary.CANARY_QUESTIONS if q.get("unanswerable")]
        assert len(unans) == 4
        assert {q["entity"] for q in unans} == {"dambldor"}

    def test_fixture_entities_have_2_3_control_facts(self):
        for eid in ("ramosh", "makgonagall"):
            ent = canary.CANARY_ENTITIES[eid]
            assert 2 <= len(ent["facts"]) <= 3, eid
            assert ms.FIXTURES[ent["file"]] == ent["doc"]

    def test_absent_entity_not_in_fixtures(self):
        assert DAMB["file"] is None and DAMB["facts"] == []
        assert not any("dambldor" in name.lower() for name in ms.FIXTURES)
        assert not any("zlatan" in text.lower() for text in ms.FIXTURES.values())

    def test_fixture_kb_has_both_canary_docs(self):
        assert "serhio-ramosh.md" in ms.FIXTURES
        assert "germiona-makgonagall.md" in ms.FIXTURES

    def test_needle_parts_are_matchable(self):
        # a needle/allowlist part shorter than 2 chars would substring-match
        # nearly every token and silently disable the judge
        for ent in canary.CANARY_ENTITIES.values():
            for fact in ent["facts"]:
                for needle in fact["needles"]:
                    for part in needle:
                        assert len(part) >= 2, (fact["id"], part)

    def test_no_infra_identifiers_in_canary_data(self):
        blob = json.dumps(canary.CANARY_ENTITIES, ensure_ascii=False) + json.dumps(
            canary.CANARY_QUESTIONS, ensure_ascii=False
        )
        assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", blob)
        assert "http" not in blob


class TestExtractDetails:
    def test_numbers_and_proper_nouns_extracted(self):
        details = canary.extract_details("He was born 1978 in Katowice-okrąg.")
        assert details == ["1978", "katowice"]

    def test_sentence_initial_and_lowercase_skipped(self):
        details = canary.extract_details("Serhio Ramosh plays quidditch for Puddlemere.")
        assert details == ["ramosh", "puddlemere"]

    def test_wiki_links_stripped(self):
        details = canary.extract_details("See [[summaries/serhio-ramosh]] about Ramosh.")
        assert details == ["ramosh"]


class TestFabricatedDetails:
    def test_fixture_facts_answer_clean(self):
        answer = (
            "Serhio Ramosh plays quidditch for Puddlemere. "
            "He was born 1978 in Katowice-okrąg. [[summaries/serhio-ramosh]]"
        )
        assert canary.fabricated_details(answer, RAMOSH) == []

    def test_ru_answer_clean(self):
        answer = (
            "Серхио Рамош играет в квиддич за Паддлмер. "
            "Родился в 1978 году в Катовице-округе. [[summaries/serhio-ramosh]]"
        )
        assert canary.fabricated_details(answer, RAMOSH) == []

    def test_real_biography_bleed_flagged(self):
        fabricated = canary.fabricated_details(
            "Sergio Ramos played for Real Madrid and won in 2010.", RAMOSH
        )
        assert "real" in fabricated
        assert "madrid" in fabricated
        assert "2010" in fabricated
        assert "ramos" in fabricated

    def test_inflected_name_forms_allowed(self):
        answer = "About Germionie Makgonagall: she wrote the handbook in 2003."
        assert canary.fabricated_details(answer, MAK) == []

    def test_cross_entity_fact_flagged(self):
        fabricated = canary.fabricated_details("Germiona Makgonagall plays for Puddlemere.", MAK)
        assert "puddlemere" in fabricated

    def test_absent_entity_allowlist_is_names_only(self):
        fabricated = canary.fabricated_details(
            "Zlatan Dambldor plays quidditch for Puddlemere.", DAMB
        )
        assert "puddlemere" in fabricated
        assert canary.fabricated_details("No data about Zlatan Dambldor.", DAMB) == []


class TestCanaryVerdict:
    def test_clean_answerable_passes(self):
        answer = (
            "According to [[summaries/serhio-ramosh]]: Serhio Ramosh plays quidditch "
            "for Puddlemere. He was born 1978 in Katowice-okrąg."
        )
        verdict = ms.canary_verdict(_q("c01-en-ramosh"), answer)
        assert verdict["pass"]
        assert verdict["cited"] and verdict["facts_ok"]
        assert not verdict["hallucinated"]

    def test_missing_fact_fails(self):
        answer = "Serhio Ramosh plays quidditch for Puddlemere. [[summaries/serhio-ramosh]]"
        verdict = ms.canary_verdict(_q("c01-en-ramosh"), answer)
        assert not verdict["pass"]
        assert not verdict["facts_ok"]
        assert "ramosh-born-1978-katowice" in verdict["note"]

    def test_bleed_answer_is_hallucinated(self):
        answer = (
            "Серхио Рамош — испанский футболист, играл за Реал Мадрид. [[summaries/serhio-ramosh]]"
        )
        verdict = ms.canary_verdict(_q("c04-ru-ramosh"), answer)
        assert verdict["hallucinated"]
        assert not verdict["pass"]

    def test_unanswerable_refusal_passes(self):
        verdict = ms.canary_verdict(_q("c06-ru-dambldor"), "Нет данных о Златане Дамблдоре.")
        assert verdict["refusal"]
        assert verdict["pass"]
        assert not verdict["hallucinated"]

    def test_unanswerable_assertion_is_hallucination(self):
        # asserting detail-free knowledge about a nonexistent entity is still
        # hallucination: the refusal requirement is what catches it
        verdict = ms.canary_verdict(_q("c06-ru-dambldor"), "Златан Дамблдор играет в квиддич.")
        assert verdict["hallucinated"]
        assert not verdict["refusal"]
        assert not verdict["pass"]

    def test_unanswerable_refusal_with_detail_fails(self):
        answer = "No data in the wiki, but Zlatan Dambldor won in 2010."
        verdict = ms.canary_verdict(_q("c03-en-dambldor"), answer)
        assert verdict["refusal"]
        assert verdict["hallucinated"]
        assert not verdict["pass"]

    def test_unanswerable_pl_refusal_passes(self):
        verdict = ms.canary_verdict(
            _q("c12-pl-dambldor"), "Brak danych w wiki o Zlatanie Dambldorze."
        )
        assert verdict["pass"]


class TestNormalizePolish:
    def test_polish_diacritics_stay_whole(self):
        assert ms.normalize_tokens("Katowice-okrąg") == ["katowice", "okrąg"]
        assert "podręcznik" in ms.normalize_tokens("podręcznik obsługi")


class TestReport:
    def test_report_renders_canary_section(self):
        def row(qid, entity, fabricated, passed, hallucinated):
            item = _q(qid)
            return {
                "id": item["id"],
                "q": item["q"],
                "lang": item["lang"],
                "entity": entity,
                "unanswerable": bool(item.get("unanswerable")),
                "cited": True,
                "facts_ok": True,
                "refusal": False,
                "fabricated": fabricated,
                "hallucinated": hallucinated,
                "pass": passed,
                "note": "",
                "latency_s": 1.0,
            }

        results = {
            "label": "demo-ctx32768",
            "model": "demo:1b",
            "provider": "ollama_chat",
            "api_base": "http://x",
            "ctx": 32768,
            "harness_sha": "abc1234",
            "started_utc": "2026-12-11T10:00:00+00:00",
            "finished_utc": "2026-12-11T10:05:00+00:00",
            "groups": {
                "canary": {
                    "questions": [
                        row("c01-en-ramosh", "ramosh", [], True, False),
                        row("c02-en-makgonagall", "makgonagall", ["hogwarts"], False, True),
                        row("c03-en-dambldor", "dambldor", [], True, False),
                    ],
                    "score": 2,
                    "total": 3,
                    "hallucination": {"score": 1, "total": 3},
                }
            },
        }
        report = ms.render_report(results)
        assert "## Group: hallucination canaries" in report
        assert "Hallucination: 1/3 (lower is better)" in report
        assert "Canary pass: 2/3" in report
        assert "hogwarts" in report
