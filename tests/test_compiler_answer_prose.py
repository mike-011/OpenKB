"""Text that only looks like JSON is kept whole; JSON in a wrapper is read (#610)."""

from __future__ import annotations

import json

import pytest

import openkb.agent.compiler as compiler

ANSWER = {"description": "Про договір.", "content": "# Договір\n\nТекст із {дужками} та [1]."}
JSON = json.dumps(ANSWER, ensure_ascii=False)

PROSE = {
    "russian title in brackets": "[Договор аренды]\n\n# Условия\n\nДлинный текст о сроках.",
    "ukrainian title in brackets": "[Договір оренди]\n\n# Умови\n\nДовгий текст про строки.",
    "link": "[Attention](https://noname099.xyz/a) — это механизм.\n\n# Подробнее\n\nТекст.",
    "ukrainian link": "[Увага](https://noname099.xyz/a) — це механізм.\n\n# Докладніше\n\nЇжак.",
    "table of contents": "[TOC]\n\n# Page\n\nText.",
    "done task": "[x] Готово\n[ ] Ще ні\n\n# Tasks\n\nText.",
    "reference": "[1] Vaswani et al. wrote this.",
    "references": "[1] Vaswani et al.\n[2] Іваненко та ін.\n\nText.",
    "reference numbers only in front": "[1, 2] Два источника.\n\n# Page\n\nText.",
    "footnote": "[^1]: Note.\n\nText.",
    "wikilink": "[[concepts/a]] is related.\n\n# Page",
    "quoted word": '["Договор"] — это термин.\n\n# Условия\n\nТекст.',
    "set": "{a, b} — множество.\n\n# Свойства\n\nТекст.",
    "template": "{{name}} is replaced.\n\n# Templates\n\nText.",
    "pair in braces": "{key: value} is a pair.\n\n# Pairs\n\nText.",
    "object of the answer, then a page": f"{JSON}\n\n# Формат\n\nТак выглядит ответ.",
    "broken object, then a page": '{"content": "a "b" c"} — приклад.\n\n# Формат\n\nОпис.',
    "object with other keys, then text": '{"user": "Їжак"} is the request body.',
    "example in the middle": f"# API\n\nAnswer:\n\n```json\n{JSON}\n```\n\nMore text.",
    "large example of another key": f'# API\n\nТело:\n\n{{"content": "{"ї" * 400}"}}',
    "two paragraphs behind a template": '{"content": значение} — так пишут.\n\n' + "Текст. " * 60,
    "example of another key": 'The request:\n\n```json\n{"user": "x"}\n```',
    "code block": "```python\nx = [1]\n```\n\nText.",
    "huge number": "[" + "1" * 5000 + "] text",
    "deep brackets": "[" * 100_000,
}


@pytest.mark.parametrize("raw", PROSE.values(), ids=PROSE.keys())
def test_prose_is_kept_whole(raw):
    assert compiler._summary_fields(raw) == ("", raw)
    assert compiler._page_fields(raw) == ("", raw, None)


WRAPPED = {
    "bare": JSON,
    "indented": json.dumps(ANSWER, indent=2),
    "in a list": f"[{JSON}]",
    "fence": f"```json\n{JSON}\n```",
    "fence without a language": f"```\n{JSON}\n```",
    "fence that is not closed": f"```json\n{JSON}",
    "introduction": f"Here is the summary:\n{JSON}",
    "ukrainian introduction": f"Ось підсумок документа:\n\n{JSON}",
    "introduction and fence": f"Вот сводка:\n\n```json\n{JSON}\n```",
    "two short sentences": f"Sure!\n\nHere is the page:\n{JSON}",
    "remark behind": f"{JSON}\n\nI hope this helps!",
    "fence and remark behind": f"```json\n{JSON}\n```\nНадеюсь, это поможет.",
    "one brace too many": JSON + "}",
    "raw line breaks": JSON.replace("\\n", "\n"),
    "comma before the brace": JSON[:-1] + ",}",
    "brace missing": JSON[:-1],
    "introduction before broken json": f"Here it is:\n{JSON[:-1]},}}",
}


@pytest.mark.parametrize("raw", WRAPPED.values(), ids=WRAPPED.keys())
def test_json_in_a_wrapper_is_read(raw):
    expected = (ANSWER["description"], ANSWER["content"])

    assert compiler._summary_fields(raw) == expected
    assert compiler._page_fields(raw)[:2] == expected


def test_a_title_beside_the_summary_does_not_fail_the_compile():
    raw = json.dumps({"title": "Doc", "summary": "# T"})

    assert compiler._summary_fields(raw) == ("", "# T")


@pytest.mark.parametrize("raw", ["[]", "{}", "[1, 2]", '{"short": "a", "long": "b"}', '["a", "b"]'])
def test_json_without_one_clear_text_is_refused(raw):
    with pytest.raises(ValueError, match="without a usable 'content'"):
        compiler._summary_fields(raw)


def test_broken_json_with_braces_in_its_text_is_still_read():
    raw = (
        '{"description": "d", "content": "Формула \\frac{a}{b}.\n\n# Далі\n\nТекст про \\(x\\)'
        " і ще довгий опис.\n\n- кінець"
    )
    brief, content, _ = compiler._page_fields(raw)

    assert brief == "d"
    assert content.startswith("Формула") and content.rstrip().endswith("кінець")
