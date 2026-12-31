"""HTTP helpers and SSE streams used by :mod:`openkb.api`."""

from __future__ import annotations

import asyncio
import json
import os
import time
from contextlib import aclosing
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from openkb import doc_names, kb_queue
from openkb.add_failure import raw_is_linked
from openkb.agent.chat import build_chat_session_agent, iter_chat_turn_events
from openkb.agent.chat_session import ChatSession, keep_unfinished_turn, load_session
from openkb.agent.query import (
    build_query_agent,
    build_run_config_from_bundle,
    iter_agent_response_events,
)
from openkb.api_detached import detached_stream
from openkb.api_errors import error_text, refusal_text, relative_path, server_error
from openkb.api_models import (
    AddFileItem,
    AddResponse,
    ChatRequest,
    DeckRequest,
    QueryRequest,
    RecompileRequest,
    RemoveRequest,
    SkillRequest,
)
from openkb.api_security import SpaStaticFiles, configured_cors_origins
from openkb.api_uploads import (
    discard_upload,
    not_tried,
    raw_candidates,
    refuse_if_nothing_supported,
    replace_document,
    reserve_replacement,
    reserve_unsupported,
    settle_upload,
    uploads_released,
    uploads_released_after_stream,
)
from openkb.api_values import check_credential, shown
from openkb.cli import (
    SUPPORTED_EXTENSIONS,
    _add_for_api,
    _is_registered_raw_artifact,
    initialize_kb,
    iter_recompile,
    run_remove_for_api,
    save_exploration,
)
from openkb.config import (
    DEFAULT_CONFIG,
    _is_kb_dir,
    register_kb_alias,
    resolve_effective_config,
    resolve_init_kb_dir,
    resolve_kb_alias,
    validate_kb_name,
)
from openkb.llm_endpoint import GatewayConfigError
from openkb.log import append_log
from openkb.own_thread import in_own_thread
from openkb.raw_guard import overwriting_raw
from openkb.removed_text import RemovalFailedError
from openkb.watch_service import WatchRegistry

security = HTTPBearer(auto_error=False)
UPLOAD_CHUNK_BYTES = 1024 * 1024
MAX_UPLOAD_FILE_BYTES = int(os.environ.get("OPENKB_MAX_UPLOAD_FILE_BYTES", str(100 * 1024 * 1024)))
MAX_UPLOAD_REQUEST_BYTES = int(
    os.environ.get("OPENKB_MAX_UPLOAD_REQUEST_BYTES", str(500 * 1024 * 1024))
)


def _configure_http(app: FastAPI) -> None:
    """App-wide HTTP behaviour: CORS and error handlers."""
    _configure_cors(app)
    _configure_error_handlers(app)


def _configure_error_handlers(app: FastAPI) -> None:
    """Report a KB's unusable ``gateway_api_base`` as the client-visible reason."""

    @app.exception_handler(GatewayConfigError)
    async def gateway_config_error(request: Request, exc: GatewayConfigError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": exc.message})


def _configure_cors(app: FastAPI) -> None:
    """Allow browser frontends to call the API (configurable via env)."""
    origins, wildcard = configured_cors_origins()
    # A wildcard origin with credentials is insecure: any site can issue
    # credentialed cross-origin requests. Reject this combination by forcing
    # credentials off for wildcards, which still allows unauthenticated
    # cross-origin GETs but blocks cookie/token-bearing requests.
    allow_credentials = not wildcard
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
    )


def _mount_web_ui(app: FastAPI) -> None:
    """Serve the bundled web UI at ``/`` when the ``web/`` bundle exists.

    The Vite build outputs to ``openkb/web`` (shipped inside the wheel via
    hatchling ``artifacts``), so the bundle sits next to this module for both
    installed packages and source checkouts. Absent (API-only install / UI not
    built) the mount is simply skipped. Mounting under the API origin avoids
    cross-origin fetch from ``file://`` so the SPA can call the REST endpoints.
    """
    web_dir = Path(__file__).resolve().parent / "web"
    if web_dir.is_dir():
        app.mount("/", SpaStaticFiles(directory=str(web_dir), html=True), name="web-ui")


