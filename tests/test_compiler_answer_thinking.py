"""The reasoning in front of an answer is cut off, a tag in the page is not (#610)."""

from __future__ import annotations

import json

import pytest

import openkb.agent.compiler as compiler

TEXT = "# Рассуждения\n\nТекст страницы."


def _json(description: str = "Опис", content: str = TEXT) -> str:
    return json.dumps({"description": description, "content": content}, ensure_ascii=False)


# Pages and descriptions that hold the tags.
MENTIONS = {
    "end": "Модель закрывает блок тегом `</think>` и отвечает.",
    "block": "Пример: <think>план</think> ответ.",
    "start only": "Блок начинается с <think>, конца нет.",
    "two blocks": "<think>а</think> б <think>в</think> г",
    "upper case": "Тег </THINK> закрывает блок.",
    "thinking": "Тег </thinking>\nзакрывает <thinking>.",
    "end and an object": 'Так: </think>\n{"content": "x", "description": "y"}',
}


@pytest.mark.parametrize("wrapper", ["{}", "```json\n{}\n```", "[{}]", "Вот:\n{}", "{}\nГотово."])
@pytest.mark.parametrize("text", MENTIONS.values(), ids=MENTIONS.keys())
def test_a_tag_in_the_page_stays(text, wrapper):
    for description, content in (("Опис", f"# A\n\n{text}"), (text, TEXT), (text, text)):
        raw = wrapper.replace("{}", _json(description, content))

        assert compiler._page_fields(raw)[1] == content
        assert compiler._summary_fields(raw)[1] == content
        assert compiler._page_fields(raw)[0] == compiler._clean_description(description)


REASONING = {
    "block": "<think>план</think>\n",
    "upper case": "<THINK>план</THINK>\n",
    "thinking": "<thinking>план</thinking>\n",
    "end only": "Описываю.\n</think>\n",
    "end only, long": "Описываю документ. " * 300 + "\n</think>\n",
    "end only, with a draft": f"Черновик: {_json('x', 'y')}\n</think>\n",
    "start only": "<think>план\n",
    "two blocks": "<think>а</think>\n<think>б</think>\n",
    "two ends": "а</think>\n</think>\n",
    "with a draft": f"<think>{_json('x', 'y')}</think>",
    "introduction behind": "<think>план</think>\nВот страница:\n",
}


@pytest.mark.parametrize("content", [TEXT, "# A\n\nТег `</think>` закрывает блок."])
@pytest.mark.parametrize("wrapper", ["{}", "```json\n{}\n```"])
@pytest.mark.parametrize("reasoning", REASONING.values(), ids=REASONING.keys())
def test_reasoning_in_front_is_cut_off(reasoning, wrapper, content):
    raw = reasoning + wrapper.replace("{}", _json(content=content))

    assert compiler._page_fields(raw)[:2] == ("Опис", content)
    assert compiler._summary_fields(raw) == ("Опис", content)


@pytest.mark.parametrize(
    "raw",
    [
        "# Теги\n\nБлок закрывает `</think>`.\n\nДальше текст.",
        f"# Теги\n\n{'Слово. ' * 20}\n\nКонец:\n</think>\n{_json('d', 'x')}",
        "Модель пишет </think> и отвечает.",
    ],
)
def test_a_page_that_mentions_a_tag_is_kept_whole(raw):
    assert compiler._page_fields(raw)[:2] == ("", raw)
