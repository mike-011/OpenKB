"""Pydantic request and response models for the OpenKB REST API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, ValidationInfo, field_validator

from openkb.api_values import check_text


class QueryRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    question: str = Field(..., min_length=1)
    stream: bool = True
    save: bool = False


class QueryResponse(BaseModel):
    answer: str
    saved_path: str | None = None


class ChatRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)
    # Same rule as the load/delete requests (#240): an id that cannot name a
    # session file is a 422 here, not an unhandled ValueError (500) later.
    # ``None`` (or omitted) still starts a new session.
    session_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    stream: bool = True


class ChatResponse(BaseModel):
    session_id: str
    answer: str
    turn_count: int


class ChatSessionItem(BaseModel):
    id: str
    title: str
    turn_count: int
    updated_at: str
    model: str


class ChatSessionListResponse(BaseModel):
    kb: str
    sessions: list[ChatSessionItem]


class ChatTraceStep(BaseModel):
    """One persisted step of a chat turn's interleaved trace: a run of
    narration/answer text (``kind="text"``) or one tool call (``kind="tool"``,
    with the raw ``name``/``arguments`` so the frontend applies on restore the
    same read-only whitelist it uses live). Turns recorded before traces
    existed or via the CLI have an empty trace, and the client then falls back
    to the flat ``assistant_texts`` entry. A turn that was stopped or failed
    ends with a step of kind ``stopped`` or ``failed``."""

    kind: str
    text: str | None = None
    name: str | None = None
    arguments: str | None = None


class ChatSessionLoadResponse(BaseModel):
    session_id: str
    title: str
    turn_count: int
    user_turns: list[str]
    assistant_texts: list[str]
    # Parallel to assistant_texts (1:1 by index); an empty inner list means
    # "no trace for this turn — render the flat assistant_texts entry instead".
    assistant_traces: list[list[ChatTraceStep]] = Field(default_factory=list)


class ChatSessionLoadRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    session_id: str = Field(..., min_length=1, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class ChatSessionDeleteRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    session_id: str = Field(..., min_length=1, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class ChatSessionDeleteResponse(BaseModel):
    deleted: bool


class InitRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    model: str | None = None
    api_key: SecretStr | None = None
    openai_api_base: str | None = None
    # Optional custom location for the KB: an ABSOLUTE directory (a relative
    # path is a 400). Absent → created under kb_root_dir() / kb. Either way the
    # KB is registered under `kb` so it resolves by name afterwards.
    path: str | None = None


class EnvWritten(BaseModel):
    api_key: bool
    openai_api_base: bool


class InitResponse(BaseModel):
    kb: str
    created: bool
    env_written: EnvWritten
    kept: list[str] = []  # wiki files that were already in the folder
    message: str


class AddFileItem(BaseModel):
    original_name: str
    saved_path: str | None = None
    status: str
    message: str
    # Why the file was not added, a key of ``add_failure.REASONS``. Not set for a
    # file that was added or is already in the knowledge base.
    reason_code: str | None = Field(default=None, exclude_if=lambda code: code is None)
    # For ``document_too_long``: size, limit and context_length, in tokens.
    reason_details: dict[str, int] | None = Field(default=None, exclude_if=lambda d: d is None)
    # Ids of PageIndex Cloud documents that are no longer used but were not deleted.
    cloud_failed: list[str] = Field(default_factory=list, exclude_if=lambda ids: not ids)
    # What to check in a file that was added, a key of ``add_failure.WARNINGS``.
    warning_code: str | None = Field(default=None, exclude_if=lambda code: code is None)
    # For ``cloud_pages_missing``: pages, such as "7, 20-25"; for ``summaries_missing``:
    # ``missing`` and ``sections``, two numbers.
    warning_details: dict[str, str] | None = Field(default=None, exclude_if=lambda d: d is None)


class AddResponse(BaseModel):
    kb: str
    files: list[AddFileItem]
    added_count: int
    added_partial_count: int = 0
    skipped_count: int
    failed_count: int


class KbRequest(BaseModel):
    kb: str = Field(..., min_length=1)


class LintRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    fix: bool = False


class DocumentItem(BaseModel):
    hash: str
    name: str
    names: list[str] = []  # all names of the document, ``name`` first (#874)
    type: str
    display_type: str
    pages: int | None = None
    # Registered compile state (#224): "complete" or "partial". Partial docs
    # carry the slugs of the concept/entity updates they still owe.
    status: str = "complete"
    missing_concepts: list[str] = []
    missing_entities: list[str] = []


class ListResponse(BaseModel):
    documents: list[DocumentItem]
    document_count: int
    summaries: list[str]
    concepts: list[str]
    entities: list[str]
    reports: list[str]


class StatusResponse(BaseModel):
    directories: dict[str, int]
    raw_count: int
    total_indexed: int
    last_compile: str | None = None
    last_lint: str | None = None


class LintResponse(BaseModel):
    skipped: bool
    reason: str | None = None
    message: str
    structural_report: str | None = None
    knowledge_report: str | None = None
    report_path: str | None = None
    lint_files_changed: int | None = None
    lint_ghosts_removed: int | None = None


class RemoveRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    # The `hash` from /list names exactly one document. A file name also works,
    # but falls back to a match by a part of the name.
    identifier: str = Field(..., min_length=1)
    keep_raw: bool = False
    keep_empty: bool = False
    dry_run: bool = False
    stream: bool = False


class RemoveActionItem(BaseModel):
    tag: str
    target: str


class RemoveResponse(BaseModel):
    status: str
    name: str | None = None
    doc_name: str | None = None
    actions: list[RemoveActionItem] = []
    concepts_deleted: list[str] = []
    entities_deleted: list[str] = []
    lint_files_changed: int | None = None
    lint_ghosts_removed: int | None = None
    pageindex_message: str | None = None
    pageindex_error: str | None = None
    message: str | None = None
    cloud_failed: list[str] = []  # ids of cloud documents that were not deleted
    candidates: list[dict[str, str]] = []


class RecompileDocItem(BaseModel):
    name: str | None = None
    doc_name: str | None = None
    type: str
    status: str
    elapsed: float | None = None
    message: str | None = None


class RecompileRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    doc_name: str | None = None
    all_docs: bool = False
    dry_run: bool = False
    refresh_schema: bool = False
    stream: bool = False


class RecompileTargetItem(BaseModel):
    name: str
    doc_name: str
    type: str


class RecompileResponse(BaseModel):
    status: str
    total: int
    recompiled: int
    partial: int = 0
    skipped: int
    # Left out, because the model server refuses connections.
    not_tried: int = 0
    docs: list[RecompileDocItem] = []
    targets: list[RecompileTargetItem] | None = None
    candidates: list[dict[str, str]] | None = None
    message: str | None = None


class DeckRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    intent: str = Field(..., min_length=1)
    stream: bool = True
    overwrite: bool = False


class DeckResponse(BaseModel):
    name: str
    status: str
    path: str


class DeckListResponse(BaseModel):
    decks: list[dict]


class SkillRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    intent: str = Field(..., min_length=1)
    stream: bool = True
    overwrite: bool = False


class SkillResponse(BaseModel):
    name: str
    status: str
    path: str


class SkillListResponse(BaseModel):
    skills: list[dict]


class GraphRequest(BaseModel):
    kb: str = Field(..., min_length=1)


class GraphResponse(BaseModel):
    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]]
    types: list[str]


class PageRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    path: str = Field(..., min_length=1)
    # One of `languages` of the knowledge base; without it the page as it is written.
    # A document in sources/ is always in its own language.
    lang: str | None = None


class PageResponse(BaseModel):
    path: str
    content: str
    version: str  # send it back with an edit, see PageEditRequest
    language: str  # of `content`
    languages: list[str]  # to choose from; the first is the one the page is written in


class DocumentSourceRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    # SHA-256 hash key from /list — the unique document identifier (avoids
    # ambiguity when two documents share a doc_name/filename stem).
    hash: str = Field(..., min_length=1)


class DocumentSourceResponse(BaseModel):
    hash: str
    name: str
    doc_name: str
    type: str
    format: str
    content: str
    # Page count for long docs (per-page JSON); None for short (single .md).
    pages: int | None = None


class PageDeleteRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    # A '<section>/<name>' wiki-page ref, e.g. "concepts/attention". Only
    # concepts/ and entities/ pages are user-deletable (validated server-side).
    path: str = Field(..., min_length=1)
    # dry_run reports the impacted backlink pages without deleting anything, so
    # the UI can show "these N pages will have their links demoted" + confirm.
    dry_run: bool = False


class PageDeleteResponse(BaseModel):
    status: str
    target: str
    # Content pages whose inbound [[links]] to the target will be / were demoted
    # to plain text (the deletion's blast radius).
    backlinks: list[str] = []
    files_changed: int | None = None
    ghosts_stripped: int | None = None


class PageLinksRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    path: str = Field(..., min_length=1)


class PageLinksResponse(BaseModel):
    status: str
    target: str
    outlinks: list[str] = []  # pages this page links to
    backlinks: list[str] = []  # pages that link to this page


class PageEditRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    path: str = Field(..., min_length=1)
    # New page BODY. The OKF frontmatter (type/description/sources) is
    # code-managed and preserved server-side; any frontmatter here is dropped.
    content: str
    # The `version` of the page the edit started from. If the page has changed
    # since then, nothing is saved and the answer is 409. Without it: no check.
    version: str | None = None


class PageEditResponse(BaseModel):
    status: str
    target: str
    # Dead [[links]] the edit introduced, demoted to plain text on save (so the
    # UI can tell the user which links didn't resolve).
    ghosts_stripped: list[str] = []
    content: str | None = None  # the saved full page (frontmatter + body)


class WatchStartRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    debounce: float = Field(default=2.0, gt=0)


class WatchEventItem(BaseModel):
    ts: float
    event: str
    data: dict[str, Any] = {}


class WatchStatusResponse(BaseModel):
    kb: str
    active: bool
    started_at: float | None = None
    raw_dir: str | None = None
    debounce: float | None = None
    counters: dict[str, int] = {}
    recent_events: list[WatchEventItem] = []


class KbSummaryItem(BaseModel):
    name: str
    # Resolved directory of the KB. Present for every item so a KB registered
    # OUTSIDE kb_root_dir() is addressable/locatable by the UI, not just root
    # children.
    path: str
    document_count: int = 0
    last_compile: str | None = None
    has_raw: bool = False


class KbListResponse(BaseModel):
    root: str
    knowledge_bases: list[KbSummaryItem]


class KbDeleteRequest(BaseModel):
    kb: str = Field(..., min_length=1)
    # Must equal `kb`: a type-the-name confirmation, re-checked server-side so
    # this irreversible delete never fires from a client that skipped the guard.
    confirm_name: str = Field(..., min_length=1)


class KbDeleteResponse(BaseModel):
    deleted: bool
    kb: str
    path: str
    kept: list[str] = []  # names of files and folders that stay
    cloud_failed: list[str] = []  # ids of cloud documents that were not deleted


class KbCloudDocumentsResponse(BaseModel):
    doc_ids: list[str]  # uploaded documents, deleted with the knowledge base
    readable: bool = True  # False: the registry is broken, the ids are unknown


class MetaResponse(BaseModel):
    version: str
    build: str = "dev"
    channel: str = "dev"


def _one_line(name: str, value: str) -> str:
    """A model or a language, checked as on the command line."""
    import click

    from openkb.cli import _coerce_language, _coerce_model

    coerce = _coerce_model if name == "model" else _coerce_language
    try:
        cleaned = coerce(value)
    except click.BadParameter as exc:
        raise ValueError(exc.message) from exc
    if cleaned is None or cleaned.splitlines() != [cleaned]:
        raise ValueError(f"{name} must be one line of text")
    return cleaned


class _KbConfigWritable(BaseModel):
    """Typed schema for the writable ``config.yaml`` fields.

    All fields are optional so a partial merge-patch validates. Used to reject
    a wrong-typed config VALUE with a 400 BEFORE it is persisted: a bad value
    that reached disk would make every future ``read_kb_config`` re-read it and
    500 (persisted corruption + endpoint DoS). Types MUST match what
    ``read_kb_config``/``KbConfigResponse`` read back.
    """

    model: str | None = None
    language: str | None = None
    # The languages a page can be read in (#1054), only for a knowledge base.
    languages: list[str] | None = None
    pageindex_threshold: int | None = Field(default=None, ge=0)
    # Entity-type vocabulary for extraction. A list REPLACES the layer below; an
    # explicit null reverts to inherited. Values are cleaned/deduped and "other"
    # is always ensured at read time (config.resolve_entity_types).
    entity_types: list[str] | None = None

    @field_validator("model", "language")
    @classmethod
    def _same_rules_as_the_command_line(cls, value: str | None, info: ValidationInfo) -> str | None:
        """Both go into prompts or log lines. ``null`` reverts to inherited."""
        return None if value is None else _one_line(info.field_name or "", value)

    @field_validator("languages")
    @classmethod
    def _each_a_language(cls, value: list[str] | None) -> list[str] | None:
        """``null`` and an empty list: only the language of the wiki."""
        return list(dict.fromkeys(_one_line("language", name) for name in value or [])) or None

    @field_validator("pageindex_threshold", mode="before")
    @classmethod
    def _no_switch(cls, value: Any) -> Any:
        """``true`` became 1: every PDF would go to PageIndex (#977)."""
        if isinstance(value, bool):
            raise ValueError("must be a number of pages")
        return value

    @field_validator("entity_types")
    @classmethod
    def _writable_types(cls, value: list[str] | None) -> list[str] | None:
        """One that no answer can hold made the settings unreadable (#964)."""
        for item in value or []:
            check_text(item)
        return value


# Single source of truth for the writable config keys (derived from the model
# above so the two never drift).
_KB_CONFIG_WRITABLE_KEYS = set(_KbConfigWritable.model_fields)


class GlobalConfigValues(BaseModel):
    """Raw global-layer values (null where global.yaml is silent)."""

    model: str | None = None
    language: str | None = None
    pageindex_threshold: int | None = None
    entity_types: list[str] | None = None


class GlobalConfigResponse(BaseModel):
    model: str
    language: str
    pageindex_threshold: int
    # Effective global entity-type vocabulary (cleaned; always includes "other").
    entity_types: list[str]
    # Effective KB root that kb_root_dir() would return (env OPENKB_KB_ROOT >
    # global.yaml kb_root > default <config>/kbs). kb_root_env_pinned is True
    # when OPENKB_KB_ROOT is set — a global.yaml kb_root is then ineffective, so
    # the UI can note that editing it won't take effect on this server.
    kb_root: str
    kb_root_env_pinned: bool
    # Global-default credentials read from ~/.config/openkb/.env (the
    # lowest-precedence credential source). openai_api_base is plaintext (a
    # config value, not a secret); has_api_key is a presence flag only — the raw
    # key value is NEVER returned by the API. Mirrors KbConfigResponse.
    openai_api_base: str | None
    has_api_key: bool


class GlobalConfigPatchRequest(BaseModel):
    config: dict[str, Any] | None = None
    # Global-default credentials (mirrors KbConfigPatchRequest). Merge-patch
    # semantics via model_fields_set: an ABSENT field is left unchanged, an
    # explicit null CLEARS it. api_key is a SecretStr so its value never lands
    # in logs/reprs.
    api_key: SecretStr | None = None
    openai_api_base: str | None = None
    # RFC 7386 merge-patch (via model_fields_set): a string SETS global.yaml
    # `kb_root`, an explicit null REMOVES it (revert to the default root), and an
    # absent field leaves it unchanged. NOT a credential — persisted to
    # global.yaml, never the .env. Env OPENKB_KB_ROOT still overrides at runtime.
    kb_root: str | None = None


class KbConfigResponse(BaseModel):
    model: str
    language: str
    # What a page can be read in; the first is `language`.
    languages: list[str]
    pageindex_threshold: int
    # Effective entity-type vocabulary (cleaned; always includes "other").
    entity_types: list[str]
    openai_api_base: str | None
    # The setting of the knowledge base that decides the address (#1088).
    api_base_setting: Literal["gateway_api_base", "litellm: api_base"] | None = None
    # The litellm: block names an address that does not count for this model.
    api_base_block_ignored: bool = False
    has_api_key: bool
    # Additive (non-breaking): which layer supplied each scalar's effective
    # value, and the raw global-layer values for the "继承 · 全局(値)" badge.
    sources: dict[str, Literal["kb", "global", "default"]]
    global_values: GlobalConfigValues


class KbConfigPatchRequest(BaseModel):
    kb: str
    config: dict[str, Any] | None = None
    api_key: SecretStr | None = None
    openai_api_base: str | None = None
