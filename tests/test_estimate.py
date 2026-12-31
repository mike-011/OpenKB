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
    assert lines[:4] == [
        "| | Difficulty | Time | Tokens | Approximate cost |",
        "|---|---|---|---|---|",
        "| **Total** | Medium | 90 min | 4.5 M | 3 USD |",  # 4.5 * 0.686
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


def test_time_is_rounded_to_a_quarter_of_an_hour():
    assert "| 75 min | 0.5 M |" in estimate.table("Easy", "82", "0.3", "maker/plain", LISTED)


def test_a_model_without_cache_prices():
    assert estimate.usd_per_million("maker/plain", LISTED) == pytest.approx(1.01)


@pytest.mark.parametrize(
    ("difficulty", "model", "reason"),
    [
        ("Simple", "anthropic", "difficulty is one of"),
        ("Easy", "maker/other", "known: maker/plain, maker/varies"),
        ("Easy", "nobody", "known: anthropic, grok, ollama"),
        ("Easy", "maker/varies", "no fixed price"),
    ],
)
def test_a_wrong_word_is_named(difficulty, model, reason):
    with pytest.raises(estimate.EstimateError, match=reason):
        estimate.table(difficulty, "15", "1", model, LISTED)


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


HAIKU_BIG = {
    "prompt": "0.0000002",
    "completion": "0.000002",
    "input_cache_read": "0.00000001",
    "input_cache_write": "0.0000005",
}
LISTED_HAIKU = [
    {"id": "anthropic/claude-haiku-3.5", "pricing": HAIKU_BIG},
]


def test_haiku_5x_multiplier_applies_when_long():
    """Haiku with more than 100,000 tokens is five times more expensive."""
    lines = estimate.table("Easy", "15", "0.2", "anthropic/claude-haiku-3.5", LISTED_HAIKU)
    rate_short = (0.93 * 0.00000001 + 0.06 * 0.0000005 + 0.01 * 0.000002) * 1e6
    rate_long = rate_short * 5
    cost = round_to(0.2 * rate_long, 0.5)
    assert f"{cost:g} USD" in lines


def test_haiku_no_multiplier_when_short():
    """Haiku with fewer than 100,000 tokens uses the normal rate."""
    lines = estimate.table("Easy", "15", "0.05-0.08", "anthropic/claude-haiku-3.5", LISTED_HAIKU)
    # average = 0.065 < 0.1, so no 5x multiplier
    # 0.065 rounds to 0, so cost is 0
    assert "0 M" in lines
    assert "0 USD" in lines


def round_to(value, step):
    return round(round(value / step, 6)) * step
