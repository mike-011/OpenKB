"""The ``context_length:`` option: how much OpenKB CE may send in one request.

A limit inside OpenKB CE only. It is never sent to the model server: the
administrator sets the length there and writes the same number, or a smaller
one, here. A request that would be longer is refused before it is sent, and a
document that does not fit is refused when it is added (#708).
"""

from __future__ import annotations

import logging
import re
import threading
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterator, NoReturn

import litellm
import pymupdf
from agents import AgentHooks
from litellm.integrations.custom_logger import CustomLogger

from openkb.add_failure import TooLong
from openkb.library_lock import uses_pymupdf
from openkb.model_lookup import stop_model_lookups

stop_model_lookups()

logger = logging.getLogger(__name__)

MIN_CONTEXT_LENGTH = 8192

# Tokens are estimated: the model's own tokenizer is usually not available here.
_ESTIMATE_MARGIN = 1.1
# Llama 2 and Code Llama share a small vocabulary and need more tokens than the estimate.
# The factor rests on published numbers for English: about 3.2 characters a token, where
# Llama 3 has about 4. It is not measured for code or for other languages.
_LLAMA_2 = re.compile(r"llama-?v?2(?!\d)|code-?llama", re.IGNORECASE)
_LLAMA_2_MARGIN = _ESTIMATE_MARGIN * 1.25
# The context holds the prompt and the answer, so every request leaves room for one.
_ANSWER_TOKENS = 2048
# The requests after the first one repeat the document and add its summary and
# more instructions, so a document leaves twice as much.
_DOCUMENT_RESERVE = 2 * _ANSWER_TOKENS

# How PageIndex cuts a long PDF: groups of pages of up to 20,000 tokens (fixed
# in its ``page_list_to_group_text``), and sections that it does not divide
# further while they span at most 11 pages (``max_page_num_each_node`` = 10).
_PAGEINDEX_GROUP_TOKENS = 20_000
_PAGEINDEX_SECTION_PAGES = 11


def resolve_context_length(config: dict) -> int | None:
    """Resolve ``context_length:``; ``None`` when it is unset or unusable."""
    value = config.get("context_length")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < MIN_CONTEXT_LENGTH:
        logger.warning(
            "config: 'context_length' must be a whole number of tokens, at least %d "
            "(for example 65536), got %r — ignoring it.",
            MIN_CONTEXT_LENGTH,
            value,
        )
        return None
    return value


# Set from the config by the CLI (cli._setup_llm_key), like the timeout. REST
# requests carry their own value in the credential bundle instead.
_runtime_context_length: int | None = None


def set_context_length(value: int | None) -> None:
    """Set the process-wide context length; ``None`` clears it."""
    global _runtime_context_length
    _runtime_context_length = value


def get_context_length(bundle=None) -> int | None:
    """The configured context length of this request, or ``None``."""
    return bundle.context_length if bundle is not None else _runtime_context_length


def limit_text(length: int) -> str:
    """Name the limit and where to change it."""
    return f"context_length {length} in config.yaml"


def _room(length: int, reserve: int, model: str) -> int:
    """How many estimated tokens fit next to *reserve*, with the margin."""
    margin = _LLAMA_2_MARGIN if _LLAMA_2.search(model) else _ESTIMATE_MARGIN
    return int((length - reserve) / margin)


def _too_long(
    tokens: int, length: int, reserve: int, model: str, advice: str, name: str = ""
) -> litellm.ContextWindowExceededError:
    """The error for a request over the limit, with a text that is safe to show."""
    room = _room(length, reserve, model)
    text = (
        f"it needs about {tokens} tokens in one request (a rough estimate), but at most "
        f"{room} fit into {limit_text(length)} next to the answer and a margin; {advice}"
    )
    message = f"Not processed: {name}: {text}" if name else text
    error = litellm.ContextWindowExceededError(message=message, model=model, llm_provider="")
    error.message = message  # without the class names that LiteLLM puts in front
    numbers = {"size": tokens, "limit": room, "context_length": length}
    error.too_long = TooLong(text, numbers)  # type: ignore[attr-defined]
    return error


def _refuse_if_longer(
    tokens: int, length: int, model: str, advice: str = "raise context_length"
) -> None:
    if tokens > _room(length, _ANSWER_TOKENS, model):
        raise _too_long(tokens, length, _ANSWER_TOKENS, model, advice)


