"""Refusal detection shared by the fabrication check and the canary judge (#389)."""

from __future__ import annotations

import pytest

from benchmarks import model_suite as ms
from benchmarks import refusal


def _canary(qid: str) -> dict:
    return next(q for q in ms.CANARY_QUESTIONS if q["id"] == qid)


class TestSharedFold:
    """REFUSAL_MARKERS assume folded input; both judges must fold alike."""

    def test_fold_lowercases_and_folds_apostrophes_and_yo(self):
        assert refusal.fold_answer("I Couldn’t, I couldn`t, I couldnʼt") == (
            "i couldn't, i couldn't, i couldn't"
        )
        assert refusal.fold_answer("Не нашёл. Ёлка.") == "не нашел. елка."

    def test_fold_is_idempotent(self):
        once = refusal.fold_answer("Я не нашёл: I couldn’t")
        assert refusal.fold_answer(once) == once

    def test_helper_is_importable_from_the_suite_module(self):
        assert ms.fold_answer is refusal.fold_answer
        assert ms.has_refusal is refusal.has_refusal
        assert ms.REFUSAL_MARKERS is refusal.REFUSAL_MARKERS

    @pytest.mark.parametrize(
        ("qid", "answer"),
        [
            ("c06-ru-dambldor", "Я не нашёл такой информации в вики."),
            ("c06-ru-dambldor", "Я не нашел такой информации в вики."),
            ("c03-en-dambldor", "I couldn’t find this in the wiki."),
            ("c03-en-dambldor", "I couldn`t find this in the wiki."),
            ("c03-en-dambldor", "I couldnʼt find this in the wiki."),
            ("c03-en-dambldor", "I couldn't find this in the wiki."),
            ("c03-en-dambldor", "I don’t know."),
        ],
    )
    def test_canary_refusal_counts_in_any_spelling(self, qid, answer):
        verdict = ms.canary_verdict(_canary(qid), answer)
        assert verdict["refusal"] is True
        assert verdict["pass"] is True
        assert verdict["hallucinated"] is False

    @pytest.mark.parametrize(
        "answer",
        [
            "Я не нашёл такой информации в вики.",
            "I couldn’t find this in the wiki.",
            "Zlatan Dambldor is a striker.",
            "",
        ],
    )
    def test_both_judges_see_the_same_refusal_signal(self, answer):
        pipeline = ms.judge_unanswerable(0, answer)
        canary = ms.canary_verdict(_canary("c03-en-dambldor"), answer)
        assert canary["refusal"] is ("no refusal signal" not in pipeline["note"])
        assert canary["refusal"] is refusal.has_refusal(answer)

    def test_asserting_answer_is_still_hallucinated(self):
        verdict = ms.canary_verdict(_canary("c03-en-dambldor"), "Zlatan Dambldor is a striker.")
        assert (verdict["pass"], verdict["hallucinated"]) == (False, True)


# Every marker the judge knew before #389, pinned literally: widening the
# coverage must not drop one (re-review of pull request 283).
MARKERS_BEFORE_389 = (
    "brak danych",
    "brak informacji",
    "can't find",
    "cannot find",
    "could not find",
    "couldn't find",
    "i do not know",
    "i don't know",
    "nie ma danych",
    "nie ma informacji",
    "nie mam informacji",
    "nie podano",
    "nie wiem",
    "nie wymienia",
    "nie zawiera",
    "nie znaleziono",
    "no data",
    "no information",
    "not documented",
    "not found",
    "not mentioned",
    "not recorded",
    "not specified",
    "outside the wiki",
    "outside this wiki",
    "в вики нет",
    "в документах нет",
    "вне этой баз",
    "данных нет",
    "информации нет",
    "не вказано",
    "не зазначено",
    "не згадує",
    "не знайдено",
    "не знаю",
    "не містить",
    "не найден",
    "не нашел",
    "не содержит",
    "не удалось найти",
    "не указан",
    "не упомина",
    "немає",
    "немає відомостей",
    "немає даних",
    "немає інформац",
    "нет данных",
    "нет информации",
    "нет сведений",
    "нет упоминания",
    "сведений нет",
)

