"""Eight places in the technical pages that had drifted from the code (#779)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from openkb.agent.query import build_query_agent

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
PROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
WEB = tomllib.loads(PROJECT)["project"]["optional-dependencies"]["web"]
WEB_NAMES = {pin.split("==")[0] for pin in WEB}


def _read(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


def _flat(name: str) -> str:
    return " ".join(_read(name).split())


def test_no_paragraph_is_there_twice():
    paragraphs = [p for p in _read("ollama_tool_call_adapter.md").split("\n\n") if len(p) > 80]
    starts = [" ".join(p.split())[:80] for p in paragraphs]
    assert len(starts) == len(set(starts))


def test_the_page_knows_that_the_web_interface_handles_reset():
    assert 'case "reset":' in (ROOT / "frontend/src/api/chat.ts").read_text(encoding="utf-8")
    text = _flat("ollama_tool_call_adapter.md")
    assert "until it handles `reset`" not in text and "case `reset`" in text


@pytest.mark.parametrize(
    ("page", "times"), [("fts-hybrid-retrieval.md", 1), ("ollama_no_tools_retry.md", 2)]
)
def test_the_list_of_tools_is_the_one_of_the_agent(page, times, tmp_path):
    tools = ", ".join(tool.name for tool in build_query_agent(str(tmp_path), "m").tools)
    assert _flat(page).count(tools) == times


def test_every_endpoint_in_the_e2e_page_exists():
    pytest.importorskip("fastapi")
    from openkb.api import create_app

    paths = create_app().openapi()["paths"]
    named = re.findall(
        r"`(GET|POST|PUT|PATCH|DELETE) (/api/v1/[\w/]+)`", _read("e2e-functional.md")
    )
    assert named
    for method, path in named:
        assert method.lower() in paths.get(path, {}), f"{method} {path}"


def test_every_contract_test_file_is_in_the_table():
    page = _read("contract-tests.md")
    for path in (ROOT / "tests" / "contract").glob("*.py"):
        if path.name != "__init__.py":
            assert f"| `tests/contract/{path.name}` |" in page, path.name


def test_counts_of_passed_tests_carry_a_date():
    page = _read("contract-tests.md")
    for section in re.split(r"^## ", page, flags=re.M):
        if re.search(r"\d+ passed", section):
            assert re.search(r"\d{4}-\d\d-\d\d", section.splitlines()[0])
    assert "10 passed, 2 skipped" not in page


def test_the_pins_page_names_the_packages_and_the_python_versions_of_ci():
    page = _read("dependency-pins.md")
    section = page.split("## What is pinned now, and why")[1].split("\n## ")[0]
    reasons = " ".join(re.findall(r"^- (.*?) —", section, flags=re.M))
    assert set(re.findall(r"`(.+?)`", reasons)) == WEB_NAMES
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    versions = re.search(r"on the Python versions CI uses \((.*?)\)", " ".join(page.split()))
    assert versions
    for version in re.findall(r"3\.\d+", versions.group(1)):
        assert version in ci, version


def test_the_comment_above_the_web_extra_names_its_packages_without_a_version():
    comment = PROJECT.split("# The Knowledge Workbench Web UI")[1].split("\nweb = [")[0]
    for name in WEB_NAMES:
        assert re.search(rf"^#   {name}\b", comment, flags=re.M), name
    assert "==" not in comment  # an update by Dependabot changes only the pin (#1072)


def test_no_table_row_starts_with_an_empty_cell_by_mistake():
    broken = [p.name for p in DOCS.glob("*.md") if re.search(r"^\|\|", p.read_text("utf-8"), re.M)]
    assert broken == []
