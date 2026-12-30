"""PageIndex indexer for long documents."""

from __future__ import annotations

import json as json_mod
import logging
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

import click
import litellm
from litellm.integrations.custom_logger import CustomLogger
from pageindex import PageIndexAPIError, PageIndexCloudClient, PageIndexLocalClient
from pageindex.utils import fallback_summary

from openkb import library_lock
from openkb.add_failure import note_warning
from openkb.agent import retry_policy
from openkb.block_address import openai_var_is_unused, process_address, process_extra
from openkb.config import resolve_concurrency, resolve_credential_bundle, resolve_effective_config
from openkb.context_length import add_own_logger
from openkb.llm_endpoint import PROCESS_FIRST, pinned_args, resolve_env_value, sent_model
from openkb.locks import atomic_write_text
from openkb.model_lookup import stop_model_lookups
from openkb.tree_renderer import render_summary_md

stop_model_lookups()

logger = logging.getLogger(__name__)

# How a PDF is indexed locally. "flash" reads the chapters from the layout and
# asks the model only for the summaries. "standard" builds the structure with
# the model, as PageIndex 0.3 did for every document.
#
# Measured on the test PDFs (#590): with an embedded table of contents flash
# gave the better tree for half the calls; without one it lost chapters that
# standard found. So the first mode depends on the PDF, and the other one is
# the fallback when the first fails.
_LOCAL_MODES = ("flash", "standard")
_MIN_TOC_ENTRIES = 3


@dataclass
class IndexResult:
    """Result of indexing a long document via PageIndex."""

    doc_id: str
    description: str
    tree: dict
    in_cloud: bool = False  # uploaded to PageIndex Cloud, not indexed on this machine


@dataclass
class CloudImportResult:
    """Result of importing an existing PageIndex Cloud document."""

    doc_id: str
    doc_name: str  # collision-resistant wiki slug
    name: str  # cloud display name (original filename in the cloud)
    description: str


@dataclass
class CloudImportData:
    """A fetched cloud doc + its resolved wiki name, before any KB write.

    Returned by :func:`prepare_cloud_import` so the caller can snapshot this
    doc's specific paths (O(1)) before :func:`_write_long_doc_artifacts` writes
    them — instead of copying the whole summaries/sources trees on every import.
    """

    doc_id: str
    doc_name: str  # collision-resistant wiki slug (resolved, not yet written)
    cloud_name: str  # cloud display name (original filename in the cloud)
    description: str
    tree: dict
    all_pages: list


def _cloud_display_stem(cloud_name: str, fallback: str) -> str:
    """Return a platform-independent stem for a PageIndex Cloud display name."""
    normalized = cloud_name.replace("\\", "/").rstrip("/")
    leaf = normalized.rsplit("/", 1)[-1] if normalized else ""
    return PurePosixPath(leaf).stem or fallback


def _normalize_page_content(raw_pages: Any) -> list[dict[str, Any]]:
    """Normalize PageIndex/local PDF page content into OpenKB's JSON shape."""
    if not isinstance(raw_pages, list):
        return []

    pages: list[dict[str, Any]] = []
    for index, item in enumerate(raw_pages, start=1):
        if isinstance(item, str):
            content = item.strip()
            if content:
                pages.append({"page": index, "content": content, "images": []})
            continue

        if not isinstance(item, dict):
            continue

        raw_page = item.get("page", item.get("page_number", item.get("page_num", index)))
        try:
            page_number = int(raw_page)
        except (TypeError, ValueError):
            page_number = index
        if page_number < 1:
            page_number = index

        raw_content = item.get("content", item.get("markdown", item.get("text", "")))
        content = "" if raw_content is None else str(raw_content).strip()

        images = item.get("images", [])
        if not isinstance(images, list):
            images = []
        normalized_images = [
            image
            for image in images
            if isinstance(image, dict) and isinstance(image.get("path"), str)
        ]

        if content or normalized_images:
            pages.append(
                {
                    "page": page_number,
                    "content": content,
                    "images": normalized_images,
                }
            )

    return pages


def _get_pdf_page_count(pdf_path: Path) -> int:
    from openkb.converter import get_pdf_page_count

    return get_pdf_page_count(pdf_path)


@library_lock.uses_pymupdf
def _convert_pdf_to_pages(pdf_path: Path, doc_name: str, images_dir: Path) -> list[dict[str, Any]]:
    from openkb.images import convert_pdf_to_pages

    return convert_pdf_to_pages(pdf_path, doc_name, images_dir)


