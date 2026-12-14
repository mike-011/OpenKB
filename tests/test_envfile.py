"""Regression tests for `.env` merge hardening (issue #246).

A key/value containing a line separator must be refused — the file is
line-oriented, so such a value would inject extra ``KEY=VALUE`` lines — and
comment/blank lines must survive a merge instead of being dropped.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openkb.envfile import merge_env_file


def test_value_with_a_line_separator_is_refused(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    with pytest.raises(ValueError):
        merge_env_file(env, {"ALPHA": "x" + chr(10) + "EVIL=1"})
    assert not env.exists()


def test_key_with_a_line_separator_is_refused(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    with pytest.raises(ValueError):
        merge_env_file(env, {"ALPHA" + chr(10) + "EVIL": "1"})
    assert not env.exists()


def test_unicode_line_separators_are_refused(tmp_path: Path) -> None:
    # str.splitlines() also treats NEL (U+0085) as a line boundary — the
    # same strict superset the REST config edge guards.
    env = tmp_path / ".env"
    with pytest.raises(ValueError):
        merge_env_file(env, {"ALPHA": "x" + chr(0x85) + "EVIL=1"})
    assert not env.exists()


def test_comments_and_blanks_survive_a_merge(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "# hand-written header\n"
        "\n"
        "ALPHA=one\n"
        "# a comment line\n"
        "export " + "BETA" + "=" + "tw" + "o\n",
        encoding="utf-8",
    )
    merge_env_file(
        env,
        {"ALPHA": "uno", "GAMMA": "three", "BETA": None},
    )
    assert env.read_text(encoding="utf-8").splitlines() == [
        "# hand-written header",
        "",
        "ALPHA=uno",
        "# a comment line",
        "GAMMA=three",
    ]


def test_untouched_assignments_stay_verbatim(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text('QUOTED="has spaces"  \nPLAIN=1\n', encoding="utf-8")
    merge_env_file(env, {"PLAIN": "2"})
    assert env.read_text(encoding="utf-8") == 'QUOTED="has spaces"  \nPLAIN=2\n'
