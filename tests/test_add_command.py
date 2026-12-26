"""Tests for the `add` CLI command (Task 10)."""

from __future__ import annotations

import json
import logging
import os
import stat
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from openkb.cli import SUPPORTED_EXTENSIONS, _find_kb_dir, cli


class TestSupportedExtensions:
    def test_pdf_supported(self):
        assert ".pdf" in SUPPORTED_EXTENSIONS

    def test_md_supported(self):
        assert ".md" in SUPPORTED_EXTENSIONS

    def test_docx_supported(self):
        assert ".docx" in SUPPORTED_EXTENSIONS

    def test_txt_supported(self):
        assert ".txt" in SUPPORTED_EXTENSIONS

    def test_unknown_not_supported(self):
        assert ".xyz" not in SUPPORTED_EXTENSIONS


class TestFindKbDir:
    def test_finds_openkb_dir(self, tmp_path, monkeypatch):
        (tmp_path / ".openkb").mkdir()
        (tmp_path / ".openkb" / "config.yaml").touch()
        monkeypatch.chdir(tmp_path)
        result = _find_kb_dir()
        assert result is not None

    def test_returns_none_if_no_openkb(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        with patch("openkb.cli.load_global_config", return_value={}):
            result = _find_kb_dir()
            assert result is None


class TestAddCommand:
    def _setup_kb(self, tmp_path):
        """Create a minimal KB structure."""
        (tmp_path / "raw").mkdir()
        (tmp_path / "wiki" / "sources" / "images").mkdir(parents=True)
        (tmp_path / "wiki" / "summaries").mkdir(parents=True)
        (tmp_path / "wiki" / "concepts").mkdir(parents=True)
        (tmp_path / "wiki" / "reports").mkdir(parents=True)
        openkb_dir = tmp_path / ".openkb"
        openkb_dir.mkdir()
        (openkb_dir / "config.yaml").write_text("model: gpt-4o-mini\n")
        (openkb_dir / "hashes.json").write_text(json.dumps({}))
        return tmp_path

    def test_add_missing_init(self, tmp_path):
        runner = CliRunner()
        with (
            runner.isolated_filesystem(temp_dir=tmp_path),
            patch("openkb.cli._find_kb_dir", return_value=None),
        ):
            result = runner.invoke(cli, ["add", "somefile.pdf"])
            assert "No knowledge base found" in result.output

    def test_add_single_file_calls_helper(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)
        doc = tmp_path / "test.md"
        doc.write_text("# Hello")

        runner = CliRunner()
        with (
            patch("openkb.cli.add_single_file") as mock_add,
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            runner.invoke(cli, ["add", str(doc)])
            mock_add.assert_called_once_with(doc, kb_dir)

    def test_add_single_file_compile_failure_rolls_back_converted_artifacts(self, tmp_path):
        from openkb.cli import add_single_file
        from openkb.state import HashRegistry

        kb_dir = self._setup_kb(tmp_path)
        doc = tmp_path / "notes.md"
        doc.write_text("# Notes\n\nBody", encoding="utf-8")

        with (
            patch("openkb.agent.compiler.compile_short_doc", side_effect=RuntimeError("boom")),
            patch("openkb.cli.time.sleep"),
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = add_single_file(doc, kb_dir)

        assert outcome == "failed"
        assert not (kb_dir / "raw" / "notes.md").exists()
        assert not (kb_dir / "wiki" / "sources" / "notes.md").exists()
        assert HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries() == {}

    def test_add_forwards_concurrency_from_config(self, tmp_path):
        from unittest.mock import AsyncMock

        from openkb.cli import add_single_file

        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\nconcurrency: 3\n", encoding="utf-8"
        )
        doc = tmp_path / "notes.md"
        doc.write_text("# Notes\n\nBody", encoding="utf-8")

        with (
            patch(
                "openkb.agent.compiler.compile_short_doc", new_callable=AsyncMock
            ) as mock_compile,
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = add_single_file(doc, kb_dir)

        assert outcome == "added"
        assert mock_compile.call_args.kwargs["max_concurrency"] == 3

    def test_add_single_file_uses_add_mutation_coordinator(self, tmp_path):
        from openkb.cli import add_single_file
        from openkb.converter import ConvertResult

        kb_dir = self._setup_kb(tmp_path)
        doc = tmp_path / "coordinated.md"
        doc.write_text("# Coordinated\n", encoding="utf-8")
        staging_root = kb_dir / ".openkb" / "staging" / "fake"
        source_path = staging_root / "wiki" / "sources" / "coordinated.md"
        raw_path = staging_root / "raw" / "coordinated.md"
        result = ConvertResult(
            raw_path=raw_path,
            source_path=source_path,
            file_hash="abc123",
            doc_name="coordinated",
        )

        with (
            patch("openkb.cli.convert_document", return_value=result),
            patch("openkb.cli.publish_staged_tree"),
            patch("openkb.cli.asyncio.run"),
            patch("openkb.cli._setup_llm_key"),
            patch("openkb.add_coordinator.run_add_mutation", return_value=True) as mock_run,
        ):
            assert add_single_file(doc, kb_dir) == "added"

        plan = mock_run.call_args.args[1]
        assert plan.operation == "add"
        assert plan.details["doc_name"] == "coordinated"
        assert kb_dir / ".openkb" / "hashes.json" in plan.touched_paths

    def _long_doc_conv(self, kb_dir, name, file_hash):
        from openkb.converter import ConvertResult

        return ConvertResult(
            raw_path=kb_dir / "raw" / f"{name}.pdf",
            source_path=None,
            is_long_doc=True,
            file_hash=file_hash,
            doc_name=name,
        )

    def test_long_doc_rollback_removes_only_the_new_blob(self, tmp_path):
        """A failed long-doc add must roll back the blob IT created under
        .openkb/files, while a pre-existing blob (another document) survives —
        the targeted track_new must not touch blobs this add didn't create."""
        from openkb.cli import add_single_file
        from openkb.indexer import IndexResult

        kb_dir = self._setup_kb(tmp_path)
        files = kb_dir / ".openkb" / "files" / "default"
        files.mkdir(parents=True)
        other = files / "other-doc.pdf"
        other.write_bytes(b"another-doc-keep-me")

        new_id = "11111111-1111-1111-1111-111111111111"

        def fake_index(raw_path, kb_dir_arg, doc_name=None):
            (files / f"{new_id}.pdf").write_bytes(b"new-blob")
            (files / new_id / "images").mkdir(parents=True)
            (files / new_id / "images" / "p1.png").write_bytes(b"img")
            return IndexResult(doc_id=new_id, description="", tree={"structure": []})

        doc = tmp_path / "paper.pdf"
        doc.write_bytes(b"%PDF-1.4 fake")
        conv = self._long_doc_conv(kb_dir, "paper", "cafebabe00" * 8)

        with (
            patch("openkb.cli.convert_document", return_value=conv),
            patch("openkb.indexer.index_long_document", side_effect=fake_index),
            patch("openkb.agent.compiler.compile_long_doc", side_effect=RuntimeError("boom")),
            patch("openkb.cli.time.sleep"),
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = add_single_file(doc, kb_dir)

        assert outcome == "failed"
        assert not (files / f"{new_id}.pdf").exists()  # new blob rolled back
        assert not (files / new_id).exists()  # new images subtree rolled back
        assert other.read_bytes() == b"another-doc-keep-me"  # pre-existing survives

    def test_long_doc_dedup_hit_does_not_delete_existing_blob(self, tmp_path):
        """PageIndex content-dedup can return an EXISTING doc_id and write no new
        blob (diverged hashes.json/pageindex.db). A failed add must NOT delete
        that pre-existing blob on rollback (regression: track_new globbing the
        doc_id would otherwise register and delete it)."""
        from openkb.cli import add_single_file
        from openkb.indexer import IndexResult

        kb_dir = self._setup_kb(tmp_path)
        files = kb_dir / ".openkb" / "files" / "default"
        files.mkdir(parents=True)
        existing_id = "22222222-2222-2222-2222-222222222222"
        existing_blob = files / f"{existing_id}.pdf"
        existing_blob.write_bytes(b"pre-existing-do-not-delete")

        def fake_index_dedup(raw_path, kb_dir_arg, doc_name=None):
            # Dedup hit: return the existing doc_id, create NO new blob.
            return IndexResult(doc_id=existing_id, description="", tree={"structure": []})

        doc = tmp_path / "dup.pdf"
        doc.write_bytes(b"%PDF-1.4 dup")
        conv = self._long_doc_conv(kb_dir, "dup", "feedface00" * 8)

        with (
            patch("openkb.cli.convert_document", return_value=conv),
            patch("openkb.indexer.index_long_document", side_effect=fake_index_dedup),
            patch("openkb.agent.compiler.compile_long_doc", side_effect=RuntimeError("boom")),
            patch("openkb.cli.time.sleep"),
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = add_single_file(doc, kb_dir)

        assert outcome == "failed"
        assert existing_blob.read_bytes() == b"pre-existing-do-not-delete"

    def test_add_directory_calls_helper_for_each_file(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        (docs_dir / "a.md").write_text("# A")
        (docs_dir / "b.txt").write_text("B content")
        (docs_dir / "ignore.xyz").write_text("skip me")

        runner = CliRunner()
        with (
            patch("openkb.cli.add_single_file") as mock_add,
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            runner.invoke(cli, ["add", str(docs_dir)])
            # Should be called for .md and .txt but not .xyz
            assert mock_add.call_count == 2
            called_names = {call.args[0].name for call in mock_add.call_args_list}
            assert "a.md" in called_names
            assert "b.txt" in called_names
            assert "ignore.xyz" not in called_names

    def test_add_directory_stops_after_dirty_rollback(self, tmp_path):
        import pytest

        from openkb.add_coordinator import DirtyRollbackError

        kb_dir = self._setup_kb(tmp_path)
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        (docs_dir / "a.md").write_text("# A")
        (docs_dir / "b.md").write_text("# B")
        dirty_error = DirtyRollbackError(
            "add",
            kb_dir / ".openkb" / "journal" / "retained.json",
        )

        runner = CliRunner()
        with (
            patch("openkb.cli.add_single_file", side_effect=dirty_error) as mock_add,
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            with pytest.raises(DirtyRollbackError) as exc_info:
                runner.invoke(cli, ["add", str(docs_dir)], catch_exceptions=False)

        assert exc_info.value is dirty_error
        mock_add.assert_called_once()
        assert mock_add.call_args.args[0].name == "a.md"

    def test_add_directory_outside_raw_keeps_files_and_dirs(self, tmp_path):
        """#192: auto_delete_added_files is raw/ inbox hygiene ONLY.

        Files outside kb_dir/raw are user originals and must never be
        deleted, and empty directories outside raw/ (hidden ones included,
        e.g. .git internals) must never be pruned. The previous expectations
        here encoded exactly the destructive behavior #192 fixes.
        """
        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\nauto_delete_added_files: true\n", encoding="utf-8"
        )
        docs_dir = tmp_path / "docs"
        sub_dir = docs_dir / "sub"
        sub_dir.mkdir(parents=True)
        hidden_dir = docs_dir / ".git" / "branches"
        hidden_dir.mkdir(parents=True)
        doc = sub_dir / "a.md"
        doc.write_text("# A")

        runner = CliRunner()
        with (
            patch("openkb.cli.add_single_file", return_value="added"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = runner.invoke(cli, ["add", str(docs_dir)])
        assert doc.exists(), "originals outside raw/ must never be auto-deleted (#192)"
        assert sub_dir.exists(), "dirs outside raw/ must never be pruned (#192)"
        assert hidden_dir.exists(), "hidden dirs must never be pruned (#192)"
        assert "Deleted: 0" in result.output
        assert "Empty dirs cleaned" not in result.output

    def test_add_skipped_file_outside_raw_is_kept(self, tmp_path):
        """#192: auto-delete must never fire on "skipped" (dedup) — a skipped
        file may be the user's only copy."""
        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\nauto_delete_added_files: true\n", encoding="utf-8"
        )
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        doc = docs_dir / "a.md"
        doc.write_text("# A")

        runner = CliRunner()
        with (
            patch("openkb.cli.add_single_file", return_value="skipped"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            runner.invoke(cli, ["add", str(docs_dir)])
        assert doc.exists(), "never auto-delete on skipped (#192)"

    def test_add_skipped_file_in_raw_is_kept(self, tmp_path):
        """#192: never delete on "skipped" inside raw/ either — that is how
        `openkb add` used to delete the KB's own canonical raw/ copies."""
        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\nauto_delete_added_files: true\n", encoding="utf-8"
        )
        sub_dir = kb_dir / "raw" / "sub"
        sub_dir.mkdir()
        doc = sub_dir / "a.md"
        doc.write_text("# A")

        runner = CliRunner()
        with (
            patch("openkb.cli.add_single_file", return_value="skipped"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = runner.invoke(cli, ["add"])
        assert doc.exists(), "never auto-delete on skipped (#192)"
        assert "Deleted: 0" in result.output

    def test_add_no_arg_keeps_registered_raw_artifact(self, tmp_path):
        """#192: a raw/ file that IS the registered raw artifact must survive
        auto_delete_added_files — otherwise the registry's raw_path dangles.

        End-to-end (real convert + registry write, compiler mocked): a fresh
        top-level raw/ drop publishes in place, so the ingested file and the
        registered raw_path are the same file.
        """
        from unittest.mock import AsyncMock

        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\nauto_delete_added_files: true\n", encoding="utf-8"
        )
        doc = kb_dir / "raw" / "notes.md"
        doc.write_text("# Notes\n\nBody")

        runner = CliRunner()
        with (
            patch("openkb.agent.compiler.compile_short_doc", new_callable=AsyncMock),
            patch("openkb.cli._setup_llm_key"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = runner.invoke(cli, ["add"])
        assert "Added: 1" in result.output
        hashes = json.loads((kb_dir / ".openkb" / "hashes.json").read_text(encoding="utf-8"))
        raw_paths = [m.get("raw_path") for m in hashes.values() if m.get("raw_path")]
        assert raw_paths == ["raw/notes.md"]
        assert doc.exists(), "the registered raw artifact must not be deleted (#192)"
        for raw_path in raw_paths:
            assert (kb_dir / raw_path).exists(), "registry raw_path must not dangle (#192)"

    def test_add_string_false_does_not_enable_delete(self, tmp_path):
        """#192: the flag is validated as a bool — the YAML string 'false' is
        truthy in Python and must not enable deletion."""
        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\nauto_delete_added_files: 'false'\n", encoding="utf-8"
        )
        sub_dir = kb_dir / "raw" / "sub"
        sub_dir.mkdir()
        doc = sub_dir / "a.md"
        doc.write_text("# A")

        runner = CliRunner()
        with (
            patch("openkb.cli.add_single_file", return_value="added"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = runner.invoke(cli, ["add"])
        assert doc.exists(), "a non-bool flag must never enable deletion (#192)"
        assert "Deleted: 0" in result.output

    def test_add_kb_dir_excludes_wiki_and_openkb(self, tmp_path):
        """#192: `add <kb_dir>` must never ingest or delete the KB's own
        wiki/ and .openkb/ trees."""
        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\nauto_delete_added_files: true\n", encoding="utf-8"
        )
        page = kb_dir / "wiki" / "sources" / "page.md"
        page.write_text("# Page")
        internal = kb_dir / ".openkb" / "extra.md"
        internal.write_text("# Internal")
        raw_doc = kb_dir / "raw" / "keep.md"
        raw_doc.write_text("# Keep")

        runner = CliRunner()
        with (
            patch("openkb.cli.add_single_file", return_value="added") as mock_add,
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            runner.invoke(cli, ["add", str(kb_dir)])

        called = [c.args[0] for c in mock_add.call_args_list]
        assert called == [raw_doc], "wiki/ and .openkb/ must never be ingested (#192)"
        assert page.exists(), "wiki/ pages must never be auto-deleted (#192)"
        assert internal.exists(), ".openkb/ files must never be auto-deleted (#192)"

    def test_add_cleanup_spares_hidden_dirs_under_raw(self, tmp_path):
        """#192: empty-dir cleanup runs under raw/ only and never prunes
        hidden directories."""
        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\nauto_delete_added_files: true\n", encoding="utf-8"
        )
        hidden = kb_dir / "raw" / ".hidden"
        hidden.mkdir()
        plain = kb_dir / "raw" / "plain"
        plain.mkdir()
        sub_dir = kb_dir / "raw" / "sub"
        sub_dir.mkdir()
        doc = sub_dir / "a.md"
        doc.write_text("# A")

        runner = CliRunner()
        with (
            patch("openkb.cli.add_single_file", return_value="added"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = runner.invoke(cli, ["add"])
        assert hidden.exists(), "hidden dirs must never be pruned (#192)"
        assert not plain.exists()
        assert not sub_dir.exists()
        assert "Empty dirs cleaned: 2" in result.output

    @pytest.mark.parametrize("name", ["missing.md", "notes.xyz"])
    def test_add_a_path_that_cannot_be_added_exits_nonzero(self, tmp_path, name):
        """#208: scripts must see that the file they named was not added."""
        kb_dir = tmp_path / "kb"
        (kb_dir / ".openkb").mkdir(parents=True)
        (kb_dir / ".openkb" / "config.yaml").write_text("model: openai/x\n")
        if name.endswith(".xyz"):
            (tmp_path / name).write_text("x")
        with patch("openkb.cli.add_single_file") as add_single:
            result = CliRunner().invoke(cli, ["--kb-dir", str(kb_dir), "add", str(tmp_path / name)])
        assert result.exit_code == 1, result.output
        add_single.assert_not_called()

    def test_add_unsupported_extension(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)
        doc = tmp_path / "file.xyz"
        doc.write_text("content")

        runner = CliRunner()
        with patch("openkb.cli._find_kb_dir", return_value=kb_dir):
            result = runner.invoke(cli, ["add", str(doc)])
            assert "Unsupported file type" in result.output

    def test_add_nonexistent_path(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)

        runner = CliRunner()
        with patch("openkb.cli._find_kb_dir", return_value=kb_dir):
            result = runner.invoke(cli, ["add", str(tmp_path / "nonexistent.pdf")])
            assert "does not exist" in result.output

    def test_add_skipped_file(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)
        doc = tmp_path / "test.md"
        doc.write_text("# Hello")

        from openkb.converter import ConvertResult

        mock_result = ConvertResult(skipped=True)

        runner = CliRunner()
        with (
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
            patch("openkb.cli.convert_document", return_value=mock_result),
            patch("openkb.cli.asyncio.run") as mock_arun,
        ):
            result = runner.invoke(cli, ["add", str(doc)])
            assert "SKIP" in result.output
            mock_arun.assert_not_called()

    def test_add_short_doc_runs_compiler(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)
        doc = tmp_path / "test.md"
        doc.write_text("# Hello")

        source_path = kb_dir / "wiki" / "sources" / "test.md"
        source_path.write_text("# Hello converted")

        from openkb.converter import ConvertResult

        mock_result = ConvertResult(
            raw_path=kb_dir / "raw" / "test.md",
            source_path=source_path,
            is_long_doc=False,
            file_hash="deadbeef00" * 8,
            doc_name="test",
        )

        # An edited doc arrives with a new content hash; the stale entry
        # for the same doc_name must be replaced, leaving exactly ONE entry.
        from openkb.state import HashRegistry

        HashRegistry(kb_dir / ".openkb" / "hashes.json").add(
            "stale-old-hash", {"name": "test.md", "doc_name": "test", "type": "md"}
        )

        compile_calls = []

        async def compile_noop(*args, **kwargs):
            compile_calls.append((args, kwargs))

        runner = CliRunner()
        with (
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
            patch("openkb.cli.convert_document", return_value=mock_result),
            patch("openkb.agent.compiler.compile_short_doc", new=compile_noop),
        ):
            result = runner.invoke(cli, ["add", str(doc)])
            assert len(compile_calls) == 1
            assert "OK" in result.output

        import json as json_mod

        hashes = json_mod.loads((kb_dir / ".openkb" / "hashes.json").read_text(encoding="utf-8"))
        meta = hashes[mock_result.file_hash]
        assert meta["doc_name"] == "test"
        assert meta["raw_path"] == "raw/test.md"
        assert meta["source_path"] == "wiki/sources/test.md"
        assert "path" in meta
        assert "stale-old-hash" not in hashes

    def test_add_short_doc_partial_compile_registers_partial_state_and_keeps_file(self, tmp_path):
        """(#224) When compile_short_doc reports an incomplete compile (some
        planned concept/entity update was still missing after its own retry
        sweep), the CLI must register the hash with the ``partial`` state and
        keep the raw file — so list/remove/recompile see the document and a
        targeted retry can converge it.

        Re-contracts the pre-#224 test
        ``test_add_short_doc_partial_compile_skips_hash_and_keeps_file``, which
        asserted the opposite registry contract (hash left UNREGISTERED). The
        raw-file half of the old contract is kept unchanged."""
        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\nauto_delete_added_files: true\n"
        )
        doc = tmp_path / "test.md"
        doc.write_text("# Hello")

        source_path = kb_dir / "wiki" / "sources" / "test.md"
        source_path.write_text("# Hello converted")

        from openkb.converter import ConvertResult

        mock_result = ConvertResult(
            raw_path=kb_dir / "raw" / "test.md",
            source_path=source_path,
            is_long_doc=False,
            file_hash="deadbeef00" * 8,
            doc_name="test",
        )

        async def compile_partial(*args, **kwargs):
            return False  # simulates an unrecovered concept/entity failure

        runner = CliRunner()
        with (
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
            patch("openkb.cli.convert_document", return_value=mock_result),
            patch("openkb.agent.compiler.compile_short_doc", new=compile_partial),
        ):
            result = runner.invoke(cli, ["add", str(doc)])

        assert "WARN" in result.output
        assert doc.exists(), "raw file must be kept (not auto-deleted) on a partial compile"

        import json as json_mod

        hashes = json_mod.loads((kb_dir / ".openkb" / "hashes.json").read_text(encoding="utf-8"))
        meta = hashes.get(mock_result.file_hash)
        assert meta is not None, (
            "a partial compile registers the hash carrying the partial state "
            "(#224) so list/remove/recompile and a targeted retry work"
        )
        assert meta["status"] == "partial"
        assert meta["missing_concepts"] == []
        assert meta["missing_entities"] == []

    def test_add_short_doc_partial_compile_records_missing_slugs(self, tmp_path):
        """(#224) The registry entry records which planned updates are still
        missing — the review's prescribed 'partial marker and the missing
        slugs' — so a targeted retry knows what it still owes."""
        kb_dir = self._setup_kb(tmp_path)
        doc = tmp_path / "test.md"
        doc.write_text("# Hello")

        source_path = kb_dir / "wiki" / "sources" / "test.md"
        source_path.write_text("# Hello converted")

        from openkb.converter import ConvertResult

        mock_result = ConvertResult(
            raw_path=kb_dir / "raw" / "test.md",
            source_path=source_path,
            is_long_doc=False,
            file_hash="deadbeef00" * 8,
            doc_name="test",
        )

        async def compile_partial(*args, **kwargs):
            from openkb.agent.compiler import CompileOutcome

            return CompileOutcome(False, ["alpha"], ["ada"])

        runner = CliRunner()
        with (
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
            patch("openkb.cli.convert_document", return_value=mock_result),
            patch("openkb.agent.compiler.compile_short_doc", new=compile_partial),
        ):
            result = runner.invoke(cli, ["add", str(doc)])

        assert result.exit_code == 1, result.output  # partial is a failed exit (#278)
        import json as json_mod

        hashes = json_mod.loads((kb_dir / ".openkb" / "hashes.json").read_text(encoding="utf-8"))
        meta = hashes[mock_result.file_hash]
        assert meta["status"] == "partial"
        assert meta["missing_concepts"] == ["alpha"]
        assert meta["missing_entities"] == ["ada"]

    def test_add_full_compile_registers_without_partial_marker(self, tmp_path):
        """(#224) A complete compile registers with no partial-state fields —
        only the partial state carries the marker."""
        kb_dir = self._setup_kb(tmp_path)
        doc = tmp_path / "test.md"
        doc.write_text("# Hello")

        source_path = kb_dir / "wiki" / "sources" / "test.md"
        source_path.write_text("# Hello converted")

        from openkb.converter import ConvertResult

        mock_result = ConvertResult(
            raw_path=kb_dir / "raw" / "test.md",
            source_path=source_path,
            is_long_doc=False,
            file_hash="deadbeef00" * 8,
            doc_name="test",
        )

        async def compile_ok(*args, **kwargs):
            return True

        runner = CliRunner()
        with (
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
            patch("openkb.cli.convert_document", return_value=mock_result),
            patch("openkb.agent.compiler.compile_short_doc", new=compile_ok),
        ):
            result = runner.invoke(cli, ["add", str(doc)])

        assert result.exit_code == 0, result.output
        import json as json_mod

        hashes = json_mod.loads((kb_dir / ".openkb" / "hashes.json").read_text(encoding="utf-8"))
        meta = hashes[mock_result.file_hash]
        assert "status" not in meta
        assert "missing_concepts" not in meta
        assert "missing_entities" not in meta

    def test_readd_of_partial_doc_runs_targeted_retry(self, tmp_path):
        """(#224) Re-adding a file whose registered entry is ``partial`` runs a
        targeted retry — the compile step only, no re-conversion or re-index —
        and clears the marker when the compile completes."""
        kb_dir = self._setup_kb(tmp_path)
        doc = tmp_path / "test.md"
        doc.write_text("# Hello")
        (kb_dir / "wiki" / "sources" / "test.md").write_text("# Hello converted")

        from openkb.state import HashRegistry

        HashRegistry(kb_dir / ".openkb" / "hashes.json").add(
            "deadbeef00" * 8,
            {
                "name": "test.md",
                "doc_name": "test",
                "type": "md",
                "path": "raw/test.md",
                "raw_path": "raw/test.md",
                "source_path": "wiki/sources/test.md",
                "status": "partial",
                "missing_concepts": ["alpha"],
                "missing_entities": [],
            },
        )

        from openkb.converter import ConvertResult

        mock_result = ConvertResult(skipped=True, file_hash="deadbeef00" * 8, doc_name="test")

        compile_calls = []

        async def compile_ok(*args, **kwargs):
            compile_calls.append((args, kwargs))
            return True

        runner = CliRunner()
        with (
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
            patch("openkb.cli.convert_document", return_value=mock_result),
            patch("openkb.agent.compiler.compile_short_doc", new=compile_ok),
        ):
            result = runner.invoke(cli, ["add", str(doc)])

        assert result.exit_code == 0, result.output
        assert "registered as partial" in result.output
        assert "the partial marker is cleared" in result.output
        assert len(compile_calls) == 1, "the targeted retry re-runs the compile only"

        from openkb.state import HashRegistry as FreshRegistry

        meta = FreshRegistry(kb_dir / ".openkb" / "hashes.json").get("deadbeef00" * 8)
        assert meta is not None, "the entry survives (it is a registered state)"
        assert "status" not in meta
        assert "missing_concepts" not in meta

    def test_readd_of_partial_doc_keeps_marker_when_retry_stays_partial(self, tmp_path):
        """(#224) A retry that is still incomplete keeps the marker and
        refreshes the missing slugs to the current failure set."""
        kb_dir = self._setup_kb(tmp_path)
        doc = tmp_path / "test.md"
        doc.write_text("# Hello")
        (kb_dir / "wiki" / "sources" / "test.md").write_text("# Hello converted")

        from openkb.state import HashRegistry

        HashRegistry(kb_dir / ".openkb" / "hashes.json").add(
            "deadbeef00" * 8,
            {
                "name": "test.md",
                "doc_name": "test",
                "type": "md",
                "path": "raw/test.md",
                "source_path": "wiki/sources/test.md",
                "status": "partial",
                "missing_concepts": ["old"],
                "missing_entities": [],
            },
        )

        from openkb.converter import ConvertResult

        mock_result = ConvertResult(skipped=True, file_hash="deadbeef00" * 8, doc_name="test")

        async def compile_partial(*args, **kwargs):
            from openkb.agent.compiler import CompileOutcome

            return CompileOutcome(False, ["beta"], [])

        runner = CliRunner()
        with (
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
            patch("openkb.cli.convert_document", return_value=mock_result),
            patch("openkb.agent.compiler.compile_short_doc", new=compile_partial),
        ):
            result = runner.invoke(cli, ["add", str(doc)])

        assert result.exit_code == 1, result.output  # partial is a failed exit (#278)
        assert "still has concept/entity updates missing" in result.output

        from openkb.state import HashRegistry as FreshRegistry

        meta = FreshRegistry(kb_dir / ".openkb" / "hashes.json").get("deadbeef00" * 8)
        assert meta is not None
        assert meta["status"] == "partial"
        assert meta["missing_concepts"] == ["beta"]

    def test_add_oldest_legacy_entry_converges_to_single_entry(self, tmp_path):
        """Editing a pre-doc_name-era document must not fork the registry.

        convert_document backfills doc_name/path onto the legacy entry on
        disk; the cli's registry instance must see that backfill (i.e. be
        constructed after convert), otherwise its full-file rewrite clobbers
        the backfill and leaves two entries for one document.
        """
        import json as json_mod

        from openkb.state import HashRegistry

        kb_dir = self._setup_kb(tmp_path)
        # oldest-generation entry: name only, no doc_name, no path
        HashRegistry(kb_dir / ".openkb" / "hashes.json").add(
            "old-hash", {"name": "notes.md", "type": "md"}
        )
        doc = tmp_path / "notes.md"
        doc.write_text("# Notes, edited")  # new content hash != "old-hash"

        # Compilation mocked out, but convert_document REAL so
        # the legacy backfill actually happens on disk mid-pipeline.
        def close_coro(coro):
            if hasattr(coro, "close"):
                coro.close()

        runner = CliRunner()
        with (
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
            patch("openkb.cli.asyncio.run", side_effect=close_coro),
        ):
            result = runner.invoke(cli, ["add", str(doc)])
            assert "OK" in result.output

        hashes = json_mod.loads((kb_dir / ".openkb" / "hashes.json").read_text(encoding="utf-8"))
        assert "old-hash" not in hashes  # stale entry replaced…
        new_entries = [m for m in hashes.values() if m.get("doc_name") == "notes"]
        assert len(new_entries) == 1  # …exactly one entry survives
        assert new_entries[0]["path"]  # with path identity persisted

    def test_add_from_pageindex_cloud_dispatches(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)
        runner = CliRunner()
        with (
            patch("openkb.cli.import_from_pageindex_cloud", return_value="added") as mock_imp,
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = runner.invoke(cli, ["add", "--from-pageindex-cloud", "doc-123"])
            mock_imp.assert_called_once_with("doc-123", kb_dir)
            assert result.exit_code == 0  # success → exit 0

    def test_add_cloud_failure_exits_nonzero(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)
        runner = CliRunner()
        with (
            patch("openkb.cli.import_from_pageindex_cloud", return_value="failed"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = runner.invoke(cli, ["add", "--from-pageindex-cloud", "doc-x"])
            assert result.exit_code == 1  # failed import must not exit 0

    def test_add_rejects_path_and_cloud_together(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)
        doc = tmp_path / "test.md"
        doc.write_text("# Hi")
        runner = CliRunner()
        with (
            patch("openkb.cli.import_from_pageindex_cloud") as mock_imp,
            patch("openkb.cli.add_single_file") as mock_add,
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = runner.invoke(cli, ["add", str(doc), "--from-pageindex-cloud", "doc-1"])
            assert "not both" in result.output
            mock_imp.assert_not_called()
            mock_add.assert_not_called()

    def test_add_no_path_processes_raw_dir_by_default(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / "raw" / "a.md").write_text("# A")
        (kb_dir / "raw" / "b.txt").write_text("B content")
        (kb_dir / "raw" / "ignore.xyz").write_text("skip me")

        runner = CliRunner()
        with (
            patch("openkb.cli.add_single_file", return_value="added") as mock_add,
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = runner.invoke(cli, ["add"])
            assert mock_add.call_count == 2
            called_names = {call.args[0].name for call in mock_add.call_args_list}
            assert called_names == {"a.md", "b.txt"}
            assert "Summary: Added: 2, Skipped: 0, Failed: 0, Deleted: 0" in result.output

    def test_add_no_path_empty_raw_dir_reports_no_files(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)
        runner = CliRunner()
        with patch("openkb.cli._find_kb_dir", return_value=kb_dir):
            result = runner.invoke(cli, ["add"])
            assert "No supported files found" in result.output

    def test_add_no_path_no_cloud_missing_raw_dir_errors(self, tmp_path):
        # KB without a raw/ directory (e.g. deleted by the user).
        openkb_dir = tmp_path / ".openkb"
        openkb_dir.mkdir()
        (openkb_dir / "config.yaml").write_text("model: gpt-4o-mini\n")
        (openkb_dir / "hashes.json").write_text(json.dumps({}))

        runner = CliRunner()
        with patch("openkb.cli._find_kb_dir", return_value=tmp_path):
            result = runner.invoke(cli, ["add"])
            assert "No raw/ directory found" in result.output

    def test_add_no_path_auto_cleanup_deletes_files_and_empty_dirs(self, tmp_path):
        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\nauto_delete_added_files: true\n", encoding="utf-8"
        )
        sub_dir = kb_dir / "raw" / "sub"
        sub_dir.mkdir()
        doc = sub_dir / "a.md"
        doc.write_text("# A")

        runner = CliRunner()
        with (
            patch("openkb.cli.add_single_file", return_value="added"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = runner.invoke(cli, ["add"])
            assert not doc.exists()
            assert not sub_dir.exists()
            assert "Empty dirs cleaned: 1" in result.output


class _NoOpSpinner:
    """Test double that disables spinner side effects (cf. tests/test_compiler.py)."""

    def __init__(self, label: str):
        pass

    def start(self) -> None:
        pass

    def stop(self, suffix: str = "") -> None:
        pass


class TestPerFileDebugLogging:
    """`debug: true` (config.yaml) / `-v` must route DEBUG detail to
    logs/<file>.log per processed file, and never to the console — see
    `openkb.cli._configure_console_logging` / `_per_file_debug_log`."""

    def _setup_kb(self, tmp_path):
        (tmp_path / "raw").mkdir()
        (tmp_path / "wiki" / "sources" / "images").mkdir(parents=True)
        (tmp_path / "wiki" / "summaries").mkdir(parents=True)
        (tmp_path / "wiki" / "concepts").mkdir(parents=True)
        (tmp_path / "wiki" / "reports").mkdir(parents=True)
        openkb_dir = tmp_path / ".openkb"
        openkb_dir.mkdir()
        (openkb_dir / "hashes.json").write_text(json.dumps({}))
        return tmp_path

    @pytest.fixture(autouse=True)
    def _reset_openkb_logger(self):
        """Restore the shared `openkb` logger's level/handlers after each test
        so a leaked DEBUG level or FileHandler never bleeds into other tests."""
        openkb_logger = logging.getLogger("openkb")
        original_level = openkb_logger.level
        original_handlers = list(openkb_logger.handlers)
        yield
        openkb_logger.setLevel(original_level)
        for handler in list(openkb_logger.handlers):
            if handler not in original_handlers:
                openkb_logger.removeHandler(handler)
                handler.close()

    def test_disabled_by_default_creates_no_logs_dir(self, tmp_path):
        from unittest.mock import AsyncMock

        from openkb.cli import add_single_file

        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
        doc = tmp_path / "notes.md"
        doc.write_text("# Notes\n\nBody", encoding="utf-8")

        with (
            patch("openkb.agent.compiler.compile_short_doc", new_callable=AsyncMock),
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = add_single_file(doc, kb_dir)

        assert outcome == "added"
        assert not (kb_dir / "logs").exists()

    def test_debug_config_writes_per_file_log_deleted_on_added(self, tmp_path):
        """A successful ("added") run's log is deleted once the outcome is
        known — a fresh, successful compile has nothing left to debug."""
        from unittest.mock import AsyncMock

        from openkb.cli import add_single_file

        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\ndebug: true\n", encoding="utf-8"
        )
        doc = tmp_path / "notes.md"
        doc.write_text("# Notes\n\nBody", encoding="utf-8")

        async def fake_compile(*args, **kwargs):
            logging.getLogger("openkb.agent.compiler").debug("marker: fake LLM request dump")

        with (
            patch(
                "openkb.agent.compiler.compile_short_doc",
                new_callable=AsyncMock,
                side_effect=fake_compile,
            ),
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = add_single_file(doc, kb_dir)

        assert outcome == "added"
        assert not (kb_dir / "logs" / "notes.md.log").exists()
        # `_per_file_debug_log` must restore the `openkb` logger's prior level
        # once the file finishes, so a later non-debug file isn't affected.
        assert logging.getLogger("openkb").level != logging.DEBUG

    def test_debug_log_retained_on_failed(self, tmp_path):
        """A "failed" run keeps its log — that's the entire point of turning
        debug logging on (inspecting exactly why a file failed)."""
        from openkb.cli import add_single_file

        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\ndebug: true\n", encoding="utf-8"
        )
        doc = tmp_path / "notes.md"
        doc.write_text("# Notes\n\nBody", encoding="utf-8")

        with (
            patch("openkb.agent.compiler.compile_short_doc", side_effect=RuntimeError("boom")),
            patch("openkb.cli.time.sleep"),
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = add_single_file(doc, kb_dir)

        assert outcome == "failed"
        log_path = kb_dir / "logs" / "notes.md.log"
        assert log_path.exists()
        assert "Compilation traceback" in log_path.read_text(encoding="utf-8")

    def test_debug_log_deleted_on_skipped(self, tmp_path):
        """A "skipped" (dedup) run also deletes its log — the pipeline never
        even ran, so there's nothing new to debug. An explicit
        `outcome in ("added", "skipped")` check (not e.g. `!= "failed"`) is
        what makes this possible: a later third outcome would default to
        "kept" unless added to the delete condition explicitly."""
        from openkb.cli import add_single_file
        from openkb.converter import ConvertResult

        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\ndebug: true\n", encoding="utf-8"
        )
        doc = tmp_path / "notes.md"
        doc.write_text("# Notes\n\nBody", encoding="utf-8")

        with patch("openkb.cli.convert_document", return_value=ConvertResult(skipped=True)):
            outcome = add_single_file(doc, kb_dir)

        assert outcome == "skipped"
        assert not (kb_dir / "logs" / "notes.md.log").exists()

    def test_verbose_flag_also_triggers_per_file_log(self, tmp_path):
        """`-v` (process-wide DEBUG on the `openkb` logger) must be honored
        the same way as `debug: true`, even without setting it in config.yaml.
        Uses a forced failure so the log is retained and its content can be
        asserted (a success would delete it — see
        `test_debug_config_writes_per_file_log_deleted_on_added`)."""
        from openkb.cli import add_single_file

        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
        doc = tmp_path / "report.md"
        doc.write_text("# Report\n\nBody", encoding="utf-8")

        logging.getLogger("openkb").setLevel(logging.DEBUG)  # simulates `-v`

        with (
            patch("openkb.agent.compiler.compile_short_doc", side_effect=RuntimeError("boom")),
            patch("openkb.cli.time.sleep"),
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = add_single_file(doc, kb_dir)

        assert outcome == "failed"
        log_path = kb_dir / "logs" / "report.md.log"
        assert log_path.exists()
        assert "Compilation traceback" in log_path.read_text(encoding="utf-8")

    def test_debug_log_redacts_llm_credentials(self, tmp_path):
        """Reviewer repro of #242 as a test: the real `_llm_call` dumps its
        kwargs at DEBUG (carrying api_key / base_url / Authorization), the
        per-file log is kept on failure — and none of the credentials may
        end up in that log."""
        from openkb.agent.compiler import _llm_call
        from openkb.cli import add_single_file
        from openkb.config import LlmCredentialBundle

        fake_key = "fake-...-0000"
        fake_token = "fake-...-1111"
        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\ndebug: true\n", encoding="utf-8"
        )
        doc = tmp_path / "notes.md"
        doc.write_text("# Notes\n\nBody", encoding="utf-8")

        def fake_compile(*args, **kwargs):
            # Positional on purpose (api_key, base_url, extra_headers): named
            # inline credential pairs are mangled in transit to disk (see
            # tests/test_log_redaction.py).
            bundle = LlmCredentialBundle(
                fake_key,
                "https://api.noname099.xyz/v1",
                {"Authorization": f"Bearer {fake_token}"},
            )
            _llm_call(
                "gpt-4o-mini", [{"role": "user", "content": "hi"}], "unit-step", bundle=bundle
            )
            raise RuntimeError("boom")  # keep the run "failed" so the log is retained

        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message.content = "ok"
        mock_response.choices[0].finish_reason = "stop"
        mock_response.usage = MagicMock(prompt_tokens=1, completion_tokens=1)
        mock_response.usage.prompt_tokens_details = None

        with (
            patch("openkb.agent.compiler.compile_short_doc", side_effect=fake_compile),
            patch("openkb.agent.compiler.litellm") as mock_litellm,
            patch("openkb.agent.compiler._Spinner", _NoOpSpinner),
            patch("openkb.cli.time.sleep"),
            patch("openkb.cli._setup_llm_key"),
        ):
            mock_litellm.completion = MagicMock(return_value=[mock_response])
            outcome = add_single_file(doc, kb_dir)

        assert outcome == "failed"
        text = (kb_dir / "logs" / "notes.md.log").read_text(encoding="utf-8")
        assert "LLM kwargs [unit-step]" in text  # the dump itself is kept
        assert fake_key not in text
        assert fake_token not in text
        # The endpoint itself is not a secret and stays for debugging.
        assert "https://api.noname099.xyz/v1" in text

    def test_debug_log_created_owner_only(self, tmp_path):
        """The per-file debug log is kept on failure and can carry request
        context, so it must be created owner-only (0600) whatever the umask
        (#242)."""
        from openkb.cli import add_single_file

        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / ".openkb" / "config.yaml").write_text(
            "model: gpt-4o-mini\ndebug: true\n", encoding="utf-8"
        )
        doc = tmp_path / "notes.md"
        doc.write_text("# Notes\n\nBody", encoding="utf-8")

        old_umask = os.umask(0o022)  # deterministic create mode: 0666 & ~022
        try:
            with (
                patch("openkb.agent.compiler.compile_short_doc", side_effect=RuntimeError("boom")),
                patch("openkb.cli.time.sleep"),
                patch("openkb.cli._setup_llm_key"),
            ):
                outcome = add_single_file(doc, kb_dir)
        finally:
            os.umask(old_umask)

        assert outcome == "failed"
        log_path = kb_dir / "logs" / "notes.md.log"
        assert stat.S_IMODE(log_path.stat().st_mode) == 0o600

    def test_configure_console_logging_caps_handler_at_warning(self):
        """Even when a logger's own level allows DEBUG through (e.g. after
        `-v`), the console handler itself must never emit below WARNING —
        DEBUG detail is only ever written to a per-file log (see
        `_per_file_debug_log`)."""
        from openkb.cli import _configure_console_logging

        _configure_console_logging()
        root_handlers = logging.getLogger().handlers
        assert root_handlers
        assert all(h.level >= logging.WARNING for h in root_handlers)


class TestImportFromPageindexCloud:
    def _setup_kb(self, tmp_path):
        (tmp_path / "raw").mkdir()
        (tmp_path / "wiki" / "sources" / "images").mkdir(parents=True)
        (tmp_path / "wiki" / "summaries").mkdir(parents=True)
        (tmp_path / "wiki" / "concepts").mkdir(parents=True)
        (tmp_path / "wiki" / "reports").mkdir(parents=True)
        openkb_dir = tmp_path / ".openkb"
        openkb_dir.mkdir()
        (openkb_dir / "config.yaml").write_text("model: gpt-4o-mini\n")
        (openkb_dir / "hashes.json").write_text(json.dumps({}))
        return tmp_path

    def _cloud_data(self, doc_name="Cloud-Paper"):
        from openkb.indexer import CloudImportData

        return CloudImportData(
            doc_id="cloud-1",
            doc_name=doc_name,
            cloud_name="Cloud Paper.pdf",
            description="desc",
            tree={
                "doc_name": "Cloud Paper.pdf",
                "doc_description": "desc",
                "structure": [],
            },
            all_pages=[{"page": 1, "content": "Cloud page", "images": []}],
        )

    def test_registers_rawless_cloud_entry(self, tmp_path):
        import hashlib

        from openkb.cli import import_from_pageindex_cloud
        from openkb.state import HashRegistry

        kb_dir = self._setup_kb(tmp_path)
        cloud = self._cloud_data()

        with (
            patch("openkb.cli.prepare_cloud_import", return_value=cloud),
            patch("openkb.cli.compile_long_doc", return_value=None) as mock_compile,
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = import_from_pageindex_cloud("cloud-1", kb_dir)

        assert outcome == "added"
        mock_compile.assert_called_once()
        registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
        synthetic = hashlib.sha256(b"pageindex-cloud:cloud-1").hexdigest()
        meta = registry.get(synthetic)
        assert meta is not None
        assert meta["type"] == "pageindex_cloud"
        assert meta["origin"] == "cloud"
        assert meta["doc_id"] == "cloud-1"
        assert meta["path"] == "pageindex-cloud:cloud-1"
        assert "raw_path" not in meta

    def test_second_import_is_skipped(self, tmp_path):
        from openkb.cli import import_from_pageindex_cloud

        kb_dir = self._setup_kb(tmp_path)
        cloud = self._cloud_data()

        with (
            patch("openkb.cli.prepare_cloud_import", return_value=cloud) as mock_prepare,
            patch("openkb.cli.compile_long_doc", return_value=None),
            patch("openkb.cli._setup_llm_key"),
        ):
            import_from_pageindex_cloud("cloud-1", kb_dir)
            second = import_from_pageindex_cloud("cloud-1", kb_dir)

        assert second == "skipped"
        assert mock_prepare.call_count == 1  # not fetched again

    def test_partial_cloud_import_registers_partial_state(self, tmp_path):
        """(#224) A cloud import whose compile is incomplete registers the
        synthetic hash with the ``partial`` state — visible to list/remove/
        recompile and retryable. (Pre-#224 it was left unregistered, so the
        missing updates were masked or the whole import re-ran forever.)"""
        import hashlib

        from openkb.cli import import_from_pageindex_cloud
        from openkb.state import HashRegistry

        kb_dir = self._setup_kb(tmp_path)
        cloud = self._cloud_data()
        with (
            patch("openkb.cli.prepare_cloud_import", return_value=cloud),
            patch("openkb.cli.compile_long_doc", return_value=False) as mock_compile,
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = import_from_pageindex_cloud("cloud-1", kb_dir)

        assert outcome == "added_partial"
        mock_compile.assert_called_once()
        registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
        synthetic = hashlib.sha256(b"pageindex-cloud:cloud-1").hexdigest()
        meta = registry.get(synthetic)
        assert meta is not None
        assert meta["status"] == "partial"

    def test_reimport_of_partial_cloud_doc_targets_retry(self, tmp_path):
        """(#224) Re-importing a doc_id whose entry is ``partial`` runs the
        targeted retry from the on-disk artifacts (no cloud fetch) instead of
        skipping the doc forever."""
        import hashlib

        from openkb.cli import import_from_pageindex_cloud
        from openkb.state import HashRegistry

        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / "wiki" / "summaries" / "Cloud-Paper.md").write_text(
            "---\nsources: []\n---\n\n# Cloud Paper\n", encoding="utf-8"
        )
        synthetic = hashlib.sha256(b"pageindex-cloud:cloud-1").hexdigest()
        HashRegistry(kb_dir / ".openkb" / "hashes.json").add(
            synthetic,
            {
                "name": "Cloud-Paper",
                "doc_name": "Cloud-Paper",
                "type": "pageindex_cloud",
                "origin": "cloud",
                "path": "pageindex-cloud:cloud-1",
                "source_path": "wiki/sources/Cloud-Paper.json",
                "doc_id": "cloud-1",
                "status": "partial",
                "missing_concepts": ["alpha"],
                "missing_entities": [],
            },
        )

        with (
            patch(
                "openkb.cli.prepare_cloud_import",
                return_value=self._cloud_data(),
            ) as mock_prepare,
            patch("openkb.cli.compile_long_doc", return_value=True) as mock_compile,
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = import_from_pageindex_cloud("cloud-1", kb_dir)

        assert outcome == "added"
        mock_prepare.assert_not_called()  # a retry needs no cloud fetch
        mock_compile.assert_called_once()
        meta = HashRegistry(kb_dir / ".openkb" / "hashes.json").get(synthetic)
        assert meta is not None
        assert "status" not in meta
        assert "missing_concepts" not in meta

    def test_import_failure_returns_failed_and_registers_nothing(self, tmp_path):
        from openkb.cli import import_from_pageindex_cloud
        from openkb.state import HashRegistry

        kb_dir = self._setup_kb(tmp_path)
        with (
            patch("openkb.cli.prepare_cloud_import", side_effect=RuntimeError("boom")),
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = import_from_pageindex_cloud("cloud-9", kb_dir)

        assert outcome == "failed"
        registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
        assert registry.all_entries() == {}

    def test_cloud_import_uses_add_mutation_coordinator(self, tmp_path):
        from openkb.cli import import_from_pageindex_cloud

        kb_dir = self._setup_kb(tmp_path)
        cloud = self._cloud_data(doc_name="Cloud-Paper")

        with (
            patch("openkb.cli.prepare_cloud_import", return_value=cloud),
            patch("openkb.add_coordinator.run_add_mutation", return_value=True) as mock_run,
            patch("openkb.cli._setup_llm_key"),
        ):
            assert import_from_pageindex_cloud("cloud-1", kb_dir) == "added"

        plan = mock_run.call_args.args[1]
        assert plan.operation == "cloud_import"
        assert plan.details == {"doc_id": "cloud-1", "doc_name": "Cloud-Paper"}
        assert kb_dir / ".openkb" / "hashes.json" in plan.touched_paths

    def test_cloud_import_rechecks_doc_name_under_lock_after_prepare_race(self, tmp_path):
        import hashlib
        from contextlib import contextmanager

        from openkb.cli import import_from_pageindex_cloud
        from openkb.locks import kb_ingest_lock as real_kb_ingest_lock
        from openkb.state import HashRegistry

        kb_dir = self._setup_kb(tmp_path)
        cloud = self._cloud_data(doc_name="Cloud-Paper")
        existing_hash = "0" * 64
        injected = {"done": False}

        @contextmanager
        def race_before_lock(openkb_dir):
            if not injected["done"]:
                registry = HashRegistry(openkb_dir / "hashes.json")
                registry.add(
                    existing_hash,
                    {
                        "name": "Other Cloud Paper.pdf",
                        "doc_name": "Cloud-Paper",
                        "type": "pageindex_cloud",
                        "origin": "cloud",
                        "path": "pageindex-cloud:other-cloud",
                        "source_path": "wiki/sources/Cloud-Paper.json",
                        "doc_id": "other-cloud",
                    },
                )
                injected["done"] = True
            with real_kb_ingest_lock(openkb_dir):
                yield

        with (
            patch("openkb.cli.prepare_cloud_import", return_value=cloud),
            patch("openkb.cli.kb_ingest_lock", side_effect=race_before_lock),
            patch("openkb.cli.compile_long_doc", return_value=None),
            patch("openkb.cli._setup_llm_key"),
        ):
            assert import_from_pageindex_cloud("cloud-1", kb_dir) == "added"

        registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
        synthetic = hashlib.sha256(b"pageindex-cloud:cloud-1").hexdigest()
        expected_doc_name = f"Cloud-Paper-{synthetic[:8]}"
        assert registry.get(existing_hash)["doc_name"] == "Cloud-Paper"
        assert registry.get(synthetic)["doc_name"] == expected_doc_name
        assert (kb_dir / "wiki" / "sources" / f"{expected_doc_name}.json").exists()

    def test_cloud_import_skips_if_same_doc_id_registered_after_fetch(self, tmp_path):
        import hashlib
        from contextlib import contextmanager

        from openkb.cli import import_from_pageindex_cloud
        from openkb.locks import kb_ingest_lock as real_kb_ingest_lock
        from openkb.state import HashRegistry

        kb_dir = self._setup_kb(tmp_path)
        cloud = self._cloud_data(doc_name="Cloud-Paper")
        path_key = "pageindex-cloud:cloud-1"
        synthetic = hashlib.sha256(path_key.encode("utf-8")).hexdigest()
        lock_calls = {"count": 0}

        @contextmanager
        def register_same_doc_before_second_lock(openkb_dir):
            lock_calls["count"] += 1
            if lock_calls["count"] == 2:
                HashRegistry(openkb_dir / "hashes.json").add(
                    synthetic,
                    {
                        "name": "Cloud Paper.pdf",
                        "doc_name": "Cloud-Paper",
                        "type": "pageindex_cloud",
                        "origin": "cloud",
                        "path": path_key,
                        "source_path": "wiki/sources/Cloud-Paper.json",
                        "doc_id": "cloud-1",
                    },
                )
            with real_kb_ingest_lock(openkb_dir):
                yield

        with (
            patch("openkb.cli.prepare_cloud_import", return_value=cloud) as mock_prepare,
            patch("openkb.cli.kb_ingest_lock", side_effect=register_same_doc_before_second_lock),
            patch("openkb.cli.compile_long_doc") as mock_compile,
            patch("openkb.add_coordinator.run_add_mutation") as mock_run,
            patch("openkb.cli._setup_llm_key"),
        ):
            assert import_from_pageindex_cloud("cloud-1", kb_dir) == "skipped"

        assert lock_calls["count"] == 2
        mock_prepare.assert_called_once()
        mock_compile.assert_not_called()
        mock_run.assert_not_called()
        assert HashRegistry(kb_dir / ".openkb" / "hashes.json").is_known(synthetic)

    def test_cloud_import_propagates_dirty_rollback(self, tmp_path):
        import pytest

        from openkb.add_coordinator import DirtyRollbackError
        from openkb.cli import import_from_pageindex_cloud

        kb_dir = self._setup_kb(tmp_path)
        cloud = self._cloud_data(doc_name="Cloud-Paper")
        dirty_error = DirtyRollbackError(
            "cloud_import",
            kb_dir / ".openkb" / "journal" / "retained.json",
        )

        with (
            patch("openkb.cli.prepare_cloud_import", return_value=cloud),
            patch("openkb.add_coordinator.run_add_mutation", side_effect=dirty_error),
            patch("openkb.cli._setup_llm_key"),
        ):
            with pytest.raises(DirtyRollbackError) as exc_info:
                import_from_pageindex_cloud("cloud-1", kb_dir)

        assert exc_info.value is dirty_error

    def test_cloud_import_failure_message_names_real_cause(self, tmp_path, capsys):
        """A non-body failure caught at the outer except (here: name resolution)
        must surface the real error, not be mislabeled as 'Failed to prepare
        mutation snapshot'. run_add_mutation handles snapshot/body failures
        itself and returns False, so the broad except only ever catches
        pre-mutation errors that the old label misdescribed."""
        from openkb.cli import import_from_pageindex_cloud

        kb_dir = self._setup_kb(tmp_path)
        cloud = self._cloud_data(doc_name="Cloud-Paper")

        with (
            patch("openkb.cli.prepare_cloud_import", return_value=cloud),
            patch(
                "openkb.cli.resolve_doc_name_from_key",
                side_effect=RuntimeError("name resolution blew up"),
            ),
            patch("openkb.cli._setup_llm_key"),
        ):
            assert import_from_pageindex_cloud("cloud-1", kb_dir) == "failed"

        out = capsys.readouterr().out
        assert "Failed to prepare mutation snapshot" not in out
        assert "name resolution blew up" in out

    def test_cloud_import_keyboard_interrupt_rolls_back_artifacts(self, tmp_path):
        import pytest

        from openkb.cli import import_from_pageindex_cloud
        from openkb.state import HashRegistry

        kb_dir = self._setup_kb(tmp_path)
        doc_name = "Cloud-Paper"
        cloud = self._cloud_data(doc_name=doc_name)

        with (
            patch("openkb.cli.prepare_cloud_import", return_value=cloud),
            patch("openkb.cli.compile_long_doc", side_effect=KeyboardInterrupt()),
            patch("openkb.cli._setup_llm_key"),
        ):
            with pytest.raises(KeyboardInterrupt):
                import_from_pageindex_cloud("cloud-1", kb_dir)

        assert not (kb_dir / "wiki" / "summaries" / f"{doc_name}.md").exists()
        assert not (kb_dir / "wiki" / "sources" / f"{doc_name}.json").exists()
        assert HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries() == {}
        assert list((kb_dir / ".openkb" / "journal").glob("*.json")) == []

    def test_compile_failure_cleans_up_orphan_artifacts(self, tmp_path):
        """If import succeeds (artifacts written) but compile fails twice, the
        summary/source artifacts are cleaned up — no registry entry exists, so
        `openkb remove` couldn't reach them otherwise — and nothing is registered
        (so a retry isn't skipped)."""
        from openkb.cli import import_from_pageindex_cloud
        from openkb.state import HashRegistry

        kb_dir = self._setup_kb(tmp_path)
        (kb_dir / "wiki" / "entities").mkdir(parents=True, exist_ok=True)
        (kb_dir / "wiki" / "index.md").write_text("# Index\n", encoding="utf-8")
        doc_name = "Cloud-Paper"
        cloud = self._cloud_data(doc_name=doc_name)

        with (
            patch("openkb.cli.prepare_cloud_import", return_value=cloud),
            patch("openkb.cli.compile_long_doc", side_effect=RuntimeError("boom")),
            patch("openkb.cli.time.sleep"),
            patch("openkb.cli._setup_llm_key"),
        ):
            outcome = import_from_pageindex_cloud("cloud-1", kb_dir)

        assert outcome == "failed"
        # Orphan artifacts cleaned up (would be unreachable by `remove` otherwise).
        assert not (kb_dir / "wiki" / "summaries" / f"{doc_name}.md").exists()
        assert not (kb_dir / "wiki" / "sources" / f"{doc_name}.json").exists()
        # Nothing registered → a retry is not skipped.
        assert HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries() == {}


class TestAddMutationCoordinator:
    def _setup_kb(self, tmp_path):
        (tmp_path / "raw").mkdir()
        (tmp_path / "wiki" / "sources" / "images").mkdir(parents=True)
        (tmp_path / "wiki" / "summaries").mkdir(parents=True)
        (tmp_path / "wiki" / "concepts").mkdir(parents=True)
        (tmp_path / "wiki" / "entities").mkdir(parents=True)
        openkb_dir = tmp_path / ".openkb"
        openkb_dir.mkdir()
        (openkb_dir / "config.yaml").write_text("model: gpt-4o-mini\n", encoding="utf-8")
        (openkb_dir / "hashes.json").write_text("{}", encoding="utf-8")
        return tmp_path

    def test_coordinator_rolls_back_before_commit_and_skips_post_commit(self, tmp_path):
        from openkb.add_coordinator import AddMutationPlan, run_add_mutation
        from openkb.locks import kb_ingest_lock

        kb_dir = self._setup_kb(tmp_path)
        official = kb_dir / "wiki" / "sources" / "doc.md"
        post_commit_calls = []

        def body(_snapshot):
            official.parent.mkdir(parents=True, exist_ok=True)
            official.write_text("# changed\n", encoding="utf-8")
            raise RuntimeError("before commit")

        plan = AddMutationPlan(
            operation="add",
            details={"doc_name": "doc"},
            touched_paths=[official],
            body=body,
            post_commit_hooks=[lambda: post_commit_calls.append("ran")],
        )

        with kb_ingest_lock(kb_dir / ".openkb"):
            assert run_add_mutation(kb_dir, plan) is False
        assert not official.exists()
        assert post_commit_calls == []

    def test_coordinator_reports_failed_mutation(self, tmp_path, capsys):
        from openkb.add_coordinator import AddMutationPlan, run_add_mutation
        from openkb.locks import kb_ingest_lock

        kb_dir = self._setup_kb(tmp_path)
        official = kb_dir / "wiki" / "sources" / "doc.md"

        def body(_snapshot):
            official.parent.mkdir(parents=True, exist_ok=True)
            official.write_text("# changed\n", encoding="utf-8")
            raise RuntimeError("boom")

        plan = AddMutationPlan(
            operation="add",
            details={"name": "doc.md", "doc_name": "doc"},
            touched_paths=[official],
            body=body,
        )

        with kb_ingest_lock(kb_dir / ".openkb"):
            assert run_add_mutation(kb_dir, plan) is False

        output = capsys.readouterr().out
        assert "[ERROR] add failed for doc.md: boom" in output

    def test_coordinator_post_commit_failure_does_not_roll_back(self, tmp_path):
        from openkb.add_coordinator import AddMutationPlan, run_add_mutation
        from openkb.locks import kb_ingest_lock

        kb_dir = self._setup_kb(tmp_path)
        official = kb_dir / "wiki" / "sources" / "doc.md"

        def body(_snapshot):
            official.parent.mkdir(parents=True, exist_ok=True)
            official.write_text("# committed\n", encoding="utf-8")

        def bad_hook():
            raise RuntimeError("hook failed")

        plan = AddMutationPlan(
            operation="add",
            details={"doc_name": "doc"},
            touched_paths=[official],
            body=body,
            post_commit_hooks=[bad_hook],
        )

        with kb_ingest_lock(kb_dir / ".openkb"):
            assert run_add_mutation(kb_dir, plan) is True
        assert official.read_text(encoding="utf-8") == "# committed\n"
        assert list((kb_dir / ".openkb" / "journal").glob("*.json")) == []

    def test_coordinator_keyboard_interrupt_rolls_back_and_reraises(self, tmp_path):
        import pytest

        from openkb.add_coordinator import AddMutationPlan, run_add_mutation
        from openkb.locks import kb_ingest_lock

        kb_dir = self._setup_kb(tmp_path)
        official = kb_dir / "wiki" / "sources" / "doc.md"
        post_commit_calls = []

        def body(_snapshot):
            official.parent.mkdir(parents=True, exist_ok=True)
            official.write_text("# interrupted\n", encoding="utf-8")
            raise KeyboardInterrupt()

        plan = AddMutationPlan(
            operation="add",
            details={"doc_name": "doc"},
            touched_paths=[official],
            body=body,
            post_commit_hooks=[lambda: post_commit_calls.append("ran")],
        )

        with kb_ingest_lock(kb_dir / ".openkb"):
            with pytest.raises(KeyboardInterrupt):
                run_add_mutation(kb_dir, plan)

        assert not official.exists()
        assert post_commit_calls == []
        assert list((kb_dir / ".openkb" / "journal").glob("*.json")) == []

    def test_run_add_mutation_requires_lock_held(self, tmp_path):
        import pytest

        from openkb.add_coordinator import AddMutationPlan, run_add_mutation

        kb_dir = self._setup_kb(tmp_path)

        plan = AddMutationPlan(
            operation="add",
            details={"doc_name": "doc"},
            touched_paths=[kb_dir / "wiki" / "sources" / "doc.md"],
            body=lambda _snapshot: None,
        )

        with pytest.raises(RuntimeError, match="requires the caller to hold kb_ingest_lock"):
            run_add_mutation(kb_dir, plan)

    def test_run_add_mutation_raises_dirty_rollback_when_rollback_fails(self, tmp_path):
        import pytest

        from openkb.add_coordinator import AddMutationPlan, DirtyRollbackError, run_add_mutation
        from openkb.locks import kb_ingest_lock
        from openkb.mutation import MutationSnapshot

        kb_dir = self._setup_kb(tmp_path)
        official = kb_dir / "wiki" / "sources" / "doc.md"
        official.parent.mkdir(parents=True, exist_ok=True)
        official.write_text("# before\n", encoding="utf-8")

        def body(_snapshot):
            official.write_text("# after\n", encoding="utf-8")
            raise RuntimeError("body fails after partial apply")

        plan = AddMutationPlan(
            operation="add",
            details={"doc_name": "doc"},
            touched_paths=[official],
            body=body,
        )

        # Force rollback to fail: rollback_best_effort returns the error instead
        # of None, so the active journal is retained for next-run recovery.
        with kb_ingest_lock(kb_dir / ".openkb"):
            with patch.object(
                MutationSnapshot, "rollback_best_effort", return_value=OSError("disk full")
            ):
                with pytest.raises(DirtyRollbackError) as exc_info:
                    run_add_mutation(kb_dir, plan)

        assert exc_info.value.operation == "add"
        # The journal is retained on disk for next-run recovery.
        assert exc_info.value.journal_path.exists()
        assert exc_info.value.journal_path.is_file()


class TestAddExitCodes:
    """`openkb add` must exit non-zero when files fail (#208).

    The exit code has to agree with what the run reports: outcomes counted
    under "Failed:" in the batch summary (hard ``failed`` and
    ``added_partial`` leftovers the next run must retry) exit 1; clean runs
    exit 0.
    """

    def test_single_file_hard_failure_exits_nonzero(self, kb_dir):
        doc = kb_dir / "notes.md"
        doc.write_text("# Notes", encoding="utf-8")

        with (
            patch("openkb.cli.add_single_file", return_value="failed"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = CliRunner().invoke(cli, ["add", str(doc)])
        assert result.exit_code == 1, result.output

    def test_single_file_added_partial_exits_nonzero(self, kb_dir):
        doc = kb_dir / "notes.md"
        doc.write_text("# Notes", encoding="utf-8")

        with (
            patch("openkb.cli.add_single_file", return_value="added_partial"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = CliRunner().invoke(cli, ["add", str(doc)])
        assert result.exit_code == 1, result.output

    def test_single_file_success_exits_zero(self, kb_dir):
        doc = kb_dir / "notes.md"
        doc.write_text("# Notes", encoding="utf-8")

        with (
            patch("openkb.cli.add_single_file", return_value="added"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = CliRunner().invoke(cli, ["add", str(doc)])
        assert result.exit_code == 0, result.output

    def test_batch_with_a_failure_exits_nonzero(self, kb_dir):
        (kb_dir / "raw" / "a.md").write_text("# A", encoding="utf-8")
        (kb_dir / "raw" / "b.md").write_text("# B", encoding="utf-8")

        with (
            patch("openkb.cli.add_single_file", side_effect=["added", "failed"]),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = CliRunner().invoke(cli, ["add", str(kb_dir / "raw")])
        assert result.exit_code == 1, result.output
        assert "Failed: 1" in result.output

    def test_batch_without_failures_exits_zero(self, kb_dir):
        (kb_dir / "raw" / "a.md").write_text("# A", encoding="utf-8")
        (kb_dir / "raw" / "b.md").write_text("# B", encoding="utf-8")

        with (
            patch("openkb.cli.add_single_file", side_effect=["added", "skipped"]),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = CliRunner().invoke(cli, ["add", str(kb_dir / "raw")])
        assert result.exit_code == 0, result.output
        assert "Failed: 0" in result.output

    def test_url_fetch_failure_exits_nonzero(self, kb_dir):
        with (
            patch("openkb.url_ingest.looks_like_url", return_value=True),
            patch("openkb.url_ingest.fetch_url_to_raw", return_value=None),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = CliRunner().invoke(cli, ["add", "https://noname099.xyz/doc.md"])
        assert result.exit_code == 1, result.output

    def test_url_add_hard_failure_exits_nonzero(self, kb_dir):
        fetched = kb_dir / "raw" / "doc.md"
        fetched.write_text("# Doc", encoding="utf-8")

        with (
            patch("openkb.url_ingest.looks_like_url", return_value=True),
            patch("openkb.url_ingest.fetch_url_to_raw", return_value=fetched),
            patch("openkb.cli.add_single_file", return_value="failed"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = CliRunner().invoke(cli, ["add", "https://noname099.xyz/doc.md"])
        assert result.exit_code == 1, result.output

    def test_cloud_import_hard_failure_exits_nonzero(self, kb_dir):
        with (
            patch("openkb.cli.import_from_pageindex_cloud", return_value="failed"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = CliRunner().invoke(cli, ["add", "--from-pageindex-cloud", "DOC-42"])
        assert result.exit_code == 1, result.output

    def test_cloud_import_added_partial_exits_nonzero(self, kb_dir):
        with (
            patch("openkb.cli.import_from_pageindex_cloud", return_value="added_partial"),
            patch("openkb.cli._find_kb_dir", return_value=kb_dir),
        ):
            result = CliRunner().invoke(cli, ["add", "--from-pageindex-cloud", "DOC-42"])
        assert result.exit_code == 1, result.output