def _write_long_doc_artifacts(
    tree: dict,
    pages: list[dict[str, Any]],
    doc_name: str,
    doc_id: str,
    kb_dir: Path,
    description: str = "",
) -> Path:
    """Write ``wiki/sources/<doc_name>.json`` + ``wiki/summaries/<doc_name>.md``.

    Returns the summary path. Shared by :func:`index_long_document` (local)
    and :func:`import_cloud_document` (cloud) so both produce identical
    artifacts. Page images, when present, are written separately by the
    caller's page extractor — this helper only persists page text + summary.

    Both artifacts go through ``locks.atomic_write_text`` — no ad-hoc writes
    to the wiki tree (golden principles: a plain ``write_text`` can leave a
    torn file behind if the process dies mid-write).
    """
    sources_dir = kb_dir / "wiki" / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(
        sources_dir / f"{doc_name}.json",
        json_mod.dumps(pages, ensure_ascii=False, indent=2),
    )

    summaries_dir = kb_dir / "wiki" / "summaries"
    summaries_dir.mkdir(parents=True, exist_ok=True)
    summary_path = summaries_dir / f"{doc_name}.md"
    atomic_write_text(
        summary_path,
        render_summary_md(tree, doc_name, doc_id, description=description),
    )
    return summary_path


def _index_backend(bundle, model: str = "") -> dict[str, Any] | None:
    """The connection settings of the knowledge base, for PageIndex's own calls.

    Without them PageIndex falls back to LiteLLM's lookup in the environment,
    which knows nothing about a ``LLM_API_KEY`` or a gateway ``base_url`` of
    this knowledge base, nor about a gateway that authenticates by a header
    (#201, #219). The keys are LiteLLM's names.
    """
    if bundle is None:
        address = process_address()
        return {"api_base": address, **process_extra()} if address else None
    backend = {
        key: value
        for key, value in {
            "api_key": bundle.api_key,
            "api_base": bundle.base_url,
            "extra_headers": bundle.extra_headers,
            "timeout": bundle.timeout,
        }.items()
        if value or (key == "timeout" and value is not None)
    }
    return backend | pinned_args(bundle, model) or None


def _local_client(
    config: dict[str, Any], bundle, storage_dir: str | Path, mode: str
) -> PageIndexLocalClient:
    """A PageIndex client that indexes on this machine, with this KB's model."""
    kwargs: dict[str, Any] = {
        "model": sent_model(config.get("model", "gpt-5.4"), bundle),
        "storage_path": str(storage_dir),
    }
    backend = _index_backend(bundle, config.get("model", ""))
    if backend:
        kwargs["index_backend"] = backend
    concurrency = resolve_concurrency(config)
    # PageIndex takes the limit in "flash" mode only and refuses it otherwise.
    if concurrency is not None and mode == "flash":
        kwargs["summary_concurrency"] = concurrency
    return PageIndexLocalClient(**kwargs)


def _fetch_tree(client, doc_id: str, fallback_name: str) -> dict[str, Any]:
    """The indexed document as OpenKB keeps it: name, description, chapters."""
    meta = client.get_document(doc_id)
    structure = client.get_tree(doc_id, node_summary=True).get("result")
    if not structure:
        raise RuntimeError(f"PageIndex returned no structure for doc_id={doc_id}")
    return {
        "doc_name": meta.get("name") or fallback_name,
        "doc_description": meta.get("description") or "",
        "structure": structure,
        "page_count": meta.get("pageNum"),
    }


def _check_model(model: str, backend: dict[str, Any]) -> None:
    """Ask the model for one word before a long document is indexed (#589).

    PageIndex tries every failed call ten times and goes on with an empty text,
    so a wrong key or a missing connection would show only after hundreds of
    calls. ``backend`` holds the connection settings PageIndex uses.
    """
    for attempt in range(1, retry_policy.MAX_LLM_ATTEMPTS + 1):
        try:
            litellm.completion(
                model=model.removeprefix("litellm/"),
                messages=[{"role": "user", "content": "Reply with the word OK."}],
                **{"drop_params": True, "num_retries": 0, **backend},
            )
            return
        except Exception as exc:
            if attempt == retry_policy.MAX_LLM_ATTEMPTS or not retry_policy.is_retryable(exc):
                raise RuntimeError(f"The model {model} does not answer: {exc}") from exc
            time.sleep(retry_policy.backoff_seconds(attempt))