def require_bearer_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> None:
    expected = os.environ.get("OPENKB_API_TOKEN")
    if not expected:
        # Auth is opt-in. With no OPENKB_API_TOKEN configured the API is open —
        # the local-first default so `openkb-api` + open the browser just works
        # with no config. A deployer who exposes the server sets
        # OPENKB_API_TOKEN to require a bearer token (main() warns when bound to
        # a non-loopback host without one).
        return
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer token required.",
        )
    from openkb.api_security import token_matches

    if not token_matches(credentials.credentials, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid bearer token.",
        )


def _resolve_kb(value: str) -> Path:
    try:
        kb_dir = resolve_kb_alias(value)
    except ValueError as exc:
        detail = refusal_text("Knowledge base lookup", exc, lambda: validate_kb_name(value))
        raise HTTPException(status_code=400, detail=detail) from exc
    if not _is_kb_dir(kb_dir):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Not a knowledge base: {shown(value)}",
        )
    return kb_dir


def _init_kb_for_api(
    kb_dir: Path,
    kb_name: str,
    *,
    model: str | None,
    api_key: str | None,
    openai_api_base: str | None,
) -> dict:
    """Run ``initialize_kb`` + ``register_kb_alias``; not on the event loop (file locks)."""
    for name, value in (("api_key", api_key), ("openai_api_base", openai_api_base)):
        if value is not None:
            check_credential(name, value)
    if model is not None:  # the rule of the settings; its error is a ValueError
        from openkb.api_models import _KbConfigWritable

        model = _KbConfigWritable(model=model).model
    # Before any file is made: this also stops at a global.yaml that cannot be read (#877).
    owner = resolve_kb_alias(kb_name)
    # A folder of this name in the root folder gets the name, unless that hides the other
    # one from the list: without an alias it is listed by the name of its folder (#1115).
    elsewhere = kb_dir != resolve_init_kb_dir(kb_name) or owner.name == kb_name
    if elsewhere and owner != kb_dir and _is_kb_dir(owner):
        raise ValueError(f"Another knowledge base has the name {kb_name}. Choose another name.")
    result = initialize_kb(
        kb_dir,
        model=model,
        api_key=api_key,
        openai_api_base=openai_api_base,
    )
    register_kb_alias(kb_name, kb_dir)
    return result


def _save_query_answer(kb_dir: Path, question: str, answer: str) -> Path | None:
    return save_exploration(kb_dir, question, answer)


def _parse_stream_form(value: str | bool | None) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return True
    return value.strip().lower() not in {"false", "0", "no", "off"}


def _safe_upload_name(filename: str | None) -> str:
    name = Path(filename or "").name
    if "\0" in name:
        raise HTTPException(status_code=400, detail="A file name must not contain a zero byte.")
    if not name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is missing a filename.",
        )
    return name


def _unique_raw_path(raw_dir: Path, filename: str) -> Path:
    return next(path for path in raw_candidates(raw_dir, filename) if not path.exists())


def _reserve_upload_path(
    raw_dir: Path, upload: UploadFile, *, replace: bool = False
) -> tuple[Path, str]:
    """Validate an upload's name/type and reserve a unique raw path for it.

    Synchronous and fast: allocates via :func:`_unique_raw_path` and creates an
    empty placeholder so a concurrent reservation sees the name as taken. The
    caller holds the per-KB mutation lock for this step alone — never for the
    (potentially slow) body transfer in :func:`_write_upload`.
    """
    original_name = _safe_upload_name(upload.filename)
    if Path(original_name).suffix.lower() not in SUPPORTED_EXTENSIONS:
        return reserve_unsupported(raw_dir.parent, original_name), original_name
    if replace and (new_version := reserve_replacement(raw_dir.parent, original_name)):
        return new_version, original_name
    saved_path = _unique_raw_path(raw_dir, original_name)
    saved_path.touch()
    return saved_path, original_name


async def _write_upload(
    saved_path: Path,
    upload: UploadFile,
    request_bytes_so_far: int,
) -> int:
    """Stream an upload's body into its already-reserved path.

    Runs outside the per-KB mutation lock so a large or slow upload does not
    block other same-KB mutations (lint/recompile/other adds). Returns the
    bytes written; unlinks the (placeholder) file on failure.
    """
    try:
        file_bytes = 0
        with saved_path.open("wb") as handle:
            while chunk := await upload.read(UPLOAD_CHUNK_BYTES):
                file_bytes += len(chunk)
                request_bytes = request_bytes_so_far + file_bytes
                if file_bytes > MAX_UPLOAD_FILE_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=(f"Uploaded file exceeds limit of {MAX_UPLOAD_FILE_BYTES} bytes."),
                    )
                if request_bytes > MAX_UPLOAD_REQUEST_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            f"Upload request exceeds limit of {MAX_UPLOAD_REQUEST_BYTES} bytes."
                        ),
                    )
                handle.write(chunk)
    except Exception as exc:
        saved_path.unlink(missing_ok=True)
        if isinstance(exc, HTTPException):
            raise
        raise server_error("Upload save", exc) from exc
    finally:
        await upload.close()
    return file_bytes


