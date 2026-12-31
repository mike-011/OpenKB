"""``openkb feedback`` leads to the tracker of OpenKB CE (#671)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from click.testing import CliRunner

from openkb.cli import cli

_ROOT = Path(__file__).resolve().parents[1]


def _opened_url() -> str:
    with patch("webbrowser.open") as browser:
        result = CliRunner().invoke(cli, ["feedback", "--type", "bug", "it fails"])
    assert result.exit_code == 0, result.output
    return browser.call_args.args[0]


def test_feedback_opens_the_openkb_ce_tracker():
    url = urlsplit(_opened_url())

    assert f"{url.scheme}://{url.netloc}{url.path}" == (
        "https://github.com/mike-011/OpenKB/issues/new"
    )


def test_feedback_link_names_an_issue_template_that_exists():
    """The tracker has no blank issues; without a template the text can be lost."""
    template = parse_qs(urlsplit(_opened_url()).query)["template"][0]

    assert (_ROOT / ".github" / "ISSUE_TEMPLATE" / template).is_file()
    # Released versions ask for this name; a form (.yml) may not take the ``body`` of the link.
    assert template == "task.md"


def test_feedback_help_thanks_the_upstream_project():
    result = CliRunner().invoke(cli, ["feedback", "--help"])

    assert "started from VectifyAI/OpenKB. Thank you" in result.output


def test_the_plugin_for_coding_agents_names_the_same_repository_as_the_package():
    urls = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["urls"]
    manifest = json.loads((_ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    plugin = manifest["plugins"][0]

    assert (plugin["homepage"], plugin["repository"]) == (urls["Homepage"], urls["Repository"])