def _has_summary(node: dict[str, Any]) -> bool:
    """Whether ``node`` has a summary, and not a stand-in for a failed call.

    When a summary call fails, PageIndex fills in the first characters of the
    section's text, or the titles of its subsections. A short section that is
    its own summary in full is no failure: PageIndex asks no model for it.
    """
    summary = " ".join(str(node.get("summary") or "").split())
    if not summary:
        return False
    if node.get("nodes"):
        return summary != " ".join(fallback_summary(node).split())
    text = " ".join(str(node.get("text") or "").split())
    return not (len(text) > len(summary) and text.startswith(summary))


class NoSummariesError(RuntimeError):
    """The model answered, but gave no summary for half of the sections or more (#1092)."""


def _check_summaries(structure: list) -> None:
    """Notice sections that PageIndex left without a summary (#589).

    The summary page is what search, questions and concepts are built on. When
    half of it or more is missing, the document is refused; single gaps, which
    a model can also cause with an empty answer, give a warning.
    """
    sections: list[dict[str, Any]] = []
    todo = list(structure)
    while todo:
        node = todo.pop()
        todo.extend(node.get("nodes") or [])
        if str(node.get("text") or "").strip():
            sections.append(node)
    missing = sum(not _has_summary(node) for node in sections)
    if not missing:
        return
    problem = f"the model gave no summary for {missing} of {len(sections)} sections"
    if missing * 2 >= len(sections):
        raise NoSummariesError(
            f"{problem}. Nothing was added; choose another model and add the file again."
        )
    click.echo(
        f"  [WARN] {problem[0].upper()}{problem[1:]}. To repeat it, remove the document "
        "and add it again."
    )
    # For the web interface (#991).
    note_warning("summaries_missing", missing=str(missing), sections=str(len(sections)))


@library_lock.uses_pymupdf
def _local_modes(pdf_path: Path) -> tuple[str, ...]:
    """The modes to try for ``pdf_path``, the better one for it first."""
    try:
        import pymupdf

        with pymupdf.open(pdf_path) as pdf:
            has_toc = len(pdf.get_toc(simple=True)) >= _MIN_TOC_ENTRIES
    except Exception:
        logger.debug("Could not read the table of contents of %s", pdf_path.name, exc_info=True)
        has_toc = False
    return _LOCAL_MODES if has_toc else _LOCAL_MODES[::-1]


_on_request: ContextVar[Callable[[], None] | None] = ContextVar("openkb_on_request", default=None)


class _RequestStarts(CustomLogger):
    """Tells the running ``_index_locally`` that PageIndex asks the model.

    LiteLLM calls this right before every request. Its ``logger_fn`` is left out for
    models that have only the Responses API (#877).
    """

    def log_pre_api_call(self, model, messages, kwargs) -> None:
        if (on_request := _on_request.get()) is not None:
            on_request()


_request_starts = _RequestStarts()


@contextmanager
def _pdfium_for(mode: str) -> Iterator[None]:
    """Hold PDFium until the first request. "standard" reads the PDF with PyPDF2."""
    if mode != "flash":
        yield
        return
    add_own_logger(_request_starts)
    with library_lock.pdfium_until_first_request() as release:
        token = _on_request.set(release)
        try:
            yield
        finally:
            _on_request.reset(token)


