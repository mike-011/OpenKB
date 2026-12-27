"""Document REST endpoints: read a document's ingested source text and pictures.

An APIRouter (sibling of api_pages_router.py) so api.py stays under the
per-file line gate. Read-only: source documents are ``Do not modify directly``
artifacts, so there is no edit/delete counterpart here (document removal lives
on ``/api/v1/remove``).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from openkb.agent.tools import _MIME_TYPES
from openkb.api_helpers import _resolve_kb, require_bearer_token
from openkb.api_models import DocumentSourceRequest, DocumentSourceResponse
from openkb.documents import read_document_source

documents_router = APIRouter()


@documents_router.post("/api/v1/document/source", response_model=DocumentSourceResponse)
async def document_source_endpoint(
    request: DocumentSourceRequest,
    _: None = Depends(require_bearer_token),
) -> DocumentSourceResponse:
    kb_dir = _resolve_kb(request.kb)
    try:
        result = await run_in_threadpool(read_document_source, kb_dir, request.hash)
    except (OSError, ValueError) as exc:
        # Corrupt/unreadable source file (bad JSON, unexpected shape, I/O error):
        # a controlled 500 with a clean message beats an unhandled stack trace.
        raise HTTPException(status_code=500, detail="Could not read document source.") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Document source not found.")
    return DocumentSourceResponse(**result)


@documents_router.get("/api/v1/document/image")
async def document_image_endpoint(
    kb: str = Query(...),
    path: str = Query(..., min_length=1),
    _: None = Depends(require_bearer_token),
) -> FileResponse:
    """Serve one picture taken out of a document.

    ``path`` is relative to ``wiki/``. Only raster pictures below
    ``wiki/sources/images/`` are given out: an SVG can carry scripts.
    """
    wiki = _resolve_kb(kb) / "wiki"
    try:
        full = (wiki / path).resolve()
        inside = full.is_relative_to((wiki / "sources" / "images").resolve())
        found = full.is_file()
    except (OSError, ValueError, RuntimeError) as exc:  # name too long, NUL byte, link loop
        raise HTTPException(status_code=400, detail="Invalid picture path.") from exc
    if not inside:
        raise HTTPException(status_code=400, detail="Path must be under sources/images/.")
    media_type = _MIME_TYPES.get(full.suffix.lower())
    if media_type is None:
        raise HTTPException(status_code=400, detail="Only raster pictures are served.")
    if not found:
        raise HTTPException(status_code=404, detail="Picture not found.")
    # A replaced document writes its new pictures under the old names.
    headers = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"}
    return FileResponse(full, media_type=media_type, headers=headers)
