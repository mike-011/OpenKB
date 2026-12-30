"""PRIVACY.md says what the code does (#875)."""

from __future__ import annotations

from pathlib import Path

from openkb.connectors.model import parse_s3_binding

_TEXT = (Path(__file__).resolve().parent.parent / "PRIVACY.md").read_text(encoding="utf-8")


def test_s3_compatible_storage_is_named():
    binding = parse_s3_binding(
        name="docs", region="", bucket="bucket", prefix="", endpoint_url="https://s3.example.org"
    )

    assert binding.location()["endpoint_url"] == "https://s3.example.org"
    assert "S3-compatible storage" in _TEXT
    assert "`--endpoint-url`" in _TEXT


def test_the_cloud_copy_is_deleted_by_remove():
    assert "do not delete that cloud copy" not in _TEXT
    assert "a copy in PageIndex Cloud stays" not in _TEXT
    assert "OpenKB CE deletes the copies that it uploaded" in _TEXT


def test_the_second_copy_of_a_long_pdf_belongs_to_earlier_versions():
    assert "- for a long PDF indexed on your machine, a second full copy" not in _TEXT


def test_a_remove_clears_the_search_index():
    assert "pieces of its text can stay inside the database files" not in _TEXT
