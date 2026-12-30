"""The advice on writing a key to ``.env`` by hand is true (#968)."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from openkb.envfile import load_env_file, merge_env_file

GUIDE = Path(__file__).parent.parent / "examples" / "configuration" / "README.md"
ROWS = re.findall(r"^\| `(.+)` \| `(LLM_API_KEY=.+)` \|$", GUIDE.read_text("utf-8"), re.MULTILINE)


@pytest.fixture
def read(tmp_path, monkeypatch):
    def run(line: str) -> str | None:
        monkeypatch.setenv("LLM_API_KEY", "x")  # so that the end of the test restores it
        monkeypatch.delenv("LLM_API_KEY")
        (tmp_path / ".env").write_text(f"{line}\n", encoding="utf-8")
        load_env_file(tmp_path / ".env")
        return os.environ.get("LLM_API_KEY")

    return run


def test_the_lines_of_the_guide_give_the_key(read, tmp_path):
    assert len(ROWS) == 3
    for key, line in ROWS:
        assert read(line) == key
        merge_env_file(tmp_path / ".env", {"LLM_API_KEY": key})
        assert (tmp_path / ".env").read_text(encoding="utf-8") == f"{line}\n"


def test_what_the_guide_warns_of(read, monkeypatch):
    assert read("LLM_API_KEY=abc #def") == "abc"
    assert not read("LLM_API_KEY='a'b'")
    assert not read("LLM_API_KEY='abc\\'")
    assert read("LLM_API_KEY='a\\\\b'") == "a\\b"
    monkeypatch.setenv("NAME", "other")
    assert read("LLM_API_KEY='a${NAME}'") == "aother"
