"""Count the estimate of a task: time, tokens and approximate cost of the whole task (#997).

Guess how hard the task is, the minutes and the million tokens. A range counts as its
average. The script rounds, takes the price of today and prints the table for the ticket.

    python3 scripts/estimate.py Medium 60-120 7 anthropic

The last word is a service (``anthropic``, ``grok``, ``ollama``), then its default model
counts, or a model as https://openrouter.ai/models names it: ``anthropic/claude-sonnet-5.6``.
Prices are read from there at each run; no key is needed.
"""

from __future__ import annotations

import http.client
import json
import sys
import urllib.request
from datetime import UTC, datetime

PRICE_LIST = "https://openrouter.ai/api/v1/models"
DIFFICULTIES = ("Trivial", "Easy", "Medium", "Hard", "Extreme")
DEFAULT_MODELS = {
    "anthropic": "anthropic/claude-opus-5.6",
    "grok": "x-ai/grok-4.7",
    "ollama": "z-ai/glm-5.4",
}
# Where the tokens of agent sessions go, measured on 372 sessions of this project with
# 2,952 million tokens (2026-12-30): most of them are the same text, read again.
CACHE_READ, NEW, OUTPUT = 0.93, 0.06, 0.01


class EstimateError(ValueError):
    """An estimate that cannot be counted; the text says why."""


def average(text: str, what: str) -> float:
    """``90`` as it is, ``60-120`` as its average."""
    try:
        values = [float(part) for part in text.split("-")]
    except ValueError:
        values = []
    if len(values) not in (1, 2) or not all(0.01 <= v <= 1e6 for v in values):
        raise EstimateError(f"{what}: expected a number from 0.01 or a range like 60-120")
    return sum(values) / len(values)


def round_to(value: float, step: float) -> float:
    return round(round(value / step, 6)) * step


def read_prices() -> list[dict]:
    """The public list of models with their prices."""
    try:
        with urllib.request.urlopen(PRICE_LIST, timeout=30) as answer:
            listed = json.load(answer)["data"]
        return [{"id": entry["id"], "pricing": entry["pricing"]} for entry in listed]
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
        raise EstimateError(f"no prices from {PRICE_LIST}: {error}") from None


def usd_per_million(model: str, listed: list[dict]) -> float:
    """The mean price of a million tokens of an agent session."""
    price = next((entry["pricing"] for entry in listed if entry["id"] == model), None)
    if price is None:
        maker = model.split("/")[0] + "/"
        names = [e["id"] for e in listed if e["id"].startswith(maker) and ":" not in e["id"]]
        known = ", ".join(sorted(names))
        raise EstimateError(
            f"{model!r} is not in the price list; known: {known or ', '.join(DEFAULT_MODELS)}"
        )
    # New text is written to the cache, where a service asks a price for that.
    new = float(price.get("input_cache_write") or price["prompt"])
    read = float(price.get("input_cache_read") or price["prompt"])
    output = float(price["completion"])
    if min(new, read, output) < 0:  # the list writes -1 for a price that varies
        raise EstimateError(f"{model!r} has no fixed price")
    return (CACHE_READ * read + NEW * new + OUTPUT * output) * 1e6


def table(difficulty: str, minutes: str, tokens: str, model: str, listed: list[dict]) -> str:
    """The block for the ticket."""
    difficulty = difficulty.capitalize()
    if difficulty not in DIFFICULTIES:
        raise EstimateError(f"difficulty is one of {', '.join(DIFFICULTIES)}")
    time = round_to(average(minutes, "minutes"), 15)
    million = round_to(average(tokens, "million tokens"), 0.5)
    model = DEFAULT_MODELS.get(model, model)
    rate = usd_per_million(model, listed)
    # Haiku charges five times more for prompts above 100,000 tokens;
    # the price list has only the lower rate.
    if "haiku" in model.lower() and average(tokens, "tokens") > 0.1:
        rate *= 5
    return "\n".join(
        [
            "| | Difficulty | Time | Tokens | Approximate cost |",
            "|---|---|---|---|---|",
            f"| **Total** | {difficulty} | {time} min | {million:g} M "
            f"| {round_to(million * rate, 0.5):g} USD |",
            "",
            f"{model}, OpenRouter prices of {datetime.now(UTC).date().isoformat()}.",
        ]
    )


def main(arguments: list[str]) -> int:
    if len(arguments) != 4:
        print(__doc__)
        return 0 if arguments in (["-h"], ["--help"]) else 2
    try:
        print(table(*arguments, read_prices()))
    except EstimateError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
