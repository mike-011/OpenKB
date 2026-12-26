"""The search finds Russian and Ukrainian words in another grammatical case (#702)."""

import pytest

from openkb.fts import search


def _kb(tmp_path, **pages):
    folder = tmp_path / "wiki" / "summaries"
    folder.mkdir(parents=True)
    for name, text in pages.items():
        (folder / f"{name}.md").write_text("filler " * 100 + text, encoding="utf-8")
    return tmp_path


def _found(kb_dir, query):
    return [
        hit["path"].removeprefix("summaries/").removesuffix(".md") for hit in search(kb_dir, query)
    ]


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("Новый ключ", "ключа"),
        ("НОВЫЙ КЛЮЧ", "Ключа"),
        ("Новый ключ", "ключами"),
        ("Один файл", "файлу"),
        ("Высокая цена", "цены"),
        ("Большая сеть", "сети"),
        ("Много слов", "слово"),
        ("Новый счёт", "счета"),
        ("Запашна м\u02bcята", "м'яту"),
        ("Новий ключ", "ключі"),
        ("Українська мова", "мови"),
        ("Українською мовою", "мова"),
        ("Старий дім", "дому"),
        ("Біля дому", "дім"),
        ("Темна ніч", "ночі"),
        ("Минулого року", "рік"),
    ],
)
def test_word_in_another_case_is_found_and_shown(tmp_path, text, query):
    (hit,) = search(_kb(tmp_path, a=text), query)
    assert text.split()[-1] in hit["snippet"]


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("Сломана ключица", "ключа"),
        ("Довге мовчання", "мови"),
        ("Игра в домино", "дому"),
        ("The key", "keys"),
        ("Нова дія", "для"),
    ],
)
def test_other_words_with_the_same_beginning_are_not_found(tmp_path, text, query):
    assert _found(_kb(tmp_path, a=text), query) == []


def test_exact_form_comes_first(tmp_path):
    kb_dir = _kb(tmp_path, a="ключ ключ ключ", b="Нет ключа")
    assert _found(kb_dir, "ключа") == ["b", "a"]


def test_all_words_in_other_forms_come_before_a_part_of_them(tmp_path):
    kb_dir = _kb(tmp_path, a="ключа ключа ключа", b="Ключ от сервера")
    assert _found(kb_dir, "сервер ключа") == ["b", "a"]


def test_pages_with_a_part_of_the_words_fill_the_list_at_the_end(tmp_path):
    """One page with all the words does not hide the others (#722)."""
    kb_dir = _kb(
        tmp_path, a="ключа ключа ключа", b="Ключ от серверов", c="Нет ключа, сервер", d="Другое"
    )
    assert _found(kb_dir, "сервер ключа") == ["c", "b", "a"]


def test_limit_holds_for_exact_and_other_forms_together(tmp_path):
    kb_dir = _kb(tmp_path, a="Нет ключа", b="Ключ", c="Ключи")
    assert len(search(kb_dir, "ключа", limit=2)) == 2