def _summarize_add_results(kb: str, results: list[AddFileItem]) -> AddResponse:
    return AddResponse(
        kb=kb,
        files=results,
        added_count=sum(1 for item in results if item.status == "added"),
        added_partial_count=sum(1 for item in results if item.status == "added_partial"),
        skipped_count=sum(1 for item in results if item.status == "skipped"),
        failed_count=sum(1 for item in results if item.status == "failed"),
    )


def _model_payload(model: BaseModel) -> dict[str, Any]:
    return model.model_dump()


def _reserve_add_uploads(
    kb_dir: Path,
    files: list[UploadFile],
    on_conflict: str = "keep_both",
) -> list[tuple[Path, str]]:
    """Reserve a unique raw path (with a placeholder) for each upload.

    With ``on_conflict="replace"`` a file named like a document becomes its new
    version. Only the first one of each name: two files of one request must not
    replace each other.

    Fast and synchronous so the caller can hold the per-KB mutation lock for
    this step alone: that makes :func:`_unique_raw_path`'s ``exists()`` check
    race-free against concurrent same-name uploads without serializing the
    body transfers that follow in :func:`_write_add_uploads`.
    """
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    reserved: list[tuple[Path, str]] = []
    try:
        for upload in files:
            names = {name for _, name in reserved}
            replace = on_conflict == "replace" and _safe_upload_name(upload.filename) not in names
            reserved.append(_reserve_upload_path(raw_dir, upload, replace=replace))
    except Exception:
        for saved_path, _ in reserved:
            discard_upload(saved_path, kb_dir)
        raise
    refuse_if_nothing_supported(reserved, kb_dir)
    return reserved


async def _write_add_uploads(
    reserved: list[tuple[Path, str]],
    files: list[UploadFile],
    kb_dir: Path,
) -> list[tuple[Path, str]]:
    """Stream each upload's body into its reserved path, outside the lock.

    ``reserved`` and ``files`` are parallel and in the same order (both come
    from the same request). Returns ``reserved`` unchanged so callers keep the
    ``(path, original_name)`` pairs; cleans up every reserved path on failure.
    """
    request_bytes = 0
    try:
        for (saved_path, _original), upload in zip(reserved, files):
            request_bytes += await _write_upload(saved_path, upload, request_bytes)
    except BaseException:
        for saved_path, _ in reserved:
            discard_upload(saved_path, kb_dir)
        raise
    return reserved


@uploads_released
async def _run_add_uploads(
    kb: str,
    kb_dir: Path,
    saved_uploads: list[tuple[Path, str]],
    *,
    bundle=None,
    overwrite_raw: bool = False,
) -> AddResponse:
    results: list[AddFileItem] = []
    for saved_path, name in saved_uploads:
        args = (kb_dir, saved_path, name, overwrite_raw)
        item = await kb_queue.run_for_kb(_add_saved_file, *args, bundle=bundle, after=results)
        results.append(item)
    return _summarize_add_results(kb, results)


@detached_stream
@uploads_released_after_stream
async def _stream_add_uploads(
    kb: str,
    kb_dir: Path,
    saved_uploads: list[tuple[Path, str]],
    *,
    bundle=None,
    overwrite_raw: bool = False,
) -> AsyncIterator[str]:
    yield _sse(
        "start",
        {"endpoint": "add", "kb": kb, "file_count": len(saved_uploads)},
    )
    results: list[AddFileItem] = []
    try:
        for saved_path, original_name in saved_uploads:
            yield _sse(
                "uploaded",
                {"original_name": original_name, "saved_path": relative_path(saved_path, kb_dir)},
            )
            yield _sse(
                "file_start",
                {"original_name": original_name, "saved_path": relative_path(saved_path, kb_dir)},
            )
            args = (kb_dir, saved_path, original_name, overwrite_raw)
            item = await kb_queue.run_for_kb(_add_saved_file, *args, bundle=bundle, after=results)
            results.append(item)
            yield _sse("file_done", _model_payload(item))
        final = _summarize_add_results(kb, results)
        yield _sse("final", _model_payload(final))
    except HTTPException as exc:
        yield _sse("error", {"message": exc.detail})
    except Exception as exc:
        yield _sse("error", {"message": error_text("Add", exc)})
    yield _sse("done", {})


