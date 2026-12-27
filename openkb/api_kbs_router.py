"""Knowledge-base lifecycle endpoints beyond config (POST /api/v1/kb/delete).

An APIRouter (sibling of api_config_router.py / api_graph.py / api_pages_router.py)
so api.py stays under the per-file line gate (tests/test_file_size.py). delete_kb
does its own filesystem removal (under the KB ingest lock) + global-registry
unregister, so this endpoint needs no create_app closure and extracts cleanly.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from openkb.api_errors import error_text, refusal_text
from openkb.api_helpers import _is_kb_dir, require_bearer_token
from openkb.api_models import KbDeleteRequest, KbDeleteResponse
from openkb.config import registered_kbs, resolve_kb_alias, validate_kb_name
from openkb.kb_admin import delete_kb
from openkb.kb_queue import run_for_kb
from openkb.shown_value import shown

kbs_router = APIRouter()


@kbs_router.post("/api/v1/kb/delete", response_model=KbDeleteResponse)
async def delete_kb_endpoint(
    request: KbDeleteRequest,
    _: None = Depends(require_bearer_token),
) -> KbDeleteResponse:
    # Type-the-name confirmation, re-checked server-side: this physically
    # removes everything OpenKB made in the folder and is irreversible, so
    # it must never fire from a client that skipped the guard.
    if request.confirm_name != request.kb:
        raise HTTPException(status_code=400, detail="confirm_name does not match the KB name.")
    try:
        kb_dir = resolve_kb_alias(request.kb)
    except ValueError as exc:  # malformed name, or a broken registry
        detail = refusal_text("Knowledge base lookup", exc, lambda: validate_kb_name(request.kb))
        raise HTTPException(status_code=400, detail=detail) from exc
    # Accept a live KB dir OR a registered name whose directory is already gone
    # (a ghost entry) — delete_kb cleans up both; reject anything else with 404.
    registered = any(p == kb_dir for _, p in registered_kbs())
    if not _is_kb_dir(kb_dir) and not registered:
        raise HTTPException(
            status_code=404, detail=f"No knowledge base named {shown(request.kb)!r}."
        )
    cloud_failed: list[str] = []  # filled by delete_kb
    try:
        kept = await run_for_kb(delete_kb, kb_dir, cloud_failed)
    except ValueError as exc:  # resolved to an existing path that is not a KB
        detail = error_text("Delete of the knowledge base", exc)
        raise HTTPException(status_code=400, detail=detail) from exc
    except FileNotFoundError:
        kept = []  # a concurrent delete already removed it — idempotent success
    except OSError as exc:  # rmtree failed (permission/disk; a still-open file on Windows)
        raise HTTPException(
            status_code=500, detail=error_text("Delete of the knowledge base", exc)
        ) from exc
    return KbDeleteResponse(
        deleted=True, kb=request.kb, path=str(kb_dir), kept=kept, cloud_failed=cloud_failed
    )
