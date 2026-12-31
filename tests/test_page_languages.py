"""A page can be read in another language than the one of the wiki (#1054)."""

from __future__ import annotations

import re
import shutil
import time

import pytest
import yaml
from fastapi.testclient import TestClient

from openkb import config, page_languages
from openkb.api import create_app
from openkb.config import resolve_effective_config
from openkb.page_languages import LostMarksError, drop_stale_translations, translate

PAGE = """---
type: concept
description: "About Heat"
---

# Heat

See [[concepts/energy]] and [[concepts/work|the work]], `T = 1` and [a page](http://x.example/a).

```python
print("heat")
```
"""


def _loud(messages: list[dict]) -> str:
    """A model that "translates" by writing the words in capitals."""
    return messages[-1]["content"].upper()


@pytest.fixture
def kb(tmp_path, monkeypatch):
    for name, file in (("GLOBAL_CONFIG_DIR", ""), ("GLOBAL_CONFIG_PATH", "global.yaml")):
        monkeypatch.setattr(config, name, tmp_path / "global" / file)
    monkeypatch.setattr(config, "GLOBAL_CONFIG_LOCK_PATH", tmp_path / "global" / "global.lock")
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    folder = tmp_path / "k"
    for name in ("concepts", "entities", "summaries", "sources"):
        (folder / "wiki" / name).mkdir(parents=True)
    (folder / ".openkb").mkdir()
    (folder / "wiki" / "index.md").write_text("# Index\n\n[[concepts/heat]]\n", encoding="utf-8")
    (folder / "wiki" / "concepts" / "heat.md").write_text(PAGE, encoding="utf-8")
    (folder / "wiki" / "sources" / "a.md").write_text("Text", encoding="utf-8")
    _set(folder, languages=["en", "ru"])
    return folder


def _set(kb, **settings):
    (kb / ".openkb" / "config.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")


@pytest.fixture
def client(kb):
    return TestClient(create_app(), base_url="http://localhost")


@pytest.fixture
def asked(monkeypatch):
    calls: list[list[dict]] = []

    def answer(_model, messages, _step, **_kwargs):
        calls.append(messages)
        return _loud(messages)

    monkeypatch.setattr("openkb.agent.compiler._llm_call_whole", answer)
    return calls


def _read(client, path="concepts/heat", **more):
    return client.post("/api/v1/page", json={"kb": "k", "path": path, **more})


def test_only_the_text_is_translated():
    text = translate(PAGE, "ru", _loud)
    assert text == PAGE.replace("# Heat", "# HEAT").replace("See ", "SEE ").replace(
        " and ", " AND "
    ).replace("the work", "THE WORK").replace("a page", "A PAGE")


def test_a_long_page_is_translated_in_parts():
    blocks = [f"Block {n} {'word ' * 100}[[concepts/p{n}]]" for n in range(40)]
    asked = []

    def ask(messages):
        asked.append(messages[-1]["content"])
        return _loud(messages)

    text = translate("\n\n".join(blocks), "ru", ask)
    assert len(asked) == 4 and max(map(len, asked)) <= page_languages.PART_CHARS
    assert re.findall(r"BLOCK (\d+) .*?p(\d+)", text) == [(str(n), str(n)) for n in range(40)]


@pytest.mark.parametrize(
    "answer",
    [
        lambda text: text.replace("⟦1⟧", ""),
        lambda text: text + " ⟦1⟧",
        lambda _text: "",
    ],
    ids=["lost", "doubled", "empty"],
)
def test_a_lost_link_is_asked_for_again_and_then_an_error(answer):
    asked = []

    def ask(messages):
        asked.append(1)
        return answer(messages[-1]["content"])

    with pytest.raises(LostMarksError):
        translate(PAGE, "ru", ask)
    assert len(asked) == 2


@pytest.mark.parametrize(
    "piece",
    [
        "$e = mc^2$",
        r"\(a + b\)",
        "[page](my file.md)",
        '[page](http://x.example/a_(b) "title")',
        "[page][ref]",
        "\n\n[ref]: http://x.example/a\n",
        "\n- item\n\n  ~~~sh\n  run me\n  ~~~\n",
    ],
)
def test_links_code_and_formulas_in_other_forms_stay(piece):
    expected = piece.replace("page]", "PAGE]").replace("title", "TITLE").replace("item", "ITEM")
    assert translate(f"warm {piece} text", "x", _loud) == f"WARM {expected} TEXT"


