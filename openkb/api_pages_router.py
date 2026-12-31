"""Wiki-page REST endpoints: read / delete a page.

An APIRouter (sibling of api_graph.py / api_config_router.py / api_kbs_router.py)
so api.py stays under the per-file line gate (tests/test_file_size.py). All
endpoints depend only on module-level helpers (_resolve_kb, require_bearer_token)
and page_ops — no create_app closure — so they extract cleanly. Page mutations
serialize via page_ops' own KB ingest lock, not the app's per-KB asyncio lock.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from starlette.concurrency import run_in_threadpool

from openkb import kb_queue, page_ops
from openkb.api_errors import refusal_text, server_error
from openkb.api_helpers import _resolve_kb, require_bearer_token
from openkb.api_models import (
    PageDeleteRequest,
    PageDeleteResponse,
    PageEditRequest,
    PageEditResponse,
    PageLinksRequest,
    PageLinksResponse,
    PageRequest,
    PageResponse,
)
from openkb.api_values import shown
from openkb.config import resolve_credential_bundle, resolve_effective_config
from openkb.config_files import ConfigError
from openkb.page_languages import LostMarksError, page_languages, read_page_in
from openkb.page_ops import delete_wiki_page, edit_wiki_page, page_link_context, page_version

pages_router = APIRouter()


def _page_refused(
    action: str, exc: ValueError, path: str, allowed: tuple[str, ...] = page_ops.EDITABLE_SECTIONS
) -> HTTPException:
    detail = refusal_text(action, exc, lambda: page_ops.validate_page_ref(path, allowed=allowed))
    return HTTPException(status_code=400, detail=detail)


@pages_router.post("/api/v1/page", response_model=PageResponse)
async def page_endpoint(
    request: PageRequest,
    _: None = Depends(require_bearer_token),
) -> PageResponse:
    kb_dir = _resolve_kb(request.kb)
    wiki_dir = (kb_dir / "wiki").resolve()
    rel = request.path if request.path.endswith(".md") else f"{request.path}.md"
    if "\0" in rel:
        raise HTTPException(status_code=400, detail="Invalid page path.")
    target = (wiki_dir / rel).resolve()
    if not target.is_relative_to(wiki_dir):
        raise HTTPException(status_code=400, detail="Invalid page path.")
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"Page not found: {shown(request.path)}")
    content = await run_in_threadpool(target.read_text, encoding="utf-8")
    version = page_version(content)
    try:
        config = await run_in_threadpool(resolve_effective_config, kb_dir)
        languages = page_languages(config[0], target.relative_to(wiki_dir).as_posix())
    except ConfigError:
        if request.lang is not None:
            raise
        languages = [""]  # damaged settings must not hide the page
    language = languages[0]
    if request.lang not in (None, language):
        offered = page_languages(config[0], "index.md")
        if request.lang not in offered:
            names = ", ".join(offered)
            detail = f"The page cannot be read in {shown(request.lang)}. Languages: {names}."
            raise HTTPException(status_code=400, detail=detail)
    if request.lang in languages[1:]:
        language = request.lang
        content = await run_in_threadpool(_page_in, kb_dir, target, content, language, config[0])
    return PageResponse(
        path=request.path,
        content=content,
        version=version,
        language=language,
        languages=[name for name in languages if name],
    )


def _page_in(kb_dir: Path, target: Path, content: str, language: str, config: dict) -> str:
    page = target.relative_to((kb_dir / "wiki").resolve()).as_posix()
    try:
        bundle = resolve_credential_bundle(kb_dir)
        return read_page_in(kb_dir, page, content, language, config, bundle)
    except LostMarksError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise server_error("Translation", exc) from exc


@pages_router.post("/api/v1/page/delete", response_model=PageDeleteResponse)
async def delete_page_endpoint(
    request: PageDeleteRequest,
    _: None = Depends(require_bearer_token),
) -> PageDeleteResponse:
    kb_dir = _resolve_kb(request.kb)
    try:
        result = await kb_queue.run_for_kb(
            delete_wiki_page, kb_dir, request.path, dry_run=request.dry_run
        )
    except ValueError as exc:  # invalid/traversal-unsafe page ref
        raise _page_refused("Page delete", exc, request.path, page_ops.DELETABLE_SECTIONS) from exc
    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail=f"Page not found: {shown(request.path)}")
    return PageDeleteResponse(**result)


@pages_router.post("/api/v1/page/links", response_model=PageLinksResponse)
async def page_links_endpoint(
    request: PageLinksRequest,
    _: None = Depends(require_bearer_token),
) -> PageLinksResponse:
    kb_dir = _resolve_kb(request.kb)
    try:
        result = await run_in_threadpool(page_link_context, kb_dir, request.path)
    except ValueError as exc:
        raise _page_refused("Page links", exc, request.path) from exc
    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail=f"Page not found: {shown(request.path)}")
    return PageLinksResponse(**result)


@pages_router.put("/api/v1/page", response_model=PageEditResponse)
async def edit_page_endpoint(
    request: PageEditRequest,
    _: None = Depends(require_bearer_token),
) -> PageEditResponse:
    kb_dir = _resolve_kb(request.kb)
    try:
        result = await kb_queue.run_for_kb(
            edit_wiki_page, kb_dir, request.path, request.content, version=request.version
        )
    except ValueError as exc:  # invalid/traversal-unsafe page ref
        raise _page_refused("Page save", exc, request.path) from exc
    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail=f"Page not found: {shown(request.path)}")
    if result["status"] == "changed":
        raise HTTPException(status_code=409, detail="The page has changed since it was opened.")
    return PageEditResponse(**result)
