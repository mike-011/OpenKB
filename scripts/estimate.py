"""Count the estimate of a task: minutes, tokens and cost by step, with a total (#997).

Whoever estimates guesses three things for each step: how hard it is, the minutes and the
million tokens. This script does the arithmetic and prints the table for the ticket.

    python3 scripts/estimate.py anthropic/claude-opus-5.6 <<'STEPS'
    The rule in CONTRIBUTING.md | Easy | 40 | 2
    The script with tests       | Medium | 120 | 5
    STEPS

Give at least the service (``anthropic``); then its default model counts. Prices are in
``scripts/model_prices.json``. ``--update-prices`` reads them again from the public list of
OpenRouter, which needs no key.
"""

from __future__ import annotations

import json
import math
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

PRICES = Path(__file__).with_name("model_prices.json")
PRICE_LIST = "https://openrouter.ai/api/v1/models"
DIFFICULTIES = ("Trivial", "Easy", "Medium", "Hard", "Extreme")
# Where the tokens of agent sessions go, measured on 372 sessions of this project with
# 2,952 million tokens (2026-12-30): most of them are the same text, read again.
SHARES = {"cache_read": 0.93, "input": 0.06, "output": 0.01}


class EstimateError(ValueError):
    """A step or a model that cannot be counted; the text says why."""


def usd_per_million(price: dict[str, float]) -> float:
    """The mean price of a million tokens. ``input`` is what is new, so written to the cache."""
    return sum(share * price[kind] for kind, share in SHARES.items())


def choose_model(name: str, services: dict) -> tuple[str, dict[str, float], bool]:
    """``(service/model, its price, whether the default was taken)``."""
    service, _, model = name.partition("/")
    if service not in services:
        raise EstimateError(f"unknown service {service!r}; known: {', '.join(sorted(services))}")
    entry = services[service]
    chosen = model or entry["default"]
    if chosen not in entry["models"]:
        known = ", ".join(sorted(entry["models"]))
        raise EstimateError(f"no price for {chosen!r} of {service}; known: {known}")
    return f"{service}/{chosen}", entry["models"][chosen], not model


def _up(value: float, step: float) -> float:
    return math.ceil(round(value / step, 6)) * step


def read_steps(text: str) -> list[tuple[str, str, int, float]]:
    """``name | difficulty | minutes | million tokens``, one step a line."""
    steps = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        parts = [part.strip() for part in line.strip().strip("|").split("|")]
        try:
            name, difficulty, minutes, tokens = parts
            row = (name, difficulty.capitalize(), float(minutes), float(tokens))
        except ValueError:
            raise EstimateError(
                f"line {number}: expected 'name | difficulty | minutes | million tokens'"
            ) from None
        if row[1] not in DIFFICULTIES:
            raise EstimateError(f"line {number}: difficulty is one of {', '.join(DIFFICULTIES)}")
        if not (0 < row[2] < math.inf and 0 <= row[3] < math.inf):
            raise EstimateError(f"line {number}: minutes and tokens must be positive numbers")
        steps.append((row[0], row[1], int(_up(row[2], 15)), _up(row[3], 0.5)))
    if not steps:
        raise EstimateError("no steps given")
    return steps


def table(steps: list[tuple[str, str, int, float]], model: str, prices: dict) -> str:
    """The block for the ticket. The whole task is as hard as its hardest step."""
    name, price, is_default = choose_model(model, prices["services"])
    rate = usd_per_million(price)
    rows = [(*step, _up(step[3] * rate, 0.5)) for step in steps]
    hardest = max((step[1] for step in steps), key=DIFFICULTIES.index)
    total = [sum(row[column] for row in rows) for column in (2, 3, 4)]
    lines = [
        "| Step | Difficulty | Time | Tokens | Cost |",
        "|---|---|---|---|---|",
        *(f"| {n} | {d} | {m} min | {t:g} M | {c:g} USD |" for n, d, m, t, c in rows),
        f"| **Total** | **{hardest}** | **{total[0]} min** | **{total[1]:g} M** "
        f"| **{total[2]:g} USD** |",
        "",
        f"Counted for {name}{' (model not given)' if is_default else ''} by the prices of "
        f"{prices['date']}, about {rate:.2f} USD for a million tokens.",
    ]
    return "\n".join(lines)


def updated_prices(prices: dict, listed: list[dict], today: str) -> dict:
    """The same services and models with the prices of the list."""
    by_id = {entry["id"]: entry["pricing"] for entry in listed}
    services = {}
    for service, entry in prices["services"].items():
        models = {}
        for model in entry["models"]:
            price = by_id.get(f"{entry['listed_as']}/{model}")
            if price is None:
                raise EstimateError(f"{service}/{model} is not in the list any more")
            new = price.get("input_cache_write") or price["prompt"]
            read = price.get("input_cache_read") or price["prompt"]
            models[model] = {
                "input": round(float(new) * 1e6, 4),
                "cache_read": round(float(read) * 1e6, 4),
                "output": round(float(price["completion"]) * 1e6, 4),
            }
        services[service] = {**entry, "models": models}
    return {**prices, "date": today, "services": services}


def main(arguments: list[str]) -> int:
    if len(arguments) != 1 or arguments[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if arguments and arguments[0] in ("-h", "--help") else 2
    prices = json.loads(PRICES.read_text(encoding="utf-8"))
    try:
        if arguments[0] == "--update-prices":
            with urllib.request.urlopen(PRICE_LIST, timeout=30) as answer:
                listed = json.load(answer)["data"]
            prices = updated_prices(prices, listed, datetime.now(UTC).date().isoformat())
            PRICES.write_text(json.dumps(prices, indent=2) + "\n", encoding="utf-8")
            print(f"{PRICES.name}: prices of {prices['date']}")
        else:
            print(table(read_steps(sys.stdin.read()), arguments[0], prices))
    except EstimateError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
