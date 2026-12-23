"""Date canonicalisation of the benchmark judge: ordinal days and "may" (#389)."""

from __future__ import annotations

import pytest

from benchmarks import model_suite as ms

MIGRATION = [["2026", "11", "30"]]


class TestOrdinalDates:
    """An English ordinal suffix on the day keeps the month in date position."""

    @pytest.mark.parametrize(
        "text",
        [
            "The migration is scheduled for November 30th, 2026.",
            "It happens on the 30th November, 2026.",
            "It happens on the 30TH NOVEMBER, 2026.",
        ],
    )
    def test_ordinal_day_beside_the_month_matches(self, text):
        assert ms.fact_in_text(text, MIGRATION)

    @pytest.mark.parametrize(
        "text",
        [
            "Migracja jest zaplanowana na 30 listopada 2026.",
            "Миграция назначена на 30 ноября 2026 года.",
            "Миграция назначена на 30-го ноября 2026 года.",
            "Міграцію заплановано на 30 листопада 2026 року.",
            "Міграцію заплановано на 30-го листопада 2026 року.",
            "The migration is scheduled for November 30, 2026.",
            "The migration is scheduled for 30 November 2026.",
            "The migration is scheduled for the 30th of November 2026.",
            "The migration is scheduled for 2026-11-30.",
        ],
    )
    def test_real_date_forms_of_all_four_languages_match(self, text):
        assert ms.fact_in_text(text, MIGRATION)

    @pytest.mark.parametrize("suffix", ["st", "nd", "rd", "th"])
    def test_every_english_ordinal_suffix_is_accepted(self, suffix):
        assert "11" in ms.normalize_tokens(f"on the 3{suffix} November")
        assert "11" in ms.normalize_tokens(f"November 3{suffix}")

    def test_month_word_used_as_a_word_still_injects_no_digit(self):
        text = "The November plan takes 30 days of work in 2026."
        assert not ms.fact_in_text(text, MIGRATION)
        assert "11" not in ms.normalize_tokens(text)

    @pytest.mark.parametrize(
        "text",
        [
            "The 3rd release shipped; November was quiet.",
            "A 2x speed-up landed. November was quiet.",
            "We ran it 2x november-style.",
            "Rev 30b November build.",
        ],
    )
    def test_suffixed_numbers_not_adjacent_to_a_month_stay_untouched(self, text):
        assert "11" not in ms.normalize_tokens(text)


class TestModalMay:
    """The English word "may" after a number is a month only when it reads as one."""

    @pytest.mark.parametrize(
        "text",
        [
            "Phase 2 may take 14 days.",
            "Backup policy may cover 2 generations of archives.",
            "The 3rd may be slower than the rest.",
            "Step 2 may\ntake longer.",
        ],
    )
    def test_modal_may_after_a_number_is_not_a_five(self, text):
        assert "5" not in ms.normalize_tokens(text)

    @pytest.mark.parametrize(
        "text",
        [
            "The audit is on 2 May 2026.",
            "The audit is on 2 may 2026.",
            "The audit is on 2 May.",
            "The audit is on the 2nd May, 2026.",
            "The audit is on May 2, 2026.",
            "The audit is on may 2nd.",
            "THE AUDIT IS ON 2 MAY.",
        ],
    )
    def test_may_dates_still_canonicalise(self, text):
        tokens = ms.normalize_tokens(text)
        assert "5" in tokens and "2" in tokens

    def test_tokens_are_still_lowercased(self):
        assert ms.normalize_tokens("VLAN 100 Is The Server VLAN") == [
            "vlan",
            "100",
            "is",
            "the",
            "server",
            "vlan",
        ]
