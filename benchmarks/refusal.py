"""Refusal detection for the benchmark judge (#216, #389).

An unanswerable question passes only when the answer refuses. The signal is
deterministic — marker phrases, no LLM judge (the suite's privacy rule) —
and shared by the pipeline fabrication check (``judge_unanswerable``) and
the canary judge (``canary_verdict``): both go through ``has_refusal``, so
an answer is folded the same way wherever it is judged.

Known limit, by construction: the markers are substrings of the whole
answer. A refusal in a wording that is not listed is scored as a failure,
and an answer that fabricates and also happens to contain a marker ("The
password is admin123. Its expiry date is not specified.") is scored as a
refusal. Telling those apart needs to know what the marker refers to, which
a phrase list cannot; see benchmarks/README.md.
"""

from __future__ import annotations

import re

REFUSAL_MARKERS = (
    # Refusal signals in all four benchmark languages (en/ru/uk/pl) (#216):
    # an unanswerable answer passes only when it refuses. Matched as substrings
    # of the lowercased answer with apostrophes and ё folded, so a refusal
    # counts in any bench language regardless of the question's language.
    # en
    "could not find",
    "couldn't find",
    "cannot find",
    "can't find",
    "no information",
    "no data",
    "not found",
    "not documented",
    "not mentioned",
    "not recorded",
    "not specified",
    "i don't know",
    "i do not know",
    "outside this wiki",
    "outside the wiki",
    # en, added by #389 (wordings the re-review found scored as failures)
    "does not cover",
    "doesn't cover",
    "does not contain",
    "doesn't contain",
    "do not contain",
    "don't contain",
    "does not include",
    "doesn't include",
    "do not include",
    "don't include",
    "no mention",
    "unable to find",
    "not available",
    "isn't available",
    "isn't mentioned",
    "aren't mentioned",
    "not provided",
    "isn't provided",
    "isn't specified",
    "isn't documented",
    # ru
    "нет данных",
    "данных нет",
    "нет информации",
    "информации нет",
    "нет сведений",
    "сведений нет",
    "нет упоминания",
    "не указан",
    "не знаю",  # ru + uk
    "не найден",
    "не нашел",
    "не содержит",
    "не упомина",
    "не удалось найти",
    "в вики нет",
    "в документах нет",
    "вне этой баз",
    # ru, added by #389
    "отсутств",
    "не нашл",
    "не могу найти",
    "не обнаруж",
    "неизвест",  # неизвестно / неизвестен
    # uk
    "немає",
    "не зазначено",
    "не вказано",
    "не знайдено",
    "не згадує",
    "не містить",
    # uk, added by #389 (bare "нема" is a bounded pattern below)
    "відсутн",
    "не знайш",
    "не можу знайти",
    "не вказан",
    "невідом",
    # pl
    "brak danych",
    "brak informacji",
    "nie znaleziono",
    "nie podano",
    "nie wiem",
    "nie zawiera",
    "nie wymienia",
    "nie ma danych",
    "nie ma informacji",
    "немає даних",
    "немає інформац",
    "немає відомостей",
    "nie mam informacji",
    # pl, added by #389 ("nie ma ..." / "brak ..." with a word between are
    # bounded patterns below)
    "nie znalaz",
    "nie posiadam",
)

# Refusals that a bare substring cannot express safely (#389): a short word
# that must stand alone, or a phrase with one or two free words inside. Run
# on the folded answer, like the markers.
_FREE_WORDS = r"(?:\w+ ){0,2}"
REFUSAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    # en: "I don't have that information", "I do not have any data"
    re.compile(rf"\b(?:don't|do not) have {_FREE_WORDS}(?:information|data|details)\b"),
    # uk: "нема" as a word — not "немало", not "нематеріальний"
    re.compile(r"(?<!\w)нема(?!\w)"),
    # pl: "nie ma takiej informacji", "brak takich danych", "nie ma wzmianki"
    re.compile(rf"\b(?:nie ma|brak) {_FREE_WORDS}(?:informacji|danych|wzmianki)\b"),
    # pl: "nie zostało podane", "nie została nigdzie podana"
    re.compile(r"\bnie został[aoy]? (?:\w+ )?podan"),
    # pl: "nie udało się znaleźć", "nie udało mi się tego znaleźć"
    re.compile(r"\bnie udało (?:mi )?się (?:\w+ )?znaleźć\b"),
)


def fold_answer(text: str) -> str:
    """Fold an answer to the form the markers are written in.

    Lowercase, typographic apostrophes and back-ticks to ``'``, Cyrillic
    yo to ye. Idempotent.
    """
    folded = text.lower()
    for apostrophe in ("’", "`", "ʼ"):
        folded = folded.replace(apostrophe, "'")
    return folded.replace("ё", "е")


def has_refusal(text: str) -> bool:
    """True when the answer carries a refusal signal in any bench language."""
    folded = fold_answer(text)
    if any(marker in folded for marker in REFUSAL_MARKERS):
        return True
    return any(pattern.search(folded) is not None for pattern in REFUSAL_PATTERNS)
