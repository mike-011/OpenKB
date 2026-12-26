"""The body of a ``get_object`` answer is closed on every way out (#745)."""

from __future__ import annotations

import pytest

from openkb.connectors import s3
from openkb.connectors.backend import ProviderError


class _Body:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.closed = False

    def iter_chunks(self, chunk_size):
        yield b"data"
        if self.error is not None:
            raise self.error

    def close(self) -> None:
        self.closed = True


def test_body_is_closed_after_a_download(tmp_path):
    body = _Body()

    s3.S3Backend._stream({"Body": body}, tmp_path / "a.md")

    assert body.closed


def test_body_is_closed_when_reading_fails(tmp_path):
    body = _Body(OSError("connection broke"))

    with pytest.raises(OSError):
        s3.S3Backend._stream({"Body": body}, tmp_path / "a.md")

    assert body.closed


@pytest.mark.parametrize("length", [None, 10])
def test_body_is_closed_when_the_object_is_too_large(tmp_path, monkeypatch, length):
    monkeypatch.setattr(s3, "MAX_DOWNLOAD_BYTES", 3)
    body = _Body()

    with pytest.raises(ProviderError):
        s3.S3Backend._stream({"Body": body, "ContentLength": length}, tmp_path / "a.md")

    assert body.closed
