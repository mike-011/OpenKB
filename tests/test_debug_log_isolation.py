"""Per-file debug logs under concurrent adds (#237).

REST adds run in parallel threads and share the process-wide ``openkb``
logger: one KB's records must not reach another KB's log file, and one capture
must not switch debug logging on, or off, for anyone else.
"""

from __future__ import annotations

import logging
import threading

from openkb.cli import _per_file_debug_log
from openkb.debug_log import debug_requested

LOGGER = logging.getLogger("openkb.test_isolation")


def test_concurrent_captures_keep_their_own_records(tmp_path):
    barrier = threading.Barrier(2, timeout=10)
    paths = {}

    def add(name):
        with _per_file_debug_log(tmp_path / name, tmp_path / "doc.md", enabled=True) as path:
            paths[name] = path
            barrier.wait()
            LOGGER.debug("record of %s", name)
            barrier.wait()

    threads = [threading.Thread(target=add, args=(name,)) for name in ("alpha", "bravo")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    for name, other in (("alpha", "bravo"), ("bravo", "alpha")):
        text = paths[name].read_text(encoding="utf-8")
        assert f"record of {name}" in text
        assert f"record of {other}" not in text


def test_level_is_restored_when_captures_end_out_of_order(tmp_path):
    openkb_logger = logging.getLogger("openkb")
    before = openkb_logger.level
    first = _per_file_debug_log(tmp_path / "a", tmp_path / "doc.md", enabled=True)
    second = _per_file_debug_log(tmp_path / "b", tmp_path / "doc.md", enabled=True)
    first.__enter__()
    second.__enter__()
    first.__exit__(None, None, None)
    assert openkb_logger.isEnabledFor(logging.DEBUG)
    second.__exit__(None, None, None)
    assert openkb_logger.level == before


def test_a_running_capture_does_not_count_as_a_debug_request(tmp_path):
    assert not debug_requested()
    with _per_file_debug_log(tmp_path, tmp_path / "doc.md", enabled=True):
        assert not debug_requested()