def _index_locally(pdf_path: Path, kb_dir: Path) -> tuple[str, dict[str, Any]]:
    """Index ``pdf_path`` on this machine; returns ``(doc_id, tree)``.

    PageIndex needs a folder to store the document in. OpenKB keeps the result
    in the wiki, so the folder is a temporary one and is gone on return, also
    on an error: there is no PageIndex state to roll back or to clean up.
    """
    config = resolve_effective_config(kb_dir)[0]
    bundle = resolve_credential_bundle(kb_dir)
    if openai_var_is_unused():  # as for every other request of the command line (#1122)
        bundle = replace(bundle, base_url=None)
    model = config.get("model", "gpt-5.4")
    _check_model(sent_model(model, bundle), _index_backend(bundle, model) or {})
    staging = kb_dir / ".openkb" / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    errors: list[tuple[str, Exception]] = []
    for mode in _local_modes(pdf_path):
        with tempfile.TemporaryDirectory(prefix="pageindex-", dir=staging) as store:
            try:
                with _pdfium_for(mode):
                    client = _local_client(config, bundle, store, mode)
                    doc_id = client.submit_document(str(pdf_path), mode=mode)["doc_id"]
            except PageIndexAPIError as exc:
                logger.warning("PageIndex mode %r failed for %s: %s", mode, pdf_path.name, exc)
                errors.append((mode, exc))
                continue
            logger.info("PageIndex indexed %s as %s (mode %s)", pdf_path.name, doc_id, mode)
            tree = _fetch_tree(client, doc_id, pdf_path.stem)
            # Only here: the cloud makes its own summaries.
            _check_summaries(tree["structure"])
            return doc_id, tree
    causes = "; ".join(f"mode {mode!r}: {exc}" for mode, exc in errors)
    # PageIndex refuses by itself when no section has a summary. It names the cause of a
    # failed call instead of this text.
    # That "flash" cannot use a document says nothing about the other mode.
    cause = next((e for _, e in errors if "no layout structure" not in str(e)), errors[0][1])
    empty = "check the model and its context limits" in str(cause)
    error = NoSummariesError if empty else RuntimeError
    raise error(f"Failed to index {pdf_path.name}: {causes}") from cause


# Ids PageIndex gives on this machine: since 0.8, and before (a plain UUID).
_LOCAL_DOC_ID = re.compile(r"pi-[0-9a-f]{32}|(?!pi-).*")


def uploaded_documents(kb_dir: Path) -> set[str]:
    """Ids of the cloud documents that adds of this knowledge base uploaded.

    Imported documents (``pageindex_cloud``) belong to the user and are left
    out, also when an add uploaded them. Entries written before the
    ``pageindex`` field existed are told by the form of the id.
    """
    from openkb.state import HashRegistry

    entries = HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries().values()
    uploaded = {
        meta["doc_id"]
        for meta in entries
        if meta.get("type") == "long_pdf"
        and meta.get("doc_id")
        and (meta.get("pageindex") == "cloud" or not _LOCAL_DOC_ID.fullmatch(meta["doc_id"]))
    }
    return uploaded - {meta.get("doc_id") for meta in entries if meta.get("origin") == "cloud"}


def cloud_api_key(kb_dir: Path) -> str:
    """The PageIndex Cloud key: from the environment, else from the ``.env`` files."""
    return resolve_env_value("PAGEINDEX_API_KEY", kb_dir, precedence=PROCESS_FIRST) or ""


_failed_deletes: ContextVar[list[str] | None] = ContextVar("failed_cloud_deletes", default=None)


@contextmanager
def failed_cloud_deletes() -> Iterator[list[str]]:
    """Collect the ids :func:`release_cloud_documents` cannot delete inside the block.

    For the web interface, where nobody reads the output of the server. A block
    around another one gets the ids of the inner block too: a source sync
    collects those of its removes.
    """
    failed: list[str] = []
    outer = _failed_deletes.get()
    token = _failed_deletes.set(failed)
    try:
        yield failed
    finally:
        _failed_deletes.reset(token)
        if outer is not None:
            outer.extend(failed)


def release_cloud_documents(kb_dir: Path, doc_ids: set[str], *, api_key: str | None = None) -> None:
    """Delete ``doc_ids`` from PageIndex Cloud, except those still registered.

    Never call it with a document that a later rollback could bring back. A
    failure is no error of the command: it gives one warning per document.
    ``api_key`` is for a knowledge base whose ``.env`` is gone already.
    """
    from openkb.error_logins import shown_error
    from openkb.state import HashRegistry

    entries = HashRegistry(kb_dir / ".openkb" / "hashes.json").all_entries().values()
    for doc_id in sorted(doc_ids - {meta.get("doc_id") for meta in entries}):
        try:
            # An empty key is refused by the client: that is the warning below.
            client = PageIndexCloudClient(cloud_api_key(kb_dir) if api_key is None else api_key)
            client.delete_document(doc_id)
        except Exception as exc:
            if getattr(exc, "status_code", None) == 404:
                continue  # gone already
            if (failed := _failed_deletes.get()) is not None:
                failed.append(doc_id)
            cause = " ".join(shown_error(exc).split())[:200].rstrip(".")
            click.echo(
                f"  [WARN] The document {doc_id} is no longer used but could not be deleted "
                f"from PageIndex Cloud: {cause}. Delete it there by hand."
            )