@pytest.mark.parametrize("text", ["a ` here\n\nand ` there", "from $5 to $10 a day"])
def test_text_between_lone_signs_is_translated(text):
    assert translate(text, "x", _loud) == text.upper()


@pytest.mark.parametrize("text", ["[[a|one]] and [[b|two]]", "[one](a.md) and `two`"])
def test_marks_in_another_order_that_breaks_a_link_are_refused(text):
    def swap(messages):
        marks = re.findall("⟦\\d+⟧", messages[-1]["content"])
        order = iter([marks[-1], *marks[1:-1], marks[0]])
        return re.sub("⟦\\d+⟧", lambda _: next(order), messages[-1]["content"])

    with pytest.raises(LostMarksError):
        translate(text, "x", swap)


def test_links_can_change_their_places():
    text = "[[a|one]] and [[b|two]]"
    answer = "⟦2⟧TWO⟦3⟧ AND ⟦0⟧ONE⟦1⟧"
    assert translate(text, "x", lambda _: answer) == "[[b|TWO]] AND [[a|ONE]]"


@pytest.mark.parametrize("sign", ["[[", "`", "$", "](", "[a](", "[", "\\\\(", "~~~", "$ a", "` "])
def test_a_damaged_page_does_not_hold_the_server(sign):
    started = time.monotonic()
    page_languages._protect(sign * 20_000)
    assert time.monotonic() - started < 5


def test_the_thinking_of_a_model_is_no_part_of_the_page():
    text = translate("Heat", "ru", lambda _m: "<think>\nHeat is...\n</think>\n\nТепло")
    assert text == "Тепло"


def test_marks_that_the_page_itself_holds_stay():
    assert translate("The mark ⟦7⟧ and `x`", "ru", _loud) == "THE MARK ⟦7⟧ AND `x`"


def test_the_reader_gets_the_languages_and_the_chosen_one(client, asked):
    page = _read(client).json()
    assert (page["language"], page["languages"], page["content"]) == ("en", ["en", "ru"], PAGE)
    assert _read(client, lang="en").json() == page
    assert not asked
    russian = _read(client, lang="ru").json()
    assert "# HEAT" in russian["content"] and "[[concepts/energy]]" in russian["content"]
    assert (russian["language"], russian["version"]) == ("ru", page["version"])
    assert "language: ru" in asked[0][0]["content"]


def test_a_page_is_translated_once_until_it_changes(kb, client, asked):
    assert _read(client, lang="ru").json() == _read(client, lang="ru").json()
    assert len(asked) == 1
    page = kb / "wiki" / "concepts" / "heat.md"
    page.write_text(PAGE.replace("# Heat", "# Cold"), encoding="utf-8")
    assert "# COLD" in _read(client, lang="ru").json()["content"]
    assert len(asked) == 2


def test_an_unknown_language_is_refused(client, asked):
    answer = _read(client, lang="de")
    assert answer.status_code == 400 and "Languages: en, ru." in answer.json()["detail"]
    assert not asked


def test_a_source_has_one_language(client, asked):
    assert _read(client, "sources/a").json()["languages"] == ["en"]
    page = _read(client, "sources/a", lang="ru").json()
    assert (page["content"], page["language"]) == ("Text", "en")
    assert _read(client, "sources/a", lang="de").status_code == 400
    assert _read(client, "index.md").json()["languages"] == ["en", "ru"]
    assert not asked


def test_with_one_language_nothing_changes(kb, client):
    _set(kb, language="ru")
    page = _read(client).json()
    assert (page["language"], page["languages"], page["content"]) == ("ru", ["ru"], PAGE)


def test_damaged_settings_do_not_hide_the_page(kb, client):
    (kb / ".openkb" / "config.yaml").write_text("model: [1]\n", encoding="utf-8")
    page = _read(client)
    assert page.status_code == 200 and page.json()["languages"] == []


