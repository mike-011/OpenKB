"""Small findings of review part 1 (#607): values in ``.env``, leftover staging."""

from __future__ import annotations

import pytest
from dotenv import dotenv_values

from openkb.envfile import merge_env_file
from openkb.locks import kb_ingest_lock
from openkb.mutation import snapshot_paths


@pytest.mark.parametrize(
    "value",
    [
        "abc #def",
        "#starts-with-hash",
        " spaces at both ends ",
        "'starts with a quote",
        '"a"b',
        "x'y\"z",
        "back\\slash",
        "pa$$word",
        "tab\there",
        "",
        "plain-sk_123+/=",
    ],
)
def test_a_value_comes_back_as_it_was_written(tmp_path, value):
    env = tmp_path / ".env"
    merge_env_file(env, {"OTHER": "1", "KEY": "old"})

    merge_env_file(env, {"KEY": value})

    assert dotenv_values(env) == {"OTHER": "1", "KEY": value}


def test_a_plain_value_is_written_without_quotes(tmp_path):
    env = tmp_path / ".env"

    merge_env_file(env, {"KEY": "sk-abc_123"})

    assert env.read_text(encoding="utf-8") == "KEY=sk-abc_123\n"


def test_a_value_that_dotenv_would_expand_is_refused(tmp_path):
    env = tmp_path / ".env"
    env.write_text("KEY=old\n", encoding="utf-8")

    with pytest.raises(ValueError, match="KEY"):
        merge_env_file(env, {"KEY": "pa${HOME}ss"})

    assert env.read_text(encoding="utf-8") == "KEY=old\n"


def test_an_unfinished_dollar_brace_is_an_ordinary_value(tmp_path):
    env = tmp_path / ".env"
    value = "${" * 500 + "x"

    merge_env_file(env, {"KEY": value})

    assert dotenv_values(env) == {"KEY": value}


def _staging(kb_dir):
    path = kb_dir / ".openkb" / "staging"
    return sorted(p.name for p in path.iterdir()) if path.is_dir() else []


def test_taking_the_lock_removes_leftover_staging_folders(tmp_path):
    staging = tmp_path / ".openkb" / "staging"
    (staging / "add-doc-12345678" / "raw").mkdir(parents=True)
    (staging / "add-doc-12345678" / "raw" / "big.pdf").write_bytes(b"x")
    (staging / "rollback-0123abcd" / "wiki").mkdir(parents=True)  # no journal: orphan
    (staging / "notes").mkdir()  # not ours

    with kb_ingest_lock(tmp_path / ".openkb"):
        pass

    assert _staging(tmp_path) == ["notes"]


def test_the_backup_of_a_running_change_is_kept(tmp_path):
    (tmp_path / "wiki").mkdir()
    (tmp_path / "wiki" / "index.md").write_text("before", encoding="utf-8")

    with kb_ingest_lock(tmp_path / ".openkb"):
        snapshot = snapshot_paths(tmp_path, [tmp_path / "wiki" / "index.md"], operation="add")
        with kb_ingest_lock(tmp_path / ".openkb"):  # taken again inside: no clean-up
            assert _staging(tmp_path) == [snapshot.backup_dir.name]
        snapshot.mark_committed()
        snapshot.discard()


def test_a_backup_whose_journal_was_set_aside_is_kept(tmp_path):
    """A journal that recovery gave up on keeps its backup for a manual look."""
    staging = tmp_path / ".openkb" / "staging"
    (staging / "rollback-0123abcd").mkdir(parents=True)
    journal_dir = tmp_path / ".openkb" / "journal"
    journal_dir.mkdir()
    (journal_dir / "0123abcd.gave-up").write_text("{}", encoding="utf-8")

    with kb_ingest_lock(tmp_path / ".openkb"):
        pass

    assert _staging(tmp_path) == ["rollback-0123abcd"]
