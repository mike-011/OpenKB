"""HTML that a model wrote is served without a way to the network (#804)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openkb.api import create_app

DECK = "/api/v1/deck/dk?kb=k"
OUTPUT = "/api/v1/output?kb=k&path=output/decks/dk/index.html"
GRAPH = "/api/v1/graph/html?kb=k"
BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


@pytest.fixture
def deck(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENKB_API_TOKEN", raising=False)
    monkeypatch.setenv("OPENKB_KB_ROOT", str(tmp_path))
    kb = tmp_path / "k"
    for folder in (".openkb", "wiki", "output/decks/dk"):
        (kb / folder).mkdir(parents=True)
    index = kb / "output" / "decks" / "dk" / "index.html"
    index.write_text("<!doctype html><p>Ґінні</p>", encoding="utf-8")
    return index


@pytest.fixture
def client(deck):
    return TestClient(create_app(), base_url="http://localhost")


def _policy(text: str) -> dict[str, str]:
    parts = (part.strip().partition(" ") for part in text.split(";"))
    return {name: value for name, _, value in parts}


@pytest.mark.parametrize("url", [DECK, OUTPUT, GRAPH])
def test_the_policy_is_in_the_header_and_first_in_the_page(client, url):
    answer = client.get(url)
    assert answer.status_code == 200
    header = _policy(answer.headers["Content-Security-Policy"])
    assert header["sandbox"] == "allow-scripts"
    assert answer.headers["Connection-Allowlist"] == "()"
    start = '<!DOCTYPE html><meta http-equiv="Content-Security-Policy" content="'
    assert answer.text.startswith(start)
    page = _policy(answer.text[len(start) :].partition('"')[0])
    for policy in (header, page):
        assert policy["default-src"] == policy["connect-src"] == "'none'"
        assert policy["form-action"] == policy["base-uri"] == "'none'"
        assert "http" not in "".join(policy.values())


def test_the_page_follows_unchanged_and_without_its_byte_order_mark(client, deck):
    page = deck.read_text(encoding="utf-8")
    deck.write_text(page, encoding="utf-8-sig")
    text = client.get(DECK).text
    assert text.endswith(f"</script>\n{page}")


@pytest.mark.parametrize("url", [DECK, OUTPUT, GRAPH])
def test_a_browser_that_opens_the_address_gets_the_page_in_a_frame(client, url):
    answer = client.get(url, headers=BROWSER)
    assert answer.text.count("<iframe") == 1
    assert '<iframe sandbox="allow-scripts"' in answer.text
    assert "frame-src blob:" in answer.headers["Content-Security-Policy"]
    assert "Accept" in answer.headers["Vary"]


def test_a_page_cannot_get_out_of_the_script_that_holds_it(client, deck):
    deck.write_text("</script><script>alert(1)</script><!-- PAGE", encoding="utf-8")
    text = client.get(DECK, headers=BROWSER).text
    assert "alert(1)" in text
    assert text.count("</script>") == 1
    assert "<!--" not in text


def test_the_interface_itself_may_load_nothing_from_another_server():
    page = Path(__file__).resolve().parents[1] / "frontend" / "index.html"
    policy = re.search(r'Content-Security-Policy" content="([^"]+)"', page.read_text("utf-8"))
    assert policy is not None
    assert _policy(policy[1])["font-src"] == "'self' data:"
    assert "http" not in policy[1]
