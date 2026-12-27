"""The login of a mistyped link is not in "Path does not exist" (#839)."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from click.testing import CliRunner

from openkb.agent.chat import _run_add
from openkb.cli import cli
from openkb.url_ingest import hide_login

# What is typed, and what the message shows.
MISTYPED = {
    "one slash": ("https:/harry:s3cret@x.xyz/a", "https:/***@x.xyz/a"),
    "no slash": ("https:harry:s3cret@x.xyz/a", "https:***@x.xyz/a"),
    "three slashes": ("https:///harry:s3cret@x.xyz/a", None),
    "pasted twice": ("https://https://harry:s3cret@x.xyz/a", None),
    "backslashes": ("https:\\\\harry:s3cret@x.xyz/a", "https:\\\\***@x.xyz/a"),
    "quotes": ('"https://harry:s3cret@x.xyz/a"', '"https://***@x.xyz/a"'),
    "single quotes": ("'https://harry:s3cret@x.xyz/a'", "'https://***@x.xyz/a'"),
    "ftp": ("ftp://harry:s3cret@x.xyz/a", "ftp://***@x.xyz/a"),
    "sftp, token only": ("sftp://s3cret@x.xyz/a", "sftp://***@x.xyz/a"),
    "zero-width space": ("\u200bhttps://harry:s3cret@x.xyz/a", "\u200bhttps://***@x.xyz/a"),
    "byte order mark": ("\ufeffhttps://harry:s3cret@x.xyz/a", "\ufeffhttps://***@x.xyz/a"),
    "no scheme": ("harry:s3cret@x.xyz/a", "harry:***@x.xyz/a"),
    "no colon": ("https//harry:s3cret@x.xyz/a", "https//harry:***@x.xyz/a"),
    "two at signs": ("https:/harry:s3cret@s3cret@x.xyz/a", "https:/***@x.xyz/a"),
    "slash in the password": ("https:/harry:s3cret/s3cret@x.xyz/a", "https:/***@x.xyz/a"),
    "space in the password": ("ftp://harry:s3cret s3cret@x.xyz/a", "ftp://***@x.xyz/a"),
    "full-width at sign": ("ftp://harry:s3cret\uff20x.xyz/a", "ftp://***@x.xyz/a"),
    "Cyrillic": ("https:/гаррі:s3cret@приклад.укр/a", "https:/***@приклад.укр/a"),
}


@pytest.mark.parametrize(("typed", "shown"), MISTYPED.values(), ids=list(MISTYPED))
def test_add_hides_the_login_of_a_mistyped_link(tmp_path, typed, shown):
    (tmp_path / ".openkb").mkdir()
    (tmp_path / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n")

    with patch("urllib.request.urlopen", side_effect=OSError("no network")) as urlopen:
        result = CliRunner().invoke(cli, ["--kb-dir", str(tmp_path), "add", typed])

    assert result.exit_code == 1
    assert "s3cret" not in result.output
    urlopen.assert_not_called()
    expected = f"Path does not exist: {shown}" if shown else "A login in a link"
    assert expected in result.output


@pytest.mark.asyncio
@pytest.mark.parametrize(("typed", "shown"), MISTYPED.values(), ids=list(MISTYPED))
async def test_slash_add_hides_the_login_of_a_mistyped_link(tmp_path, typed, shown):
    printed: list[str] = []
    with patch(
        "openkb.agent.chat._fmt", lambda _style, *parts: printed.extend(t for _, t in parts)
    ):
        assert await _run_add(typed, tmp_path, None) is False

    output = "".join(printed)
    assert "s3cret" not in output
    assert (f"Path does not exist: {shown}" if shown else "A login in a link") in output


@pytest.mark.parametrize(
    "path",
    [
        "docs/звіт.pdf",
        "C:\\Users\\me@corp\\a.pdf",
        "C:/me@corp/a.pdf",
        "a@b.pdf",
        "https:/x.xyz/a",
        "",
    ],
)
def test_other_paths_are_shown_as_typed(path):
    assert hide_login(path) == path
