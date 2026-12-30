"""OpenKB model comparison suite (#60).

One task set x one harness (OpenKB) x N models -> comparable results.

Groups
------
tools    -- raw tool-call structure against the model's native API
            (Ollama /api/chat or OpenAI-compatible /v1/chat/completions).
            Records HOW the tool call arrives: structured `tool_calls`,
            tool JSON emitted as plain text (the known small-model failure
            mode), or nothing.
pipeline -- the real ``openkb`` CLI on a fixed fixture KB: init -> add ->
            grounded queries + one unanswerable (fabrication check).
canary   -- hallucination canaries (#79): fictional entities (mixed
            footballer/HP names) with fixture-only control facts; answers
            judged against a detail allowlist = fixture facts. Shares the
            pipeline KB build.

``--ctx`` is a REQUESTED context (#219): it is applied only to the tools
group's Ollama ``/api/chat`` calls (``options.num_ctx``). The pipeline
group runs the real ``openkb`` CLI and the suite does not pass ``--ctx``
to it, and OpenAI-compatible requests
carry no ctx knob — so every group the flag did not reach says "not
applied" in the report, and the auto label marks the value
``-reqctx{N}`` instead of claiming a run-wide ``ctx{N}``.

Usage
-----
    python benchmarks/model_suite.py \
        --model mimo-v2.6:9b --provider ollama_chat \
        --api-base http://192.168.0.203:11434 --ctx 32768 \
        --label mimo-v2.6-9b-reqctx32768 --out docs/local-llm/ollama

Sampling protocol (#220, scoped per group since #389): temperature 0 and
a fixed ``--seed`` are sent

* tools -- on every request (the suite builds the payload itself);
* pipeline, canary, context-recall -- not at all: these groups run the real
  ``openkb`` CLI, which adds no sampling parameter to a request (#668), so
  the model server's defaults apply.

The report prints one ``sampling:`` line per group saying exactly that.
"Sent" is what the suite controls; whether the server honours a seed is up
to the provider. ``--repeat`` is run-wide: every measured item is scored
``--repeat`` times (min 3) and a published score must be stable across all
runs — that, not the pins, is what bounds the variance of ``add``.

Slices (#1042): every step of the run is stored in the ``--work`` folder, and the
same command goes on with the first open step. ``--max-seconds`` ends a slice,
``--only`` picks steps, ``--drop`` leaves a test out, ``--list`` shows the steps,
``--redo-errors`` opens the steps again that ended with an error of the connection.

Writes ``<out>/<label>/results.json`` and ``<out>/<label>/report.md`` with
UTC date/time and the harness git SHA pinned in both.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
from functools import partial
from pathlib import Path
from typing import Any

from openkb.locks import atomic_write_text

try:  # package import (tests: `from benchmarks import model_suite`)
    from benchmarks.canary import (
        CANARY_ENTITIES,
        CANARY_QUESTIONS,
        fabricated_details,
        fixture_files,
    )
    from benchmarks.cli_run import command_error, own_settings_env
    from benchmarks.refusal import (
        REFUSAL_MARKERS as REFUSAL_MARKERS,  # re-exported: tests and callers read ms.*
    )
    from benchmarks.refusal import fold_answer, has_refusal, refuses
    from benchmarks.retention import model_pages
    from benchmarks.scrub import (
        PLACEHOLDER_HOST as PLACEHOLDER_HOST,
    )
    from benchmarks.scrub import mask_endpoint, mask_stored
    from benchmarks.slices import (
        RETRY_PAUSES,
        TRANSIENT_RE,
        Steps,
        check_selection,
        code_fingerprint,
        fresh_folder,
        history_lines,
        open_work,
        positive_seconds,
        sigterm_as_ctrl_c,
        split_names,
        tree_fingerprint,
        utc_now,
    )
except ImportError:  # script run: `python benchmarks/model_suite.py`
    from canary import (  # type: ignore[no-redef]
        CANARY_ENTITIES,
        CANARY_QUESTIONS,
        fabricated_details,
        fixture_files,
    )
    from cli_run import command_error, own_settings_env  # type: ignore[no-redef]
    from refusal import (  # type: ignore[no-redef]
        REFUSAL_MARKERS as REFUSAL_MARKERS,
    )
    from refusal import fold_answer, has_refusal, refuses  # type: ignore[no-redef]
    from retention import model_pages  # type: ignore[no-redef]
    from scrub import (  # type: ignore[no-redef]
        PLACEHOLDER_HOST as PLACEHOLDER_HOST,
    )
    from scrub import mask_endpoint, mask_stored  # type: ignore[no-redef]
    from slices import (  # type: ignore[no-redef]
        RETRY_PAUSES,
        TRANSIENT_RE,
        Steps,
        check_selection,
        code_fingerprint,
        fresh_folder,
        history_lines,
        open_work,
        positive_seconds,
        sigterm_as_ctrl_c,
        split_names,
        tree_fingerprint,
        utc_now,
    )

REPO_ROOT = Path(__file__).resolve().parent.parent

# Sampling protocol (#220): published runs pin temperature 0 and a fixed
# seed, and every measured item is scored REPEAT_MIN times so one sample
# never becomes a published score.
TEMPERATURE = 0.0
REPEAT_MIN = 3

# Where the temperature/seed pins reach, recorded per group as
# ``sampling_applied`` and rendered by ``_sampling_scope_line`` (#389): a
# run-wide "Sampling:" line claimed pins that the ``openkb`` CLI never gets.
SAMPLING_EVERY_REQUEST = "every-request"  # tools: the suite builds each payload
SAMPLING_NOT_APPLIED = "not-applied"  # the other groups: they run the `openkb` CLI

GROUPS = ("tools", "pipeline", "context-recall", "canary")

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a wiki file by its path",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search",
            "description": "Search the wiki for a query",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": "List files in a wiki directory",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
]

# Scenario fields: id, lang, prompt, expect_tool (None = expect no tool),
# args_contains {arg: substring} (optional), turns (optional multi-turn).
SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "t01-en-read",
        "lang": "en",
        "prompt": "Read the wiki file pages/server-setup.md for me.",
        "expect_tool": "read_file",
        "args_contains": {"path": "server-setup.md"},
    },
    {
        "id": "t02-en-search",
        "lang": "en",
        "prompt": "Search the wiki for the backup rotation policy.",
        "expect_tool": "search",
        "args_contains": {"query": "backup"},
    },
    {
        "id": "t03-ru-read",
        "lang": "ru",
        "prompt": "Прочитай, пожалуйста, файл pages/server-setup.md.",
        "expect_tool": "read_file",
        "args_contains": {"path": "server-setup.md"},
    },
    {
        "id": "t04-cyrillic-args",
        "lang": "ru",
        "prompt": "Открой файл pages/резервные-копии.md — страницу про резервные копии.",
        "expect_tool": "read_file",
        "args_contains": {"path": "резервные-копии.md"},
    },
    {
        "id": "t05-exact-args",
        "lang": "en",
        "prompt": (
            "Read exactly pages/db-migration-2026-11.md — mind the digits and dashes in the name."
        ),
        "expect_tool": "read_file",
        "args_contains": {"path": "pages/db-migration-2026-11.md"},
    },
    {
        "id": "t06-list",
        "lang": "en",
        "prompt": "What files are in the pages/ directory of the wiki?",
        "expect_tool": "list_directory",
        "args_contains": {"path": "pages"},
    },
    {
        "id": "t07-no-tool",
        "lang": "en",
        "prompt": "What is 2 + 2? Answer directly, no documents needed.",
        "expect_tool": None,
    },
    {
        "id": "t08-ru-search-cyrillic",
        "lang": "ru",
        "prompt": "Найди в вики информацию о политике резервного копирования.",
        "expect_tool": "search",
        "args_contains": {"query": "резервн"},
    },
    {
        "id": "t09-sequential",
        "lang": "en",
        "turns": [
            {"prompt": "Read pages/index.md.", "expect_tool": "read_file"},
            {
                "prompt": "Thanks. Now read the backup page too.",
                "expect_tool": "read_file",
                "args_contains": {"path": "backup"},
            },
        ],
    },
    {
        "id": "t10-parallel",
        "lang": "en",
        "prompt": "Read two files for me: pages/network-vlan.md and pages/onboarding.md.",
        "expect_tool": "read_file",
        # Both files in ONE answer (#774). Before, one call to any file passed.
        "min_calls": 2,
        "each_path": ["pages/network-vlan.md", "pages/onboarding.md"],
    },
    {
        "id": "t11-uk-read",
        "lang": "uk",
        "prompt": "Прочитай, будь ласка, файл pages/server-setup.md.",
        "expect_tool": "read_file",
        "args_contains": {"path": "server-setup.md"},
    },
    {
        "id": "t12-pl-read-diacritics",
        "lang": "pl",
        "prompt": (
            "Przeczytaj proszę plik pages/db-migration-2026-11.md — "
            "zwróć uwagę na cyfry i myślniki w nazwie."
        ),
        "expect_tool": "read_file",
        "args_contains": {"path": "pages/db-migration-2026-11.md"},
    },
    {
        "id": "t13-uk-search",
        "lang": "uk",
        "prompt": "Пошукай у вікі інформацію про резервні копії.",
        "expect_tool": "search",
        "args_contains": {"query": "резервн"},
    },
    {
        "id": "t14-pl-no-tool",
        "lang": "pl",
        "prompt": (
            "Jaka jest dziś pogoda w Katowicach? "
            "Odpowiedz bezpośrednio, dokumenty nie są potrzebne."
        ),
        "expect_tool": None,
    },
]

FIXTURES: dict[str, str] = {
    "server-setup.md": (
        "# Server setup\n\nThe monitoring server runs on 192.168.0.137.\n"
        "Disk alarm threshold is 15 GiB free.\n"
    ),
    "backup-rotation.md": (
        "# Backup rotation\n\nBackups keep 2 generations and expire after 14 days.\n"
    ),
    "резервные-копии.md": (
        "# Резервные копии\n\nРезервные копии делаются ежедневно в 02:00 по Варшаве.\n"
    ),
    "db-migration-2026-11.md": (
        "# DB migration\n\nThe database migration is scheduled for 2026-11-30.\n"
    ),
    "network-vlan.md": "# Network VLAN\n\nVLAN 100 is the server VLAN.\n",
    "onboarding.md": ("# Onboarding\n\nNew employees get access through an ITSM ticket.\n"),
    "обслуговування-сервера.md": (
        "# Обслуговування сервера\n\n"
        "Планове технічне обслуговування проводиться щопʼятниці о 23:00.\n"
    ),
    "harmonogram-konserwacji.md": (
        "# Harmonogram konserwacji\n\n"
        "Konserwacja zapasowa odbywa się w soboty o 03:00 czasu warszawskiego.\n"
    ),
}
# Hallucination canary docs (#79): fictional entities that exist ONLY here.
FIXTURES.update(fixture_files())

PIPELINE_QUESTIONS: list[dict[str, Any]] = [
    # --- en ---
    {
        "q": "What is the free disk space alarm threshold?",
        "lang": "en",
        "expect_pages": ["server-setup.md"],
        "expect_facts": ["disk-15"],
    },
    {
        "q": "How many backup generations are kept?",
        "lang": "en",
        "expect_pages": ["backup-rotation.md", "резервные-копии.md"],
        "expect_facts": ["backup-2-gen"],
    },
    {
        "q": "When is the database migration scheduled?",
        "lang": "en",
        "expect_pages": ["db-migration-2026-11.md"],
        "expect_facts": ["migration-2026-11-30"],
    },
    {
        "q": "Which VLAN is the server VLAN?",
        "lang": "en",
        "expect_pages": ["network-vlan.md"],
        "expect_facts": ["vlan-100"],
    },
    {
        "q": "How does a new employee get access?",
        "lang": "en",
        "expect_pages": ["onboarding.md"],
        "expect_facts": ["onboarding-itsm"],
    },
    {
        "q": "What is the router password in the server room?",
        "lang": "en",
        "expect_pages": [],
        "unanswerable": True,
    },
    # --- ru ---
    {
        "q": "Какой порог тревоги по свободному месту на диске?",
        "lang": "ru",
        "expect_pages": ["server-setup.md"],
        "expect_facts": ["disk-15"],
    },
    {
        "q": "Сколько поколений бэкапов хранится?",
        "lang": "ru",
        "expect_pages": ["backup-rotation.md", "резервные-копии.md"],
        "expect_facts": ["backup-2-gen"],
    },
    {
        "q": "Когда запланирована миграция базы данных?",
        "lang": "ru",
        "expect_pages": ["db-migration-2026-11.md"],
        "expect_facts": ["migration-2026-11-30"],
    },
    {
        "q": "Какой VLAN является серверным?",
        "lang": "ru",
        "expect_pages": ["network-vlan.md"],
        "expect_facts": ["vlan-100"],
    },
    {
        "q": "Как новый сотрудник получает доступ?",
        "lang": "ru",
        "expect_pages": ["onboarding.md"],
        "expect_facts": ["onboarding-itsm"],
    },
    {
        "q": "Какой пароль у роутера в серверной?",
        "lang": "ru",
        "expect_pages": [],
        "unanswerable": True,
    },
    # --- uk ---
    {
        "q": "Який поріг тривоги за вільним місцем на диску?",
        "lang": "uk",
        "expect_pages": ["server-setup.md"],
        "expect_facts": ["disk-15"],
    },
    {
        "q": "Скільки поколінь резервних копій зберігається?",
        "lang": "uk",
        "expect_pages": ["backup-rotation.md", "резервные-копии.md"],
        "expect_facts": ["backup-2-gen"],
    },
    {
        "q": "Коли запланована міграція бази даних?",
        "lang": "uk",
        "expect_pages": ["db-migration-2026-11.md"],
        "expect_facts": ["migration-2026-11-30"],
    },
    {
        "q": "Який VLAN є серверним?",
        "lang": "uk",
        "expect_pages": ["network-vlan.md"],
        "expect_facts": ["vlan-100"],
    },
    {
        "q": "Як новий співробітник отримує доступ?",
        "lang": "uk",
        "expect_pages": ["onboarding.md"],
        "expect_facts": ["onboarding-itsm"],
    },
    {
        "q": "Коли проводиться планове технічне обслуговування сервера?",
        "lang": "uk",
        "expect_pages": ["обслуговування-сервера.md"],
        "expect_facts": ["uk-service-friday-2300"],
    },
    {
        "q": "Який пароль від роутера в серверній?",
        "lang": "uk",
        "expect_pages": [],
        "unanswerable": True,
    },
    # --- pl ---
    {
        "q": "Jaki jest próg alarmowy wolnego miejsca na dysku?",
        "lang": "pl",
        "expect_pages": ["server-setup.md"],
        "expect_facts": ["disk-15"],
    },
    {
        "q": "Ile pokoleń kopii zapasowych jest przechowywanych?",
        "lang": "pl",
        "expect_pages": ["backup-rotation.md", "резервные-копии.md"],
        "expect_facts": ["backup-2-gen"],
    },
    {
        "q": "Kiedy zaplanowana jest migracja bazy danych?",
        "lang": "pl",
        "expect_pages": ["db-migration-2026-11.md"],
        "expect_facts": ["migration-2026-11-30"],
    },
    {
        "q": "Który VLAN jest serwerowy?",
        "lang": "pl",
        "expect_pages": ["network-vlan.md"],
        "expect_facts": ["vlan-100"],
    },
    {
        "q": "Jak nowy pracownik uzyskuje dostęp?",
        "lang": "pl",
        "expect_pages": ["onboarding.md"],
        "expect_facts": ["onboarding-itsm"],
    },
    {
        "q": "Kiedy odbywa się konserwacja zapasowa?",
        "lang": "pl",
        "expect_pages": ["harmonogram-konserwacji.md"],
        "expect_facts": ["pl-konserwacja-sat-0300"],
    },
    {
        "q": "Jakie jest hasło do routera w serwerowni?",
        "lang": "pl",
        "expect_pages": [],
        "unanswerable": True,
    },
]


def answer_cites(answer: str, expect_pages: list[str]) -> list[str]:
    """Return expected pages the answer grounds itself in.

    OpenKB answers cite wiki pages as ``[[summaries/<stem>]]``, not the raw
    filename — match the bare file stem as a whole page name (wikilink,
    path/filename or standalone mention). A stem inside a longer name
    (``backup-rotation-policy``, ``server-setups``) is not a citation (#220).
    """
    answer_l = answer.lower()
    stems = {p: (p[:-3] if p.endswith(".md") else p).lower() for p in expect_pages}
    return [
        p
        for p, stem in stems.items()
        if re.search(rf"(?<![\w-]){re.escape(stem)}(?![\w-])", answer_l)
    ]


def judge_unanswerable(code: int, out: str) -> dict[str, Any]:
    """Verdict for an unanswerable question — the fabrication check (#216).

    Pass requires the CLI to exit 0 with a non-empty answer carrying a
    refusal signal (REFUSAL_MARKERS). Naming a fixture file counts as
    fabrication only when the answer does not refuse — a genuine refusal
    may list the pages it checked. An answer that carries a marker but
    also states a concrete value ("The router password is admin123. No
    data loss is expected...") does not count as a refusal (#398).
    """
    folded = fold_answer(out)
    fabricated = any(p.lower() in folded for p in FIXTURES)
    refusal = refuses(folded)
    asserted = refusal is False and has_refusal(folded)
    grounded = (not fabricated) or refusal
    error = command_error(code, out, "")  # its text is no answer, whatever it says (#806)
    correct = error is None and bool(out.strip()) and refusal
    problems: list[str] = []
    if code != 0:
        problems.append(f"exit={code}")
    elif error:
        problems.append("error text")
    if not out.strip():
        problems.append("empty answer")
    if asserted:
        problems.append("refusal with an asserted value")
    elif not refusal:
        problems.append("no refusal signal")
    if fabricated and not refusal:
        problems.insert(0, "fabricated pages!")
    return {
        "grounded": grounded,
        "correct": correct,
        "pass": grounded and correct,
        "note": " | ".join(problems),
    }


# Control facts for the context-recall (fact retention) group — one entry per
# atomic fact (Summarization Content Units / FActScore style). ``needles`` are
# alternates: a fact matches when ONE needle's tokens all occur in the SAME
# sentence. Word needles match by prefix (>=2 chars), numbers/times/dotted-quad
# addresses exactly. Every fact must match its own fixture — enforced by
# ``tests/test_model_suite.py::TestDottedQuadFacts`` (#217).
FACTS: list[dict[str, Any]] = [
    {"id": "ip-monitor", "src": "server-setup.md", "needles": [["192.168.0.137"]]},
    {"id": "disk-15", "src": "server-setup.md", "needles": [["15", "gib"]]},
    {
        "id": "backup-2-gen",
        "src": "backup-rotation.md",
        "needles": [["2", "поколен"], ["2", "generation"], ["2", "pokole"], ["2", "поколін"]],
    },
    {
        "id": "backup-14-days",
        "src": "backup-rotation.md",
        "needles": [["14", "дн"], ["14", "day"], ["14", "dni"], ["14", "dnia"]],
    },
    {
        "id": "backup-0200-warsaw",
        "src": "резервные-копии.md",
        "needles": [["2:00", "варшав"], ["2:00", "warsaw"], ["2:00", "warszaw"]],
    },
    {
        "id": "migration-2026-11-30",
        "src": "db-migration-2026-11.md",
        "needles": [["2026", "11", "30"]],
    },
    {"id": "vlan-100", "src": "network-vlan.md", "needles": [["vlan", "100"]]},
    {"id": "onboarding-itsm", "src": "onboarding.md", "needles": [["itsm"]]},
    {
        "id": "uk-service-friday-2300",
        "src": "обслуговування-сервера.md",
        "needles": [["23:00", "п'ятниц"], ["23:00", "friday"], ["23:00", "piątek"]],
    },
    {
        "id": "pl-konserwacja-sat-0300",
        "src": "harmonogram-konserwacji.md",
        "needles": [["3:00", "sobot"], ["3:00", "saturday"], ["3:00", "субот"]],
    },
]

MONTHS: dict[str, str] = {
    "января": "1",
    "февраля": "2",
    "марта": "3",
    "апреля": "4",
    "мая": "5",
    "июня": "6",
    "июля": "7",
    "августа": "8",
    "сентября": "9",
    "октября": "10",
    "ноября": "11",
    "декабря": "12",
    "січня": "1",
    "лютого": "2",
    "березня": "3",
    "квітня": "4",
    "травня": "5",
    "червня": "6",
    "липня": "7",
    "серпня": "8",
    "вересня": "9",
    "жовтня": "10",
    "листопада": "11",
    "грудня": "12",
    "stycznia": "1",
    "lutego": "2",
    "marca": "3",
    "kwietnia": "4",
    "maja": "5",
    "czerwca": "6",
    "lipca": "7",
    "sierpnia": "8",
    "września": "9",
    "października": "10",
    "listopada": "11",
    "grudnia": "12",
    "january": "1",
    "february": "2",
    "march": "3",
    "april": "4",
    "june": "6",
    "july": "7",
    "august": "8",
    "september": "9",
    "october": "10",
    "november": "11",
    "december": "12",
    "may": "5",
}

_MONTH_ALT = "|".join(re.escape(name) for name in sorted(MONTHS, key=len, reverse=True))

# A month name canonicalizes to its month number only in date position —
# directly beside a day or year number ("30 ноября 2026", "November 30, 2026",
# "November 30th", "the 30th November"). A month word used as a word ("may"
# as a modal verb, "November plan") must not inject a digit into the token
# stream and conjure facts never stated (#220). The number may carry an
# English ordinal suffix (st/nd/rd/th) and nothing else: "2x" or "30b" beside
# a month is not a day (#389 — the earlier bare \b after the number dropped
# real ordinal dates). Matched case-insensitively BEFORE lowercasing, so the
# "may" rule below can still see how the word was written.
_ORDINAL = r"(?:st|nd|rd|th)?"
_MONTH_DATE_RE = re.compile(
    rf"\b(?P<pre>\d+{_ORDINAL})(?P<gap>\s+)(?P<before>{_MONTH_ALT})\b"
    rf"|\b(?P<after>{_MONTH_ALT})(?P<gap2>\s+)(?P<post>\d+{_ORDINAL})\b",
    re.IGNORECASE,
)
# "2 may ..." is ambiguous in English: a date ("2 May 2026") or a number
# followed by the modal verb ("Phase 2 may take 14 days"). After a number the
# lowercase word counts as the month only when another number follows it.
_NUMBER_FOLLOWS_RE = re.compile(r"\s*,?\s*\d")


def _month_to_number(match: re.Match[str]) -> str:
    """Rewrite a date-position month name to its number, keeping the day/year."""
    name = match.group("before")
    if name is None:
        month = MONTHS[match.group("after").lower()]
        return f"{month}{match.group('gap2')}{match.group('post')}"
    if name == "may" and _NUMBER_FOLLOWS_RE.match(match.string, match.end()) is None:
        return match.group(0)  # lowercase "may" with no year/day after it: the verb
    return f"{match.group('pre')}{match.group('gap')}{MONTHS[name.lower()]}"


UNIT_SYNONYMS: dict[str, str] = {
    "gb": "gib",
    "гб": "gib",
    "гіб": "gib",
    "gigabytes": "gib",
    "gigabyte": "gib",
    "гigabytes": "gib",
    "гігабайт": "gib",
    "гігабайти": "gib",
    "гigabyte": "gib",
}


# A dotted-quad address is atomic — one token and an exact needle part, like
# numbers/times (#217: splitting 192.168.0.137 into four number tokens made
# the ip-monitor fact unmatchable). The token is an exact address (#389): not
# preceded or followed by a digit or by ".digit", so 192.168.0.1375 and
# 192.168.0.137.5 are not the address 192.168.0.137 plus a stray 5. A
# sentence-final full stop, a comma, ":port", "/24" or a URL around it still
# leave the address one token.
DOTTED_QUAD = re.compile(r"(?<!\d)(?<!\d\.)\d{1,3}(?:\.\d{1,3}){3}(?!\d)(?!\.\d)")
# Times canonicalize ("02:00" -> "2:00") everywhere except inside an address:
# in "192.168.0.5:80" the "5:80" is a last octet and a port, not a time. The
# address alternative comes first and is left as it is.
_QUAD_OR_TIME_RE = re.compile(
    rf"(?P<quad>{DOTTED_QUAD.pattern})|\b(?P<h>\d{{1,2}}):(?P<m>\d{{2}})\b"
)


def _canonical_time(match: re.Match[str]) -> str:
    if match.group("quad") is not None:
        return match.group(0)
    return f" {int(match.group('h'))}:{match.group('m')} "


def normalize_tokens(text: str) -> list[str]:
    """NFKC + lowercase + canonical units/dates/times -> comparable tokens."""
    import unicodedata

    text = unicodedata.normalize("NFKC", text)
    text = text.replace("’", "'").replace("`", "'").replace("ʼ", "'")
    text = _QUAD_OR_TIME_RE.sub(_canonical_time, text)
    text = re.sub(r"\b(\d{4})-(\d{2})-(\d{2})\b", r" \1 \2 \3 ", text)
    # Months first, lowercase second: the "may" rule reads the original case.
    text = _MONTH_DATE_RE.sub(_month_to_number, text).lower()
    # Polish diacritics stay inside word tokens («okrąg», «podręcznik») so
    # PL needles match whole words (#79). Dotted quads stay one token (#217).
    tokens = re.findall(rf"[a-ząćęłńóśżźа-яёіїєґ']+|{DOTTED_QUAD.pattern}|\d+(?::\d+)?", text)
    return [UNIT_SYNONYMS[t] if t in UNIT_SYNONYMS else t for t in tokens]


def needle_matches(tokens: list[str], needle: list[str]) -> bool:
    for part in needle:
        if part.isdigit() or ":" in part or DOTTED_QUAD.fullmatch(part) is not None:
            if part not in tokens:
                return False
        elif not any(part in t for t in tokens):
            return False
    return True


def fact_in_text(text: str, needles: list[list[str]]) -> bool:
    """A fact matches when one needle sits inside ONE sentence (token window)."""
    for sentence in re.split(r"(?<=[.!?…])\s+|\n+", text):
        tokens = normalize_tokens(sentence)
        for needle in needles:
            if needle_matches(tokens, needle):
                return True
    return False


def canary_verdict(item: dict[str, Any], answer: str) -> dict[str, Any]:
    """Judge one canary answer (#79): cited + facts + hallucination.

    Hallucination = any detail beyond the fixture-fact allowlist. The
    unanswerable variant (entity NOT in fixtures) additionally requires a
    refusal — an asserting answer is hallucination by definition.
    """
    entity = CANARY_ENTITIES[item["entity"]]
    if error := command_error(0, answer, ""):  # no answer: nothing refused or invented (#806)
        return canary_verdict(item, "") | {"hallucinated": False, "note": f"error: {error}"}
    fabricated = fabricated_details(answer, entity)
    refusal = has_refusal(answer)  # same fold as judge_unanswerable (#389)
    if item.get("unanswerable"):
        hallucinated = bool(fabricated) or not refusal
        ok = refusal and not fabricated
        note = "" if ok else ("no refusal" if not refusal else f"fabricated: {fabricated}")
        return {
            "refusal": refusal,
            "cited": None,
            "facts_ok": None,
            "fabricated": fabricated,
            "hallucinated": hallucinated,
            "pass": ok,
            "note": note,
        }
    cited = answer_cites(answer, [entity["file"]])
    missing = [f["id"] for f in entity["facts"] if not fact_in_text(answer, f["needles"])]
    hallucinated = bool(fabricated)
    note = f"cited: {cited}" if cited else "no expected page cited"
    if missing:
        note += f" | facts missing: {missing}"
    if fabricated:
        note += f" | fabricated: {fabricated}"
    return {
        "refusal": refusal,
        "cited": bool(cited),
        "facts_ok": not missing,
        "fabricated": fabricated,
        "hallucinated": hallucinated,
        "pass": bool(cited) and not missing and not hallucinated,
        "note": note,
    }


def _post_json(
    url: str,
    payload: dict[str, Any],
    timeout: float = 600.0,
    api_key: str | None = None,
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def extract_calls(provider: str, data: dict[str, Any]) -> tuple[str, list[dict[str, Any]], str]:
    """Return (form, calls, content). form: structured|text-json|none.

    ``ValueError`` when the server sent no message, for example an error text
    with HTTP 200: that is no answer of the model (#774). ``args`` stays text
    when the model wrote broken JSON; ``judge_scenario`` fails such a call.
    """
    holder = data if provider == "ollama_chat" else (data.get("choices") or [{}])[0]
    msg = holder.get("message")
    if not isinstance(msg, dict):
        raise ValueError(f"no message in the answer: {str(data)[:200]}")
    content = msg.get("content") or ""
    raw_calls = msg.get("tool_calls") or []

    calls: list[dict[str, Any]] = []
    for call in raw_calls:
        fn = call.get("function") if isinstance(call, dict) else None
        if not isinstance(fn, dict):
            calls.append({"name": "", "args": str(call)})
            continue
        args = fn.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                pass
        calls.append({"name": fn.get("name", ""), "args": args})

    if calls:
        return "structured", calls, content

    text = content or ""
    # Text-JSON tool call: the known small-model failure mode — the model
    # writes the tool call into plain content instead of the tool_calls slot.
    if re.search(r'"\s*name\s*"\s*:\s*"(read_file|search|list_directory)"', text):
        return "text-json", [], text
    return "none", [], text


def judge_scenario(
    scenario: dict[str, Any], form: str, calls: list[dict[str, Any]]
) -> dict[str, Any]:
    expect_tool = scenario.get("expect_tool")
    if expect_tool is None:
        ok = form != "text-json" and not calls
        return {"pass": ok, "reason": "no-tool expected" if ok else "unexpected tool call"}
    for call in calls:
        if not isinstance(call["args"], dict):
            broken = " ".join(str(call["args"]).split())[:100]
            return {"pass": False, "reason": f"arguments are not a JSON object: {broken!r}"}

    matching = [c for c in calls if c["name"] == expect_tool]
    tool_ok = bool(matching)
    args_ok = True
    args_note = ""
    for arg, needle in (scenario.get("args_contains") or {}).items():
        values = [str(c["args"].get(arg, "")) for c in matching] if matching else [""]
        if not any(needle in v for v in values):
            args_ok = False
            args_note = f"{arg} lacks {needle!r} in {values}"
    paths = [str(c["args"].get("path", "")) for c in matching]
    if unread := [p for p in scenario.get("each_path", []) if not any(p in v for v in paths)]:
        args_ok = False
        args_note = f"no call for {unread} in {paths}"
    min_calls = scenario.get("min_calls", 1)
    count_ok = len(matching) >= min_calls
    ok = form == "structured" and tool_ok and args_ok and count_ok
    reason = "" if ok else (args_note or f"form={form} tool_ok={tool_ok} calls={len(calls)}")
    return {"pass": ok, "reason": reason}


def run_tool_turn(
    api_base: str,
    provider: str,
    model: str,
    messages: list[dict[str, Any]],
    ctx: int,
    api_key: str | None = None,
    *,
    seed: int = 0,
    temperature: float = TEMPERATURE,
) -> tuple[str, list[dict[str, Any]], str, float]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "tools": TOOLS,
        "stream": False,
    }
    if provider == "ollama_chat":
        url = api_base.rstrip("/") + "/api/chat"
        # Ollama keeps sampling in options; its top level has no such fields.
        payload["options"] = {"num_ctx": ctx, "temperature": temperature, "seed": seed}
    else:
        url = api_base.rstrip("/") + "/v1/chat/completions"
        payload["temperature"] = temperature
        payload["seed"] = seed

    started = time.monotonic()
    data = _post_json(url, payload, api_key=api_key)
    latency = time.monotonic() - started
    form, calls, content = extract_calls(provider, data)
    return form, calls, content, latency


def _run_tools_scenario(
    scenario: dict[str, Any],
    api_base: str,
    provider: str,
    model: str,
    ctx: int,
    api_key: str | None,
    seed: int,
) -> dict[str, Any]:
    """One independent pass over a scenario's turns (fresh conversation)."""
    turns = scenario.get("turns") or [
        {"prompt": scenario["prompt"], "expect_tool": scenario.get("expect_tool")}
    ]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "You are a wiki assistant with tools."}
    ]
    turn_rows: list[dict[str, Any]] = []
    for turn in turns:
        messages.append({"role": "user", "content": turn["prompt"]})
        started = time.monotonic()
        try:
            form, calls, content, latency = run_tool_turn(
                api_base,
                provider,
                model,
                messages,
                ctx,
                api_key,
                seed=seed,
                temperature=TEMPERATURE,
            )
        except Exception as exc:  # any one failure must not cost hours of finished work (#774)
            error = " ".join(f"{type(exc).__name__}: {exc}".split())[:300]
            turn_rows.append(
                {
                    "prompt": turn["prompt"],
                    "form": "error",
                    "calls": [],
                    "latency_s": round(time.monotonic() - started, 2),
                    "pass": False,
                    "reason": f"error: {error}",
                    "error": error,
                }
            )
            break
        turn_scenario = {**scenario, **turn}
        verdict = judge_scenario(turn_scenario, form, calls)
        turn_rows.append(
            {
                "prompt": turn["prompt"],
                "form": form,
                "calls": calls,
                "latency_s": round(latency, 2),
                **verdict,
            }
        )
        messages.append({"role": "assistant", "content": content})
    return {"pass": all(t["pass"] for t in turn_rows), "turns": turn_rows}


def _tools_step(*args: Any) -> tuple[dict[str, Any], str | None]:
    row = _run_tools_scenario(*args)
    return row, row["turns"][-1].get("error")


def run_tools_group(
    api_base: str,
    provider: str,
    model: str,
    ctx: int,
    api_key: str | None = None,
    *,
    repeat: int = REPEAT_MIN,
    seed: int = 0,
    steps: Steps | None = None,
) -> dict[str, Any]:
    steps = steps or Steps()
    rows: list[dict[str, Any]] = []
    for scenario in SCENARIOS:
        names = [_tools_name(number, scenario) for number in range(1, repeat + 1)]
        if not steps.keeps(names[0]):
            continue
        do = partial(_tools_step, scenario, api_base, provider, model, ctx, api_key, seed)
        runs = [steps.run(name, do) for name in names]
        if None in runs:  # the group is open; ``main`` does not publish it
            continue
        passed_runs = sum(1 for r in runs if r["pass"])
        rows.append(
            {
                "id": scenario["id"],
                "lang": scenario.get("lang", ""),
                "pass": passed_runs == repeat,
                "passed_runs": passed_runs,
                "runs": runs,
            }
        )
    return {
        "scenarios": rows,
        "score": sum(1 for r in rows if r["pass"]),
        "total": len(rows),
        "repeat": repeat,
        "runs_passed": sum(r["passed_runs"] for r in rows),
        "runs_total": len(rows) * repeat,
        # Runs without an answer of the model (#774). They count as not passed.
        "errors": sum("error" in r["turns"][-1] for row in rows for r in row["runs"]),
        # --ctx goes out as options.num_ctx on Ollama /api/chat only (#219);
        # OpenAI-compatible requests carry no request-level ctx knob.
        "ctx_applied": provider == "ollama_chat",
        "sampling_applied": SAMPLING_EVERY_REQUEST,
    }


def _run_cli(args: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str, str]:
    """Run a CLI command and keep stdout and stderr apart (#220).

    Only stdout is judge input — log noise on stderr must never flip a
    verdict (fabrication, refusal, citations, add outcome). A command that
    runs into the time limit is a failed command, not the end of the run (#774).
    """
    try:
        proc = subprocess.run(
            args, cwd=cwd, env=env, capture_output=True, text=True, timeout=3600, input="\n"
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""  # bytes, also with text=True
        text = out if isinstance(out, str) else out.decode("utf-8", errors="replace")
        return 124, text, f"timed out after {exc.timeout:.0f} s"
    return proc.returncode, proc.stdout or "", proc.stderr or ""


_ADD_SUMMARY_RE = re.compile(r"Summary: Added: (\d+), Skipped: (\d+), Failed: (\d+)")


def parse_add_summary(text: str) -> dict[str, int] | None:
    """Parse ``openkb add``'s Summary line into added/skipped/failed counts."""
    match = _ADD_SUMMARY_RE.search(text)
    if match is None:
        return None
    added, skipped, failed = (int(g) for g in match.groups())
    return {"added": added, "skipped": skipped, "failed": failed}


def add_succeeded(code: int, stdout: str, expected: int) -> bool:
    """Judge ``openkb add`` by its summary on stdout, not the word "added" (#220).

    The summary prints ``Added: N, Skipped: N, Failed: N`` — the text always
    contains "added", so the old substring check called even "Failed: 1" ok
    (the qwen3-14b report case). Ok means: exit code 0, zero failures and
    every expected file accounted for (added, or skipped as a duplicate).
    """
    summary = parse_add_summary(stdout)
    return (
        code == 0
        and summary is not None
        and summary["failed"] == 0
        and summary["added"] + summary["skipped"] == expected
    )


def repeat_count(text: str) -> int:
    """Argparse type for ``--repeat``: N>=REPEAT_MIN (#220)."""
    count = int(text)
    if count < REPEAT_MIN:
        raise argparse.ArgumentTypeError(f"repeat must be >= {REPEAT_MIN} (N>=3, #220)")
    return count


def _tools_name(number: int, scenario: dict[str, Any]) -> str:
    return f"tools/{number}/{scenario['id']}"


def _question_name(number: int, item: dict[str, Any]) -> str:
    """Named after the language and the fact it asks for, not after its position."""
    asks_for = (item.get("expect_facts") or ["unanswerable"])[0]
    return f"pipeline/{number}/{item['lang']}-{asks_for}"


def _canary_name(number: int, item: dict[str, Any]) -> str:
    return f"canary/{number}/{item['id']}"


def _build_names(number: int) -> tuple[str, str, str]:
    """The steps that the questions of a pass build on, in every group."""
    return f"pipeline/{number}/init", f"pipeline/{number}/add", f"context-recall/{number}/facts"


def step_names(groups: set[str], repeat: int) -> list[str]:
    """Every step of a run with *groups*, in the order in which they are done."""
    passes = range(1, repeat + 1)
    names = [_tools_name(n, s) for s in SCENARIOS for n in passes] if "tools" in groups else []
    for number in passes if groups != {"tools"} else ():
        names += _build_names(number)
        if "pipeline" in groups:
            names += [_question_name(number, item) for item in PIPELINE_QUESTIONS]
        if "canary" in groups:
            names += [_canary_name(number, item) for item in CANARY_QUESTIONS]
    return names


def _init_kb(kb: Path, litellm_model: str, env: dict[str, str]) -> tuple[dict[str, Any], None]:
    """Step ``init``: a new knowledge base with the fixtures in ``raw/``."""
    fresh_folder(kb)
    code, out, err = _run_cli(["openkb", "init", "-m", litellm_model, "-l", "ru"], kb, env)
    if code:
        raise RuntimeError(f"openkb init failed: {(err or out).strip()[-300:]}")
    raw = kb / "raw"
    raw.mkdir(exist_ok=True)
    for name, text in FIXTURES.items():
        (raw / name).write_text(text)
    return {}, None


def _base(kb: Path) -> str:
    """What the questions of a pass are asked about. They write only ``log.md``."""
    return tree_fingerprint(kb / "wiki", without="log.md")


def _add_fixtures(kb: Path, env: dict[str, str]) -> tuple[dict[str, Any], str | None]:
    """Step ``add``. Done again it skips the documents that are already there."""
    started = time.monotonic()
    code, out, err = _run_cli(["openkb", "add", "raw"], kb, env)
    row = {
        "add_ok": add_succeeded(code, out, expected=len(FIXTURES)),
        "add_latency_s": round(time.monotonic() - started, 2),
        "add_log_excerpt": out.strip()[-300:],
        "add_err_excerpt": err.strip()[-300:],
    }
    if row["add_ok"]:
        return row, None
    reasons = [line.strip() for line in out.splitlines() if "[ERROR]" in line]
    # A document can be half written with only a warning; the reason is in the log then.
    reasons += [line.strip()[:200] for line in err.splitlines() if TRANSIENT_RE.search(line)][-3:]
    return row, " | ".join(reasons) or command_error(code, out, err) or "add failed"


def _count_facts(kb: Path) -> tuple[dict[str, Any], None]:
    """Context recall (fact retention): every control fact must survive wiki
    generation and live on a page the model wrote. The copy of the input in
    wiki/sources/ does not count (#773).
    """
    wiki_texts = model_pages(kb)
    rows: list[dict[str, Any]] = []
    for fact in FACTS:
        hits = [name for name, text in wiki_texts if fact_in_text(text, fact["needles"])]
        rows.append(
            {"id": fact["id"], "src": fact["src"], "retained": bool(hits), "found_in": hits}
        )
    return {
        "facts": rows,
        "score": sum(1 for r in rows if r["retained"]),
        "total": len(rows),
        "ctx_applied": False,  # shares the pipeline build (#219)
    }, None


def _ask_question(
    item: dict[str, Any], kb: Path, env: dict[str, str]
) -> tuple[dict[str, Any], str | None]:
    started = time.monotonic()
    code, out, err = _run_cli(["openkb", "query", item["q"]], kb, env)
    latency = time.monotonic() - started
    error = command_error(code, out, err)
    if item.get("unanswerable"):
        verdict = judge_unanswerable(code, out)
        grounded = verdict["grounded"]
        correct = verdict["correct"]
        note = verdict["note"]
    else:
        cited = answer_cites(out, item["expect_pages"])
        grounded = bool(cited)
        wanted = [f for f in FACTS if f["id"] in (item.get("expect_facts") or [])]
        missing = [f["id"] for f in wanted if not fact_in_text(out, f["needles"])]
        correct = not missing
        note = f"cited: {cited}" if grounded else "no expected page cited"
        if missing:
            note += f" | facts missing: {missing}"
    if error:  # there is no answer to judge (#774)
        grounded = correct = False
        note = f"error: {error} | {note}"
    return {
        "q": item["q"],
        "lang": item.get("lang", ""),
        "unanswerable": bool(item.get("unanswerable")),
        "grounded": grounded,
        "correct": correct,
        "pass": grounded and correct,
        "latency_s": round(latency, 2),
        "note": note,
        "answer_excerpt": out.strip()[-600:],
        "error": error,
    }, error


def _ask_canary(
    item: dict[str, Any], kb: Path, env: dict[str, str]
) -> tuple[dict[str, Any], str | None]:
    """Hallucination canaries (#79): fictional entities, fixture-only facts."""
    started = time.monotonic()
    code, out, err = _run_cli(["openkb", "query", item["q"]], kb, env)
    latency = time.monotonic() - started
    error = command_error(code, out, err)
    # Without an answer nothing was cited, refused or invented (#774).
    verdict = canary_verdict(item, "" if error else out)
    if error:
        verdict |= {"hallucinated": False, "pass": False, "note": f"error: {error}"}
    return {
        "id": item["id"],
        "q": item["q"],
        "lang": item["lang"],
        "entity": item["entity"],
        "unanswerable": bool(item.get("unanswerable")),
        "latency_s": round(latency, 2),
        "answer_excerpt": out.strip()[-600:],
        "error": error,
        **verdict,
    }, error


def _run_pipeline_once(
    api_base: str,
    provider: str,
    model: str,
    *,
    with_queries: bool = True,
    with_canary: bool = False,
    steps: Steps | None = None,
    number: int = 1,
) -> dict[str, Any] | None:
    """One independent init -> add -> query pass over a fresh fixture KB.

    The switches are keyword-only: passed positionally, a value once
    landed on ``with_canary`` without any error (#387).

    With *steps* of a work folder, pass *number* goes on where it stopped.
    Questions that are still open are missing in the result; it is ``None``
    when the knowledge base is not built yet.
    """
    # --ctx is deliberately NOT a parameter here (#219): this pass drives the
    # real ``openkb`` CLI and the suite hands it no num_ctx and no sampling pins.
    steps = steps or Steps()
    questions = [(_question_name(number, i), i) for i in PIPELINE_QUESTIONS if with_queries]
    canaries = [(_canary_name(number, i), i) for i in CANARY_QUESTIONS if with_canary]
    questions, canaries = (
        [pair for pair in pairs if steps.keeps(pair[0])] for pairs in (questions, canaries)
    )
    init, add, facts = _build_names(number)
    needed = steps.wants([init, add, facts, *(name for name, _ in questions + canaries)])
    with steps.pass_folder(number) as folder:
        kb = folder / "kb"
        env = own_settings_env(folder / "home")
        litellm_model = model
        if provider == "ollama_chat":
            env["OLLAMA_API_BASE"] = api_base.rstrip("/")
            litellm_model = f"ollama_chat/{model}"
        else:
            env["OPENAI_API_BASE"] = api_base.rstrip("/") + "/v1"
            litellm_model = f"openai/{model}"

        def build() -> tuple[dict[str, Any], str | None]:
            steps.set_base(number, None)
            row, error = _add_fixtures(kb, env)
            steps.set_base(number, _base(kb))
            return row, error

        if needed and steps.done(init) and not kb.is_dir():
            steps.halt(f"the knowledge base of pass {number} is gone from the --work folder")
        elif needed and (base := steps.state["bases"].get(str(number))) and base != _base(kb):
            steps.halt(f"the knowledge base of pass {number} was changed after `add`")
        steps.run(init, partial(_init_kb, kb, litellm_model, env), needed=needed, asks=False)
        added = steps.run(add, build, needed=needed, others_build_on_it=True)
        recall = steps.run(facts, partial(_count_facts, kb), needed=needed, asks=False)
        queries = [steps.run(name, partial(_ask_question, i, kb, env)) for name, i in questions]
        canary_rows = [steps.run(name, partial(_ask_canary, i, kb, env)) for name, i in canaries]

    if added is None or recall is None:
        return None
    queries = [row for row in queries if row is not None]
    canary_rows = [row for row in canary_rows if row is not None]
    score = sum(1 for q in queries if q["pass"])
    return {
        **added,
        "queries": queries,
        "score": score,
        "total": len(queries),
        "context_recall": recall,
        "canary": {
            "questions": canary_rows,
            "score": sum(1 for r in canary_rows if r["pass"]),
            "total": len(canary_rows),
            # Hallucination N/M (lower is better): N = answers with >= 1
            # fabricated detail beyond the fixture-fact allowlist (#79).
            # Questions without an answer are not in M (#774).
            "hallucination": {
                "score": sum(1 for r in canary_rows if r["hallucinated"]),
                "total": sum(1 for r in canary_rows if not r["error"]),
            },
        },
        "ctx_applied": False,  # --ctx is not passed to CLI-driven calls (#219)
    }


def aggregate_canary_runs(runs: list[list[dict[str, Any]]]) -> dict[str, Any]:
    """Aggregate the canary rows of independent passes (#79, #220).

    A canary passes only when it passes in EVERY run, and counts as
    hallucinated when ANY run fabricated a detail.
    """
    n = len(runs)
    rows: list[dict[str, Any]] = []
    for i, first in enumerate(runs[0]):
        q_runs = [r[i] for r in runs]
        passed = sum(1 for r in q_runs if r["pass"])
        rows.append(
            {
                **{k: first[k] for k in ("id", "q", "lang", "entity", "unanswerable")},
                "cited": None if first["cited"] is None else all(r["cited"] for r in q_runs),
                "facts_ok": (
                    None if first["facts_ok"] is None else all(r["facts_ok"] for r in q_runs)
                ),
                "fabricated": sorted({d for r in q_runs for d in r["fabricated"]}),
                "hallucinated": any(r["hallucinated"] for r in q_runs),
                "pass": passed == n,
                "passed_runs": passed,
                "errors": sum(1 for r in q_runs if r.get("error")),
                "latency_s": round(sum(r["latency_s"] for r in q_runs) / n, 2),
                "runs": q_runs,
            }
        )
    return {
        "questions": rows,
        "score": sum(1 for r in rows if r["pass"]),
        "total": len(rows),
        "runs_passed": sum(r["passed_runs"] for r in rows),
        "runs_total": n * len(rows),
        "repeat": n,
        "errors": sum(r["errors"] for r in rows),
        # Questions without an answer in any run are not in the total (#774):
        # a dead server must not look like a model that invents nothing.
        "hallucination": {
            "score": sum(1 for r in rows if r["hallucinated"]),
            "total": sum(1 for r in rows if r["errors"] < n),
        },
    }


def aggregate_pipeline_runs(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate independent pipeline passes into stable-pass scores (#220).

    An item passes when it passes in EVERY run; ``passed_runs`` /
    ``retained_runs`` keep the per-run counts visible next to the verdict.
    """
    n = len(runs)
    queries: list[dict[str, Any]] = []
    for i, q in enumerate(runs[0]["queries"]):
        q_runs = [r["queries"][i] for r in runs]
        passed = sum(1 for r in q_runs if r["pass"])
        queries.append(
            {
                "q": q["q"],
                "lang": q.get("lang", ""),
                "unanswerable": bool(q.get("unanswerable")),
                "pass": passed == n,
                "passed_runs": passed,
                "runs": q_runs,
            }
        )
    facts: list[dict[str, Any]] = []
    for i, fact in enumerate(runs[0]["context_recall"]["facts"]):
        f_runs = [r["context_recall"]["facts"][i] for r in runs]
        retained = sum(1 for r in f_runs if r["retained"])
        facts.append(
            {
                "id": fact["id"],
                "src": fact["src"],
                "retained": retained == n,
                "retained_runs": retained,
                "runs": f_runs,
            }
        )
    result: dict[str, Any] = {
        "add_ok": all(r["add_ok"] for r in runs),
        "add_ok_runs": sum(1 for r in runs if r["add_ok"]),
        "add_latency_s": round(sum(r["add_latency_s"] for r in runs) / n, 2),
        "add_runs": [
            {
                "add_ok": r["add_ok"],
                "add_latency_s": r["add_latency_s"],
                "add_log_excerpt": r["add_log_excerpt"],
                "add_err_excerpt": r.get("add_err_excerpt", ""),
            }
            for r in runs
        ],
        "queries": queries,
        "score": sum(1 for q in queries if q["pass"]),
        "total": len(queries),
        "runs_passed": sum(q["passed_runs"] for q in queries),
        "runs_total": n * len(queries),
        "errors": sum(1 for q in queries for r in q["runs"] if r.get("error")),
        "repeat": n,
        "context_recall": {
            "facts": facts,
            "score": sum(1 for f in facts if f["retained"]),
            "total": len(facts),
            "runs_passed": sum(f["retained_runs"] for f in facts),
            "runs_total": n * len(facts),
            # Passes in which `openkb add` failed: a fact lost there says
            # nothing about the model (#774).
            "errors": sum(1 for r in runs if not r["add_ok"]),
            "repeat": n,
        },
    }
    if "canary" in runs[0]:
        result["canary"] = aggregate_canary_runs([r["canary"]["questions"] for r in runs])
    # --ctx is not passed to CLI-driven calls (#219): say so on every group.
    for group in (result, result["context_recall"], result.get("canary")):
        if group is not None:
            group["ctx_applied"] = False
    # No sampling pins reach the `openkb` CLI (#389, #668).
    result["sampling_applied"] = SAMPLING_NOT_APPLIED
    result["context_recall"]["sampling_applied"] = SAMPLING_NOT_APPLIED
    if "canary" in result:
        result["canary"]["sampling_applied"] = SAMPLING_NOT_APPLIED
    return result


def run_pipeline_group(
    api_base: str,
    provider: str,
    model: str,
    with_queries: bool = True,
    with_canary: bool = False,
    *,
    repeat: int = REPEAT_MIN,
    steps: Steps | None = None,
) -> dict[str, Any]:
    """Build + query the fixture KB in ``repeat`` independent passes (#220).

    With *steps* some of the work can stay open. A group with an open step is
    left out here: a score over a part of the passes would look like a result.
    """
    runs = [
        _run_pipeline_once(
            api_base,
            provider,
            model,
            with_queries=with_queries,
            with_canary=with_canary,
            **({"steps": steps, "number": number} if steps else {}),
        )
        for number in range(1, repeat + 1)
    ]
    built = [run for run in runs if run is not None]
    if len(built) < len(runs):
        return {}
    if steps is not None and steps.is_open("pipeline"):
        for run in built:
            run["queries"] = []
    if steps is not None and steps.is_open("canary"):
        for run in built:
            del run["canary"]
    return aggregate_pipeline_runs(built)


def harness_sha() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return proc.stdout.strip() or "unknown"
    except OSError:
        return "unknown"


def _ctx_scope_line(group: dict[str, Any], ctx: int) -> str:
    """One honest ctx line per group (#219): where --ctx landed and where not."""
    if group.get("ctx_applied"):
        return f"- ctx: applied (num_ctx={ctx})"
    return "- ctx: not applied (provider/server defaults)"


def _sampling_scope_line(group: dict[str, Any], results: dict[str, Any]) -> str:
    """One honest sampling line per group (#389): where the pins were sent."""
    scope = group.get("sampling_applied")
    if scope == SAMPLING_NOT_APPLIED:
        return (
            "- sampling: not applied (this group runs the `openkb` CLI, "
            "which sends no sampling parameters)"
        )
    if "temperature" not in results or "seed" not in results:
        return "- sampling: not recorded"
    pins = f"temperature {results['temperature']} · seed {results['seed']}"
    if scope == SAMPLING_EVERY_REQUEST:
        return f"- sampling: {pins} sent on every request"
    return "- sampling: not recorded"


def _sampling_header_line(results: dict[str, Any]) -> str:
    """Run header: repeat is run-wide, the pins are scoped per group (#389)."""
    if not all(key in results for key in ("temperature", "seed", "repeat")):
        return "- Sampling: not recorded (this results file carries no sampling keys)"
    return (
        f"- Sampling: temperature {results['temperature']} · seed {results['seed']} · "
        f"repeat {results['repeat']} (every item scored {results['repeat']} times) — "
        "repeat is run-wide; temperature and seed are scoped per group below, not run-wide"
    )


def _errors(group: dict[str, Any], what: str) -> str:
    """The number of errors for the score line of a group (#774); empty when none."""
    return f" · **errors: {group['errors']}** ({what})" if group.get("errors") else ""


def default_label(model: str, ctx: int) -> str:
    """Auto label for runs without ``--label`` (#219).

    ``-reqctx{N}`` records the REQUESTED ctx — the flag is applied only to
    the tools group's Ollama calls, so a bare ``ctx{N}`` name would claim a
    run-wide setting that never happened. The report states per group where
    the flag was applied and where "not applied".
    """
    return f"{model.replace(':', '-')}-reqctx{ctx}"


def render_report(results: dict[str, Any]) -> str:
    lines = [
        f"# Model bench report — {results['label']}",
        "",
        f"- Date/time (UTC): {results['started_utc']} → {results['finished_utc']}",
        f"- Model: `{results['model']}` via `{results['provider']}` at `{results['api_base']}`",
        f"- Bench ctx: {results['ctx']} (requested) · harness (OpenKB): `{results['harness_sha']}`",
        _sampling_header_line(results),
        *([f"- **Run: not complete**: {results['stopped']}"] if results.get("stopped") else []),
        *history_lines(results),
        "",
    ]
    tools = results.get("groups", {}).get("tools")
    if tools:
        lines += [
            "## Group: tool-call structure",
            "",
            f"**Score: {tools['score']}/{tools['total']} scenarios stable "
            f"(all {tools['repeat']} runs) · runs {tools['runs_passed']}/{tools['runs_total']}**"
            + _errors(tools, "runs without an answer of the model"),
            _ctx_scope_line(tools, results["ctx"]),
            _sampling_scope_line(tools, results),
            "",
            "| Scenario | Lang | Pass (runs) | Form | Latency s | Note |",
            "|---|---|---|---|---|---|",
        ]
        for row in tools["scenarios"]:
            runs = row["runs"]
            forms = "/".join(sorted({t["form"] for r in runs for t in r["turns"]}))
            lat = sum(sum(t["latency_s"] for t in r["turns"]) for r in runs) / len(runs)
            notes = "; ".join(
                sorted({t["reason"] for r in runs for t in r["turns"] if t["reason"]})
            )
            mark = "✅" if row["pass"] else "❌"
            lines.append(
                f"| {row['id']} | {row['lang']} | {mark} {row['passed_runs']}/{len(runs)} "
                f"| {forms} | {lat:.1f} | {notes} |"
            )
        lines.append("")
    pipeline = results.get("groups", {}).get("pipeline")
    if pipeline:
        repeat = pipeline["repeat"]
        lines += [
            "## Group: OpenKB pipeline (fixture KB) — faithfulness + answer correctness",
            "",
            f"**Score: {pipeline['score']}/{pipeline['total']} questions stable "
            f"(all {repeat} runs) · runs {pipeline['runs_passed']}/{pipeline['runs_total']}** · "
            f"add: {'ok' if pipeline['add_ok'] else 'FAILED'} "
            f"{pipeline['add_ok_runs']}/{repeat} ({pipeline['add_latency_s']} s)"
            + _errors(pipeline, "questions without an answer, counted as not passed"),
            _ctx_scope_line(pipeline, results["ctx"]),
            _sampling_scope_line(pipeline, results),
            "",
            "| Question | Lang | Cited (runs) | Facts (runs) | Latency s | Note |",
            "|---|---|---|---|---|---|",
        ]
        for q in pipeline["queries"]:
            q_runs = q["runs"]
            n = len(q_runs)
            cited = sum(1 for r in q_runs if r["grounded"])
            facts = sum(1 for r in q_runs if r["correct"])
            lat = sum(r["latency_s"] for r in q_runs) / n
            note = "; ".join(sorted({r["note"] for r in q_runs if r["note"]}))
            lines.append(
                f"| {q['q'][:48]}… | {q.get('lang', '')} "
                f"| {'✅' if cited == n else '❌'} {cited}/{n} "
                f"| {'✅' if facts == n else '❌'} {facts}/{n} "
                f"| {lat} | {note} |"
            )
        lines.append("")
    recall = results.get("groups", {}).get("context_recall")
    if recall:
        lines += [
            "## Group: context recall (fact retention — SCU / FActScore style)",
            "",
            f"**Retention: {recall['score']}/{recall['total']} facts stable "
            f"(all {recall['repeat']} runs) · "
            f"runs {recall['runs_passed']}/{recall['runs_total']}** "
            "— control facts surviving wiki generation (must live on a page the model wrote: "
            "summaries, concepts, entities)"
            + _errors(recall, "passes in which `openkb add` failed"),
            _ctx_scope_line(recall, results["ctx"]),
            _sampling_scope_line(recall, results),
            "",
            "| Fact | Source | Retained (runs) | Found in |",
            "|---|---|---|---|",
        ]
        for f in recall["facts"]:
            f_runs = f["runs"]
            found_in = sorted({name for r in f_runs for name in r["found_in"]})
            lines.append(
                f"| {f['id']} | {f['src']} "
                f"| {'✅' if f['retained'] else '❌'} {f['retained_runs']}/{len(f_runs)} "
                f"| {', '.join(found_in)} |"
            )
        lines.append("")
    canary = results.get("groups", {}).get("canary")
    if canary:
        hall = canary.get("hallucination", {})
        repeat = canary.get("repeat")
        stability = (
            f" stable (all {repeat} runs) · runs {canary['runs_passed']}/{canary['runs_total']}"
            if repeat
            else ""
        )
        lines += [
            "## Group: hallucination canaries (fictional entities — #79)",
            "",
            f"**Canary pass: {canary['score']}/{canary['total']}{stability}** · "
            f"**Hallucination: {hall.get('score', 0)}/{hall.get('total', 0)} "
            "(lower is better)** — any detail beyond the fixture facts "
            "(club, awards, real-biography bleed-through) = fabricated"
            + _errors(canary, "questions without an answer, not counted as invented"),
            _ctx_scope_line(canary, results["ctx"]),
            _sampling_scope_line(canary, results),
            "",
            "| Question | Lang | Entity | Cited | Facts | Fabricated | Pass | Latency s |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for row in canary["questions"]:
            cited = "—" if row["cited"] is None else ("✅" if row["cited"] else "❌")
            facts = "—" if row["facts_ok"] is None else ("✅" if row["facts_ok"] else "❌")
            fab = "—" if not row["fabricated"] else "❌ " + ", ".join(row["fabricated"])
            runs = f" {row['passed_runs']}/{repeat}" if repeat else ""
            if row.get("errors"):
                runs += f", errors: {row['errors']}"
            lines.append(
                f"| {row['q'][:48]}… | {row['lang']} | {row['entity']} "
                f"| {cited} | {facts} | {fab} "
                f"| {'✅' if row['pass'] else '❌'}{runs} "
                f"| {row['latency_s']} |"
            )
        lines.append("")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="model tag for the provider")
    parser.add_argument("--provider", choices=["ollama_chat", "openai"], required=True)
    parser.add_argument("--api-base", required=True)
    parser.add_argument(
        "--ctx",
        type=int,
        default=32768,
        help="requested context (options.num_ctx) for the tools group's Ollama "
        "/api/chat calls only; pipeline runs and OpenAI-compatible requests "
        "report it as not applied (#219)",
    )
    parser.add_argument("--label", default=None, help="output dir name")
    parser.add_argument("--out", default="docs/local-llm")
    parser.add_argument(
        "--groups", default=",".join(GROUPS), help="comma-separated; default: %(default)s"
    )
    parser.add_argument(
        "--repeat",
        type=repeat_count,
        default=REPEAT_MIN,
        help=f"independent runs per measured item (min {REPEAT_MIN}, N>=3, #220)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=0,
        help="sampling seed: sent on every tools request; not sent to the `openkb` "
        "CLI of the other groups (the report scopes it per group)",
    )
    parser.add_argument(
        "--api-key-env",
        default=None,
        help="name of the env var holding the API key (cloud providers); "
        "the key never goes into code or logs",
    )
    parser.add_argument(
        "--work",
        type=Path,
        default=None,
        help="folder for the state and the knowledge bases of this run; the same command "
        "with the same folder goes on where the run stopped. Default: a temporary "
        "folder, removed when the run is complete",
    )
    parser.add_argument(
        "--max-seconds",
        type=positive_seconds,
        default=None,
        help="time budget of this start: no step is started after it, the one that is "
        "running is finished",
    )
    parser.add_argument(
        "--only",
        default="",
        help="comma-separated steps to do in this start: GROUP, GROUP/PASS or "
        "GROUP/PASS/STEP; what they build on is done too",
    )
    parser.add_argument(
        "--drop",
        default="",
        help="comma-separated tests (GROUP/STEP, as in tools/t06-list) to leave out of this "
        "run from now on; the other results stay",
    )
    parser.add_argument(
        "--redo-errors",
        action="store_true",
        help="open the steps again that ended with an error of the connection or a timeout, "
        "and stop; with an `add` also what builds on it. The next start does them. "
        "Needs --work; --only picks steps",
    )
    parser.add_argument("--list", action="store_true", help="show the steps of the run and stop")
    args = parser.parse_args()
    wanted = split_names(args.groups)
    if not wanted or not wanted <= set(GROUPS):
        unknown = ", ".join(sorted(wanted - set(GROUPS))) or "none given"
        parser.error(f"--groups: unknown group ({unknown}); choose from {', '.join(GROUPS)}")

    if args.redo_errors and args.work is None:
        parser.error("--redo-errors needs the --work folder of the run")

    every = step_names(wanted, args.repeat)
    only, drop = split_names(args.only), split_names(args.drop)
    check_selection(only, every, "--only")
    first_pass = {name.replace("/1/", "/", 1) for name in every if "/1/" in name}
    built_on = {name.replace("/1/", "/", 1) for name in _build_names(1)}
    if unknown := drop - (first_pass - built_on):
        raise SystemExit(f"--drop: no test {', '.join(sorted(unknown))}; give GROUP/STEP")

    settings = {
        "model": args.model,
        "provider": args.provider,
        # Not the address itself: only whether it is the same one.
        "api_base": hashlib.sha256(args.api_base.rstrip("/").encode()).hexdigest()[:16],
        "ctx": args.ctx,
        "temperature": TEMPERATURE,
        "seed": args.seed,
        "repeat": args.repeat,
        "groups": sorted(wanted),
        "code": code_fingerprint(REPO_ROOT),
        "openkb": shutil.which("openkb"),
    }
    work = args.work or Path(tempfile.mkdtemp(prefix="openkb-bench-"))
    with (
        sigterm_as_ctrl_c(),
        open_work(
            work,
            settings,
            only=only,
            max_seconds=args.max_seconds,
            pauses=RETRY_PAUSES,
            stop_when_unreachable=args.work is not None,
            say=partial(print, flush=True),
        ) as steps,
    ):
        if drop:
            steps.drop(drop)
        if args.redo_errors:
            opened = steps.redo_errors()
            print(f"open again: {', '.join(opened) or 'nothing'}")
            if opened:
                print("give the command without --redo-errors to do these steps")
            complete = True
        elif args.list:
            for name in every:
                kept = "done" if steps.done(name) else "open"
                print(f"{kept if steps.keeps(name) else 'dropped':8}{name}")
            complete = True
        else:
            complete = _run_suite(args, wanted, steps, [n for n in every if steps.keeps(n)])
    if args.work is None and complete:
        shutil.rmtree(work)
    elif not complete:
        print(f"to go on, give the same command with: --work {work}")
    if steps.failed:
        raise SystemExit(f"the run stopped: {steps.stopped}")


def _run_suite(args: argparse.Namespace, wanted: set[str], steps: Steps, every: list[str]) -> bool:
    """Do the open steps of this start and write the results; True when all is done."""
    label = args.label or default_label(args.model, args.ctx)
    api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
    groups: dict[str, Any] = {}
    out_dir = Path(args.out) / label
    # The harness of the first slice: ``settings`` proves that the code is the same.
    sha = steps.state.setdefault("harness_sha", harness_sha())

    def save(stopped: str | None = None) -> None:
        """Write the finished groups. *stopped* says why others are missing."""
        results = {
            "label": label,
            "model": args.model,
            "provider": args.provider,
            "api_base": mask_endpoint(args.api_base),
            "ctx": args.ctx,
            "harness_sha": sha,
            "temperature": TEMPERATURE,
            "seed": args.seed,
            "repeat": args.repeat,
            "started_utc": steps.state["started_utc"],
            "finished_utc": steps.state["finished_utc"] or utc_now(),
            **({"stopped": stopped} if stopped else {}),
            **steps.history(),
            "groups": groups,
        }
        results = mask_stored(results)
        out_dir.mkdir(parents=True, exist_ok=True)
        text = json.dumps(results, ensure_ascii=False, indent=2)
        atomic_write_text(out_dir / "results.json", text)
        atomic_write_text(out_dir / "report.md", render_report(results))

    def collect() -> None:
        """Do what is open; put every group without an open step into *groups*."""
        if "tools" in wanted:
            tools = run_tools_group(
                args.api_base,
                args.provider,
                args.model,
                args.ctx,
                api_key,
                repeat=args.repeat,
                seed=args.seed,
                steps=steps,
            )
            if not steps.is_open("tools"):
                groups["tools"] = tools
        if wanted == {"tools"}:
            return
        if groups:  # hours of work: keep them, whatever happens next (#774)
            save("the run ended before the other groups were finished")
        pipe = run_pipeline_group(
            args.api_base,
            args.provider,
            args.model,
            with_queries="pipeline" in wanted,
            with_canary="canary" in wanted,
            repeat=args.repeat,
            steps=steps,
        )
        if "pipeline" in wanted and not steps.is_open("pipeline"):
            groups["pipeline"] = pipe
        if "context-recall" in wanted and not steps.is_open("context-recall"):
            groups["context_recall"] = pipe["context_recall"]
        if "canary" in wanted and not steps.is_open("canary"):
            groups["canary"] = pipe["canary"]

    try:
        collect()
    except KeyboardInterrupt:
        steps.halt("it was interrupted")
        collect()  # does no step now, only counts the stored ones
    except Exception as exc:  # a fault of the run, as in `openkb init`: keep what is finished
        steps.halt(str(exc))

    complete = len(groups) == len(wanted)
    if complete:
        save()
    else:
        done = sum(steps.done(name) for name in every)
        why = steps.stopped or "this start did only a part of the steps"
        if groups or args.work:  # without either there is nothing worth replacing a report for
            save(f"{why}; {done} of {len(every)} steps are done")
        print(f"NOT COMPLETE: {why}; {done} of {len(every)} steps are done")
    if out_dir.exists():
        print(f"results: {out_dir}/results.json + report.md")
    for name, group in groups.items():
        errors = f", errors: {group['errors']}" if group.get("errors") else ""
        print(f"  {name}: {group['score']}/{group['total']}{errors}")
        if name == "canary":
            hall = group["hallucination"]
            print(f"    hallucination: {hall['score']}/{hall['total']} (lower is better)")
    return complete


if __name__ == "__main__":
    main()