def ensure_fits(model: str, messages: list[dict], bundle=None) -> None:
    """Raise ``ContextWindowExceededError`` when *messages* are too long.

    Does nothing unless ``context_length`` is set.
    """
    length = get_context_length(bundle)
    if length is not None:
        _refuse_if_longer(litellm.token_counter(model=model, messages=messages), length, model)


def _texts(value: Any) -> Iterator[str]:
    """Every string in agent input items, except embedded images."""
    if isinstance(value, str):
        if not value.startswith("data:"):
            yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _texts(item)


class _ContextGuard(AgentHooks):
    """Checks every request of an agent: question, history and pages read."""

    def __init__(self, model: str, length: int) -> None:
        self.model = model
        self.length = length

    async def on_llm_start(self, context, agent, system_prompt, input_items) -> None:
        text = "\n".join(_texts([system_prompt or "", input_items]))
        tokens = litellm.token_counter(model=self.model, text=text)
        advice = "ask a narrower question or start a new chat"
        _refuse_if_longer(tokens, self.length, self.model, advice)


def context_guard(model: str, bundle=None) -> AgentHooks | None:
    """Agent hooks that enforce ``context_length``; ``None`` when it is unset."""
    length = get_context_length(bundle)
    return None if length is None else _ContextGuard(model, length)


def _refuse(name: str, tokens: int, length: int, model: str) -> NoReturn:
    advice = "split the document, or raise the length on the model server and in config.yaml"
    raise _too_long(tokens, length, _DOCUMENT_RESERVE, model, advice, name)


def refuse_long_document(name: str, text: str, length: int | None, model: str) -> None:
    """Refuse a document whose *text*, with the instructions around it, does not fit."""
    if length is None:
        return
    tokens = litellm.token_counter(model=model, text=text)
    if tokens > _room(length, _DOCUMENT_RESERVE, model):
        _refuse(name, tokens, length, model)


@uses_pymupdf
def _page_texts(pdf: Path) -> list[str]:
    with pymupdf.open(str(pdf)) as doc:
        return [page.get_text() for page in doc]


def refuse_long_pdf(name: str, pdf: Path, length: int | None, model: str) -> None:
    """Refuse a long PDF when a piece that PageIndex sends may not fit.

    The size of the whole PDF does not matter: PageIndex never sends it at once.
    """
    if length is None:
        return
    pages = [litellm.token_counter(model=model, text=text) for text in _page_texts(pdf)]
    section = max(
        (sum(pages[start : start + _PAGEINDEX_SECTION_PAGES]) for start in range(len(pages))),
        default=0,
    )
    piece = max(section, min(sum(pages), _PAGEINDEX_GROUP_TOKENS))
    if piece > _room(length, _DOCUMENT_RESERVE, model):
        _refuse(name, piece, length, model)


_request_sizes: ContextVar[list[int] | None] = ContextVar("openkb_request_sizes", default=None)


class _RequestSizes(CustomLogger):
    """Notes the size of requests made inside a library, which we cannot refuse."""

    def log_pre_api_call(self, model, messages, kwargs) -> None:
        sizes = _request_sizes.get()
        if sizes is not None:
            sizes.append(litellm.token_counter(model=model, messages=messages))


_size_logger = _RequestSizes()


# For every change of ``litellm.callbacks``: two at once would each write a list without
# the logger of the other.
callbacks_lock = threading.Lock()


def add_own_logger(logger: CustomLogger) -> None:
    """Add a logger of OpenKB to those of the user, whose setting can also be a mapping or a set."""
    with callbacks_lock:
        if logger not in (litellm.callbacks or ()):
            litellm.callbacks = [*(litellm.callbacks or ()), logger]


def watch_requests(length: int | None) -> None:
    """Note the size of every request from now on, for ``refuse_cut_requests``."""
    if length is not None:
        add_own_logger(_size_logger)
    _request_sizes.set(None if length is None else [])


def refuse_cut_requests(name: str, length: int | None, model: str) -> None:
    """Refuse a document when a request since ``watch_requests`` was too long.

    PageIndex answers an error with ten retries and an empty section, so its
    requests cannot be refused one by one. The document is refused afterwards.
    """
    largest = max(_request_sizes.get() or [0])
    _request_sizes.set(None)
    if length is not None and largest > _room(length, _ANSWER_TOKENS, model):
        _refuse(name, largest, length, model)
