"""The web chat names every page the agent has read (#767)."""

from __future__ import annotations

import re
from pathlib import Path

from openkb.agent.query import build_chat_agent, build_query_agent

CHAT_TS = Path(__file__).resolve().parents[1] / "frontend" / "src" / "api" / "chat.ts"

# Tools that do not read a page. A new tool of the agent belongs either here or
# into READ_TOOLS of frontend/src/api/chat.ts, or the chat hides what it read.
NOT_A_SOURCE = {"search", "list_directory", "get_image", "write_file", "list_skills", "read_skill"}


def _web_read_tools() -> set[str]:
    block = re.search(
        r"const READ_TOOLS[^\n]*= \{\n(.*?)\n\}\n", CHAT_TS.read_text(encoding="utf-8"), re.S
    )
    assert block, f"READ_TOOLS not found in {CHAT_TS}"
    return set(re.findall(r"^  (\w+):", block[1], re.M))


def test_every_tool_that_reads_a_page_is_shown_in_the_web_chat(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    skill = tmp_path / "skills" / "demo" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: demo\ndescription: d\n---\nbody\n", encoding="utf-8")
    (tmp_path / "wiki").mkdir()

    agents = [
        build_query_agent(str(tmp_path / "wiki"), "test/model"),
        build_chat_agent(tmp_path, "test/model"),
    ]
    tools = {tool.name for agent in agents for tool in agent.tools}
    assert tools - NOT_A_SOURCE == _web_read_tools()
    assert NOT_A_SOURCE <= tools