def _index_in_cloud(
    pdf_path: Path, client: PageIndexCloudClient, doc_id: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Wait for the uploaded ``pdf_path``; returns ``(tree, pages)``.

    ``pages`` is empty when the cloud gave no page text; the caller then reads
    the pages from the PDF itself.
    """
    client.wait_document(doc_id)
    logger.info("PageIndex Cloud indexed %s as %s", pdf_path.name, doc_id)
    tree = _fetch_tree(client, doc_id, pdf_path.stem)
    try:
        pages = _fetch_cloud_pages(client, doc_id, _get_pdf_page_count(pdf_path))
    except Exception as exc:
        logger.warning("Cloud get_page_content failed for %s: %s", pdf_path.name, exc)
        pages = []
    if not pages:
        logger.warning(
            "Cloud returned no pages for %s; falling back to local pymupdf", pdf_path.name
        )
    return tree, pages


def index_long_document(pdf_path: Path, kb_dir: Path, doc_name: str | None = None) -> IndexResult:
    """Index a long PDF document using PageIndex and write wiki pages.

    ``doc_name`` is the collision-resistant wiki name used for all written
    artifacts; defaults to the PDF's stem for backward compatibility. If
    anything fails after an upload to PageIndex Cloud, the upload is deleted.
    """
    source_name = doc_name or pdf_path.stem
    pageindex_api_key = os.environ.get("PAGEINDEX_API_KEY", "")
    if not pageindex_api_key:
        doc_id, tree = _index_locally(pdf_path, kb_dir)
        return _store_index(pdf_path, kb_dir, source_name, doc_id, tree, [])

    client = PageIndexCloudClient(pageindex_api_key)
    # Not wait=True: when the wait fails, its error does not give the id.
    doc_id = client.submit_document(str(pdf_path))["doc_id"]
    try:
        tree, pages = _index_in_cloud(pdf_path, client, doc_id)
        result = _store_index(pdf_path, kb_dir, source_name, doc_id, tree, pages)
    except BaseException:
        release_cloud_documents(kb_dir, {doc_id})
        raise
    result.in_cloud = True
    return result


def _store_index(
    pdf_path: Path,
    kb_dir: Path,
    source_name: str,
    doc_id: str,
    tree: dict[str, Any],
    all_pages: list[dict[str, Any]],
) -> IndexResult:
    """Write the wiki pages of an indexed PDF; without pages, read them from it."""
    if not all_pages:
        images_dir = kb_dir / "wiki" / "sources" / "images" / source_name
        all_pages = _normalize_page_content(
            _convert_pdf_to_pages(pdf_path, source_name, images_dir)
        )
    if not all_pages:
        raise RuntimeError(f"No page content extracted for {pdf_path.name}")

    description: str = tree["doc_description"]
    _write_long_doc_artifacts(tree, all_pages, source_name, doc_id, kb_dir, description=description)
    return IndexResult(doc_id=doc_id, description=description, tree=tree)


# The PageIndex client refuses a request for more pages than this. Every request
# downloads the whole document and picks the pages on this machine, so a smaller
# window would only download it more often (#945).
_CLOUD_PAGE_WINDOW = 10_000
# Safety bound on the windowed fetch (in pages) in case a backend never stops
# giving pages — caps the loop at _CLOUD_PAGE_MAX / _CLOUD_PAGE_WINDOW calls.
_CLOUD_PAGE_MAX = 1_000_000


def _page_numbers(window: Any) -> set[int]:
    """The page numbers in an answer of the cloud, those of blank pages included."""
    items = window if isinstance(window, list) else []
    numbers = (item.get("page") for item in items if isinstance(item, dict))
    return {number for number in numbers if isinstance(number, int)}


def _ranges(numbers: set[int]) -> str:
    """``{3, 4, 5, 9}`` as ``3-5, 9``; at most ten parts, so that it fits a log line.

    ``(+12)`` at the end is the number of pages left out. It needs no translation, and
    the texts that show the list go on with a full stop (#968).
    """
    parts: list[list[int]] = []
    for number in sorted(numbers):
        if parts and number == parts[-1][1] + 1:
            parts[-1][1] = number
        else:
            parts.append([number, number])
    texts = [str(a) if a == b else f"{a}-{b}" for a, b in parts]
    left = sum(b - a + 1 for a, b in parts[10:])
    return ", ".join(texts[:10]) + (f" (+{left})" if left else "")


def _fetch_cloud_pages(client, doc_id: str, page_count: int | None) -> list[dict[str, Any]]:
    """Fetch all OCR pages of a cloud doc, in windows of ``_CLOUD_PAGE_WINDOW``.

    A page can be missing in the answer, so a window with fewer pages than it asked
    for is not always the last one (#958). ``page_count`` is the length of the
    document as the PDF or the cloud gives it. The loop goes on up to it, and past it
    while the last page of a window is there: the count can be too low, as the tree
    of a real paper was. Without a count only a window without new pages ends it.

    Missing pages do not stop the add. The text of the other pages is worth having,
    and a second try gives the same answer. A warning names them.
    """
    expected = page_count if isinstance(page_count, int) else 0
    pages: list[dict[str, Any]] = []
    found: set[int] = set()
    start = 1
    while start <= _CLOUD_PAGE_MAX:
        end = start + _CLOUD_PAGE_WINDOW - 1
        window = client.get_page_content(doc_id, f"{start}-{end}")
        numbers = _page_numbers(window)
        if start == 1 or numbers - found:
            pages.extend(_normalize_page_content(window))
            found |= numbers
        elif start > expected:
            break
        if 0 < expected <= end and end not in numbers:
            break
        start = end + 1
    missing = set(range(1, max(found | {expected}) + 1)) - found if found else set()
    if missing:
        logger.warning(
            "PageIndex Cloud gave no text for %d page(s) of document %s: %s. "
            "The other pages are used.",
            len(missing),
            doc_id,
            _ranges(missing),
        )
        note_warning("cloud_pages_missing", pages=_ranges(missing))  # for the web interface
    return pages


def prepare_cloud_import(doc_id: str, kb_dir: Path, path_key: str) -> CloudImportData:
    """Fetch a PageIndex Cloud doc and resolve its wiki name WITHOUT writing.

    Cloud fetch + collision-resistant name resolution only — no KB mutation —
    so the caller knows ``doc_name`` before writing and can snapshot just this
    doc's paths instead of copying the whole summaries/sources trees. Name
    resolution reads the registry but does not mutate it.
    """
    from openkb.converter import resolve_doc_name_from_key
    from openkb.state import HashRegistry

    pageindex_api_key = os.environ.get("PAGEINDEX_API_KEY", "")
    if not pageindex_api_key:
        raise RuntimeError(
            "Importing from PageIndex Cloud requires the PAGEINDEX_API_KEY environment variable."
        )

    client = PageIndexCloudClient(pageindex_api_key)
    tree = _fetch_tree(client, doc_id, doc_id)
    cloud_name: str = tree["doc_name"]
    description: str = tree["doc_description"]

    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    stem = _cloud_display_stem(cloud_name, doc_id)
    doc_name = resolve_doc_name_from_key(stem, path_key, registry)

    all_pages = _fetch_cloud_pages(client, doc_id, tree["page_count"])
    if not all_pages:
        raise RuntimeError(f"No page content returned from PageIndex Cloud for doc_id={doc_id}")

    return CloudImportData(
        doc_id=doc_id,
        doc_name=doc_name,
        cloud_name=cloud_name,
        description=description,
        tree=tree,
        all_pages=all_pages,
    )


def import_cloud_document(doc_id: str, kb_dir: Path, path_key: str) -> CloudImportResult:
    """Import an already-indexed PageIndex Cloud document by ``doc_id``.

    Fetches structure + OCR'd page content from the cloud (no local PDF) and
    writes the same wiki artifacts as :func:`index_long_document`. Requires
    ``PAGEINDEX_API_KEY``. ``path_key`` is the synthetic identity key
    (``pageindex-cloud:<doc_id>``) used to resolve a collision-resistant
    wiki name.

    Writes immediately. Callers that need to snapshot before writing (e.g. the
    crash-safe CLI path) should call :func:`prepare_cloud_import` then
    :func:`_write_long_doc_artifacts`, so the snapshot can cover only this
    doc's paths.
    """
    cloud = prepare_cloud_import(doc_id, kb_dir, path_key)
    _write_long_doc_artifacts(
        cloud.tree,
        cloud.all_pages,
        cloud.doc_name,
        cloud.doc_id,
        kb_dir,
        description=cloud.description,
    )
    return CloudImportResult(
        doc_id=cloud.doc_id,
        doc_name=cloud.doc_name,
        name=cloud.cloud_name,
        description=cloud.description,
    )
