"""Entity types in every alphabet, from the settings to the page (#770)."""

from __future__ import annotations

import unicodedata

import pytest
import yaml
from fastapi.testclient import TestClient

from openkb.agent.compiler import _parse_entities_plan, _write_entity
from openkb.api import create_app
from openkb.entity_types import resolve_entity_types
from openkb.frontmatter import parse as parse_frontmatter


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("Проект", "проект"),
        ("Об'єкт", "об'єкт"),
        ("Пам\u2019ятка", "пам'ятка"),
        ("Об\u02bcєкт", "об'єкт"),
        ("Об`єкт", "об'єкт"),
        ("`Проєкт`", "проєкт"),
        ("Місто України", "місто україни"),
        ("größe", "größe"),
        ("项目", "项目"),
        ("परियोजना", "परियोजना"),  # the vowel signs are marks, not letters
        ("этап_2-й", "этап_2-й"),
    ],
)
def test_letters_of_every_alphabet_are_kept(typed, kept):
    assert resolve_entity_types({"entity_types": [typed]}) == [kept, "other"]


def test_the_two_ways_to_write_a_letter_are_one_type():
    decomposed = unicodedata.normalize("NFD", "Район")
    assert decomposed != "Район"
    types = resolve_entity_types({"entity_types": ["Район", decomposed]})
    assert types == ["район", "other"]


def test_punctuation_of_every_alphabet_stays_out():
    typed = ["{проект}", "«город»: да", 'a"b\n---', "№5", "…", "'"]
    types = resolve_entity_types({"entity_types": typed})
    assert types == ["проект", "город да", "ab---", "5", "other"]


@pytest.mark.parametrize("sign", ["'", "\u2019", "\u02bc", "\u2018", "`"])
@pytest.mark.parametrize("word", ["пам'ятка", "Об'єкт", "ім'я файлу"])
def test_the_model_may_write_another_apostrophe(sign, word):
    types = resolve_entity_types({"entity_types": [word]})
    item = {"name": "kyiv", "title": "Київ", "type": word.replace("'", sign)}

    plan = _parse_entities_plan(
        {"entities": {"create": [item], "update": [item]}}, frozenset(types)
    )

    assert plan["create"][0]["type"] == plan["update"][0]["type"] == types[0]


@pytest.mark.parametrize("type_", ["пам'ять", "{}", "", None, 5])
def test_an_unknown_type_is_still_other(type_):
    items = {"entities": {"create": [{"name": "a", "type": type_}]}}

    plan = _parse_entities_plan(items, frozenset({"пам'ятка", "other"}))

    assert plan["create"][0]["type"] == "other"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_DIR", tmp_path)
    monkeypatch.setattr("openkb.config.GLOBAL_CONFIG_PATH", tmp_path / "global.yaml")
    return TestClient(create_app(), base_url="http://localhost")


def test_the_settings_answer_with_the_saved_types(client):
    body = {"config": {"entity_types": ["person", "проект", "машина"]}}
    answer = client.patch("/api/v1/config", json=body)
    assert answer.status_code == 200
    assert answer.json()["entity_types"] == ["person", "проект", "машина", "other"]


@pytest.mark.parametrize(
    ("type_", "shown"),
    [("проект", "Проект"), ("пам'ятка", "Пам'ятка"), ("data-set", "Data-Set")],
)
def test_the_compiler_and_the_page_header_take_such_a_type(tmp_path, type_, shown):
    types = frozenset(resolve_entity_types({"entity_types": [type_]}))
    created = [{"name": "apollo", "title": "Аполлон", "type": type_}]
    plan = _parse_entities_plan({"entities": {"create": created}}, types)
    entity = plan["create"][0]
    assert entity["type"] == type_

    page = tmp_path / "entities" / "apollo.md"
    for is_update in (False, True):
        _write_entity(
            tmp_path, "apollo", "# Аполлон", "summaries/a.md", is_update, brief="b", type_=type_
        )
        text = page.read_text(encoding="utf-8")
        assert yaml.safe_load(text.split("---")[1])["type"] == shown
        assert parse_frontmatter(text)["type"] == shown
