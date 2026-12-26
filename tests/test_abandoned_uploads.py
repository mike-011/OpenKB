"""An upload of a killed server is cleared; one in progress stays (#794)."""

from __future__ import annotations

import asyncio
import json
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from openkb.api_helpers import _run_add_uploads
from openkb.api_uploads import discard_upload, reserve_replacement
from openkb.locks import kb_ingest_lock

WORD = "zyqorvantex"

# A server process in the middle of an upload: it has saved the file and waits.
_UPLOADING = f"""
import sys
from pathlib import Path
from openkb.api_uploads import reserve_replacement
reserve_replacement(Path(sys.argv[1]), "note.md").write_text("{WORD}")
print("saved", flush=True)
sys.stdin.read()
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


def _uploading_process(kb_dir: Path) -> subprocess.Popen:
    process = subprocess.Popen(
        [sys.executable, "-c", _UPLOADING, str(kb_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout.readline() == "saved\n"
    return process


def test_an_upload_of_another_process_stays_while_it_runs(note_kb):
    process = _uploading_process(note_kb)
    try:
        _next_writer(note_kb)

        saved = list((note_kb / ".openkb" / "staging").glob("upload-*/note.md"))
        assert [p.read_text() for p in saved] == [WORD]
    finally:
        process.kill()
        process.communicate()


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")
def test_an_upload_of_a_killed_process_is_removed(note_kb):
    process = _uploading_process(note_kb)
    process.send_signal(signal.SIGKILL)
    process.communicate()
    assert _staging(note_kb)

    _next_writer(note_kb)

    assert _staging(note_kb) == []


def test_an_upload_of_this_process_stays_until_it_is_discarded(note_kb):
    saved = reserve_replacement(note_kb, "note.md")
    saved.write_text(WORD)

    _next_writer(note_kb)
    other_request = threading.Thread(target=_next_writer, args=(note_kb,))
    other_request.start()
    other_request.join()

    assert saved.read_text() == WORD
    discard_upload(saved, note_kb)
    assert _staging(note_kb) == []


def test_a_request_that_ends_early_owns_its_uploads_no_more(note_kb, monkeypatch):
    saved = reserve_replacement(note_kb, "note.md")

    def fail(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("openkb.api_helpers.replace_document", fail)
    with pytest.raises(RuntimeError):
        asyncio.run(_run_add_uploads("kb", note_kb, [(saved, "note.md")]))

    _next_writer(note_kb)

    assert _staging(note_kb) == []