def _add_saved_file(
    kb_dir: Path, saved_path: Path, original_name: str, overwrite_raw=False, bundle=None, after=()
) -> AddFileItem:
    if item := not_tried(after, saved_path, original_name, kb_dir):
        return item
    unwanted = False
    with overwriting_raw(overwrite_raw), doc_names.given_name(original_name):
        result = replace_document(saved_path, kb_dir, bundle=bundle)
        if result is None:
            uploaded, saved_path = saved_path, settle_upload(saved_path, original_name, kb_dir)
            result = _add_for_api(saved_path, kb_dir, bundle=bundle)
            # Not after settling: that file was in raw/ before (#1137).
            unwanted = raw_is_linked() and saved_path == uploaded
    item = AddFileItem(**result.__dict__)
    item.original_name = original_name
    if item.status == "skipped" or unwanted:
        # A running watch may have added this very file first (#574): then it is
        # the original of the document, not a spare copy.
        if _is_registered_raw_artifact(saved_path, kb_dir):
            item.saved_path = str(saved_path)
        else:
            saved_path.unlink(missing_ok=True)
            item.saved_path = None
    item.saved_path = relative_path(item.saved_path, kb_dir)
    return item


def _load_or_create_session(kb_dir: Path, session_id: str | None) -> ChatSession:
    if session_id:
        try:
            return load_session(kb_dir, session_id)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Chat session not found: {shown(session_id)}",
            ) from exc

    config = resolve_effective_config(kb_dir)[0]
    model = config.get("model", DEFAULT_CONFIG["model"])
    language = config.get("language", "en")
    return ChatSession.new(kb_dir, model, language)


def _sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


async def _stream_query(
    request: QueryRequest,
    kb_dir: Path,
    model: str,
    fastapi_request: Request,
    *,
    bundle=None,
) -> AsyncIterator[str]:
    yield _sse("start", {"endpoint": "query"})
    run_config = build_run_config_from_bundle(model, bundle)
    try:
        config = resolve_effective_config(kb_dir)[0]
        language = config.get("language", "en")
        agent = build_query_agent(str(kb_dir / "wiki"), model, language=language, bundle=bundle)
        final_answer = ""
        async for event in iter_agent_response_events(
            agent, request.question, run_config=run_config, config=config
        ):
            data = event["data"]
            if event["event"] == "final":
                # Persist the fully-computed answer *before* checking for a
                # disconnect: the caller asked to save it, so a client that
                # drops at the last moment must not lose the write. Only the
                # client-facing SSE frame is skipped when disconnected.
                final_answer = data["answer"]
                append_log(kb_dir / "wiki", "query", request.question)
                saved_path = None
                if request.save:
                    saved_path = await kb_queue.run_for_kb(
                        _save_query_answer, kb_dir, request.question, final_answer
                    )
                if await fastapi_request.is_disconnected():
                    break
                yield _sse(
                    "final",
                    {
                        "answer": final_answer,
                        "saved_path": relative_path(saved_path, kb_dir),
                    },
                )
            else:
                if await fastapi_request.is_disconnected():
                    break
                yield _sse(event["event"], data)
    except Exception as exc:
        yield _sse("error", {"message": error_text("Query", exc)})
    yield _sse("done", {})


async def _stream_chat(
    request: ChatRequest,
    kb_dir: Path,
    session: ChatSession,
    fastapi_request: Request,
    *,
    bundle=None,
) -> AsyncIterator[str]:
    yield _sse("start", {"endpoint": "chat", "session_id": session.id})
    run_config = build_run_config_from_bundle(session.model, bundle)
    config = resolve_effective_config(kb_dir)[0]
    try:
        append_log(kb_dir / "wiki", "query", request.message)

        def turn() -> AsyncIterator[dict[str, Any]]:
            agent = build_chat_session_agent(kb_dir, session, bundle=bundle)
            return iter_chat_turn_events(
                agent, session, request.message, run_config=run_config, config=config
            )

        async with aclosing(keep_unfinished_turn(turn, session, request.message)) as events:
            async for event in events:
                if await fastapi_request.is_disconnected():
                    break
                yield _sse(event["event"], event["data"])
    except Exception as exc:
        yield _sse("error", {"message": error_text("Chat", exc)})
    yield _sse("done", {})


