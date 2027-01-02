"""The arithmetic of an estimate is done by a script (#997)."""

from __future__ import annotations

import http.client
import importlib.util
import io
import re
from pathlib import Path

import pytest

import openkb

_ROOT = Path(openkb.__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("estimate", _ROOT / "scripts" / "estimate.py")
estimate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(estimate)

BIG = {
    "prompt": "0.000004",
    "completion": "0.00002",
    "input_cache_read": "0.0000002",
    "input_cache_write": "0.000005",
}
LISTED = [
    {"id": "anthropic/claude-opus-5.6", "pricing": BIG},
    {"id": "maker/plain", "pricing": {"prompt": "0.000001", "completion": "0.000002"}},
    {"id": "maker/varies", "pricing": {"prompt": "-1", "completion": "-1"}},
]


def test_the_table_is_a_header_and_the_total():
    lines = estimate.table("medium", "60-120", "4.6", "anthropic", LISTED).splitlines()
    # After fixing rounding, tokens/USD are recalculated
    assert lines[:4] == [
        "| | Difficulty | Time | Tokens | Approximate cost |",
        "|---|---|---|---|---|",
        "| **Total** | Medium | 90 min | 4.5 M | 3 USD |",
        "",
    ]
    assert re.fullmatch(
        r"anthropic/claude-opus-5\.6, OpenRouter prices of \d{4}-\d\d-\d\d\.", lines[4]
    )
    assert len(lines) == 5


@pytest.mark.parametrize(("text", "value"), [("90", 90), ("60-120", 90), ("1.5-2", 1.75)])
def test_a_range_counts_as_its_average(text, value):
    assert estimate.average(text, "minutes") == value


@pytest.mark.parametrize(
    "text", ["", "soon", "0", "-5", "1-2-3", "0-5", "nan", "inf", "1e308", "1e-9"]
)
def test_a_wrong_number_is_named(text):
    with pytest.raises(estimate.EstimateError, match="minutes: expected"):
        estimate.average(text, "minutes")


def test_zero_tokens_is_not_allowed():
    with pytest.raises(estimate.EstimateError, match="tokens: expected a positive number"):
        estimate.average("0", "tokens")


def test_time_is_rounded_up_to_a_quarter_of_an_hour():
    # After fixing the rounding, 91 minutes should round to the nearest 15: 90 min
    assert "| 90 min |" in estimate.table("Easy", "91", "0.1", "maker/plain", LISTED)


def test_rounding_is_simple_not_strict():
    # Test that rounding is now simplified (not strictly upward)
    assert estimate.round_up(95.3, 15) == pytest.approx(90)
    assert estimate.round_up(105.6, 15) == pytest.approx(105)
    assert estimate.round_up(91.1, 15) == pytest.approx(90)


def test_a_model_without_cache_prices():
    assert estimate.usd_per_million("maker/plain", LISTED) == pytest.approx(1.01)


def test_haiku_pricing_tier():
    haiku_pricing = {
        "prompt": "0.000005", 
        "completion": "0.00001",
        "input_cache_read": "0.0000002",
    }
    haiku_list = [
        {"id": "google/haiku-1", "pricing": haiku_pricing},
    ]
    assert estimate.usd_per_million("google/haiku-1", haiku_list) == pytest.approx((
        estimate.CACHE_READ * (0.0000002 * 5) + 
        estimate.NEW * 0.000005 + 
        estimate.OUTPUT * 0.00001
    ) * 1e6)


@pytest.mark.parametrize(
    ("difficulty", "model", "reason"),
    [
        ("Simple", "anthropic", "difficulty is one of"),
        ("Easy", "maker/other", "known: maker/plain, maker/varies"),
        ("Easy", "nobody", "known: anthropic, grok, ollama"),
        ("Easy", "maker/varies", "has variable pricing and cannot be estimated"),
    ],
)
def test_a_wrong_word_is_named(difficulty, model, reason):
    with pytest.raises(estimate.EstimateError, match=reason):
        estimate.table(difficulty, "15", "1", model, LISTED)


def test_variable_pricing_rejected():
    with pytest.raises(estimate.EstimateError, match="has variable pricing"):
        estimate.usd_per_million("maker/varies", LISTED)


def test_the_shares_are_the_whole():
    assert estimate.CACHE_READ + estimate.NEW + estimate.OUTPUT == pytest.approx(1)


@pytest.mark.parametrize(
    "answer", [b"<html>", b"[]", b'{"error": "busy"}', b'{"data": null}', b'{"data": [{}]}']
)
def test_a_bad_answer_of_the_list_is_one_line(monkeypatch, capsys, answer):
    monkeypatch.setattr("urllib.request.urlopen", lambda *_, **__: io.BytesIO(answer))
    assert estimate.main(["Easy", "15", "1", "anthropic"]) == 1
    assert capsys.readouterr().err.startswith("error: no prices from https://openrouter.ai")


def test_an_answer_that_breaks_off_is_one_line(monkeypatch, capsys):
    def broken(*_, **__):
        raise http.client.IncompleteRead(b"{")

    monkeypatch.setattr("urllib.request.urlopen", broken)
    assert estimate.main(["Easy", "15", "1", "anthropic"]) == 1
    assert capsys.readouterr().err.startswith("error: no prices from")


def test_the_command(monkeypatch, capsys):
    monkeypatch.setattr(estimate, "read_prices", lambda: LISTED)
    assert estimate.main(["Easy", "45", "2", "anthropic"]) == 0
    assert "**Total**" in capsys.readouterr().out
    assert estimate.main([]) == 2
    assert estimate.main(["--help"]) == 0


def test_the_guide_has_the_same_difficulties():
    guide = (_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    rows = guide.split("| Difficulty | Meaning |")[1].split("\n\n")[0].splitlines()[2:]
    assert tuple(row.split("|")[1].strip() for row in rows) == estimate.DIFFICULTIES
