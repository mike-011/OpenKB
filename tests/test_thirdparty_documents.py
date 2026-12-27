"""Third-party test documents: each is credited, and OpenKB can read it (#466)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pymupdf
import pytest
import yaml

from openkb.converter import convert_document

ROOT = Path(__file__).resolve().parent.parent / "benchmarks" / "thirdparty"
DATA = yaml.safe_load((ROOT / "documents.yaml").read_text(encoding="utf-8"))
SOURCES, DOCUMENTS = DATA["sources"], DATA["documents"]
NOT_DOCUMENTS = {"README.md", "documents.yaml", "rag-multi-corpus/LICENSE"}
MAX_TOTAL_BYTES = 3_000_000


def test_every_file_is_listed_once_and_exists():
    on_disk = {p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*") if p.is_file()}
    assert sorted(d["file"] for d in DOCUMENTS) == sorted(on_disk - NOT_DOCUMENTS)


def test_every_source_is_credited():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert {d["source"] for d in DOCUMENTS} == set(SOURCES)
    for name, source in SOURCES.items():
        assert all(source[k] for k in ("title", "authors", "url", "revision", "licence")), name
        assert source["url"] in readme, name


def test_every_language_has_at_least_two_documents():
    counts = Counter(d["language"] for d in DOCUMENTS)
    assert len(counts) == 24
    assert min(counts.values()) >= 2


def test_the_set_stays_small():
    assert sum(p.stat().st_size for p in ROOT.rglob("*") if p.is_file()) < MAX_TOTAL_BYTES


@pytest.mark.parametrize("document", DOCUMENTS, ids=lambda d: d["file"])
def test_openkb_reads_the_document_and_finds_the_answers(document, kb_dir):
    path = ROOT / document["file"]
    result = convert_document(path, kb_dir)
    text = "" if result.is_long_doc else Path(result.source_path).read_text(encoding="utf-8")
    assert document["questions"]
    for question in document["questions"]:
        if "options" in question:
            assert question["answer"] in question["options"]
            with pymupdf.open(path) as pdf:
                assert 1 <= question["page"] <= len(pdf)
        else:
            assert question["expect"]
            for fact in question["expect"]:
                assert fact in text


def test_one_document_takes_the_long_document_path(kb_dir):
    long = [
        d["file"]
        for d in DOCUMENTS
        if d["file"].endswith(".pdf") and convert_document(ROOT / d["file"], kb_dir).is_long_doc
    ]
    assert len(long) == 1
