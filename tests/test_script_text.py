"""Shell and batch scripts in the wiki (#472)."""

from __future__ import annotations

import codecs
from pathlib import Path

import pytest

from openkb.cli import SUPPORTED_EXTENSIONS
from openkb.converter import convert_document
from openkb.script_text import SCRIPT_LANGUAGES, decode_script, script_to_markdown

RUSSIAN = "Останавливаем службу перед обновлением"
UKRAINIAN = "Зупиняємо службу перед оновленням, щоб не втратити її дані"
FIXTURES = Path(__file__).parent / "fixtures" / "scripts"


def test_scripts_are_supported_documents():
    assert set(SCRIPT_LANGUAGES) == {".sh", ".bat", ".cmd", ".ps1", ".py"}
    assert set(SCRIPT_LANGUAGES) <= SUPPORTED_EXTENSIONS


# The Unicode encodings are told by their first bytes, whatever the text says. The
# old ones are told by the letters: every one has a sentence, and each unusual text
# stands in the encoding where it is hardest to tell from the others.
# Russian in koi8_r is the same bytes as in koi8_u.
@pytest.mark.parametrize(
    ("text", "encoding"),
    [
        *((UKRAINIAN, e) for e in ("utf-8", "utf-8-sig", "utf-16", "cp1251", "koi8_u", "cp1125")),
        *((RUSSIAN, e) for e in ("cp1251", "koi8_u", "cp866")),
        (RUSSIAN.upper(), "cp1251"),
        (RUSSIAN.upper(), "koi8_u"),
        ("Копия", "cp1251"),
        ("rem Готово", "cp1251"),
        ("echo Ошибка: файл не найден", "cp1251"),
        ("echo Ошибка: файл не найден", "koi8_u"),
        ("Съёмный диск, объём 5 ГБ", "cp1251"),
        ("════════ Меню ════════", "koi8_u"),
        ("════════ Меню ════════", "cp866"),
        (UKRAINIAN.upper(), "koi8_u"),
        ("Копія ключів", "cp1125"),
        ("Копія ключів", "koi8_u"),
        ("Ґанок і її під'їзд", "cp1251"),
        ("Ґанок і її під'їзд", "koi8_u"),
        ("Стан мережi", "koi8_u"),
        ("Ґрунт", "cp1251"),  # needs the weight of "ґ"
        ("Перевiрка мережi", "cp1251"),  # typed with a Latin "i"
    ],
)
def test_russian_and_ukrainian_survive_every_encoding(text, encoding):
    assert decode_script(text.encode(encoding)) == text


def test_big_endian_utf16_is_read():
    assert decode_script(codecs.BOM_UTF16_BE + UKRAINIAN.encode("utf-16-be")) == UKRAINIAN


def test_western_text_is_not_turned_into_cyrillic():
    text = "rem Prüfung für die Übergabe, déjà vu"
    assert decode_script(text.encode("cp1252")) == text


def test_ascii_and_empty_files():
    assert decode_script(b"") == ""
    assert decode_script(b"echo ok") == "echo ok"


def test_shell_comments_come_first_and_code_is_unchanged(tmp_path):
    code = (
        "#!/bin/bash\n"
        "############\n"
        "# Nightly backup of the wiki.\n"
        "# Keeps 14 copies.\n"
        "\n"
        "if [[ -f /tmp/lock ]]; then\n"
        "    # Another run is active\n"
        "    exit 1  # give up\n"
        "fi\n"
        "echo $#\n"
    )
    path = tmp_path / "backup.sh"
    path.write_text(code)
    assert script_to_markdown(path) == (
        "# backup.sh\n\n"
        "## Comments in the script\n\n"
        "- Line 3: Nightly backup of the wiki. Keeps 14 copies.\n"
        "- Line 7: Another run is active\n\n"
        "## Code\n\n"
        f"```bash\n{code}```\n"
    )


def test_batch_comments_in_all_spellings(tmp_path):
    path = tmp_path / "Deploy.CMD"
    path.write_bytes(
        b"@echo off\r\nREM Stop the service\r\n@rem and wait\r\nnet stop owl\r\n"
        b":: Copy the files\r\n:copy\r\nremove.exe old\r\nrem\r\n"
    )
    page = script_to_markdown(path)
    assert "- Line 2: Stop the service and wait\n- Line 5, `copy`: Copy the files\n\n" in page
    assert page.count("- Line") == 2
    assert "```bat\n@echo off\nREM Stop the service\n" in page
    assert "\r" not in page


def test_script_without_comments_has_no_comment_section(tmp_path):
    path = tmp_path / "a.sh"
    path.write_text("echo ok\n")
    assert script_to_markdown(path) == "# a.sh\n\n## Code\n\n```bash\necho ok\n```\n"


def test_backticks_in_the_code_do_not_end_the_block(tmp_path):
    path = tmp_path / "a.sh"
    path.write_text("cat <<X\n```\n# not a heading\n```\nX\n")
    page = script_to_markdown(path)
    assert "````bash\n" in page and page.endswith("\n````\n")


@pytest.mark.parametrize("suffix", sorted(SCRIPT_LANGUAGES))
def test_a_script_becomes_a_source_page(tmp_path, kb_dir, suffix):
    comment = "rem " if suffix in (".bat", ".cmd") else "# "
    path = tmp_path / f"stop{suffix}"
    path.write_bytes(f"{comment}{UKRAINIAN}\nexit\n".encode("koi8_u"))
    result = convert_document(path, kb_dir)
    page = Path(result.source_path).read_text(encoding="utf-8")
    assert f"- Line 1: {UKRAINIAN}" in page
    assert result.raw_path.read_bytes() == path.read_bytes()


@pytest.mark.parametrize(
    ("name", "comment"),
    [
        ("backup-koi8u.sh", "- Line 2: Резервна копія вікі проєкту"),
        ("deploy-cp866.bat", "- Line 2: Обновление службы Карта Метрик."),
        ("cleanup-cp1251.cmd", "- Line 2: Очистка журналов старше тридцати дней"),
    ],
)
def test_example_scripts_as_they_come_from_old_machines(name, comment, kb_dir):
    result = convert_document(FIXTURES / name, kb_dir)
    assert comment in Path(result.source_path).read_text(encoding="utf-8")
