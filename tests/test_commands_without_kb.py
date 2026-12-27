"""Commands that need a knowledge base say so when there is none."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb.cli import cli


@pytest.mark.parametrize("command", ["list", "status", "lint"])
def test_command_says_that_there_is_no_knowledge_base(command):
    with patch("openkb.cli._find_kb_dir", return_value=None):
        result = CliRunner().invoke(cli, [command])
    assert "No knowledge base found" in result.output
