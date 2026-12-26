"""Small findings from the review of adding documents (#553)."""

from __future__ import annotations

import pymupdf
import pytest

from openkb.cli import _add_for_api
from openkb.converter import _registry_path, convert_document
from openkb.state import HashRegistry

NAMES = ["report", "отчёт", "звіт"]


def _locked_pdf(path, user_pw="pw"):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "The minutes of the meeting.")
    doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=user_pw, owner_pw="owner")
    doc.close()
    return path


@pytest.mark.parametrize("name", NAMES)
def test_pdf_with_password_says_to_remove_it(kb_dir, tmp_path, name):
    pdf = _locked_pdf(tmp_path / f"{name}.pdf")

    with pytest.raises(ValueError, match=f"{name}.pdf is protected by a password. Remove"):
        convert_document(pdf, kb_dir)


def test_api_answer_says_to_remove_the_password(kb_dir):
    result = _add_for_api(_locked_pdf(kb_dir / "raw" / "locked.pdf"), kb_dir)

    assert (result.status, result.reason_code) == ("failed", "password")
    assert "remove the password" in result.message


def test_pdf_that_opens_without_password_is_added(kb_dir, tmp_path):
    # Only the rights (printing, copying) are restricted; anyone can read it.
    result = convert_document(_locked_pdf(tmp_path / "open.pdf", user_pw=""), kb_dir)

    assert "minutes of the meeting" in result.source_path.read_text(encoding="utf-8")


def _add(kb_dir, path, text):
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")
    result = convert_document(path, kb_dir)
    HashRegistry(kb_dir / ".openkb" / "hashes.json").add(
        result.file_hash,
        {"name": path.name, "doc_name": result.doc_name, "path": _registry_path(path, kb_dir)},
    )
    return result


@pytest.mark.parametrize("name", NAMES)
def test_names_that_differ_only_in_case_stay_two_files(kb_dir, tmp_path, name):
    first = _add(kb_dir, tmp_path / "a" / f"{name.capitalize()}.md", "First document.")

    second = _add(kb_dir, tmp_path / "b" / f"{name}.md", "Second document.")

    assert first.doc_name == name.capitalize()
    # Windows and macOS see names that differ only in case as one file.
    assert second.doc_name.casefold() != first.doc_name.casefold()
    assert second.doc_name.startswith(f"{name}-")


def test_changed_file_keeps_its_name(kb_dir, tmp_path):
    path = tmp_path / "a" / "Report.md"
    _add(kb_dir, path, "Old text.")

    assert _add(kb_dir, path, "New text.").doc_name == "Report"
