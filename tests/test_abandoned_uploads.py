"""An upload of a killed server is cleared; one in progress stays (#794, #836)."""

from __future__ import annotations

import asyncio
import json
import signal
import subprocess
import sys
import threading
from pathlib import Path

import portalocker
import pytest

from openkb.api_helpers import _run_add_uploads
from openkb.api_uploads import discard_upload, reserve_replacement, reserve_unsupported
from openkb.locks import kb_ingest_lock
from openkb.removed_text import remove_abandoned_uploads

WORD = "zyqorvantex"

# The two kinds of upload that have a folder of their own in the staging folder.
UPLOADS = [
    pytest.param(reserve_replacement, "note.md", id="replacement"),
    pytest.param(reserve_unsupported, "note.exe", id="unsupported"),
]

# A server process in the middle of an upload: it has saved the file and waits.
_UPLOADING = f"""
import sys
from pathlib import Path
from openkb import api_uploads
getattr(api_uploads, sys.argv[2])(Path(sys.argv[1]), sys.argv[3]).write_text("{WORD}")
print("saved", flush=True)
sys.stdin.read()
"""

# A server process that has made the lock file of an upload, but not yet the folder.
_RESERVING = """
import sys
from pathlib import Path
from openkb import api_uploads
own = api_uploads.own_upload_folder
def stop_here(folder):
    own(folder)
    print("saved", flush=True)
    sys.stdin.read()
api_uploads.own_upload_folder = stop_here
getattr(api_uploads, sys.argv[2])(Path(sys.argv[1]), sys.argv[3])
"""


@pytest.fixture
def note_kb(kb_dir):
    entry = {"name": "note.md", "doc_name": "note", "type": "md", "path": "raw/note.md"}
    (kb_dir / ".openkb" / "hashes.json").write_text(json.dumps({"h": entry}), encoding="utf-8")
    return kb_dir


def _staging(kb_dir: Path) -> list[str]:
    staging = kb_dir / ".openkb" / "staging"
    return sorted(p.name for p in staging.iterdir())


def _next_writer(kb_dir: Path) -> None:
    with kb_ingest_lock(kb_dir / ".openkb"):
        pass


def _uploading_process(kb_dir: Path, reserve, name: str, code=_UPLOADING) -> subprocess.Popen:
    process = subprocess.Popen(
        [sys.executable, "-c", code, str(kb_dir), reserve.__name__, name],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout.readline() == "saved\n"
    return process


@pytest.mark.parametrize(("reserve", "name"), UPLOADS)
def test_an_upload_of_another_process_stays_while_it_runs(note_kb, reserve, name):
    process = _uploading_process(note_kb, reserve, name)
    try:
        _next_writer(note_kb)

        saved = list((note_kb / ".openkb" / "staging").glob(f"*/{name}"))
        assert [p.read_text() for p in saved] == [WORD]
    finally:
        process.kill()
        process.communicate()


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")
@pytest.mark.parametrize(("reserve", "name"), UPLOADS)
def test_an_upload_of_a_killed_process_is_removed(note_kb, reserve, name):
    process = _uploading_process(note_kb, reserve, name)
    process.send_signal(signal.SIGKILL)
    process.communicate()
    assert _staging(note_kb)

    _next_writer(note_kb)

    assert _staging(note_kb) == []


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")
@pytest.mark.parametrize(("reserve", "name"), UPLOADS)
def test_the_lock_file_of_a_process_killed_before_the_folder_is_removed(note_kb, reserve, name):
    process = _uploading_process(note_kb, reserve, name, _RESERVING)
    process.send_signal(signal.SIGKILL)
    process.communicate()
    assert [p.rsplit(".", 1)[1] for p in _staging(note_kb)] == ["lock"]

    _next_writer(note_kb)

    assert _staging(note_kb) == []


@pytest.mark.parametrize(("reserve", "name"), UPLOADS)
def test_the_lock_file_of_a_running_process_stays_before_the_folder_is_made(note_kb, reserve, name):
    process = _uploading_process(note_kb, reserve, name, _RESERVING)
    try:
        _next_writer(note_kb)

        assert [p.rsplit(".", 1)[1] for p in _staging(note_kb)] == ["lock"]
    finally:
        process.kill()
        process.communicate()


@pytest.mark.parametrize(("reserve", "name"), UPLOADS)
def test_a_clean_up_between_the_lock_file_and_its_lock_does_no_harm(
    note_kb, monkeypatch, reserve, name
):
    """The server reserves without the KB lock, so another process may clean up then."""
    lock = portalocker.lock

    def clean_up_first(handle, flags):
        monkeypatch.setattr(portalocker, "lock", lock)
        remove_abandoned_uploads(note_kb)
        lock(handle, flags)

    monkeypatch.setattr(portalocker, "lock", clean_up_first)
    saved = reserve(note_kb, name)
    saved.write_text(WORD)

    _next_writer(note_kb)

    assert saved.read_text() == WORD
    discard_upload(saved, note_kb)
    assert _staging(note_kb) == []


@pytest.mark.parametrize(("reserve", "name"), UPLOADS)
def test_an_upload_of_this_process_stays_until_it_is_discarded(note_kb, reserve, name):
    saved = reserve(note_kb, name)
    saved.write_text(WORD)

    _next_writer(note_kb)
    other_request = threading.Thread(target=_next_writer, args=(note_kb,))
    other_request.start()
    other_request.join()

    assert saved.read_text() == WORD
    discard_upload(saved, note_kb)
    assert _staging(note_kb) == []


@pytest.mark.parametrize(("reserve", "name"), UPLOADS)
def test_a_request_that_ends_early_owns_its_uploads_no_more(note_kb, monkeypatch, reserve, name):
    saved = reserve(note_kb, name)

    def fail(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("openkb.api_helpers.replace_document", fail)
    with pytest.raises(RuntimeError):
        asyncio.run(_run_add_uploads("kb", note_kb, [(saved, name)]))

    _next_writer(note_kb)

    assert _staging(note_kb) == []


def test_an_unsupported_upload_without_an_owner_file_is_removed(note_kb):
    """Left by an earlier version, which gave these folders no owner."""
    folder = note_kb / ".openkb" / "staging" / "unsupported-0123"
    folder.mkdir(parents=True)
    (folder / "note.exe").write_text(WORD)

    _next_writer(note_kb)

    assert _staging(note_kb) == []
