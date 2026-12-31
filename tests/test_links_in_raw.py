"""A link in ``raw/`` belongs to the user: no upload or download touches it (#1191)."""

from __future__ import annotations

import pytest

from openkb import url_ingest

pytest.importorskip("fastapi")

from openkb import api_uploads  # noqa: E402
from openkb.api_models import AddFileItem  # noqa: E402


@pytest.fixture
def raw(kb_dir):
    (kb_dir / ".openkb").mkdir(exist_ok=True)
    (kb_dir / "raw").mkdir(exist_ok=True)
    return kb_dir / "raw"


def test_a_link_that_leads_nowhere_has_its_name(raw, tmp_path):
    (raw / "report.md").symlink_to(tmp_path / "gone.md")

    assert api_uploads.free_raw_path(raw, "report.md") == raw / "report-1.md"
    assert url_ingest._unique_path(raw / "report.md") == raw / "report_2.md"

    (raw / "report_2.md").symlink_to(tmp_path / "gone.md")
    assert url_ingest._unique_path(raw / "report.md") == raw / "report_3.md"


@pytest.mark.parametrize("broken", [False, True])
def test_an_upload_does_not_replace_a_link(raw, kb_dir, tmp_path, broken):
    target = tmp_path / "mine.md"
    if not broken:
        target.write_text("same", encoding="utf-8")
    link, upload = raw / "report.md", raw / "report-1.md"
    link.symlink_to(target)
    upload.write_text("same", encoding="utf-8")

    assert api_uploads.settle_upload(upload, "report.md", kb_dir) == upload
    assert link.is_symlink() and upload.read_text(encoding="utf-8") == "same"


@pytest.mark.parametrize("edited", [False, True])
def test_an_upload_that_is_not_tried_goes_unless_it_was_edited(raw, kb_dir, edited):
    upload = raw / "report.md"
    upload.write_text("uploaded", encoding="utf-8")
    api_uploads.remember_upload(upload)
    if edited:
        upload.write_text("my own words", encoding="utf-8")
    refused = AddFileItem(
        original_name="first.md", status="failed", message="x", reason_code="model_refused"
    )

    item = api_uploads.not_tried([refused], upload, "report.md", kb_dir)

    assert item is not None and item.reason_code == "not_tried"
    assert upload.exists() is edited
    api_uploads._release_uploads([(upload, "report.md")])
    assert not api_uploads._received
