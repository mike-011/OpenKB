"""PowerShell and Python files, and long scripts split at their functions (#477)."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from openkb.agent.tools import get_wiki_page_content
from openkb.cli import _is_long_doc, add_single_file
from openkb.converter import convert_document
from openkb.script_pages import LONG_SCRIPT_CHARS, PAGE_CHARS, split_pages
from openkb.script_text import scan, script_to_markdown

POWERSHELL = """<#
.SYNOPSIS
  Backs up the wiki.
#>
param([string]$Target)

# Writes one line to the log.
# Never fails.
function Write-Note {
    # inside
    Add-Content log.txt $args
}
function Get-One { 1 }

if ($Target) {
    # main part
    Write-Note "x"  # not a block
}
"""
PYTHON = '''"""Tools for the backup."""

SAMPLE = """
def not_a_function():
    # not a comment
"""


# How many copies to keep.
KEEP = 14


class Store:
    """Where the copies are."""

    @property
    async def size(
        self,
    ) -> int:
        r"""Size in bytes."""
        # Links count once.
        return 1


if KEEP:
    # Start here.
    raise SystemExit
'''
SHELL = """# Start the service
start() {
    # wait
    sleep 1
}
function stop
{
    # kill
    exit
}
# Main
start
"""
BATCH = """@echo off
rem Main
:copy
rem Copy the files
echo 1
:end
"""


@pytest.mark.parametrize(
    ("suffix", "code", "expected"),
    [
        (
            ".ps1",
            POWERSHELL,
            [
                (1, ".SYNOPSIS Backs up the wiki.", ""),
                (7, "Writes one line to the log. Never fails.", "Write-Note"),
                (10, "inside", "Write-Note"),
                (16, "main part", ""),
            ],
        ),
        (
            ".py",
            PYTHON,
            [
                (1, "Tools for the backup.", ""),
                (9, "How many copies to keep.", ""),
                (14, "Where the copies are.", "Store"),
                (20, "Size in bytes.", "Store.size"),
                (21, "Links count once.", "Store.size"),
                (26, "Start here.", ""),
            ],
        ),
        (
            ".sh",
            SHELL,
            [
                (1, "Start the service", "start"),
                (3, "wait", "start"),
                (8, "kill", "stop"),
                (11, "Main", ""),
            ],
        ),
        (".bat", BATCH, [(2, "Main", ""), (4, "Copy the files", "copy")]),
    ],
)
def test_comments_name_the_function_they_belong_to(suffix, code, expected):
    if suffix == ".py":  # a comment inside a string is text, but found by line
        expected = sorted([*expected, (5, "not a comment", "")])
    if suffix == ".bat":  # right above a label a comment explains that label
        expected = [(2, "Main", "copy"), *expected[1:]]
    assert [tuple(c) for c in scan(code, suffix)[1]] == expected


def test_python_2_is_read_by_line():
    code = "# Old\ndef run():\n    print 'x\n"
    definitions, comments = scan(code, ".py")
    assert [d.name for d in definitions] == ["run"]
    assert [c.text for c in comments] == ["Old"]


def test_a_file_is_only_read(tmp_path):
    marker = tmp_path / "ran"
    path = tmp_path / "a.py"
    path.write_text(f"open({str(marker)!r}, 'w')\n")
    assert "```python\nopen(" in script_to_markdown(path)
    assert not marker.exists()


def _long_module(functions: int = 400) -> str:
    body = "    value = 1\n" * 12
    return "".join(
        f'# Note {i}\ndef step_{i}():\n    """Does step {i}."""\n{body}\n' for i in range(functions)
    )


def test_pages_end_between_functions_and_lose_nothing():
    code = _long_module()
    pages = split_pages(code, scan(code, ".py")[0])
    assert "".join(text for _, text in pages) == code
    assert all(len(text) <= PAGE_CHARS and text.startswith("# Note") for _, text in pages)
    for first, text in pages:
        assert code.split("\n")[first - 1] == text.split("\n")[0]


@pytest.mark.parametrize("code", ["x" * 30_000, "echo 1\n" * 5_000, "a\fb\u2028c\n" * 3_000, ""])
def test_code_without_functions_is_divided_too(code):
    pages = split_pages(code, [])
    assert "".join(text for _, text in pages) == code
    assert all(len(text) <= PAGE_CHARS for _, text in pages)


def test_a_long_script_becomes_pages_with_an_outline(tmp_path, kb_dir):
    code = _long_module()
    assert len(code) > LONG_SCRIPT_CHARS
    path = tmp_path / "steps.py"
    path.write_text(code)
    with (
        patch("openkb.agent.compiler.compile_long_doc", return_value=None) as compile_long,
        patch("openkb.cli.asyncio.run", return_value=None),
        patch("openkb.cli._setup_llm_key"),
    ):
        assert add_single_file(path, kb_dir) == "added"
    assert compile_long.call_args.args[0] == "steps"

    outline = (kb_dir / "wiki/summaries/steps.md").read_text(encoding="utf-8")
    line = next(x for x in outline.splitlines() if "`step_399`" in x and x.startswith("#"))
    page = line.rsplit("–", 1)[1].rstrip(")")
    assert "- `step_399`: Does step 399." in outline
    assert "def step_399():" in get_wiki_page_content("steps", page, str(kb_dir / "wiki"))

    (entry,) = json.loads((kb_dir / ".openkb/hashes.json").read_text()).values()
    assert _is_long_doc(entry)
    assert entry["doc_id"]


def test_a_short_script_stays_one_page(tmp_path, kb_dir):
    path = tmp_path / "a.ps1"
    path.write_text(POWERSHELL)
    result = convert_document(path, kb_dir)
    assert result.is_long_doc is False
    assert "- Line 10, `Write-Note`: inside" in result.source_path.read_text(encoding="utf-8")
