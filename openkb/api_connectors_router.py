"""REST mirror of ``openkb source``.

Lock-holding work runs in a thread of the knowledge base (``kb_queue``), not
in the shared pool. ``kb_lock`` reentrancy is per-thread, so these handlers
must not take the lock on the event loop.
"""

from __future__ import annotations

from functools import partial

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from starlette.concurrency import run_in_threadpool

from openkb.api_helpers import _resolve_kb, require_bearer_token
from openkb.api_values import WritableText, shown
from openkb.config import resolve_credential_bundle
from openkb.connectors.backend import ProviderError
from openkb.connectors.credentials import s3_credentials
from openkb.connectors.gdrive import prepare_gdrive_binding
from openkb.connectors.model import parse_s3_binding
from openkb.connectors.onedrive import prepare_onedrive_binding
from openkb.connectors.state import BUSY_MESSAGE, LOCK_TIMEOUT_SECONDS, KbBusyError
from openkb.connectors.store import remove_binding, upsert_binding
from openkb.connectors.sync import binding_views, sync_bindings
from openkb.kb_queue import QueueTimeoutError, run_for_kb_within, run_sync_for_kb

connectors_router = APIRouter()


class ConnectorView(BaseModel):
    name: str
    provider: str
    location: dict[str, str]
    description: str
    stale: bool
    last_sync_at: str | None = None
    added: int = 0
    skipped: int = 0
    updated: int = 0
    failed: int = 0
    removed: int = 0
    error: str | None = None
    # Only for an entry that cannot be used: how to remove it, whatever its name.
    entry_id: str | None = Field(default=None, exclude_if=lambda value: value is None)


class ConnectorListResponse(BaseModel):
    connectors: list[ConnectorView]


class ConnectorAddRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    name: str
    provider: str = "s3"
    region: str = ""
    bucket: str = ""
    prefix: str = ""
    endpoint_url: str = ""
    folder: str = ""
    path: str = ""


class ConnectorRemoveRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    name: str | None = None
    entry_id: str | None = None

    @model_validator(mode="after")
    def _one_of_both(self) -> ConnectorRemoveRequest:
        if (self.name is None) == (self.entry_id is None):
            raise ValueError("give either name or entry_id")
        return self


class ConnectorSyncRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    name: WritableText | None = None  # the answer repeats it


class NotProcessedView(BaseModel):
    name: str
    reason_code: str
    message: str
    reason_details: dict[str, int] | None = Field(default=None, exclude_if=lambda d: d is None)


class FileWarningView(BaseModel):
    name: str
    warning_code: str
    message: str
    warning_details: dict[str, str] | None = Field(default=None, exclude_if=lambda d: d is None)


class BindingSyncView(BaseModel):
    name: str
    provider: str
    ok: bool
    added: int
    skipped: int
    updated: int
    failed: int
    removed: int
    error: str | None = None
    warnings: list[FileWarningView] = Field(default_factory=list)
    not_processed: list[NotProcessedView] = Field(default_factory=list)
    # Ids of PageIndex Cloud documents that are no longer used but were not deleted.
    cloud_failed: list[str] = Field(default_factory=list, exclude_if=lambda ids: not ids)


class ConnectorSyncResponse(BaseModel):
    exit_code: int
    results: list[BindingSyncView]


class ConnectorMessage(BaseModel):
    message: str


def _add(kb_dir, request: ConnectorAddRequest) -> str:
    if request.provider == "gdrive":
        return prepare_gdrive_binding(
            kb_dir,
            name=request.name,
            folder=request.folder,
            non_interactive=True,
        )
    if request.provider == "onedrive":
        return prepare_onedrive_binding(
            kb_dir,
            name=request.name,
            path=request.path,
            non_interactive=True,
        )
    if request.provider != "s3":
        raise ValueError("Only the s3, gdrive, and onedrive providers are available.")
    if s3_credentials(kb_dir) is None:
        raise ValueError(
            "S3 credentials are missing. Set OPENKB_S3_ACCESS_KEY_ID and "
            "OPENKB_S3_SECRET_ACCESS_KEY in the environment or <kb>/.env."
        )
    binding = parse_s3_binding(
        name=request.name,
        region=request.region,
        bucket=request.bucket,
        prefix=request.prefix,
        endpoint_url=request.endpoint_url,
    )
    return upsert_binding(kb_dir, binding)


@connectors_router.get("/api/v1/connectors", response_model=ConnectorListResponse)
async def list_connectors_endpoint(
    kb: str = Query(...),
    _: None = Depends(require_bearer_token),
) -> ConnectorListResponse:
    kb_dir = _resolve_kb(kb)
    views = await run_in_threadpool(binding_views, kb_dir)
    return ConnectorListResponse(connectors=[ConnectorView(**view) for view in views])


@connectors_router.post("/api/v1/connectors", response_model=ConnectorMessage)
async def add_connector_endpoint(
    request: ConnectorAddRequest,
    _: None = Depends(require_bearer_token),
) -> ConnectorMessage:
    kb_dir = _resolve_kb(request.kb)
    try:
        message = await run_for_kb_within(LOCK_TIMEOUT_SECONDS, _add, kb_dir, request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KbBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except QueueTimeoutError as exc:
        raise HTTPException(status_code=409, detail=BUSY_MESSAGE) from exc
    return ConnectorMessage(message=message)


@connectors_router.post("/api/v1/connectors/remove", response_model=ConnectorMessage)
async def remove_connector_endpoint(
    request: ConnectorRemoveRequest,
    _: None = Depends(require_bearer_token),
) -> ConnectorMessage:
    kb_dir = _resolve_kb(request.kb)

    try:
        message = await run_for_kb_within(
            LOCK_TIMEOUT_SECONDS,
            partial(remove_binding, name=request.name, entry_id=request.entry_id),
            kb_dir,
        )
    except KeyError as exc:
        detail = "This entry is not in the settings any more. Load the list again."
        if request.name is not None:
            detail = f"No binding named {shown(request.name)!r}."
        raise HTTPException(status_code=404, detail=detail) from exc
    except KbBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except QueueTimeoutError as exc:
        raise HTTPException(status_code=409, detail=BUSY_MESSAGE) from exc
    return ConnectorMessage(message=message)


@connectors_router.post("/api/v1/connectors/sync", response_model=ConnectorSyncResponse)
async def sync_connectors_endpoint(
    request: ConnectorSyncRequest,
    _: None = Depends(require_bearer_token),
) -> ConnectorSyncResponse:
    kb_dir = _resolve_kb(request.kb)

    def _sync(kb_dir):
        return sync_bindings(
            kb_dir,
            name=request.name,
            non_interactive=True,
            bundle=resolve_credential_bundle(kb_dir),
        )

    try:
        outcome = await run_sync_for_kb(_sync, kb_dir)
    except KbBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    for item in outcome.reports:
        if request.name and not item.provider:  # there is no source of this name
            item.name = shown(request.name)
            item.error = f"No binding named {item.name!r}."
    return ConnectorSyncResponse(
        exit_code=outcome.exit_code,
        results=[
            BindingSyncView(
                name=item.name,
                provider=item.provider,
                ok=item.ok,
                added=item.added,
                skipped=item.skipped,
                updated=item.updated,
                failed=item.failed,
                removed=item.removed,
                error=item.error,
                warnings=[FileWarningView(**vars(entry)) for entry in item.warnings],
                not_processed=[NotProcessedView(**vars(entry)) for entry in item.not_processed],
                cloud_failed=item.cloud_failed,
            )
            for item in outcome.reports
        ],
    )
