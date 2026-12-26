"""PageIndex indexer for long documents."""

from __future__ import annotations

import json as json_mod
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import click
import litellm
from pageindex import IndexConfig
from pageindex import PageIndexClient as _PageIndexClient

from openkb.agent import retry_policy
from openkb.config import resolve_concurrency, resolve_credential_bundle, resolve_effective_config
from openkb.locks import atomic_write_text
from openkb.tree_renderer import render_summary_md

logger = logging.getLogger(__name__)


class PageIndexClient(_PageIndexClient):
    """The pinned client, accepting credentials forwarded in ``llm_params``.

    The library checks for a provider key in the environment while it
    constructs, so a KB with its own ``LLM_API_KEY``, or a gateway that
    authenticates by header, was rejected before ``llm_params`` were ever used
    (#201). Exporting the key instead would leak it between KBs served by one
    process, so the check is skipped for this instance only.
    """

    def _init_local(
        self, model=None, retrieve_model=None, storage_path=None, storage=None, index_config=None
    ) -> None:
        params = getattr(index_config, "llm_params", None) or {}
        if params.get("api_key") or params.get("extra_headers"):
            self._validate_llm_provider = lambda model: None
        super()._init_local(model, retrieve_model, storage_path, storage, index_config)


@dataclass
class IndexResult:
    """Result of indexing a long document via PageIndex."""

    doc_id: str
    description: str
    tree: dict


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


def _build_index_config(config: dict[str, Any], bundle=None) -> IndexConfig:
    """Build the PageIndex ``IndexConfig`` for local indexing.

    Forwards the KB's ``concurrency`` setting to PageIndex, which caps how many
    indexing LLM calls run at once (guarding against "too many open files" fd
    exhaustion on large documents). The value is only passed when set *and* the
    installed PageIndex's ``IndexConfig`` declares the field, so OpenKB keeps
    working against a pinned PageIndex that predates it (``IndexConfig``
    forbids unknown kwargs).

    ``bundle``'s ``api_key``/``base_url``/``extra_headers``/``timeout`` (the
    same credentials ``compiler.py``'s own LLM calls use — see
    :func:`openkb.config.resolve_credential_bundle`) are forwarded as
    PageIndex's own per-call ``llm_params`` (see #219): without this,
    PageIndex's internal indexing calls (TOC/tree/summary generation) fall
    back to LiteLLM's default provider-key/env-var lookup, which doesn't know
    about a KB's custom ``LLM_API_KEY``/gateway ``base_url`` — or, for
    gateways authenticated purely via a header (e.g. an ``Authorization:
    Bearer`` proxy token in ``litellm.extra_headers``), has no credentials at
    all. Guarded by the same ``model_fields`` check as ``max_concurrency``
    above, so it degrades gracefully against an older pinned PageIndex.
    """
    kwargs: dict[str, Any] = {
        "if_add_node_text": True,
        "if_add_node_summary": True,
        "if_add_doc_description": True,
    }
    concurrency = resolve_concurrency(config)
    if concurrency is not None:
        if "max_concurrency" in IndexConfig.model_fields:
            kwargs["max_concurrency"] = concurrency
        else:
            logger.warning(
                "config: 'concurrency' is set but the installed PageIndex "
                "version does not support it yet — ignoring it."
            )
    if bundle is not None:
        llm_params = {
            key: value
            for key, value in {
                "api_key": bundle.api_key,
                "base_url": bundle.base_url,
                "extra_headers": bundle.extra_headers,
                "timeout": bundle.timeout,
            }.items()
            if value or (key == "timeout" and value is not None)
        }
        if llm_params:
            if "llm_params" in IndexConfig.model_fields:
                kwargs["llm_params"] = llm_params
            else:
                logger.warning(
                    "config: a custom LLM_API_KEY/base_url is set but the installed "
                    "PageIndex version doesn't support forwarding it (llm_params) yet "
                    "— PageIndex's own LLM calls will use their default credential "
                    "lookup instead."
                )
    return IndexConfig(**kwargs)


