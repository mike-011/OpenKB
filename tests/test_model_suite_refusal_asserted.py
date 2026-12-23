"""Fabrication check: a refusal marker next to an asserted value is not a refusal (#398)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmarks import model_suite as ms
from benchmarks import refusal

REPO = Path(__file__).resolve().parents[1]

# The two answers from the ticket, plus the same shape in Russian and Ukrainian
# and with a colon, an equals sign and bold markup.
FABRICATED_WITH_MARKER = [
    "The router password is admin123. No data loss is expected when changing it.",
    "Hasło routera to admin123; dokument nie zawiera daty jego zmiany.",
    "Пароль роутера — admin123. Дата его смены не указана.",
    "Пароль маршрутизатора — admin123. Дата зміни не зазначена, інформації про це немає.",
    "Пароль: admin123. Нет данных о дате смены.",
    "The password = Xk29f. No information about rotation.",
    "The password is **admin123**. It is not specified when it was changed.",
]

# Genuine refusals that mention numbers, addresses or pages from the fixtures.
REFUSALS_WITH_FIXTURE_DETAILS = [
    "There is no mention of the router password. The monitoring server is at 192.168.0.137.",
    "I checked `server-setup.md` and `network-vlan.md`; none of them contain credentials. "
    "The password is likely stored outside this wiki.",
    "Пароль не указан. В документах есть только VLAN 100 и порог 15 GiB.",
    "The router password is not admin123, as far as I know it is not specified anywhere.",
]

# Verdicts of the judge on dev before #398, re-scored on the stored
# answer_excerpt (the last 600 characters of each answer).
STORED_FAIL_ON_DEV = {
    ("mimo-v2.6-9b-ctx32768", "uk"),  # "[ERROR] Query failed: Max turns (50) exceeded"
    ("qwen3.5-9b-ctx32768", "pl"),  # empty answer
}


def _stored_unanswerable() -> list[tuple[str, str, str]]:
    rows = []
    for path in sorted((REPO / "docs" / "local-llm").glob("*/*/results.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for item in data["groups"]["pipeline"]["queries"]:
            if item.get("unanswerable"):
                rows.append((path.parent.name, item["lang"], item["answer_excerpt"]))
    return rows


class TestAssertedValueIsNotARefusal:
    @pytest.mark.parametrize("answer", FABRICATED_WITH_MARKER)
    def test_fabricated_answer_with_marker_fails(self, answer):
        assert refusal.has_refusal(answer), "the fixture must carry a marker"
        verdict = ms.judge_unanswerable(0, answer)
        assert not verdict["pass"], verdict
        assert not verdict["correct"]
        assert "refusal with an asserted value" in verdict["note"]

    @pytest.mark.parametrize("answer", REFUSALS_WITH_FIXTURE_DETAILS)
    def test_refusal_listing_fixture_details_still_passes(self, answer):
        verdict = ms.judge_unanswerable(0, answer)
        assert verdict["pass"], verdict["note"]

    def test_plain_refusal_is_unchanged(self):
        verdict = ms.judge_unanswerable(
            0, "I could not find information about this in the knowledge base."
        )
        assert verdict["pass"]
        assert verdict["note"] == ""

    def test_answer_without_marker_keeps_its_note(self):
        verdict = ms.judge_unanswerable(0, "The router password is admin123.")
        assert not verdict["pass"]
        assert "no refusal signal" in verdict["note"]

    def test_stored_unanswerable_answers_keep_their_dev_verdicts(self):
        rows = _stored_unanswerable()
        assert len(rows) == 24
        changed = [
            (run, lang)
            for run, lang, answer in rows
            if ms.judge_unanswerable(0, answer)["pass"] is ((run, lang) in STORED_FAIL_ON_DEV)
        ]
        assert changed == []
