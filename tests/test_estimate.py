"""The arithmetic of an estimate is done by a script (#997)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

import openkb

_ROOT = Path(openkb.__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("estimate", _ROOT / "scripts" / "estimate.py")
estimate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(estimate)

PRICES = {
    "date": "2026-12-30",
    "services": {
        "one": {
            "default": "big",
            "listed_as": "maker",
            "models": {
                "big": {"input": 5.0, "cache_read": 0.2, "output": 20.0},
                "small": {"input": 0.0, "cache_read": 0.0, "output": 0.0},
            },
        }
    },
}


def test_a_table_with_rounded_steps_and_a_total():
    steps = estimate.read_steps("Rule | easy | 40 | 2\n\n| Script | Hard | 120 | 4.6 |\n")
    assert estimate.table(steps, "one", PRICES).splitlines() == [
        "| Step | Difficulty | Time | Tokens | Cost |",
        "|---|---|---|---|---|",
        "| Rule | Easy | 45 min | 2 M | 1.5 USD |",  # 2 * 0.686
        "| Script | Hard | 120 min | 5 M | 3.5 USD |",
        "| **Total** | **Hard** | **165 min** | **7 M** | **5 USD** |",
        "",
        "Counted for one/big (model not given) by the prices of 2026-12-30, about 0.69 USD "
        "for a million tokens.",
    ]


def test_the_named_model_counts():
    text = estimate.table([("Rule", "Easy", 15, 2.0)], "one/small", PRICES)
    assert "0 USD" in text and "one/small by" in text


@pytest.mark.parametrize(
    ("steps", "reason"),
    [
        ("", "no steps"),
        ("Rule | Easy | 45", "line 1: expected"),
        ("Rule | Easy | soon | 2", "line 1: expected"),
        ("Rule | Simple | 45 | 2", "difficulty is one of"),
        ("Rule | Easy | 0 | 2", "positive"),
        ("Rule | Easy | nan | 2", "positive"),
        ("Rule | Easy | inf | 2", "positive"),
    ],
)
def test_a_wrong_step_is_named(steps, reason):
    with pytest.raises(estimate.EstimateError, match=reason):
        estimate.read_steps(steps)


@pytest.mark.parametrize("model", ["two", "one/huge"])
def test_an_unknown_model_names_the_known_ones(model):
    with pytest.raises(estimate.EstimateError, match="known: "):
        estimate.choose_model(model, PRICES["services"])


def test_prices_are_read_from_the_list():
    listed = [
        {"id": "maker/big", "pricing": {"prompt": "0.000004", "completion": "0.00002"}},
        {
            "id": "maker/small",
            "pricing": {
                "prompt": "0.000001",
                "completion": "0.000002",
                "input_cache_read": "0.0000001",
                "input_cache_write": "0.00000125",
            },
        },
    ]
    new = estimate.updated_prices(PRICES, listed, "2027-01-01")
    assert new["date"] == "2027-01-01"
    assert new["services"]["one"]["models"] == {
        "big": {"input": 4.0, "cache_read": 4.0, "output": 20.0},
        "small": {"input": 1.25, "cache_read": 0.1, "output": 2.0},
    }
    with pytest.raises(estimate.EstimateError, match="not in the list"):
        estimate.updated_prices(PRICES, listed[:1], "2027-01-01")


def test_the_shipped_prices_and_the_shares_can_be_used():
    assert sum(estimate.SHARES.values()) == pytest.approx(1)
    prices = json.loads(estimate.PRICES.read_text(encoding="utf-8"))
    for service, entry in prices["services"].items():
        for model in entry["models"]:
            assert estimate.usd_per_million(
                estimate.choose_model(f"{service}/{model}", prices["services"])[1]
            )
        assert estimate.choose_model(service, prices["services"])[2]


def test_the_guide_has_the_same_difficulties():
    guide = (_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    rows = guide.split("| Difficulty | Meaning |")[1].split("\n\n")[0].splitlines()[2:]
    assert tuple(row.split("|")[1].strip() for row in rows) == estimate.DIFFICULTIES


def test_the_command(monkeypatch, capsys):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("Rule | Easy | 45 | 2\n"))
    assert estimate.main(["anthropic"]) == 0
    assert "**Total**" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO("Rule\n"))
    assert estimate.main(["anthropic"]) == 1
    assert "line 1" in capsys.readouterr().err
    assert estimate.main([]) == 2
