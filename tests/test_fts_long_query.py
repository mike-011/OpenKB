"""A very long query has a time limit and says which part of it was searched (#722)."""

import time

import pytest

from openkb.fts import format_hits, search

COMMON = " ".join(f"common{i}" for i in range(60))


@pytest.fixture
def kb_dir(tmp_path):
    folder = tmp_path / "wiki" / "summaries"
    folder.mkdir(parents=True)
    for number in range(20):
        (folder / f"p{number}.md").write_text(COMMON, encoding="utf-8")
    (folder / "rare.md").write_text("Новый ключ gpt-4 公司", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("rare", ["ключ", "gpt-4", "公司"])
def test_the_rarest_words_of_a_long_query_are_kept(kb_dir, rare):
    hits = search(kb_dir, f"{COMMON} {rare}", limit=30)
    assert "summaries/rare.md" in [hit["path"] for hit in hits]
    assert hits[0]["words_left_out"] > 0


@pytest.mark.parametrize(("text", "word"), [("Новый ключ", "ключа"), ("Новий ключ", "ключі")])
def test_a_word_that_is_found_only_in_another_case_is_kept(kb_dir, text, word):
    """It is on a page, so it is not left out as a word that cannot find one (#832)."""
    (kb_dir / "wiki" / "summaries" / "rare.md").write_text(text, encoding="utf-8")
    hits = search(kb_dir, f"{word} {COMMON}", limit=30)
    assert "summaries/rare.md" in [hit["path"] for hit in hits]


def test_the_result_says_that_words_were_left_out(kb_dir):
    # 60 common words, one rare word and one that is on no page: 40 are kept.
    hits = search(kb_dir, f"{COMMON} {COMMON} ключ нигде")
    assert {hit["words_left_out"] for hit in hits} == {22}
    assert "22 other words were left out" in format_hits(hits)


def test_a_query_of_normal_length_is_searched_whole(kb_dir):
    hits = search(kb_dir, " ".join(COMMON.split()[:40]))
    assert {hit["words_left_out"] for hit in hits} == {0}
    assert "left out" not in format_hits(hits)


@pytest.mark.parametrize("separator", [" ", "-"])
def test_a_very_long_query_does_not_take_long(kb_dir, separator):
    words = [f"слово{chr(0x430 + i % 32)}{chr(0x430 + i // 32 % 32)}" for i in range(1000)]
    for number in range(8):
        text = " ".join(words) + " filler" * 5000 + " ключ"
        (kb_dir / "wiki" / "summaries" / f"long{number}.md").write_text(text, encoding="utf-8")
    search(kb_dir, "ключ")  # builds the index
    many = [f"другое{chr(0x430 + i % 32)}{chr(0x430 + i // 32 % 32)}{i}" for i in range(3000)]
    started = time.monotonic()
    assert search(kb_dir, "ключ " + separator.join(words + many))
    assert time.monotonic() - started < 5


def test_very_long_words_do_not_take_long(kb_dir):
    words = [chr(0x430 + number % 32) * (2500 + number) for number in range(39)]
    started = time.monotonic()
    assert search(kb_dir, "ключ " + " ".join(words))
    assert time.monotonic() - started < 5