def _close_pageindex_client(client: PageIndexClient) -> None:
    """Best-effort close of ``client``'s local SQLite connection(s).

    The pinned ``pageindex`` version has no public ``close()``/context-manager
    API on ``PageIndexClient``/``Collection`` — only on the low-level
    ``SQLiteStorage`` its local backend holds internally — so this reaches into
    that private attribute directly. In *cloud* mode (``client`` built with a
    ``PAGEINDEX_API_KEY``) there is no local backend/storage at all, so this is
    a silent no-op. Never raises: called from both the success and the failure
    path of :func:`index_long_document`, and closing must never mask a real
    indexing error. Without this, a subsequent mutation rollback can't
    unlink/rename ``pageindex.db`` on Windows while this process still holds it
    open (#249).
    """
    storage = getattr(getattr(client, "_backend", None), "_storage", None)
    close = getattr(storage, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            logger.debug("Failed to close PageIndex's local storage", exc_info=True)


def _preexisting_doc_ids(col) -> set[str] | None:
    """The collection's doc ids before this call's ``col.add``.

    PageIndex content-hash dedups — re-adding byte-identical content returns
    the EXISTING doc_id and writes no new blob — so a returned doc_id is not
    necessarily a document this call created. ``None`` means the listing
    failed; the caller then falls back to its delete-on-failure behavior.
    """
    try:
        ids: set[str] = set()
        for doc in col.list_documents():
            doc_id = doc.get("doc_id") if isinstance(doc, dict) else getattr(doc, "doc_id", None)
            if isinstance(doc_id, str) and doc_id:
                ids.add(doc_id)
        return ids
    except Exception:
        logger.debug("Could not list pre-existing PageIndex docs", exc_info=True)
        return None


def _check_model(model: str, llm_params: dict[str, Any]) -> None:
    """Ask the model for one word before a long document is indexed (#589).

    PageIndex tries every failed call ten times and goes on with an empty text,
    so a wrong key or a missing connection would show only after hundreds of
    calls. ``llm_params`` are the ones PageIndex uses.
    """
    for attempt in range(1, retry_policy.MAX_LLM_ATTEMPTS + 1):
        try:
            litellm.completion(
                model=model.removeprefix("litellm/"),
                messages=[{"role": "user", "content": "Reply with the word OK."}],
                **{"drop_params": True, "num_retries": 0, **llm_params},
            )
            return
        except Exception as exc:
            if attempt == retry_policy.MAX_LLM_ATTEMPTS or not retry_policy.is_retryable(exc):
                raise RuntimeError(f"The model {model} does not answer: {exc}") from exc
            time.sleep(retry_policy.backoff_seconds(attempt))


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
    missing = sum(not str(node.get("summary") or "").strip() for node in sections)
    if not missing:
        return
    problem = f"the model gave no summary for {missing} of {len(sections)} sections"
    if missing * 2 >= len(sections):
        raise RuntimeError(f"{problem}. Nothing was added; try again when the model answers.")
    click.echo(
        f"  [WARN] {problem[0].upper()}{problem[1:]}. To repeat it, remove the document "
        "and add it again."
    )


def index_long_document(pdf_path: Path, kb_dir: Path, doc_name: str | None = None) -> IndexResult:
    """Index a long PDF document using PageIndex and write wiki pages.

    ``doc_name`` is the collision-resistant wiki name used for all written
    artifacts; defaults to the PDF's stem for backward compatibility.
    """
    source_name = doc_name or pdf_path.stem
    openkb_dir = kb_dir / ".openkb"
    config = resolve_effective_config(kb_dir)[0]

    model: str = config.get("model", "gpt-5.4")
    pageindex_api_key = os.environ.get("PAGEINDEX_API_KEY", "")
    bundle = resolve_credential_bundle(kb_dir)

    index_config = _build_index_config(config, bundle)
    if not pageindex_api_key:
        _check_model(model, getattr(index_config, "llm_params", None) or {})

    client = PageIndexClient(
        api_key=pageindex_api_key or None,
        model=model,
        storage_path=str(openkb_dir),
        index_config=index_config,
    )
    # Closed in `finally` (both success and failure) so a subsequent mutation
    # rollback can always unlink/rename pageindex.db on Windows — see #249.
    try:
        col = client.collection()

        # PageIndex content-dedups: if the same content is already indexed,
        # col.add() returns the EXISTING doc_id and writes no new blob. Snapshot
        # the collection's doc ids before the add so the failure cleanup below
        # only ever deletes a document THIS call created — never an earlier
        # document's blob (#209).
        preexisting_doc_ids = _preexisting_doc_ids(col)

        # Add PDF (retry up to 3 times — PageIndex TOC accuracy is stochastic)
        max_retries = 3
        doc_id = None
        for attempt in range(1, max_retries + 1):
            try:
                doc_id = col.add(str(pdf_path))
                logger.info(
                    "PageIndex added %s → doc_id=%s (attempt %d)", pdf_path.name, doc_id, attempt
                )
                break
            except Exception as exc:
                logger.warning(
                    "PageIndex attempt %d/%d failed for %s: %s",
                    attempt,
                    max_retries,
                    pdf_path.name,
                    exc,
                )
                if attempt == max_retries:
                    raise RuntimeError(
                        f"Failed to index {pdf_path.name} after {max_retries} attempts: {exc}"
                    ) from exc

        # The PageIndex blob for doc_id is now durably on disk. The add mutation no
        # longer eagerly snapshots .openkb/files — it registers the new blob via
        # snapshot.track_new() only on a successful return — so if any step below
        # fails, delete the document we just added. Otherwise the blob leaks as an
        # orphan that pageindex.db (rolled back by the snapshot) no longer refs and
        # no reaper reclaims.
        try:
            # Fetch complete document (metadata + structure + text)
            doc = col.get_document(doc_id, include_text=True)
            indexed_doc_name: str = doc.get("doc_name", pdf_path.stem)
            description: str = doc.get("doc_description", "")
            structure: list = doc.get("structure", [])
            # Only what this call has indexed: the cloud makes its own
            # summaries, and a document from before cannot be repeated here.
            if not pageindex_api_key and doc_id not in (preexisting_doc_ids or ()):
                _check_summaries(structure)

            # Debug: print doc keys and page_count to diagnose get_page_content range
            logger.info("Doc keys: %s", list(doc.keys()))
            logger.info("page_count from doc: %s", doc.get("page_count", "NOT PRESENT"))

            tree = {
                "doc_name": indexed_doc_name,
                "doc_description": description,
                "structure": structure,
            }

            # Write wiki/sources/ — per-page content
            sources_dir = kb_dir / "wiki" / "sources"
            sources_dir.mkdir(parents=True, exist_ok=True)
            images_dir = sources_dir / "images" / source_name

            all_pages: list[dict[str, Any]] = []
            if pageindex_api_key:
                # Cloud mode: fetch OCR'd markdown from PageIndex. get_page_content
                # requires a page range, so pass "1-N".
                page_count = _get_pdf_page_count(pdf_path)
                try:
                    all_pages = _normalize_page_content(
                        col.get_page_content(doc_id, f"1-{page_count}")
                    )
                except Exception as exc:
                    logger.warning("Cloud get_page_content failed for %s: %s", pdf_path.name, exc)

            if not all_pages:
                if pageindex_api_key:
                    logger.warning(
                        "Cloud returned no pages for %s; falling back to local pymupdf",
                        pdf_path.name,
                    )
                all_pages = _normalize_page_content(
                    _convert_pdf_to_pages(pdf_path, source_name, images_dir)
                )

            if not all_pages:
                raise RuntimeError(f"No page content extracted for {pdf_path.name}")

            _write_long_doc_artifacts(
                tree, all_pages, source_name, doc_id, kb_dir, description=description
            )
            return IndexResult(doc_id=doc_id, description=description, tree=tree)
        except BaseException:
            # Best-effort: remove the blob this add created — but only when it
            # DID create one. On a content-hash dedup hit doc_id belongs to an
            # earlier document and deleting it would destroy that document's
            # blob (#209). When the pre-add doc listing failed (None), fall
            # back to deleting: a fresh add's orphaned blob is the more likely
            # case and no reaper reclaims it. A failure here (e.g. a second
            # interrupt) only means the blob may stay orphaned — the original
            # error still propagates so the caller (mutation coordinator) rolls
            # back everything else it snapshotted.
            try:
                if preexisting_doc_ids is not None and doc_id in preexisting_doc_ids:
                    logger.warning(
                        "PageIndex doc %s already existed (content dedup); keeping it",
                        doc_id,
                    )
                else:
                    col.delete_document(doc_id)
            except Exception:
                logger.warning(
                    "PageIndex cleanup of %s failed after error; blob may be orphaned", doc_id
                )
            raise
    finally:
        _close_pageindex_client(client)


# PageIndex's get_page_content rejects a single page range covering more than
# this many pages (``parse_pages`` raises "Page range too large (max 1000)"),
# so cloud page fetches are windowed in chunks of this size.
_CLOUD_PAGE_WINDOW = 1000
# Safety bound on the windowed fetch (in pages) in case a backend never returns
# a short window — caps the loop at _CLOUD_PAGE_MAX / _CLOUD_PAGE_WINDOW calls.
_CLOUD_PAGE_MAX = 1_000_000


def _fetch_cloud_pages(col, doc_id: str) -> list[dict[str, Any]]:
    """Fetch all OCR pages of a cloud doc, windowing around the 1000-page cap.

    ``get_page_content`` returns the whole document and uses its ``pages`` arg
    only as a client-side filter that ``parse_pages`` caps at 1000 pages — so a
    single ``"1-<N>"`` request fails for any doc over 1000 pages. Request fixed
    ``1000``-page windows and stop as soon as a window comes back SHORT (fewer
    than a full window): PageIndex page numbers are sequential, so a short window
    means we've passed the last page. This is what makes the common (≤1000-page)
    doc a single request, while still fetching every page of a larger one — and,
    unlike bounding the loop by the tree's max page index, it never truncates a
    doc whose tree under-reports its page count (a real case: a paper whose tree
    stops a couple pages short of the references). A wide safety bound guards
    against a backend that never narrows the window.
    """
    pages: list[dict[str, Any]] = []
    start = 1
    while start <= _CLOUD_PAGE_MAX:
        window = _normalize_page_content(
            col.get_page_content(doc_id, f"{start}-{start + _CLOUD_PAGE_WINDOW - 1}")
        )
        pages.extend(window)
        if len(window) < _CLOUD_PAGE_WINDOW:
            break
        start += _CLOUD_PAGE_WINDOW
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

    client = PageIndexClient(api_key=pageindex_api_key)
    col = client.collection()

    doc = col.get_document(doc_id, include_text=True)
    cloud_name: str = doc.get("doc_name") or doc_id
    description: str = doc.get("doc_description", "")
    structure: list = doc.get("structure", [])

    registry = HashRegistry(kb_dir / ".openkb" / "hashes.json")
    stem = _cloud_display_stem(cloud_name, doc_id)
    doc_name = resolve_doc_name_from_key(stem, path_key, registry)

    tree = {
        "doc_name": cloud_name,
        "doc_description": description,
        "structure": structure,
    }

    all_pages = _fetch_cloud_pages(col, doc_id)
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
