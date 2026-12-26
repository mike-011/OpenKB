"""Names of downloaded files keep the letters of all scripts (#555)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from openkb.url_ingest import _pdf_filename, _sanitize_filename, fetch_url_to_raw

TITLES = [
    ("Як налаштувати сервер", "Як-налаштувати-сервер"),
    ("机器学习", "机器学习"),
    ("Über Größe", "Über-Größe"),
    # Vowel signs are combining marks, not letters; they belong to the word.
    ("हिन्दी भाषा", "हिन्दी-भाषा"),
    # A decomposed title gives the same name as a composed one.
    ("U\u0308ber", "Über"),
    # The invisible emoji selector does not stay behind.
    ("⚡\ufe0f Швидко", "Швидко"),
]


@pytest.mark.parametrize(("title", "stem"), TITLES)
def test_page_name_keeps_letters(title, stem):
    assert _sanitize_filename(title, ".md") == f"{stem}.md"


def test_page_is_saved_under_its_title(tmp_path):
    response = MagicMock()
    response.headers = {"Content-Type": "text/html"}
    response.read = MagicMock(return_value=b"<html>")
    response.__enter__.return_value = response
    metadata = MagicMock(title="Як налаштувати сервер")
    with (
        patch("urllib.request.urlopen", return_value=response),
        patch("trafilatura.fetch_url", return_value="<html></html>"),
        patch("trafilatura.extract", return_value="text " * 100),
        patch("trafilatura.extract_metadata", return_value=metadata),
    ):
        saved = fetch_url_to_raw("https://noname099.xyz/post", tmp_path)

    assert saved == tmp_path / "raw" / "Як-налаштувати-сервер.md"


def test_pdf_name_from_url_keeps_letters():
    url = "https://noname099.xyz/%D0%97%D0%B2%D1%96%D1%82.pdf"
    assert _pdf_filename(url, None) == "Звіт.pdf"


def test_pdf_name_from_raw_utf8_header_is_not_garbled():
    # http.client decodes header bytes as latin-1.
    header = 'attachment; filename="Звіт.pdf"'.encode().decode("latin-1")
    assert _pdf_filename("https://noname099.xyz/get", header) == "Звіт.pdf"


def test_pdf_name_from_latin1_header_stays():
    header = 'attachment; filename="Größe.pdf"'
    assert _pdf_filename("https://noname099.xyz/get", header) == "Größe.pdf"


@pytest.mark.parametrize("char", ["я", "机", "𠜎"])
def test_long_name_fits_the_file_system(tmp_path, char):
    name = _sanitize_filename(char * 300, ".pdf")
    # Room for "_9999", ".part" and the ".<name>.XXXXXXXX.tmp" of atomic writes.
    assert len(name.encode()) <= 255 - 24
    (tmp_path / name).write_bytes(b"x")
    assert name.startswith(char * 50)