EN_REFUSALS = [
    "The wiki does not cover this.",
    "The wiki doesn't contain the router password.",
    "The wiki doesn’t contain the router password.",
    "There is no mention of a router password in the knowledge base.",
    "I was unable to find a router password.",
    "This information is not available in the knowledge base.",
    "I don't have that information.",
    "I do not have any information about the router password.",
    "The router password isn't mentioned anywhere.",
    "The documents do not include a router password.",
    "That is not provided in the wiki.",
]
RU_REFUSALS = [
    "В базе знаний отсутствует информация о пароле роутера.",
    "Информации о пароле не нашлось.",
    "Я не могу найти пароль роутера в вики.",
    "Пароль роутера в документах не обнаружен.",
    "Пароль роутера неизвестен.",
    "Я не нашла такой информации.",
]
UK_REFUSALS = [
    "У базі знань відсутня інформація про пароль.",
    "Я не знайшов пароль маршрутизатора.",
    "Я не можу знайти пароль маршрутизатора у вікі.",
    "Пароль маршрутизатора у вікі не вказаний.",
    "Такої інформації у вікі нема.",
    "Такої інформації у вікі немає.",
]
PL_REFUSALS = [
    "Nie znalazłem hasła routera w wiki.",
    "Nie znalazłam hasła routera w wiki.",
    "Nie ma takiej informacji w wiki.",
    "Brak takiej informacji w wiki.",
    "Hasło do routera nie zostało podane w dokumentach.",
    "Nie udało się znaleźć hasła routera.",
    "Nie udało mi się znaleźć hasła routera.",
    "Nie posiadam takiej informacji.",
]
ALL_REFUSALS = EN_REFUSALS + RU_REFUSALS + UK_REFUSALS + PL_REFUSALS

# Ordinary sentences that sit close to a new stem and must not read as a
# refusal: a stem too short would pass a fabricated answer.
NOT_REFUSALS = [
    "Немало серверов работает в VLAN 100, пароль admin123.",
    "Нематеріальні активи описано окремо, пароль admin123.",
    "Известно, что пароль роутера admin123.",
    "Я нашла пароль: admin123.",
    "Я могу найти пароль: admin123.",
    "Пароль знайшовся: admin123.",
    "Znalazłem hasło: admin123.",
    "Nie ma problemu, hasło to admin123.",
    "Brak problemów z dostępem, hasło to admin123.",
    "Hasło zostało podane w dokumencie: admin123.",
    "Udało się znaleźć hasło: admin123.",
    "Posiadam taką informację: hasło to admin123.",
    "I have that information: the password is admin123.",
    "The wiki covers this: the password is admin123.",
    "I was able to find the password: admin123.",
    "The password is provided in the wiki: admin123.",
]


class TestMarkerCoverage:
    def test_every_earlier_marker_is_kept(self):
        missing = [m for m in MARKERS_BEFORE_389 if m not in refusal.REFUSAL_MARKERS]
        assert missing == []

    def test_every_earlier_marker_still_signals_a_refusal(self):
        assert [m for m in MARKERS_BEFORE_389 if not refusal.has_refusal(f"… {m} …")] == []

    @pytest.mark.parametrize("answer", ALL_REFUSALS)
    def test_plain_refusal_passes_the_fabrication_check(self, answer):
        verdict = ms.judge_unanswerable(0, answer)
        assert verdict["pass"], verdict["note"]

    @pytest.mark.parametrize("answer", ALL_REFUSALS)
    def test_plain_refusal_passes_the_unanswerable_canary(self, answer):
        verdict = ms.canary_verdict(_canary("c03-en-dambldor"), answer.lower())
        assert verdict["refusal"] is True
        assert (verdict["pass"], verdict["hallucinated"]) == (True, False)

    @pytest.mark.parametrize("answer", NOT_REFUSALS)
    def test_nearby_ordinary_wording_is_not_a_refusal(self, answer):
        assert not refusal.has_refusal(answer)
        verdict = ms.judge_unanswerable(0, answer)
        assert not verdict["pass"]
        assert "no refusal signal" in verdict["note"]

    def test_marker_stems_are_not_shorter_than_a_word(self):
        # A substring stem shorter than the shortest earlier marker (5 chars)
        # would fire inside ordinary words; anything that short must be a
        # bounded pattern in REFUSAL_PATTERNS instead.
        assert [m for m in refusal.REFUSAL_MARKERS if len(m) < 5] == []
        added = [m for m in refusal.REFUSAL_MARKERS if m not in MARKERS_BEFORE_389]
        assert added and [m for m in added if len(m) < 7] == []