async def _stream_remove(
    request: RemoveRequest,
    kb_dir: Path,
) -> AsyncIterator[str]:
    """SSE view of remove: start, plan, per-stage progress, final, done.

    Maps ``run_remove_for_api``'s status codes to events so a streaming
    client can react to ``not_found`` / ``multiple`` / ``partial`` without
    waiting on an HTTP error.
    """
    yield _sse("start", {"endpoint": "remove", "identifier": request.identifier})
    try:
        result = await kb_queue.run_for_kb(
            run_remove_for_api,
            kb_dir,
            request.identifier,
            keep_raw=request.keep_raw,
            keep_empty=request.keep_empty,
            dry_run=request.dry_run,
        )
        status_value = result.get("status")
        if status_value == "not_found":
            yield _sse("error", {"code": 404, "message": "Document not found."})
        elif status_value == "multiple":
            yield _sse(
                "error",
                {
                    "code": 409,
                    "message": "Identifier matches multiple documents.",
                    "candidates": result.get("candidates", []),
                },
            )
        else:
            yield _sse(
                "plan",
                {
                    "name": result.get("name"),
                    "doc_name": result.get("doc_name"),
                    "actions": result.get("actions", []),
                },
            )
            if status_value == "dry_run":
                yield _sse("final", {"status": "dry_run", **result})
            else:
                yield _sse("progress", {"stage": "wiki_cleanup"})
                yield _sse("final", {"status": status_value, **result})
    except Exception as exc:
        if isinstance(exc, RemovalFailedError) and exc.is_refusal:
            yield _sse("error", {"code": 409, "message": str(exc)})
        else:
            yield _sse("error", {"message": error_text("Remove", exc)})
    yield _sse("done", {})


async def _stream_recompile(
    request: RecompileRequest,
    kb_dir: Path,
    mutation_lock: asyncio.Lock,
    fastapi_request: Request,
    *,
    bundle=None,
) -> AsyncIterator[str]:
    """SSE view of recompile: start, per-doc progress, final, done.

    Maps ``iter_recompile``'s events to SSE so a streaming client can react
    to ``doc`` (ok/skipped/error) and terminal ``error`` (404/409/etc.) as
    they happen, without waiting on an HTTP error.
    """
    yield _sse("start", {"endpoint": "recompile"})
    # Hold the per-KB asyncio.Lock for the entire stream: the recompiles of
    # one KB wait here, not each in a thread of its own.
    async with mutation_lock:
        try:
            async for event in in_own_thread(
                iter_recompile,
                kb_dir,
                request.doc_name,
                all_docs=request.all_docs,
                dry_run=request.dry_run,
                refresh_schema=request.refresh_schema,
                bundle=bundle,
            ):
                # Cooperative stop: an aborting client (Stop / navigate-away)
                # must let the generator exit so ``async with mutation_lock``
                # releases the per-KB lock instead of holding it for the whole
                # (unwatched) LLM recompile.
                if await fastapi_request.is_disconnected():
                    break
                name = event.get("event")
                if name == "error":
                    yield _sse(
                        "error",
                        {
                            "code": event.get("code", 500),
                            "message": event.get("message", "Recompile failed."),
                            **(
                                {"candidates": event["candidates"]} if "candidates" in event else {}
                            ),
                        },
                    )
                elif name == "plan":
                    yield _sse("plan", {"targets": event.get("targets", [])})
                elif name == "doc":
                    yield _sse("doc", {k: v for k, v in event.items() if k != "event"})
                elif name == "final":
                    yield _sse("final", {k: v for k, v in event.items() if k != "event"})
        except Exception as exc:
            yield _sse("error", {"message": error_text("Recompile", exc)})
    yield _sse("done", {})