def test_an_error_of_the_model_is_named_without_its_text(client, monkeypatch):
    def fail(*_args, **_kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr("openkb.agent.compiler._llm_call_whole", fail)
    answer = _read(client, lang="ru")
    assert answer.status_code == 500 and "secret detail" not in answer.text


def test_a_translation_of_a_removed_or_changed_page_is_deleted(kb, client, asked):
    _read(client, lang="ru")
    _read(client, "index", lang="ru")
    folder = kb / ".openkb" / "translations" / "ru"
    drop_stale_translations(kb)
    assert (folder / "concepts" / "heat.md").is_file() and (folder / "index.md").is_file()
    body = {"kb": "k", "path": "concepts/heat"}
    assert client.post("/api/v1/page/delete", json=body).status_code == 200
    assert not list(folder.rglob("*.md")), "index.md changed as well"


def test_a_long_name_of_a_language(kb, client, asked):
    name = "українська " * 4
    _set(kb, languages=["en", name.strip()])
    for _ in range(2):
        assert _read(client, lang=name.strip()).status_code == 200
    assert len(asked) == 1


def test_a_deleted_knowledge_base_does_not_come_back(kb, monkeypatch):
    def delete(*args, **kwargs):
        shutil.rmtree(kb)
        return "TEXT"

    monkeypatch.setattr(page_languages, "translate", delete)
    page_languages.read_page_in(kb, "concepts/heat.md", PAGE, "ru", {"model": "m"}, None)
    assert not kb.exists()


def test_a_language_cannot_lead_out_of_the_folder(kb, client, asked):
    _set(kb, languages=["en", "../../../x", ".."])
    for name in ("../../../x", ".."):
        assert _read(client, lang=name).status_code == 200
    stored = list((kb / ".openkb" / "translations").rglob("heat.md"))
    assert len(stored) == 2 and len(list(kb.parent.rglob("heat.md"))) == 3


@pytest.mark.parametrize(
    ("stored", "main", "listed"),
    [
        ({"languages": ["ru", "en"]}, "ru", ["ru", "en"]),
        ({"languages": ["ru", "en"], "language": "en"}, "en", ["en", "ru"]),
        ({"languages": ["ru", "ru", " en "]}, "ru", ["ru", "en"]),
        ({"languages": "ru"}, "en", ["en"]),
        ({"languages": [5, "a\nb", "x" * 51, "ru"]}, "ru", ["ru"]),
        ({"languages": []}, "en", ["en"]),
        ({"language": "ru"}, "ru", ["ru"]),
    ],
)
def test_what_the_settings_mean(kb, client, stored, main, listed):
    _set(kb, **stored)
    answer = client.get("/api/v1/kb/config", params={"kb": "k"}).json()
    assert (answer["language"], answer["languages"]) == (main, listed)


def _patch(client, **settings):
    return client.patch("/api/v1/kb/config", json={"kb": "k", "config": settings})


def test_the_list_is_set_in_the_settings(kb, client):
    _set(kb)
    answer = _patch(client, languages=["en", "ru", "en"]).json()
    assert answer["languages"] == ["en", "ru"]
    assert answer["sources"]["language"] == "default", "still the inherited language"
    assert _patch(client, languages=["a\nb"]).status_code == 400
    assert _patch(client, languages=[]).json()["languages"] == ["en"]
    assert "languages" not in yaml.safe_load((kb / ".openkb" / "config.yaml").read_text())


def test_the_language_of_the_wiki_can_be_changed_and_inherited_again(kb, client):
    answer = _patch(client, language="ru").json()
    assert (answer["languages"], answer["sources"]["language"]) == (["ru", "en"], "kb")
    answer = _patch(client, language=None).json()
    assert (answer["languages"], answer["sources"]["language"]) == (["en", "ru"], "default")


def test_the_list_is_no_global_setting(client):
    answer = client.patch("/api/v1/config", json={"config": {"languages": ["en"]}})
    assert answer.status_code == 400 and "Unknown config field" in answer.text


def test_compiling_uses_the_first_language(kb):
    _set(kb, languages=["ru", "en"])
    assert resolve_effective_config(kb)[0]["language"] == "ru"
