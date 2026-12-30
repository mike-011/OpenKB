"""Every JSON answer that was read before #610 is still read, with the same text.

The expected values were written down from the parser before #610, except in
``BETTER``: there the old parser lost text or saved raw JSON.
"""

from __future__ import annotations

import json

import pytest

import openkb.agent.compiler as compiler

TEXT = "# Договор\n\nТекст страницы."
BOTH = json.dumps({"description": "Опис", "content": TEXT}, ensure_ascii=False)
ONLY = json.dumps({"content": TEXT}, ensure_ascii=False)
FENCED = f"```json\n{BOTH}\n```"
READ = ("Опис", TEXT)
LONG = "Я внимательно прочитал документ. " * 20

AS_BEFORE = {
    "bold introduction": (f"**Готово:**\n\n{FENCED}", READ),
    "heading as introduction": (f"## Готово\n\n{FENCED}", READ),
    "quote as introduction": (f"> Готово\n\n{FENCED}", READ),
    "long introduction": (f"{LONG}\n\n{FENCED}", READ),
    "long introduction, no fence": (f"{LONG}\n\n{BOTH}", READ),
    "introduction with a list": (f"Зроблено:\n- прочитав\n- описав\n\n{FENCED}", READ),
    "introduction of five lines": (f"а\nб\nв\nг\nґ\n{BOTH}", READ),
    "introduction with brackets": (f"Использую {{скобки}} и [1]:\n{FENCED}", READ),
    "introduction on the same line": (f"Вот страница: {BOTH}", READ),
    "thinking": (f"<think>Нужно описать договор.</think>\n{BOTH}", READ),
    "thinking and fence": (f"<think>\nТреба {{описати}}.\n\n1. a\n</think>\n\n{FENCED}", READ),
    "end of thinking only": (f"Описываю.\n</think>\n{BOTH}", READ),
    "only content": (f"Вот:\n```json\n{ONLY}\n```", ("", TEXT)),
    "only content, no fence": (f"Вот:\n{ONLY}", ("", TEXT)),
    "only content, short": ('Тело запроса:\n{"content": "привіт"}', ("", "привіт")),
    "bold remark behind": (f"{FENCED}\n\n**Примечание:** готово.", READ),
    "list behind": (f"{FENCED}\n\n- усе\n- готово", READ),
    "keys without quotes": ('{description: "d", content: "# T"}', ("d", "# T")),
    "the same with introduction": ('Вот:\n{description: "d", content: "# T"}', ("d", "# T")),
    "single quotes": ("Вот:\n{'description': 'd', 'content': '# T'}", ("d", "# T")),
    "line comment": ('{\n  // x\n  "description": "d",\n  "content": "# T"\n}', ("d", "# T")),
    "comment inside": ('{"description": "d", // x\n "content": "# T"}', ("d", "# T")),
    "block comment": ('{ /* x */ "description": "d", "content": "# T"}', ("d", "# T")),
    "broken first key": ('{description": "d", "content": "# T"}', ("d", "# T")),
    "colon missing": ('{"description" "d", "content": "# T"}', ("d", "# T")),
    "one brace too many in front": ("{" + BOTH, READ),
    "cut off": (
        'Вот:\n{"description": "d", "content": "# T\n\ntext goes',
        ("d", "# T\n\ntext goes"),
    ),
    "quotes in the text": ('{"description": "d", "content": "он "да" и"}', ("d", 'он "да" и')),
    "more keys": ('Ось:\n{"title": "Т", "description": "d", "content": "# T"}', ("d", "# T")),
    "tilde fence": (f"~~~json\n{BOTH}\n~~~", READ),
    "other fence language": (f"```json5\n{BOTH}\n```", READ),
    "tag around": (f"<answer>{BOTH}</answer>", READ),
    "byte order mark": ("\ufeff" + BOTH, READ),
    "list in an introduction": (f"Вот:\n[{BOTH}]", READ),
    "two versions": (
        f'{BOTH}\n\nВиправлено:\n{{"description": "2", "content": "# 2"}}',
        ("2", "# 2"),
    ),
    "object of the answer and a remark": (f"{BOTH}\nТак выглядит ответ.", READ),
}


@pytest.mark.parametrize(("raw", "expected"), AS_BEFORE.values(), ids=AS_BEFORE.keys())
def test_the_answer_is_read_as_before(raw, expected):
    assert compiler._page_fields(raw)[:2] == expected
    assert compiler._summary_fields(raw) == expected


BETTER = {
    # Before: the text of the example, or of the first bracket, and nothing else.
    "page with an example": f"# API\n\nОтвет:\n\n{FENCED}\n\nЕщё текст.",
    "page behind an example": f"{BOTH}\n\n# Формат\n\nТак выглядит ответ.",
    "long page with an example at its end": f"# API\n\n{LONG}\n\n{BOTH}",
    "page behind a template": '{"content": значення} — так пишуть.\n\n# Формат\n\nОпис.',
}


@pytest.mark.parametrize("raw", BETTER.values(), ids=BETTER.keys())
def test_a_page_with_an_example_is_not_cut_to_the_example(raw):
    assert compiler._page_fields(raw)[:2] == ("", raw)
    assert compiler._summary_fields(raw) == ("", raw)


def test_a_thinking_block_does_not_hide_the_draft_in_it():
    raw = f'<think>Черновик: {{"description": "x", "content": "y"}}</think>\n{BOTH}'

    assert compiler._page_fields(raw)[:2] == READ