async def _iter_deck(
    request: DeckRequest,
    kb_dir: Path,
    *,
    bundle=None,
) -> AsyncIterator[dict[str, Any]]:
    """Raw event generator for deck generation.

    Yields plain dicts (``start`` / ``error`` / ``final``); both
    ``_stream_deck`` (SSE) and ``deck_endpoint``'s non-stream branch consume
    this directly. Mirrors ``iter_recompile``'s split so the SSE formatting
    lives only in the thin ``_stream_deck`` wrapper, never here.
    """
    from openkb.api_errors import generation_error
    from openkb.cli import _preflight_skill_new
    from openkb.skill.generator import Generator

    yield {"event": "start", "endpoint": "deck"}
    err = _preflight_skill_new(kb_dir, request.name)
    if err:
        yield {"event": "error", "code": 400, "message": err}
        return
    config = resolve_effective_config(kb_dir)[0]
    model = config.get("model", DEFAULT_CONFIG["model"])
    gen = Generator(
        target_type="deck",
        name=request.name,
        intent=request.intent,
        kb_dir=kb_dir,
        model=model,
        overwrite=request.overwrite,
        bundle=bundle,
    )
    try:
        await gen.run()
        gen.require_good_deck()
    except Exception as exc:
        event = generation_error("Deck generation", exc)
        # An existing or busy output is named in the text.
        event["message"] = event["message"].replace(request.name, shown(request.name))
        yield event
        return
    yield {
        "event": "final",
        "name": request.name,
        "status": "done",
        "path": relative_path(gen.output_dir, kb_dir),
    }


async def _iter_skill(
    request: SkillRequest,
    kb_dir: Path,
    *,
    bundle=None,
) -> AsyncIterator[dict[str, Any]]:
    """Raw event generator for skill generation — same shape as ``_iter_deck``."""
    from openkb.api_errors import generation_error
    from openkb.cli import _preflight_skill_new
    from openkb.skill.generator import Generator

    yield {"event": "start", "endpoint": "skill"}
    err = _preflight_skill_new(kb_dir, request.name)
    if err:
        yield {"event": "error", "code": 400, "message": err}
        return
    config = resolve_effective_config(kb_dir)[0]
    model = config.get("model", DEFAULT_CONFIG["model"])
    gen = Generator(
        target_type="skill",
        name=request.name,
        intent=request.intent,
        kb_dir=kb_dir,
        model=model,
        overwrite=request.overwrite,
        bundle=bundle,
    )
    try:
        await gen.run()
    except Exception as exc:
        event = generation_error("Skill generation", exc)
        # An existing or busy output is named in the text.
        event["message"] = event["message"].replace(request.name, shown(request.name))
        yield event
        return
    yield {
        "event": "final",
        "name": request.name,
        "status": "done",
        "path": relative_path(gen.output_dir, kb_dir),
    }


# Default cap for /watch/events SSE so abandoned clients do not poll forever.
_WATCH_SSE_TIMEOUT = float(os.environ.get("OPENKB_WATCH_SSE_TIMEOUT", "300"))


async def _stream_watch_events(
    registry: WatchRegistry,
    kb: str,
    max_events: int | None,
    timeout_seconds: float | None,
    request: Request,
) -> AsyncIterator[str]:
    """Tail a KB's watch event ring buffer as an SSE stream.

    Replays existing events then polls for new ones. Terminates when the
    watcher stops, or when ``max_events``/``timeout_seconds`` is reached (so
    bounded clients and tests can drain without hanging). With both unset the
    stream is capped by a default timeout when none is given.
    """
    state = await run_in_threadpool(registry.get, kb)  # a start may hold its lock
    yield _sse("start", {"endpoint": "watch", "kb": kb, "active": state is not None})
    if state is None:
        yield _sse("error", {"message": f"No active watcher for KB: {shown(kb)}"})
        yield _sse("done", {})
        return
    if timeout_seconds is None:
        timeout_seconds = _WATCH_SSE_TIMEOUT
    next_seq = 0
    emitted = 0
    started = time.monotonic()
    try:
        while True:
            if await request.is_disconnected():
                return
            for ev in list(state.events):
                if ev["seq"] < next_seq:
                    continue
                next_seq = ev["seq"] + 1
                yield _sse(ev["event"], ev["data"])
                emitted += 1
                if ev["event"] == "watcher_stopped":
                    yield _sse("done", {})
                    return
                if max_events is not None and emitted >= max_events:
                    yield _sse("done", {})
                    return
            if timeout_seconds is not None and (time.monotonic() - started) >= timeout_seconds:
                yield _sse("done", {})
                return
            await asyncio.sleep(0.5)
    except Exception as exc:
        yield _sse("error", {"message": error_text("Watch events stream", exc)})
    yield _sse("done", {})
