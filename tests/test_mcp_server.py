"""Other AI programs read the wiki through ``openkb mcp`` (#513)."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from openkb.cli import cli

PICTURE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture
def kb(tmp_path):
    kb = tmp_path / "мої нотатки"
    for name in ("concepts", "entities", "summaries", "sources/images/heat", "explorations"):
        (kb / "wiki" / name).mkdir(parents=True)
    (kb / ".openkb").mkdir()
    (kb / ".openkb" / "config.yaml").write_text("model: openai/x\n", encoding="utf-8")
    (kb / ".env").write_text("LLM_API_KEY=secret-value\n", encoding="utf-8")
    wiki = kb / "wiki"
    (wiki / "index.md").write_text("# Index\n\n[[concepts/heat]]\n", encoding="utf-8")
    (wiki / "concepts" / "heat.md").write_text("# Heat\n\nТепло grows.\n", encoding="utf-8")
    pages = [{"page": n, "content": f"Text of page {n}"} for n in (1, 2, 3)]
    (wiki / "sources" / "heat.json").write_text(json.dumps(pages), encoding="utf-8")
    (wiki / "sources" / "images" / "heat" / "p1.png").write_bytes(PICTURE)
    return kb


def _talk(kb: Path, *calls: tuple[str, dict]):
    """The answers of a real ``openkb mcp`` process, started as an AI program does."""

    async def run():
        command = [sys.executable, "-c", "from openkb.cli import cli; cli()"]
        server = StdioServerParameters(
            command=command[0], args=[*command[1:], "--kb-dir", str(kb), "mcp"]
        )
        async with stdio_client(server) as streams, ClientSession(*streams) as session:
            hello = await session.initialize()
            tools = (await session.list_tools()).tools
            return hello, tools, [await session.call_tool(*call) for call in calls]

    return asyncio.run(asyncio.wait_for(run(), 60))


def test_a_program_reads_the_wiki(kb):
    before = {p: p.read_bytes() for p in kb.rglob("*") if p.is_file() and "fts" not in p.name}
    hello, tools, answers = _talk(
        kb,
        ("search", {"query": "Тепло"}),
        ("list_pages", {"folder": "concepts"}),
        ("read_page", {"path": "index.md"}),
        ("read_document_pages", {"document": "heat", "pages": "2-3"}),
        ("view_picture", {"path": "images/heat/p1.png"}),
        ("view_picture", {"path": "images/heat/no.png"}),
    )
    assert "search" in (hello.instructions or "")
    assert all(tool.annotations.read_only_hint for tool in tools)
    assert not any(answer.is_error for answer in answers)
    search, listed, page, pages, picture, missing = [answer.content[0] for answer in answers]
    assert "concepts/heat" in search.text
    names = {tool.name for tool in tools}
    assert "read_page" in search.text and "read_file" not in search.text
    assert {"read_page", "read_document_pages"} <= names
    assert "heat.md" in listed.text
    assert "[[concepts/heat]]" in page.text
    assert "Text of page 2" in pages.text and "Text of page 1" not in pages.text
    assert picture.mime_type == "image/png" and base64.b64decode(picture.data) == PICTURE
    assert "not found" in missing.text
    after = {p: p.read_bytes() for p in kb.rglob("*") if p.is_file() and "fts" not in p.name}
    assert after == before


@pytest.mark.parametrize("path", ["../.env", "../.openkb/config.yaml", "/etc/passwd"])
def test_nothing_outside_the_wiki_is_read(kb, path):
    asked = [("read_page", {"path": path}), ("view_picture", {"path": path})]
    asked += [("list_pages", {"folder": str(Path(path).parent)})]
    asked += [("read_document_pages", {"document": path, "pages": "1"})]
    for answer in _talk(kb, *asked)[2]:
        text = answer.content[0].text
        assert "secret-value" not in text and "model:" not in text and "root:" not in text


def test_the_entry_for_the_settings_starts_the_server(kb, monkeypatch, tmp_path):
    monkeypatch.setattr("openkb.mcp_server.shutil.which", lambda name: str(tmp_path / "openkb"))
    result = CliRunner().invoke(cli, ["--kb-dir", str(kb), "mcp", "--show-config"])
    (name,) = json.loads(result.output)["mcpServers"]
    assert re.fullmatch(r"openkb-[0-9a-f]{6}", name)  # Claude Code refuses other letters
    assert json.loads(result.output) == {
        "mcpServers": {
            name: {
                "command": str(tmp_path / "openkb"),
                "args": ["--kb-dir", str(kb.resolve()), "mcp"],
            }
        }
    }


def test_no_names_from_a_folder_that_is_a_link_to_another_place(kb, tmp_path):
    (kb / "wiki" / "sources").rename(tmp_path / "private")
    (kb / "wiki" / "sources").symlink_to(tmp_path / "private")
    for answer in _talk(kb, *(("list_pages", {"folder": f}) for f in ("sources", "./sources/")))[2]:
        assert answer.content[0].text == "Access denied: path escapes wiki root."


def test_what_cannot_be_read_is_said(kb):
    (kb / "wiki" / "concepts" / "old.md").write_bytes(b"\xff\xfe\x00")
    (kb / "wiki" / "sources" / "bad.json").write_text("[{", encoding="utf-8")
    (kb / "wiki" / "sources" / "odd.json").write_text('{"a": 1}', encoding="utf-8")
    folder, no_text, damaged, odd, zero, sources = _talk(
        kb,
        ("read_page", {"path": "concepts"}),
        ("read_page", {"path": "concepts/old.md"}),
        ("read_document_pages", {"document": "bad", "pages": "1"}),
        ("read_document_pages", {"document": "odd", "pages": "1"}),
        ("read_page", {"path": "a\0b"}),
        ("list_pages", {"folder": "./sources"}),
    )[2]
    for answer in (odd, zero):
        assert not answer.is_error and answer.content[0].text
    assert "could not be read" in folder.content[0].text
    assert "not text in UTF-8" in no_text.content[0].text
    assert "damaged" in damaged.content[0].text
    assert sources.content[0].text.splitlines() == ["bad.json", "heat.json", "odd.json"]


def test_without_a_knowledge_base_stdout_stays_empty(tmp_path):
    result = CliRunner().invoke(cli, ["--kb-dir", str(tmp_path), "mcp"])
    assert result.exit_code == 1 and result.stdout == ""
    assert "--kb-dir" in result.stderr
