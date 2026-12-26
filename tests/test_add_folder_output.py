"""Adding the knowledge base folder leaves out its own ``output/`` (#670)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb.cli import cli


@pytest.fixture
def kb(tmp_path: Path) -> Path:
    kb_dir = tmp_path / "kb"
    for name in ("raw", "wiki", ".openkb"):
        (kb_dir / name).mkdir(parents=True)
    (kb_dir / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
    (kb_dir / ".openkb" / "hashes.json").write_text("{}", encoding="utf-8")
    return kb_dir


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Doc", encoding="utf-8")
    return path


def _added_files(folder: Path, kb_dir: Path) -> list[Path]:
    with patch("openkb.cli.add_single_file", return_value="added") as add:
        result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "add", str(folder)])
    assert result.exit_code == 0, result.output
    return [call.args[0] for call in add.call_args_list]


def test_output_of_the_knowledge_base_is_left_out(kb):
    raw_doc = _write(kb / "raw" / "r.md")
    _write(kb / "output" / "skills" / "x" / "SKILL.md")
    _write(kb / "output" / "decks" / "d" / "index.html")
    assert _added_files(kb, kb) == [raw_doc]


def test_a_folder_named_output_elsewhere_is_added(kb):
    outside = _write(kb.parent / "docs" / "output" / "report.md")
    in_raw = _write(kb / "raw" / "output" / "scan.md")
    assert _added_files(kb.parent, kb) == [outside, in_raw]
