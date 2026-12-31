"""FastAPI REST service for OpenKB query and chat."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import litellm
from agents import set_tracing_disabled
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from openkb.agent.chat import build_chat_session_agent, iter_chat_turn_events
from openkb.agent.chat_session import (
    delete_session,
    keep_unfinished_turn,
    list_sessions,
    load_session,
)
from openkb.agent.query import build_run_config_from_bundle, run_query
from openkb.api_config import apply_kb_config_patch, read_kb_config
from openkb.api_config_router import config_router
from openkb.api_connectors_router import connectors_router
from openkb.api_deck_skill import _stream_deck, _stream_skill
from openkb.api_documents_router import documents_router
from openkb.api_errors import chat_error, init_refusal, relative_path, server_error
from openkb.api_graph import graph_router
from openkb.api_helpers import (
    MAX_UPLOAD_REQUEST_BYTES,
    _configure_http,
    _init_kb_for_api,
    _iter_deck,
    _iter_skill,
    _load_or_create_session,
    _mount_web_ui,
    _parse_stream_form,
    _reserve_add_uploads,
    _resolve_kb,
    _run_add_uploads,
    _save_query_answer,
    _stream_add_uploads,
    _stream_chat,
    _stream_query,
    _stream_recompile,
    _stream_remove,
    _stream_watch_events,
    _write_add_uploads,
    require_bearer_token,
)
from openkb.api_kbs import _list_knowledge_bases
from openkb.api_kbs_router import kbs_router
from openkb.api_models import (
    AddResponse,
    ChatRequest,
    ChatResponse,
    ChatSessionDeleteRequest,
    ChatSessionDeleteResponse,
    ChatSessionListResponse,
    ChatSessionLoadRequest,
    ChatSessionLoadResponse,
    DeckListResponse,
    DeckRequest,
    DeckResponse,
    InitRequest,
    InitResponse,
    KbConfigPatchRequest,
    KbConfigResponse,
    KbListResponse,
    KbRequest,
    LintRequest,
    LintResponse,
    ListResponse,
    MetaResponse,
    QueryRequest,
    QueryResponse,
    RecompileRequest,
    RecompileResponse,
    RemoveRequest,
    RemoveResponse,
    SkillListResponse,
    SkillRequest,
    SkillResponse,
    StatusResponse,
    WatchStartRequest,
    WatchStatusResponse,
)
from openkb.api_output import artifact_file, output_router
from openkb.api_pages_router import pages_router
from openkb.api_security import (
    add_request_guards,
    ensure_safe_bind,
    unread_token_hint,
    warn_unread_settings,
)
from openkb.api_stream import event_stream
from openkb.api_telemetry import telemetry_config
from openkb.api_unwritable import EXCEPTION_HANDLERS
from openkb.api_values import init_dir, invalid_setting, shown
from openkb.cli import (
    get_kb_list,
    get_kb_status,
    iter_recompile,
    run_lint_report,
    run_remove_for_api,
)
from openkb.config import (
    DEFAULT_CONFIG,
    resolve_credential_bundle,
    resolve_effective_config,
    validate_kb_name,
)
from openkb.config_files import ConfigError
from openkb.envfile import load_env_file
from openkb.host_notice import announce_start_folder
from openkb.kb_queue import run_for_kb
from openkb.log import append_log
from openkb.own_thread import in_own_thread
from openkb.removed_text import RemovalFailedError
from openkb.watch_service import WatchRegistry

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    # One registry per app instance so each TestClient is isolated.
    # Keep process-wide setup inside create_app() so importing the module
    # does not mutate global state for tests or library consumers.
    set_tracing_disabled(True)
    from openkb.error_logins import install_log_filter

    install_log_filter()  # no login of an address in a log record (#950)
    litellm.suppress_debug_info = True
    load_env_file(Path(".env"))  # of the folder the server runs in

    registry = WatchRegistry()

    # The changes of one KB queue here, not each in a thread. Never take kb_ingest_lock
    # on the event loop: it stops all requests, and it counts reentrancy per thread.
    kb_mutation_locks: dict[str, asyncio.Lock] = {}

    def _kb_mutation_lock(kb: str) -> asyncio.Lock:
        lock = kb_mutation_locks.get(kb)
        if lock is None:
            lock = asyncio.Lock()
            kb_mutation_locks[kb] = lock
        return lock

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        announce_start_folder()
        # Auth is opt-in (see require_bearer_token). Warn once at server startup
        # when no token is configured, so an exposed deployment is never
        # silently world-open. Fires for every launch path (uvicorn/gunicorn/
        # the openkb-api CLI); harmless on loopback. (create_app() can't see the
        # bind host under a factory launch, so this is host-agnostic.)
        if not os.environ.get("OPENKB_API_TOKEN"):
            logger.warning(
                "OPENKB_API_TOKEN is not set — the REST API is unauthenticated. "
                "This is fine for local use; set OPENKB_API_TOKEN to require a "
                "bearer token before exposing the server on a reachable interface.%s",
                unread_token_hint(),
            )
        warn_unread_settings()
        try:
            yield
        finally:
            registry.stop_all()

    app = FastAPI(
        title="OpenKB API",
        lifespan=lifespan,
        telemetry=telemetry_config(),
        exception_handlers=EXCEPTION_HANDLERS,
    )

    _configure_http(app)
    add_request_guards(app, max_upload_bytes=MAX_UPLOAD_REQUEST_BYTES)
    app.include_router(graph_router)
    app.include_router(output_router)
    app.include_router(config_router)
    app.include_router(kbs_router)
    app.include_router(pages_router)
    app.include_router(documents_router)
    app.include_router(connectors_router)

    @app.get("/api/v1/kbs", response_model=KbListResponse)
    def list_kbs_endpoint(
        _: None = Depends(require_bearer_token),
    ) -> KbListResponse:
        return KbListResponse(**_list_knowledge_bases())

    @app.get("/api/v1/meta", response_model=MetaResponse)
    async def meta_endpoint(
        _: None = Depends(require_bearer_token),
    ) -> MetaResponse:
        from openkb.version import build_stamp, channel, release

        return MetaResponse(version=release(), build=build_stamp(), channel=channel())

    @app.get("/api/v1/version")
    async def version_endpoint(
        _: None = Depends(require_bearer_token),
    ) -> dict[str, str]:
        from openkb.version import version_info

        return version_info()

    @app.get("/api/v1/kb/config", response_model=KbConfigResponse)
    def kb_config_get_endpoint(
        kb: str = Query(...),
        _: None = Depends(require_bearer_token),
    ) -> KbConfigResponse:
        return read_kb_config(_resolve_kb(kb))

    @app.patch("/api/v1/kb/config", response_model=KbConfigResponse)
    async def kb_config_patch_endpoint(
        request: KbConfigPatchRequest,
        _: None = Depends(require_bearer_token),
    ) -> KbConfigResponse:
        # The merge-PATCH is a read-modify-write over config.yaml + .env; hold
        # the per-KB mutation lock so two concurrent patches cannot drop fields.
        kb_dir = _resolve_kb(request.kb)
        async with _kb_mutation_lock(request.kb):
            await run_in_threadpool(apply_kb_config_patch, kb_dir, request)
        return await run_in_threadpool(read_kb_config, kb_dir)

    @app.post("/api/v1/init", response_model=InitResponse)
    async def init_endpoint(
        request: InitRequest,
        _: None = Depends(require_bearer_token),
    ) -> InitResponse:
        try:
            kb_name = validate_kb_name(request.kb)
            kb_dir = init_dir(kb_name, request.path)
            # Run lock-holding work in a threadpool so each request gets its
            # own threading.local (kb_ingest_lock reentrancy is per-thread)
            # and the event loop is not blocked by file I/O / flock.
            result = await run_in_threadpool(
                _init_kb_for_api,
                kb_dir,
                kb_name,
                model=request.model,
                api_key=request.api_key.get_secret_value() if request.api_key else None,
                openai_api_base=request.openai_api_base,
            )
        except ValidationError as exc:  # a setting; the text of the error holds its value
            raise HTTPException(status_code=400, detail=invalid_setting(exc)) from exc
        except (ValueError, FileExistsError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=init_refusal(exc, shown(request.kb.strip())),
            ) from exc
        except ConfigError:
            raise  # its own answer names the settings file
        except Exception as exc:
            raise server_error("Init", exc) from exc

        return InitResponse(kb=kb_name, **result)

    @app.post("/api/v1/add", response_model=AddResponse)
    async def add_endpoint(
        kb: str = Form(...),
        stream: str = Form("true"),
        on_conflict: Literal["keep_both", "replace"] = Form("keep_both"),
        overwrite_raw: bool = Form(False),
        files: list[UploadFile] = File(default=[]),
        _: None = Depends(require_bearer_token),
    ) -> Any:
        resolved_kb_dir = _resolve_kb(kb)
        bundle = await run_in_threadpool(resolve_credential_bundle, resolved_kb_dir)
        if not files:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No files uploaded.",
            )
        # Reserve paths under the lock so that uploads with one name cannot overwrite
        # each other; stream the (maybe slow) bodies outside it.
        async with _kb_mutation_lock(kb):
            reserved = await run_in_threadpool(
                _reserve_add_uploads, resolved_kb_dir, files, on_conflict
            )
        saved_uploads = await _write_add_uploads(reserved, files, resolved_kb_dir)
        options: dict[str, Any] = {"bundle": bundle, "overwrite_raw": overwrite_raw}
        if _parse_stream_form(stream):
            return event_stream(_stream_add_uploads(kb, resolved_kb_dir, saved_uploads, **options))
        return await _run_add_uploads(kb, resolved_kb_dir, saved_uploads, **options)

    @app.post("/api/v1/query", response_model=QueryResponse)
    async def query_endpoint(
        request: QueryRequest,
        fastapi_request: Request,
        _: None = Depends(require_bearer_token),
    ) -> Any:
        kb_dir = _resolve_kb(request.kb)
        bundle = await run_in_threadpool(resolve_credential_bundle, kb_dir)
        config = resolve_effective_config(kb_dir)[0]
        model = config.get("model", DEFAULT_CONFIG["model"])
        run_config = build_run_config_from_bundle(model, bundle)

        if request.stream:
            return event_stream(
                _stream_query(request, kb_dir, model, fastapi_request, bundle=bundle)
            )

        try:
            answer = await run_query(
                request.question,
                kb_dir,
                model,
                stream=False,
                run_config=run_config,
                bundle=bundle,
            )
            append_log(kb_dir / "wiki", "query", request.question)
            saved_path = None
            if request.save:
                saved_path = await run_for_kb(_save_query_answer, kb_dir, request.question, answer)
        except Exception as exc:
            raise server_error("Query", exc) from exc
        return QueryResponse(answer=answer, saved_path=relative_path(saved_path, kb_dir))

    @app.post("/api/v1/chat", response_model=ChatResponse)
    async def chat_endpoint(
        request: ChatRequest,
        fastapi_request: Request,
        _: None = Depends(require_bearer_token),
    ) -> Any:
        kb_dir = _resolve_kb(request.kb)
        bundle = await run_in_threadpool(resolve_credential_bundle, kb_dir)
        session = _load_or_create_session(kb_dir, request.session_id)
        run_config = build_run_config_from_bundle(session.model, bundle)
        config = resolve_effective_config(kb_dir)[0]

        if request.stream:
            return event_stream(
                _stream_chat(request, kb_dir, session, fastapi_request, bundle=bundle)
            )

        try:
            answer = ""
            append_log(kb_dir / "wiki", "query", request.message)

            def turn() -> Any:
                agent = build_chat_session_agent(kb_dir, session, bundle=bundle)
                return iter_chat_turn_events(
                    agent, session, request.message, run_config=run_config, config=config
                )

            # Like a streamed turn, one that fails is saved (#723).
            async for event in keep_unfinished_turn(turn, session, request.message):
                if event["event"] == "final":
                    answer = event["data"]["answer"]
        except Exception as exc:
            return chat_error(exc, session)
        return ChatResponse(
            session_id=session.id,
            answer=answer,
            turn_count=session.turn_count,
        )

    @app.post("/api/v1/chat/sessions", response_model=ChatSessionListResponse)
    def chat_sessions_endpoint(
        request: KbRequest,
        _: None = Depends(require_bearer_token),
    ) -> ChatSessionListResponse:
        kb_dir = _resolve_kb(request.kb)
        try:
            sessions = list_sessions(kb_dir)
        except Exception as exc:
            raise server_error("List sessions", exc) from exc
        return ChatSessionListResponse(kb=request.kb, sessions=sessions)

    @app.post("/api/v1/chat/sessions/load", response_model=ChatSessionLoadResponse)
    def chat_session_load_endpoint(
        request: ChatSessionLoadRequest,
        _: None = Depends(require_bearer_token),
    ) -> ChatSessionLoadResponse:
        kb_dir = _resolve_kb(request.kb)
        try:
            session = load_session(kb_dir, request.session_id)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Chat session not found: {shown(request.session_id)}",
            ) from exc
        except Exception as exc:
            raise server_error("Load session", exc) from exc
        return ChatSessionLoadResponse(
            session_id=session.id,
            title=session.title,
            turn_count=session.turn_count,
            user_turns=session.user_turns,
            assistant_texts=session.assistant_texts,
            assistant_traces=session.assistant_traces,
        )

    @app.post("/api/v1/chat/sessions/delete", response_model=ChatSessionDeleteResponse)
    def chat_session_delete_endpoint(
        request: ChatSessionDeleteRequest,
        _: None = Depends(require_bearer_token),
    ) -> ChatSessionDeleteResponse:
        kb_dir = _resolve_kb(request.kb)
        try:
            deleted = delete_session(kb_dir, request.session_id)
        except Exception as exc:
            raise server_error("Delete session", exc) from exc
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Chat session not found: {shown(request.session_id)}",
            )
        return ChatSessionDeleteResponse(deleted=True)

    @app.post("/api/v1/list", response_model=ListResponse)
    def list_endpoint(
        request: KbRequest,
        _: None = Depends(require_bearer_token),
    ) -> ListResponse:
        kb_dir = _resolve_kb(request.kb)
        try:
            return ListResponse(**get_kb_list(kb_dir))
        except Exception as exc:
            raise server_error("List", exc) from exc

    @app.post("/api/v1/status", response_model=StatusResponse)
    def status_endpoint(
        request: KbRequest,
        _: None = Depends(require_bearer_token),
    ) -> StatusResponse:
        kb_dir = _resolve_kb(request.kb)
        try:
            return StatusResponse(**get_kb_status(kb_dir))
        except Exception as exc:
            raise server_error("Status", exc) from exc

    @app.post("/api/v1/lint", response_model=LintResponse)
    async def lint_endpoint(
        request: LintRequest,
        _: None = Depends(require_bearer_token),
    ) -> LintResponse:
        kb_dir = _resolve_kb(request.kb)
        bundle = await run_in_threadpool(resolve_credential_bundle, kb_dir)
        try:
            # Only fix=True mutations need serialization; read-only lint
            # (fix=False) is a report and may run concurrently.
            if request.fix:
                async with _kb_mutation_lock(request.kb):
                    return LintResponse(**await run_lint_report(kb_dir, fix=True, bundle=bundle))
            return LintResponse(**await run_lint_report(kb_dir, fix=False, bundle=bundle))
        except Exception as exc:
            raise server_error("Lint", exc) from exc

    @app.post("/api/v1/remove", response_model=RemoveResponse)
    async def remove_endpoint(
        request: RemoveRequest,
        _: None = Depends(require_bearer_token),
    ) -> Any:
        kb_dir = _resolve_kb(request.kb)
        if request.stream:
            return event_stream(_stream_remove(request, kb_dir))
        try:
            result = await run_for_kb(
                run_remove_for_api,
                kb_dir,
                request.identifier,
                keep_raw=request.keep_raw,
                keep_empty=request.keep_empty,
                dry_run=request.dry_run,
            )
        except RemovalFailedError as exc:
            if not exc.is_refusal:
                raise
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        status_value = result.get("status")
        if status_value == "not_found":
            detail = result.get("message", "Document not found.")
            raise HTTPException(status_code=404, detail=detail)
        if status_value == "multiple":
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "Identifier matches multiple documents.",
                    "candidates": result.get("candidates", []),
                },
            )
        return RemoveResponse(**result)

    @app.post("/api/v1/recompile", response_model=RecompileResponse)
    async def recompile_endpoint(
        request: RecompileRequest,
        fastapi_request: Request,
        _: None = Depends(require_bearer_token),
    ) -> Any:
        kb_dir = _resolve_kb(request.kb)
        bundle = await run_in_threadpool(resolve_credential_bundle, kb_dir)
        if request.stream:
            lock = _kb_mutation_lock(request.kb)
            return event_stream(
                _stream_recompile(request, kb_dir, lock, fastapi_request, bundle=bundle)
            )
        # Aggregate the async generator into a single JSON response. Terminal
        # errors map to HTTP codes; the final event carries the aggregate.
        targets: list[dict] | None = None
        candidates: list[dict[str, str]] | None = None
        error_code: int | None = None
        error_message: str | None = None
        result: dict = {}
        async with _kb_mutation_lock(request.kb):
            async for event in in_own_thread(
                iter_recompile,
                kb_dir,
                request.doc_name,
                all_docs=request.all_docs,
                dry_run=request.dry_run,
                refresh_schema=request.refresh_schema,
                bundle=bundle,
            ):
                name = event.get("event")
                if name == "plan":
                    targets = event.get("targets", [])
                elif name == "error":
                    error_code = event.get("code", 500)
                    error_message = event.get("message", "Recompile failed.")
                    candidates = event.get("candidates")
                elif name == "final":
                    result = event
        if error_code is not None:
            if error_code == 409 and candidates is not None:
                raise HTTPException(
                    status_code=409,
                    detail={"message": error_message, "candidates": candidates},
                )
            raise HTTPException(status_code=error_code, detail=error_message)
        return RecompileResponse(
            status=result.get("status", "done"),
            **{
                key: result.get(key, 0)
                for key in ("total", "recompiled", "partial", "skipped", "not_tried")
            },
            docs=result.get("docs", []),
            targets=targets,
            candidates=candidates,
        )

    @app.post("/api/v1/watch/start", response_model=WatchStatusResponse)
    def watch_start_endpoint(
        request: WatchStartRequest,
        _: None = Depends(require_bearer_token),
    ) -> WatchStatusResponse:
        kb_dir = _resolve_kb(request.kb)
        try:
            registry.start(request.kb, kb_dir, debounce=request.debounce)
        except Exception as exc:
            raise server_error("Watch start", exc) from exc
        return WatchStatusResponse(**registry.status(request.kb))

    @app.post("/api/v1/watch/stop", response_model=WatchStatusResponse)
    def watch_stop_endpoint(
        request: KbRequest,
        _: None = Depends(require_bearer_token),
    ) -> WatchStatusResponse:
        _resolve_kb(request.kb)
        if not registry.stop(request.kb):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"No active watcher for KB: {shown(request.kb)}",
            )
        # active=False in both cases: the watcher is gone, or its worker still
        # finishes a document but new files are no longer noticed.
        return WatchStatusResponse(**registry.status(request.kb))

    @app.post("/api/v1/watch/status", response_model=WatchStatusResponse)
    def watch_status_endpoint(
        request: KbRequest,
        _: None = Depends(require_bearer_token),
    ) -> WatchStatusResponse:
        _resolve_kb(request.kb)
        return WatchStatusResponse(**registry.status(request.kb))

    @app.get("/api/v1/watch/events")
    async def watch_events_endpoint(
        request: Request,
        kb: str = Query(..., min_length=1),
        max_events: int | None = Query(default=None, ge=1),
        timeout_seconds: float | None = Query(default=None, ge=0),
        _: None = Depends(require_bearer_token),
    ) -> Any:
        _resolve_kb(kb)
        return event_stream(
            _stream_watch_events(registry, kb, max_events, timeout_seconds, request)
        )

    @app.post("/api/v1/deck", response_model=DeckResponse)
    async def deck_endpoint(
        request: DeckRequest,
        fastapi_request: Request,
        _: None = Depends(require_bearer_token),
    ) -> Any:
        kb_dir = _resolve_kb(request.kb)
        bundle = await run_in_threadpool(resolve_credential_bundle, kb_dir)
        if request.stream:
            lock = _kb_mutation_lock(request.kb)
            return event_stream(_stream_deck(request, kb_dir, lock, fastapi_request, bundle=bundle))
        error_code: int | None = None
        error_message: str | None = None
        result: dict = {}
        async with _kb_mutation_lock(request.kb):
            async for event in _iter_deck(request, kb_dir, bundle=bundle):
                name = event.get("event")
                if name == "error":
                    error_code = event.get("code", 500)
                    error_message = event.get("message", "Deck generation failed.")
                elif name == "final":
                    result = event
        if error_code is not None:
            raise HTTPException(status_code=error_code, detail=error_message)
        return DeckResponse(name=result["name"], status=result["status"], path=result["path"])

    @app.get("/api/v1/deck", response_model=DeckListResponse)
    def deck_list_endpoint(
        kb: str = Query(...),
        _: None = Depends(require_bearer_token),
    ) -> DeckListResponse:
        from openkb.deck import decks_root

        kb_dir = _resolve_kb(kb)
        root = decks_root(kb_dir)
        decks = (
            sorted(
                p.name for p in root.iterdir() if p.is_dir() and not p.name.endswith("-workspace")
            )
            if root.is_dir()
            else []
        )
        return DeckListResponse(decks=[{"name": n} for n in decks])

    @app.get("/api/v1/deck/{name}")
    async def deck_download_endpoint(
        request: Request,
        name: str,
        kb: str = Query(...),
        _: None = Depends(require_bearer_token),
    ) -> Any:
        from openkb.cli import _validate_skill_name
        from openkb.deck import decks_root

        if _validate_skill_name(name):
            raise HTTPException(status_code=400, detail="Invalid deck name.")
        kb_dir = _resolve_kb(kb)
        root = decks_root(kb_dir).resolve()
        index = os.path.realpath(root / name / "index.html")
        if not index.startswith(f"{root}{os.sep}"):
            raise HTTPException(status_code=400, detail="Invalid deck name.")
        if not os.path.isfile(index):
            raise HTTPException(status_code=404, detail=f"Deck not found: {shown(name)}")
        return await artifact_file(index, request)

    @app.post("/api/v1/skill", response_model=SkillResponse)
    async def skill_endpoint(
        request: SkillRequest,
        fastapi_request: Request,
        _: None = Depends(require_bearer_token),
    ) -> Any:
        kb_dir = _resolve_kb(request.kb)
        bundle = await run_in_threadpool(resolve_credential_bundle, kb_dir)
        if request.stream:
            lock = _kb_mutation_lock(request.kb)
            return event_stream(
                _stream_skill(request, kb_dir, lock, fastapi_request, bundle=bundle)
            )
        error_code: int | None = None
        error_message: str | None = None
        result: dict = {}
        async with _kb_mutation_lock(request.kb):
            async for event in _iter_skill(request, kb_dir, bundle=bundle):
                name = event.get("event")
                if name == "error":
                    error_code = event.get("code", 500)
                    error_message = event.get("message", "Skill generation failed.")
                elif name == "final":
                    result = event
        if error_code is not None:
            raise HTTPException(status_code=error_code, detail=error_message)
        return SkillResponse(name=result["name"], status=result["status"], path=result["path"])

    @app.get("/api/v1/skill", response_model=SkillListResponse)
    def skill_list_endpoint(
        kb: str = Query(...),
        _: None = Depends(require_bearer_token),
    ) -> SkillListResponse:
        from openkb.skill import skills_root

        kb_dir = _resolve_kb(kb)
        root = skills_root(kb_dir)
        skills = (
            sorted(
                p.name for p in root.iterdir() if p.is_dir() and not p.name.endswith("-workspace")
            )
            if root.is_dir()
            else []
        )
        return SkillListResponse(skills=[{"name": n} for n in skills])

    @app.get("/api/v1/skill/{name}/archive")
    def skill_archive_endpoint(
        name: str,
        kb: str = Query(...),
        _: None = Depends(require_bearer_token),
    ) -> Any:
        import io
        import zipfile

        from openkb.cli import _validate_skill_name
        from openkb.skill import skill_dir, skills_root

        if _validate_skill_name(name):
            raise HTTPException(status_code=400, detail="Invalid skill name.")
        kb_dir = _resolve_kb(kb)
        root = skills_root(kb_dir).resolve()
        target = skill_dir(kb_dir, name).resolve()
        if not target.is_relative_to(root):
            raise HTTPException(status_code=400, detail="Invalid skill name.")
        if not target.is_dir():
            raise HTTPException(status_code=404, detail=f"Skill not found: {shown(name)}")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in target.rglob("*"):
                if f.is_file():
                    zf.write(f, f.relative_to(target))
        buf.seek(0)
        return StreamingResponse(buf, media_type="application/zip")

    # Catch-all for unknown API paths so they return JSON 404 instead of being
    # swallowed by the StaticFiles mount below (which serves index.html for SPA
    # routing and would turn API 404s into HTML 200s).
    @app.api_route(
        "/api/{path:path}",
        methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"],
    )
    async def api_not_found(path: str) -> Any:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Not found",
        )

    _mount_web_ui(app)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the OpenKB REST API.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7566)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    load_env_file(Path(".env"))  # the bind check reads OPENKB_API_TOKEN
    ensure_safe_bind(args.host)
    import uvicorn

    # Factory form: reload gets a fresh app, and importing has no side effects.
    uvicorn.run(
        "openkb.api:create_app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        factory=True,
    )


if __name__ == "__main__":
    main()
