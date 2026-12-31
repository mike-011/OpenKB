"""Russian and Ukrainian .txt and .md files in old encodings (#474)."""

from __future__ import annotations

from pathlib import Path

import pytest

from openkb.converter import convert_document
from openkb.script_text import decode_if_cyrillic

RUSSIAN = "Останавливаем службу перед обновлением.\nПосле проверки запускаем её снова.\n"
UKRAINIAN = "Зупиняємо службу перед оновленням, щоб не втратити її дані.\nПотім вмикаємо.\n"
# Russian in koi8_r is the same bytes as in koi8_u.
CYRILLIC = [
    (RUSSIAN, "utf-8"),
    *((RUSSIAN, e) for e in ("cp1251", "cp866", "koi8_u")),
    *((UKRAINIAN, e) for e in ("cp1251", "cp1125", "koi8_u")),
]
OTHER = {
    "cp1250": "Zażółć gęślą jaźń. Płatność w ciągu trzydziestu dni od daty wystawienia.",
    "cp1252": "Vielen Dank für Ihre Anfrage. Die Übergabe erfolgt gemäß Prüfbericht.",
    "cp1253": "Σταματάμε την υπηρεσία πριν από την ενημέρωση και μετά την ξεκινάμε πάλι.",
    "cp1254": "Güncellemeden önce hizmeti durduruyoruz, ardından yeniden başlatıyoruz.",
    "shift_jis": "更新の前にサービスを停止し、確認してから再び開始します。",
    "euc_kr": "업데이트하기 전에 서비스를 중지하고 확인한 후 다시 시작합니다.",
    "gbk": "更新之前先停止服务，检查之后再重新启动。",
}


def _page(path: Path, kb_dir: Path) -> str:
    return Path(convert_document(path, kb_dir).source_path).read_bytes().decode("utf-8")


# Both kinds of file use the same decoder; .md needs only one old encoding and UTF-8.
@pytest.mark.parametrize(
    ("text", "encoding", "suffix"),
    [*((*c, ".txt") for c in CYRILLIC), *((*c, ".md") for c in CYRILLIC[:2])],
)
def test_russian_and_ukrainian_files_are_readable(tmp_path, kb_dir, text, encoding, suffix):
    path = tmp_path / f"notes{suffix}"
    path.write_bytes(text.replace("\n", "\r\n").encode(encoding))
    assert _page(path, kb_dir).strip() == text.strip()


@pytest.mark.parametrize("encoding", OTHER)
def test_other_languages_go_the_usual_way(encoding):
    assert decode_if_cyrillic(OTHER[encoding].encode(encoding)) is None


def test_greek_that_scores_like_cyrillic_goes_the_usual_way():
    text = "Το συμβόλαιο ισχύει για δύο χρόνια και ανανεώνεται αυτόματα κάθε φορά που λήγει."
    assert decode_if_cyrillic(text.encode("cp1253")) is None


@pytest.mark.parametrize("data", [b"", b"plain", "5 €".encode("cp1252"), "да".encode("cp1251")])
def test_too_little_cyrillic_is_left_alone(data):
    assert decode_if_cyrillic(data) is None


def test_a_markdown_file_in_another_encoding_still_fails(tmp_path, kb_dir):
    path = tmp_path / "notes.md"
    path.write_bytes(OTHER["cp1252"].encode("cp1252"))
    with pytest.raises(UnicodeDecodeError):
        convert_document(path, kb_dir)
