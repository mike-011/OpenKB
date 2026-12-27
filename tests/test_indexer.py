"""Tests for openkb.indexer."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pageindex import PageIndexAPIError

from openkb.indexer import (
    IndexResult,
    _index_backend,
    _local_client,
    _normalize_page_content,
    index_long_document,
)


class _FakeBundle:
    gateway = False

    def __init__(self, api_key=None, base_url=None, extra_headers=None, timeout=None):
        self.api_key = api_key
        self.base_url = base_url
        self.extra_headers = extra_headers or {}
        self.timeout = timeout


class TestIndexBackend:
    """The KB's own connection settings reach PageIndex's calls (#201, #219)."""

    def test_key_and_base_url_use_the_names_of_litellm(self):
        backend = _index_backend(_FakeBundle(api_key="sk-kb", base_url="https://gw/v1"))
        assert backend == {"api_key": "sk-kb", "api_base": "https://gw/v1"}

    def test_no_bundle_or_an_empty_one_gives_nothing(self):
        assert _index_backend(None) is None
        assert _index_backend(_FakeBundle()) is None

    def test_only_set_fields_are_passed(self):
        assert _index_backend(_FakeBundle(base_url="https://gw/v1")) == {
            "api_base": "https://gw/v1"
        }

    def test_headers_and_timeout_are_passed(self):
        backend = _index_backend(
            _FakeBundle(extra_headers={"Authorization": "Bearer t"}, timeout=30)
        )
        assert backend == {"extra_headers": {"Authorization": "Bearer t"}, "timeout": 30}

    def test_zero_timeout_is_passed(self):
        assert _index_backend(_FakeBundle(timeout=0)) == {"timeout": 0}


class TestLocalClient:
    def _kwargs(self, config, bundle=None, mode="flash"):
        with patch("openkb.indexer.PageIndexLocalClient") as cls:
            _local_client(config, bundle, "/store", mode)
        return cls.call_args.kwargs

    def test_model_and_store_folder(self):
        assert self._kwargs({"model": "openai/m"}) == {
            "model": "openai/m",
            "storage_path": "/store",
        }

    def test_backend_is_passed_when_there_is_one(self):
        kwargs = self._kwargs({"model": "m"}, _FakeBundle(api_key="sk-kb"))
        assert kwargs["index_backend"] == {"api_key": "sk-kb"}

    def test_concurrency_goes_to_the_fast_mode(self):
        assert self._kwargs({"model": "m", "concurrency": 4})["summary_concurrency"] == 4

    def test_concurrency_is_left_out_in_the_classic_mode(self):
        # PageIndex refuses the setting there (see the contract test).
        assert "summary_concurrency" not in self._kwargs(
            {"model": "m", "concurrency": 4}, mode="standard"
        )

    def test_an_invalid_concurrency_is_left_out(self):
        assert "summary_concurrency" not in self._kwargs({"model": "m", "concurrency": "many"})


class TestNormalizePageContent:
    def test_normalizes_pageindex_dicts(self):
        pages = _normalize_page_content(
            [
                {
                    "page_number": "2",
                    "markdown": "  Page two  ",
                    "images": [{"path": "sources/images/doc/a.png"}],
                },
                {"page_num": 3, "text": "Page three", "images": "bad"},
            ]
        )

        assert pages == [
            {
                "page": 2,
                "content": "Page two",
                "images": [{"path": "sources/images/doc/a.png"}],
            },
            {"page": 3, "content": "Page three", "images": []},
        ]

    def test_normalizes_string_pages(self):
        pages = _normalize_page_content([" page one ", "", "page three"])

        assert pages == [
            {"page": 1, "content": "page one", "images": []},
            {"page": 3, "content": "page three", "images": []},
        ]

    def test_rejects_unusable_shapes(self):
        assert _normalize_page_content({"page": 1}) == []
        assert _normalize_page_content([None, {}, {"content": ""}]) == []


def _fake_client(doc_id: str, sample_tree: dict, name: str = "sample.pdf"):
    """A stand-in for a PageIndex client that has indexed one document."""
    client = MagicMock()
    client.submit_document.return_value = {"doc_id": doc_id}
    client.get_document.return_value = {
        "id": doc_id,
        "name": name,
        "description": sample_tree["doc_description"],
        "status": "completed",
    }
    client.get_tree.return_value = {"doc_id": doc_id, "result": sample_tree["structure"]}
    client.get_page_content.return_value = []
    return client


def _fake_pages():
    return [
        {"page": 1, "content": "Page one text.", "images": []},
        {"page": 2, "content": "Page two text.", "images": []},
    ]


def _pdf(tmp_path):
    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 fake")
    return pdf_path


class TestIndexLongDocumentLocally:
    @pytest.fixture(autouse=True)
    def _no_cloud_key(self, monkeypatch):
        monkeypatch.delenv("PAGEINDEX_API_KEY", raising=False)
        # The fake PDF cannot be opened; these tests take the order for a PDF
        # with a table of contents. TestLocalModes covers the choice itself.
        monkeypatch.setattr("openkb.indexer._local_modes", lambda path: ("flash", "standard"))

    def _index(self, kb_dir, pdf_path, client_cls, pages=None, **kwargs):
        with (
            patch("openkb.indexer.PageIndexLocalClient", client_cls),
            patch(
                "openkb.images.convert_pdf_to_pages",
                return_value=_fake_pages() if pages is None else pages,
            ),
        ):
            return index_long_document(pdf_path, kb_dir, **kwargs)

    def test_returns_index_result(self, kb_dir, sample_tree, tmp_path):
        client = _fake_client("pi-abc", sample_tree)

        result = self._index(kb_dir, _pdf(tmp_path), MagicMock(return_value=client))

        assert isinstance(result, IndexResult)
        assert result.doc_id == "pi-abc"
        assert result.description == sample_tree["doc_description"]
        assert result.tree["structure"] == sample_tree["structure"]
        client.submit_document.assert_called_once_with(str(tmp_path / "sample.pdf"), mode="flash")
        client.get_tree.assert_called_once_with("pi-abc", node_summary=True)

    def test_pages_and_summary_are_written(self, kb_dir, sample_tree, tmp_path):
        import json

        self._index(
            kb_dir, _pdf(tmp_path), MagicMock(return_value=_fake_client("pi-abc", sample_tree))
        )

        pages = json.loads((kb_dir / "wiki" / "sources" / "sample.json").read_text())
        assert [p["content"] for p in pages] == ["Page one text.", "Page two text."]
        summary = (kb_dir / "wiki" / "summaries" / "sample.md").read_text()
        assert "Introduction" in summary

    def test_explicit_doc_name_names_the_pages(self, kb_dir, sample_tree, tmp_path):
        client_cls = MagicMock(return_value=_fake_client("pi-abc", sample_tree))

        self._index(kb_dir, _pdf(tmp_path), client_cls, doc_name="sample-1a2b")

        assert (kb_dir / "wiki" / "sources" / "sample-1a2b.json").exists()
        assert (kb_dir / "wiki" / "summaries" / "sample-1a2b.md").exists()

    def test_nothing_of_pageindex_stays_in_the_knowledge_base(self, kb_dir, sample_tree, tmp_path):
        stores = []

        def make_client(**kwargs):
            store = kwargs["storage_path"]
            assert (kb_dir / ".openkb" / "staging") in Path(store).parents
            stores.append(Path(store))
            (stores[-1] / "manifest.json").write_text("{}")
            return _fake_client("pi-abc", sample_tree)

        self._index(kb_dir, _pdf(tmp_path), make_client)

        assert len(stores) == 1
        assert not stores[0].exists()
        assert list((kb_dir / ".openkb" / "staging").iterdir()) == []
        assert not (kb_dir / ".openkb" / "pageindex.db").exists()

    def test_the_database_of_an_older_version_is_left_alone(self, kb_dir, sample_tree, tmp_path):
        """A knowledge base made with PageIndex 0.3 has ``pageindex.db`` and
        ``files``. A new long document is added without reading or changing them."""
        old_db = kb_dir / ".openkb" / "pageindex.db"
        old_db.write_bytes(b"SQLite format 3\x00old")
        old_copy = kb_dir / ".openkb" / "files" / "default" / "old-doc.pdf"
        old_copy.parent.mkdir(parents=True)
        old_copy.write_bytes(b"%PDF-old")

        result = self._index(
            kb_dir, _pdf(tmp_path), MagicMock(return_value=_fake_client("pi-new", sample_tree))
        )

        assert result.doc_id == "pi-new"
        assert old_db.read_bytes() == b"SQLite format 3\x00old"
        assert old_copy.read_bytes() == b"%PDF-old"
        assert sorted(p.name for p in (kb_dir / ".openkb" / "files" / "default").iterdir()) == [
            "old-doc.pdf"
        ]

    def test_the_store_is_removed_on_an_error_too(self, kb_dir, sample_tree, tmp_path):
        client = _fake_client("pi-abc", sample_tree)
        client.get_tree.side_effect = RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            self._index(kb_dir, _pdf(tmp_path), MagicMock(return_value=client))

        assert list((kb_dir / ".openkb" / "staging").iterdir()) == []

    def test_the_classic_mode_is_tried_when_the_fast_mode_refuses(
        self, kb_dir, sample_tree, tmp_path
    ):
        fast = _fake_client("pi-fast", sample_tree)
        fast.submit_document.side_effect = PageIndexAPIError("Flash found no layout structure")
        classic = _fake_client("pi-classic", sample_tree)
        client_cls = MagicMock(side_effect=[fast, classic])
        (kb_dir / ".openkb" / "config.yaml").write_text("model: m\nconcurrency: 3\n")

        result = self._index(kb_dir, _pdf(tmp_path), client_cls)

        assert result.doc_id == "pi-classic"
        classic.submit_document.assert_called_once_with(
            str(tmp_path / "sample.pdf"), mode="standard"
        )
        assert client_cls.call_args_list[0].kwargs["summary_concurrency"] == 3
        assert "summary_concurrency" not in client_cls.call_args_list[1].kwargs

    def test_both_modes_failing_is_an_error_that_names_the_cause(
        self, kb_dir, sample_tree, tmp_path
    ):
        client = _fake_client("pi-abc", sample_tree)
        client.submit_document.side_effect = PageIndexAPIError("the model said no")

        with pytest.raises(RuntimeError, match="Failed to index sample.pdf.*the model said no"):
            self._index(kb_dir, _pdf(tmp_path), MagicMock(return_value=client))

        assert client.submit_document.call_count == 2
        assert not (kb_dir / "wiki" / "summaries" / "sample.md").exists()

    def test_an_empty_structure_is_an_error(self, kb_dir, sample_tree, tmp_path):
        client = _fake_client("pi-abc", sample_tree)
        client.get_tree.return_value = {"doc_id": "pi-abc", "result": []}

        with pytest.raises(RuntimeError, match="no structure"):
            self._index(kb_dir, _pdf(tmp_path), MagicMock(return_value=client))

    def test_no_page_text_is_an_error(self, kb_dir, sample_tree, tmp_path):
        client_cls = MagicMock(return_value=_fake_client("pi-abc", sample_tree))

        with pytest.raises(RuntimeError, match="No page content"):
            self._index(kb_dir, _pdf(tmp_path), client_cls, pages=[])

    def test_the_settings_of_the_knowledge_base_reach_the_client(
        self, kb_dir, sample_tree, tmp_path
    ):
        (kb_dir / ".openkb" / "config.yaml").write_text("model: openai/kb-model\n")
        client_cls = MagicMock(return_value=_fake_client("pi-abc", sample_tree))

        with patch(
            "openkb.indexer.resolve_credential_bundle",
            return_value=_FakeBundle(api_key="sk-kb", base_url="https://gw/v1"),
        ):
            self._index(kb_dir, _pdf(tmp_path), client_cls)

        kwargs = client_cls.call_args.kwargs
        assert kwargs["model"] == "openai/kb-model"
        backend = dict(kwargs["index_backend"])
        assert callable(backend.pop("logger_fn"))  # frees PDFium, see test_library_lock.py
        assert backend == {"api_key": "sk-kb", "api_base": "https://gw/v1"}


class TestLocalModes:
    """Which mode is tried first (numbers in #590)."""

    def _pdf(self, tmp_path, toc_entries):
        import pymupdf

        pdf = pymupdf.open()
        for number in range(1, 6):
            pdf.new_page().insert_text((72, 72), f"Page {number}")
        pdf.set_toc([[1, f"Chapter {n}", n] for n in range(1, toc_entries + 1)])
        path = tmp_path / "doc.pdf"
        pdf.save(path)
        return path

    def test_a_pdf_with_a_table_of_contents_starts_with_the_fast_mode(self, tmp_path):
        from openkb.indexer import _local_modes

        assert _local_modes(self._pdf(tmp_path, 3)) == ("flash", "standard")

    @pytest.mark.parametrize("entries", [0, 2])
    def test_a_pdf_without_one_starts_with_the_classic_mode(self, tmp_path, entries):
        from openkb.indexer import _local_modes

        assert _local_modes(self._pdf(tmp_path, entries)) == ("standard", "flash")

    def test_an_unreadable_pdf_starts_with_the_classic_mode(self, tmp_path):
        from openkb.indexer import _local_modes

        broken = tmp_path / "broken.pdf"
        broken.write_bytes(b"%PDF-1.4 fake")
        assert _local_modes(broken) == ("standard", "flash")

    def test_the_fast_mode_is_the_fallback_when_the_classic_mode_fails(
        self, kb_dir, sample_tree, tmp_path, monkeypatch
    ):
        monkeypatch.delenv("PAGEINDEX_API_KEY", raising=False)
        classic = _fake_client("pi-classic", sample_tree)
        classic.submit_document.side_effect = PageIndexAPIError("Processing failed")
        fast = _fake_client("pi-fast", sample_tree)
        client_cls = MagicMock(side_effect=[classic, fast])

        with (
            patch("openkb.indexer.PageIndexLocalClient", client_cls),
            patch("openkb.images.convert_pdf_to_pages", return_value=_fake_pages()),
        ):
            result = index_long_document(_pdf(tmp_path), kb_dir)

        assert result.doc_id == "pi-fast"
        classic.submit_document.assert_called_once_with(
            str(tmp_path / "sample.pdf"), mode="standard"
        )
        fast.submit_document.assert_called_once_with(str(tmp_path / "sample.pdf"), mode="flash")


class TestIndexLongDocumentInCloud:
    @pytest.fixture(autouse=True)
    def _cloud_key(self, monkeypatch):
        monkeypatch.setenv("PAGEINDEX_API_KEY", "pi-key")
        monkeypatch.setattr("openkb.indexer._get_pdf_page_count", lambda path: 2)

    def _index(self, kb_dir, pdf_path, client, local_pages=()):
        with (
            patch("openkb.indexer.PageIndexCloudClient", return_value=client) as cls,
            patch("openkb.indexer.PageIndexLocalClient") as local_cls,
            patch("openkb.images.convert_pdf_to_pages", return_value=list(local_pages)),
        ):
            result = index_long_document(pdf_path, kb_dir)
        cls.assert_called_once_with("pi-key")
        local_cls.assert_not_called()
        return result

    def test_cloud_pages_are_used(self, kb_dir, sample_tree, tmp_path):
        import json

        client = _fake_client("pi-cloud", sample_tree)
        client.get_page_content.return_value = [{"page": 1, "text": "Cloud page."}]

        result = self._index(kb_dir, _pdf(tmp_path), client)

        assert result.doc_id == "pi-cloud"
        client.submit_document.assert_called_once_with(str(tmp_path / "sample.pdf"))
        client.wait_document.assert_called_once_with("pi-cloud")
        client.get_page_content.assert_called_once_with("pi-cloud", "1-10000")
        pages = json.loads((kb_dir / "wiki" / "sources" / "sample.json").read_text())
        assert pages == [{"page": 1, "content": "Cloud page.", "images": []}]
        client.delete_document.assert_not_called()

    def test_pages_come_from_the_pdf_when_the_cloud_gives_none(self, kb_dir, sample_tree, tmp_path):
        import json

        client = _fake_client("pi-cloud", sample_tree)
        client.get_page_content.side_effect = PageIndexAPIError("not ready")

        self._index(kb_dir, _pdf(tmp_path), client, local_pages=_fake_pages())

        pages = json.loads((kb_dir / "wiki" / "sources" / "sample.json").read_text())
        assert [p["content"] for p in pages] == ["Page one text.", "Page two text."]

    def test_the_cloud_document_is_deleted_when_reading_it_fails(
        self, kb_dir, sample_tree, tmp_path
    ):
        client = _fake_client("pi-cloud", sample_tree)
        client.get_tree.side_effect = PageIndexAPIError("gone")

        with pytest.raises(PageIndexAPIError):
            self._index(kb_dir, _pdf(tmp_path), client)

        client.delete_document.assert_called_once_with("pi-cloud")


class TestImportCloudDocument:
    def test_writes_artifacts_and_returns_result(self, kb_dir, sample_tree, monkeypatch):
        from openkb.indexer import CloudImportResult, import_cloud_document

        monkeypatch.setenv("PAGEINDEX_API_KEY", "test-key")
        client = _fake_client("cloud-1", sample_tree, name="Cloud Paper.pdf")
        client.get_page_content.return_value = [{"page": 1, "text": "Cloud page one."}]

        with patch("openkb.indexer.PageIndexCloudClient", return_value=client) as cls:
            result = import_cloud_document("cloud-1", kb_dir, "pageindex-cloud:cloud-1")

        cls.assert_called_once_with("test-key")
        assert isinstance(result, CloudImportResult)
        assert result.doc_id == "cloud-1"
        assert result.name == "Cloud Paper.pdf"
        assert result.doc_name == "Cloud-Paper"
        assert (kb_dir / "wiki" / "sources" / "Cloud-Paper.json").exists()
        assert (kb_dir / "wiki" / "summaries" / "Cloud-Paper.md").exists()
        # The document already exists in the cloud: nothing is uploaded.
        client.submit_document.assert_not_called()

    def test_requires_api_key(self, kb_dir, monkeypatch):
        from openkb.indexer import import_cloud_document

        monkeypatch.delenv("PAGEINDEX_API_KEY", raising=False)
        with pytest.raises(RuntimeError, match="PAGEINDEX_API_KEY"):
            import_cloud_document("cloud-1", kb_dir, "pageindex-cloud:cloud-1")

    def test_empty_pages_raise(self, kb_dir, sample_tree, monkeypatch):
        from openkb.indexer import import_cloud_document

        monkeypatch.setenv("PAGEINDEX_API_KEY", "test-key")
        client = _fake_client("cloud-1", sample_tree, name="Cloud Paper.pdf")

        with (
            patch("openkb.indexer.PageIndexCloudClient", return_value=client),
            pytest.raises(RuntimeError, match="No page content"),
        ):
            import_cloud_document("cloud-1", kb_dir, "pageindex-cloud:cloud-1")

        assert not (kb_dir / "wiki" / "sources" / "Cloud-Paper.json").exists()


def test_write_long_doc_artifacts_writes_json_and_summary(kb_dir, sample_tree):
    from openkb.indexer import _write_long_doc_artifacts

    pages = [{"page": 1, "content": "Hello.", "images": []}]
    summary_path = _write_long_doc_artifacts(sample_tree, pages, "my-doc", "doc-1", kb_dir)

    assert summary_path == kb_dir / "wiki" / "summaries" / "my-doc.md"
    assert summary_path.exists()
    json_file = kb_dir / "wiki" / "sources" / "my-doc.json"
    assert json_file.exists()
    assert '"content": "Hello."' in json_file.read_text(encoding="utf-8")
    assert "doc_type: pageindex" in summary_path.read_text(encoding="utf-8")


def test_fetch_cloud_pages_joins_windows(monkeypatch):
    """_fetch_cloud_pages requests fixed windows (never a wider range) and
    concatenates them, preserving real page numbers. The size is made small here;
    ``tests/contract/test_pageindex_page_limit.py`` checks the real one.
    """
    from openkb.indexer import _fetch_cloud_pages

    monkeypatch.setattr("openkb.indexer._CLOUD_PAGE_WINDOW", 1000)

    def fake_get(doc_id, rng):
        start = int(rng.split("-")[0])
        if start == 1:
            return [{"page": p, "content": f"p{p}"} for p in range(1, 1001)]
        if start == 1001:
            return [{"page": p, "content": f"p{p}"} for p in range(1001, 1501)]
        return []

    col = MagicMock()
    col.get_page_content.side_effect = fake_get

    pages = _fetch_cloud_pages(col, "doc", 1500)
    assert len(pages) == 1500
    assert pages[0]["page"] == 1 and pages[-1]["page"] == 1500
    ranges = [c.args[1] for c in col.get_page_content.call_args_list]
    # The document has 1,500 pages, so the second window is the last one.
    assert ranges == ["1-1000", "1001-2000"]
    # Every requested window spans exactly the size of a window.
    for r in ranges:
        a, b = (int(x) for x in r.split("-"))
        assert b - a + 1 == 1000


def test_fetch_cloud_pages_full_window_triggers_next_fetch(monkeypatch):
    """A doc whose pages exactly fill the first window must still fetch the next
    one. Regression: bounding the loop by the tree's max page index dropped the
    straggler page(s) of a doc whose tree under-reported its page count.
    """
    from openkb.indexer import _fetch_cloud_pages

    monkeypatch.setattr("openkb.indexer._CLOUD_PAGE_WINDOW", 1000)

    def fake_get(doc_id, rng):
        start = int(rng.split("-")[0])
        if start == 1:
            return [{"page": p, "content": "x"} for p in range(1, 1001)]  # full window
        if start == 1001:
            return [{"page": 1001, "content": "x"}]  # one straggler past the window
        return []

    col = MagicMock()
    col.get_page_content.side_effect = fake_get

    pages = _fetch_cloud_pages(col, "doc", 1000)
    assert [p["page"] for p in pages] == list(range(1, 1002))  # page 1001 NOT dropped


def test_fetch_cloud_pages_blank_page_does_not_end_the_import(monkeypatch):
    """(#557) 2,500 pages, page 7 blank: everything after page 1,000 was lost."""
    from openkb.indexer import _fetch_cloud_pages

    monkeypatch.setattr("openkb.indexer._CLOUD_PAGE_WINDOW", 1000)

    def fake_get(doc_id, rng):
        start, end = (int(x) for x in rng.split("-"))
        return [
            {"page": p, "content": "" if p == 7 else "x"} for p in range(start, min(end, 2500) + 1)
        ]

    col = MagicMock()
    col.get_page_content.side_effect = fake_get

    pages = _fetch_cloud_pages(col, "doc", 2500)
    assert [p["page"] for p in pages] == [p for p in range(1, 2501) if p != 7]


def test_import_cloud_document_no_indices_avoids_oversized_range(kb_dir, monkeypatch):
    """A cloud tree with no integer page indices must NOT request a 100000-page
    range (the client refuses it); it windows from page 1 instead.
    """
    from openkb.indexer import _CLOUD_PAGE_WINDOW, import_cloud_document

    monkeypatch.setenv("PAGEINDEX_API_KEY", "test-key")
    client = MagicMock()
    client.get_document.return_value = {"id": "c", "name": "NoIdx.pdf", "description": "d"}
    # no start/end_index anywhere
    client.get_tree.return_value = {"result": [{"title": "n", "nodes": []}]}
    client.get_page_content.side_effect = lambda doc_id, rng: (
        [{"page": 1, "text": "x"}] if rng == f"1-{_CLOUD_PAGE_WINDOW}" else []
    )

    with patch("openkb.indexer.PageIndexCloudClient", return_value=client):
        result = import_cloud_document("c", kb_dir, "pageindex-cloud:c")

    assert result.doc_id == "c"
    for call in client.get_page_content.call_args_list:
        a, b = (int(x) for x in call.args[1].split("-"))
        assert b - a + 1 == _CLOUD_PAGE_WINDOW


class TestWriteLongDocArtifactsAtomicWrites:
    """Golden principle: all wiki writes go through ``locks.py``/
    ``mutation.py``'s atomic helpers (#209) — ``Path.write_text`` can leave a
    torn file behind if the process dies mid-write."""

    def test_artifacts_are_written_through_the_atomic_writer(
        self, kb_dir, sample_tree, monkeypatch
    ):
        import openkb.indexer as indexer_mod
        from openkb.indexer import _write_long_doc_artifacts
        from openkb.locks import atomic_write_text as real_atomic_write_text

        written: list = []

        def spy(path, content, *, encoding="utf-8"):
            written.append(path)
            real_atomic_write_text(path, content, encoding=encoding)

        # raising=False: against the unpatched tree the module has no such
        # name — the assertion below must fail (red), not the patch itself.
        monkeypatch.setattr(indexer_mod, "atomic_write_text", spy, raising=False)

        pages = [{"page": 1, "content": "Hello.", "images": []}]
        summary_path = _write_long_doc_artifacts(sample_tree, pages, "my-doc", "doc-1", kb_dir)

        assert written == [
            kb_dir / "wiki" / "sources" / "my-doc.json",
            kb_dir / "wiki" / "summaries" / "my-doc.md",
        ]
        json_file = kb_dir / "wiki" / "sources" / "my-doc.json"
        assert '"content": "Hello."' in json_file.read_text(encoding="utf-8")
        assert summary_path.read_text(encoding="utf-8").startswith("---")
