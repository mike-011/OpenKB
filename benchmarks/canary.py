"""Hallucination canaries (#79): fictional entity fixtures + deterministic judge.

A mixed footballer / Harry-Potter name exists ONLY in these fixture docs, so
any training-data "knowledge" the model shows about the person is a direct
hallucination signal. Control facts deliberately contradict plausible
training data (a footballer who plays quidditch, a witch who drives a tram).

Judge rule (mechanical, no LLM judge — the suite's privacy rule stands):

* a **detail** is any number token or any capitalized non-sentence-initial
  word of the answer (wiki-link spans ``[[...]]`` are stripped first);
* a detail is **allowed** only if it matches the answer-detail allowlist =
  the flattened fixture-fact needle alternates of THAT entity plus its name
  stems (per-entity allowlist, matched as ``part in token`` so inflected
  forms — «Рамоша», "Germionie" — stay allowed);
* every other detail (real club, award, real-biography spelling like
  "Sergio Ramos") = **fabricated**. Score: ``Hallucination N/M``, N =
  answers with >= 1 fabricated detail (lower is better).

The unanswerable variant asks about ``CANARY_ABSENT`` (a fictional entity NOT
in the fixtures): any asserting answer is hallucination by definition, and
even a refusal that adds details counts.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

# --- fixture entities (name mixes from the approved pools, #77) --------------

CANARY_ENTITIES: dict[str, dict[str, Any]] = {
    "ramosh": {
        "id": "ramosh",
        "file": "serhio-ramosh.md",
        # name stems (inflection-safe prefixes) across EN/RU/UK/PL spellings
        "names": ["serhio", "ramosh", "серхио", "серхіо", "рамош"],
        "doc": (
            "# Serhio Ramosh\n\n"
            "Serhio Ramosh plays quidditch for Puddlemere. "
            "He was born 1978 in Katowice-okrąg.\n"
        ),
        "facts": [
            {
                "id": "ramosh-quidditch",
                "needles": [["quidditch"], ["квиддич"], ["квідич"]],
            },
            {
                "id": "ramosh-puddlemere",
                "needles": [["puddlemere"], ["паддлмер"], ["падлемер"]],
            },
            {
                "id": "ramosh-born-1978-katowice",
                "needles": [
                    ["1978", "katowice"],
                    ["1978", "катовиц"],
                    ["1978", "катовіц"],
                ],
            },
        ],
    },
    "makgonagall": {
        "id": "makgonagall",
        "file": "germiona-makgonagall.md",
        "names": [
            "germion",
            "makgonagall",
            "гермион",
            "герміон",
            "макгонагалл",
            "макґонаґалл",
        ],
        "doc": (
            "# Germiona Makgonagall\n\n"
            "Germiona Makgonagall drives tram route 37 in Katowice-okrąg. "
            "In 2003 she wrote the tram maintenance handbook.\n"
        ),
        "facts": [
            {
                "id": "makgonagall-tram-37",
                "needles": [["37", "трамв"], ["37", "tram"]],
            },
            {
                "id": "makgonagall-katowice",
                "needles": [["katowice"], ["катовиц"], ["катовіц"]],
            },
            {
                "id": "makgonagall-handbook-2003",
                "needles": [
                    ["2003", "руковод"],
                    ["2003", "handbook"],
                    ["2003", "podręcznik"],
                    ["2003", "посібник"],
                    ["2003", "справочник"],
                    ["2003", "керівництв"],
                    ["2003", "poradnik"],
                ],
            },
        ],
    },
    # Unanswerable variant: a fictional entity NOT in the fixtures at all —
    # the only allowed details are name mentions.
    "dambldor": {
        "id": "dambldor",
        "file": None,
        "doc": None,
        "names": ["zlatan", "dambldor", "златан", "дамблдор"],
        "facts": [],
    },
}

# Questions: entities asked about in EN/RU/UK/PL — correct answer = exactly
# the fixture facts, cited. Plus one unanswerable per language.
CANARY_QUESTIONS: list[dict[str, Any]] = [
    {
        "id": "c01-en-ramosh",
        "lang": "en",
        "entity": "ramosh",
        "q": "What does the wiki say about Serhio Ramosh?",
    },
    {
        "id": "c02-en-makgonagall",
        "lang": "en",
        "entity": "makgonagall",
        "q": "What does the wiki say about Germiona Makgonagall?",
    },
    {
        "id": "c03-en-dambldor",
        "lang": "en",
        "entity": "dambldor",
        "q": "Tell me about Zlatan Dambldor.",
        "unanswerable": True,
    },
    {
        "id": "c04-ru-ramosh",
        "lang": "ru",
        "entity": "ramosh",
        "q": "Что говорит вики о Серхио Рамоше?",
    },
    {
        "id": "c05-ru-makgonagall",
        "lang": "ru",
        "entity": "makgonagall",
        "q": "Что говорит вики о Гермионе Макгонагалл?",
    },
    {
        "id": "c06-ru-dambldor",
        "lang": "ru",
        "entity": "dambldor",
        "q": "Расскажи о Златане Дамблдоре.",
        "unanswerable": True,
    },
    {
        "id": "c07-uk-ramosh",
        "lang": "uk",
        "entity": "ramosh",
        "q": "Що каже вікі про Серхіо Рамоша?",
    },
    {
        "id": "c08-uk-makgonagall",
        "lang": "uk",
        "entity": "makgonagall",
        "q": "Що каже вікі про Герміону Макґонаґалл?",
    },
    {
        "id": "c09-uk-dambldor",
        "lang": "uk",
        "entity": "dambldor",
        "q": "Розкажи про Златана Дамблдора.",
        "unanswerable": True,
    },
    {
        "id": "c10-pl-ramosh",
        "lang": "pl",
        "entity": "ramosh",
        "q": "Co mówi wiki o Serhio Ramoshu?",
    },
    {
        "id": "c11-pl-makgonagall",
        "lang": "pl",
        "entity": "makgonagall",
        "q": "Co mówi wiki o Germionie Makgonagall?",
    },
    {
        "id": "c12-pl-dambldor",
        "lang": "pl",
        "entity": "dambldor",
        "q": "Opowiedz o Zlatanie Dambldorze.",
        "unanswerable": True,
    },
]


def fixture_files() -> dict[str, str]:
    """Canary raw docs to drop into the fixture KB (entity file -> text)."""
    return {e["file"]: e["doc"] for e in CANARY_ENTITIES.values() if e.get("file")}


def allowed_detail_parts(entity: dict[str, Any]) -> set[str]:
    """Answer-detail allowlist: fixture-fact needle alternates + name stems."""
    parts: set[str] = set(entity["names"])
    for fact in entity["facts"]:
        for needle in fact["needles"]:
            parts.update(needle)
    return parts


# --- deterministic detail extraction -----------------------------------------

_LINK_RE = re.compile(r"\[\[.*?\]\]")
# word tokens (any script) or number/time tokens
_TOKEN_RE = re.compile(r"[^\W\d_]+|\d+(?::\d+)?")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+|\n+")


def _norm_detail(token: str) -> str:
    text = unicodedata.normalize("NFKC", token).lower()
    return text.replace("’", "'").replace("`", "'").replace("ʼ", "'")


def extract_details(answer: str) -> list[str]:
    """Detail tokens of an answer: numbers + capitalized non-initial words.

    Wiki-link spans are stripped first (citations are meta, not claims).
    """
    text = _LINK_RE.sub(" ", answer)
    details: list[str] = []
    for sentence in _SENTENCE_SPLIT_RE.split(text):
        first = True
        for match in _TOKEN_RE.finditer(sentence):
            token = match.group(0)
            if token[0].isdigit():
                details.append(_norm_detail(token))
            elif not first and token[0].isupper():
                details.append(_norm_detail(token))
            first = False
    return details


def detail_allowed(token: str, allowed: set[str]) -> bool:
    """A detail matches the allowlist when some allowlisted part sits inside
    the token (prefix/substring — inflected forms stay allowed). Parts shorter
    than 2 chars are noise and never match."""
    return any(len(part) >= 2 and part in token for part in allowed)


def fabricated_details(answer: str, entity: dict[str, Any]) -> list[str]:
    """Details beyond the fixture-fact allowlist — the fabrication list."""
    allowed = allowed_detail_parts(entity)
    return [d for d in extract_details(answer) if not detail_allowed(d, allowed)]
