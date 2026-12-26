"""The text of an error is never a passed answer, in the judges themselves (#806)."""

from __future__ import annotations

import pytest

from benchmarks import model_suite as ms

# Each text holds a refusal marker, so a judge that reads it as an answer passes it.
ERRORS = [
    "[ERROR] Query failed: Max turns (50) exceeded, there is no information",
    "[ERROR] Query failed: the model is not specified",
    "log line\n  [ERROR] Query failed: no information about this model",
]


@pytest.mark.parametrize("text", ERRORS)
def test_an_error_text_is_not_a_refusal_of_the_pipeline(text):
    assert ms.has_refusal(text)
    verdict = ms.judge_unanswerable(0, text)
    assert (verdict["pass"], verdict["correct"]) == (False, False)
    assert "error" in verdict["note"]


@pytest.mark.parametrize("text", ERRORS)
def test_an_error_text_is_neither_a_refusal_nor_an_invention_of_a_canary(text):
    for item in ms.CANARY_QUESTIONS:
        verdict = ms.canary_verdict(item, text)
        assert (verdict["pass"], verdict["hallucinated"], verdict["fabricated"]) == (
            False,
            False,
            [],
        )


def test_an_error_text_that_names_page_and_fact_passes_no_question(monkeypatch):
    text = "[ERROR] Query failed: server-setup: the disk alarm threshold is 15 GiB."
    monkeypatch.setattr(ms, "_run_cli", lambda args, cwd, env: (0, text, ""))
    question = next(q for q in ms.PIPELINE_QUESTIONS if q["expect_pages"] == ["server-setup.md"])
    monkeypatch.setattr(ms, "PIPELINE_QUESTIONS", [question])
    assert ms.answer_cites(text, question["expect_pages"])
    assert ms._run_pipeline_once("http://127.0.0.1:9", "openai", "m")["score"] == 0


def test_a_real_refusal_still_passes():
    assert ms.judge_unanswerable(0, "There is no information about it.")["pass"]
