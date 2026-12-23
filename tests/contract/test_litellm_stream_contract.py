"""Contract tests against real ``litellm`` 1.98.0 stream chunks.

The mock-based suite never feeds a real ``ModelResponseStream`` to
``_merge_stream_chunks`` (fakes are MagicMocks exposing BOTH ``.message`` and
``.delta``), so an inverted chunk guard survives every test — QA proved this
with mutation L1 on ``origin/dev`` = ``a9c87bc`` (#227). These tests build the
chunks exactly as litellm emits them (``StreamingChoices`` with ``.delta`` and
no ``.message``) and pin the merge contract offline.
"""

from __future__ import annotations

import litellm
import pytest
from litellm.types.utils import Delta, ModelResponse, ModelResponseStream, StreamingChoices

from openkb.agent import compiler

pytestmark = pytest.mark.contract

_MESSAGES = [{"role": "user", "content": "hi"}]


def _chunk(
    content: str, *, role: str | None = None, finish_reason: str | None = None
) -> ModelResponseStream:
    """One real stream chunk, in the shape litellm actually emits."""
    delta = Delta(content=content) if role is None else Delta(role=role, content=content)
    choice = (
        StreamingChoices(index=0, delta=delta)
        if finish_reason is None
        else StreamingChoices(index=0, delta=delta, finish_reason=finish_reason)
    )
    return ModelResponseStream(id="c1", model="gpt-x", choices=[choice])


def test_streaming_choices_carry_delta_and_no_message():
    """Pin the real chunk shape behind the guard at compiler.py:505.

    The "single chunk with ``.message``" shortcut in ``_merge_stream_chunks``
    exists for test doubles only — a pinned litellm chunk has ``.delta`` and no
    ``.message``, so the shortcut can never fire on a real stream.
    """
    choice = _chunk("Hello ", role="assistant").choices[0]
    assert isinstance(choice, StreamingChoices)
    assert hasattr(choice, "delta")
    assert not hasattr(choice, "message")


def test_merge_single_real_chunk_returns_a_model_response():
    merged = compiler._merge_stream_chunks([_chunk("Hello ", role="assistant")], _MESSAGES)
    assert isinstance(merged, ModelResponse)
    assert merged.choices[0].message.content == "Hello "


def test_merge_two_real_chunks_returns_a_model_response():
    chunks = [
        _chunk("Hello ", role="assistant"),
        _chunk("world", finish_reason="stop"),
    ]
    merged = compiler._merge_stream_chunks(chunks, _MESSAGES)
    assert isinstance(merged, ModelResponse)
    assert merged.choices[0].message.content == "Hello world"


def test_real_chunks_are_merged_via_stream_chunk_builder(monkeypatch):
    """Real chunks must route through ``litellm.stream_chunk_builder``.

    This is the call mutation L1 inverted (the guard returning the raw chunk
    instead); with a real single chunk the guard must NOT take the
    test-double shortcut.
    """
    chunk = _chunk("Hello ", role="assistant")
    calls: list = []
    real_builder = litellm.stream_chunk_builder

    def spy(chunks, messages=None, **kwargs):
        calls.append((chunks, messages))
        return real_builder(chunks, messages=messages, **kwargs)

    monkeypatch.setattr(litellm, "stream_chunk_builder", spy)
    merged = compiler._merge_stream_chunks([chunk], _MESSAGES)
    assert len(calls) == 1
    assert calls[0][0] == [chunk]
    assert calls[0][1] is _MESSAGES
    assert isinstance(merged, ModelResponse)
    assert merged.choices[0].message.content == "Hello "
