"""Q&A agent for querying the OpenKB knowledge base."""

from __future__ import annotations

from pathlib import Path
from typing import Any, AsyncIterator

from agents import Agent, Runner, ToolOutputImage, ToolOutputText, function_tool

from openkb.agent.ollama_adapter import (
    AttemptResetEvent,
    arun_with_retry,
    is_ollama_backend,
    rewrite_ollama_model,
    run_streamed_with_retry,
)
from openkb.agent.picture_messages import with_picture_messages
from openkb.agent.tools import (
    artifact_event_from_write,
    get_wiki_page_content,
    read_wiki_file,
    read_wiki_files,
    read_wiki_image,
    write_kb_file,
)
from openkb.config import LlmCredentialBundle, resolve_model_settings
from openkb.context_length import context_guard
from openkb.llm_endpoint import llm_route, request_model
from openkb.schema import get_agents_md, is_inside

MAX_TURNS = 50

# Printed on its own line when a streamed attempt fails and is retried (#194).
# Text already written to the terminal cannot be unsent, so the fragment above
# the notice is marked as discarded; the returned answer never contains it.
STREAM_RETRY_NOTICE = "[retrying - the partial text above is discarded]"

# Cap for wiki files pre-loaded into the system prompt (the catalog). The
# prompt rides on EVERY request, so an index.md of a large KB must not balloon
# it (observed: 5.6 MB index.md → 5.2 M chars in the prompt, #199). The cap is
# applied on a line boundary with a truncation notice; the full file remains
# reachable through the read_file tool.
MAX_CATALOG_CHARS = 20_000

_QUERY_INSTRUCTIONS_TEMPLATE = """\
You are OpenKB, a knowledge-base Q&A agent.

HARD RULE: Your answer MUST be based only on content you retrieved using the \
tools below. Never use your training knowledge to fill gaps. If the wiki does \
not contain enough information, say exactly: \
"I could not find information about this in the knowledge base."

{schema_md}

## Search strategy
1. Use the `search` tool with the question's key terms (Chinese and/or
   English) first — it is a BM25-ranked full-text index over the ENTIRE wiki
   and returns candidate pages with snippets in milliseconds. Hits on long
   documents include page numbers you can pass straight to get_page_content.
   If `search` returns no hits or the question is about overall KB scope,
   read index.md to see all documents and concepts with brief summaries.
   Each document is marked (short) or (pageindex) to indicate its type.
2. Read relevant summary pages (summaries/) for document overviews.
   Summaries may omit details — if you need more, follow the summary's
   `full_text` frontmatter field to the source (see step 4).
3. Read concept pages (concepts/) for cross-document synthesis.
4. For "who/what is X" questions about a specific named person, organization,
   place, or product, read the matching page in entities/ first.
5. When you need detailed source document content, each summary page has a
   `full_text` frontmatter field with the path to the original document content:
   - Short documents (doc_type: short): read_file with that path.
   - PageIndex documents (doc_type: pageindex): use get_page_content(doc_name, pages)
     with tight page ranges. The summary shows document tree structure with page
     ranges to help you target. Never fetch the whole document.
6. Source content may reference images. Short-doc .md pages link them
   note-relative (e.g. ![image](images/doc/file.png), resolved from
   wiki/sources/); long-doc JSON page metadata lists them wiki-root-relative
   (e.g. sources/images/doc/file.png). Pass either form as seen to the
   get_image tool — it accepts both.
7. Synthesize a clear, concise, well-cited answer grounded in wiki content.

## Wiki catalog (pre-loaded)

The following index shows everything currently in the wiki. It may be \
truncated to keep the prompt small (a truncation notice says so) — the \
full index.md is always reachable with read_file. Use it to identify \
which pages are relevant, then call read_files to read their full content.

### index.md
{index_md}

## How to answer

You MUST call at least one tool before writing your answer. \
Do not answer from the catalog above alone — always read the full page first.

### Step 1 — Identify relevant pages
Scan the index.md catalog above. Pick every entry that may be relevant to \
the question.

### Step 2 — Load all relevant pages at once
Convert each identified wikilink to a file path by appending ".md". \
The directory prefix is exact — never change it.

Conversion table:
  [[summaries/X]]  →  "summaries/X.md"
  [[concepts/X]]   →  "concepts/X.md"
  [[entities/X]]   →  "entities/X.md"

Collect ALL relevant paths from Step 1, then call read_files ONCE with \
the full list. Do not call read_file or read_files separately for each path.

### Step 3 — Depth-1 link follow (one more read_files call, then stop)
After reading the pages from Step 2, collect every [[wikilink]] in those \
pages and in their "Related" sections. Call read_files ONCE with all of \
those linked paths that are relevant to the question.
This is your depth-1 pass. Do NOT follow any links found in these depth-1 \
pages. Stop here.

### Step 4 — Get the original source text when needed
Check the frontmatter of each summary page you read. It contains a \
"doc_type" field. Use the table below — do not improvise:

| doc_type   | What to do                                                          |
|------------|---------------------------------------------------------------------|
| short      | Call read_file with the path in the "full_text" frontmatter field.  |
| pageindex  | Call get_page_content(doc_name, pages) using the page ranges shown  |
|            | in the summary tree. Keep page ranges tight (only what you need).   |

### Step 5 — Verify before writing
Before writing your answer, confirm:
- Did you call read_file, read_files, or get_page_content at least once?
- Is every fact you are about to state present in the tool output you received?

If either check fails, go back and call the missing tools now.

### Step 6 — Write your answer
Write a thorough, detailed answer that:
- Synthesizes content from ALL pages you read — do not summarize one page \
and ignore the others.
- Explains every concept in full — not just names or one-line descriptions. \
Expand on how things work, why they matter, and how they relate to each other.
- Explicitly cross-references related pages: when two pages share a concept \
or dependency, describe that connection in your answer.
- Never says "refer to page X for more information" or "see X for details" — \
if that page is relevant, you must have already read it and included its \
content above.
- Contains ONLY information from tool output. Do not use training data.
"""


def _read_wiki_section(wiki_root: str, filename: str) -> str:
    """Read a wiki file for pre-loading into the system prompt.

    The content is capped at ``MAX_CATALOG_CHARS`` characters, cut on a line
    boundary, with a truncation notice appended. The system prompt is sent on
    every request, so an oversized index.md must not balloon it (#199); the
    full file stays reachable via the ``read_file`` tool.
    """
    path = Path(wiki_root) / filename
    if not is_inside(path, Path(wiki_root)):
        return f"({filename} not found)"
    text = path.read_text(encoding="utf-8")
    if len(text) <= MAX_CATALOG_CHARS:
        return text
    head = text[:MAX_CATALOG_CHARS]
    cut = head.rfind("\n")
    if cut > 0:
        head = head[:cut]
    return (
        head
        + f"\n({filename} truncated: showing the first {len(head)} of "
        + f"{len(text)} characters — read_file('{filename}') returns the rest)"
    )


def build_query_agent(
    wiki_root: str,
    model: str,
    language: str = "en",
    bundle: "LlmCredentialBundle | None" = None,
) -> Agent:
    """Build and return the Q&A agent."""
    schema_md = get_agents_md(Path(wiki_root))
    index_md = _read_wiki_section(wiki_root, "index.md")
    instructions = _QUERY_INSTRUCTIONS_TEMPLATE.format(
        schema_md=schema_md,
        index_md=index_md,
    )
    instructions += f"\n\nIMPORTANT: Answer in {language} language."

    @function_tool
    def read_file(path: str) -> str:
        """Read a Markdown file from the wiki.
        Args:
            path: File path relative to wiki root (e.g. 'summaries/paper.md').
        """
        return read_wiki_file(path, wiki_root)

    @function_tool
    def read_files(paths: list[str]) -> str:
        """Read multiple Markdown files from the wiki in a single call.
        Use this for the initial batch load (Step 2) and the depth-1 link
        follow (Step 3). Prefer this over calling read_file repeatedly.
        Args:
            paths: List of file paths relative to wiki root
                   (e.g. ['summaries/foo.md', 'concepts/bar.md']).
        """
        return read_wiki_files(paths, wiki_root)

    @function_tool
    def get_page_content(doc_name: str, pages: str) -> str:
        """Get text content of specific pages from a PageIndex (long) document.
        Only use for documents with doc_type: pageindex. For short documents,
        use read_file instead.
        Args:
            doc_name: Document name (e.g. 'attention-is-all-you-need').
            pages: Page specification (e.g. '3-5,7,10-12').
        """
        return get_wiki_page_content(doc_name, pages, wiki_root)

    @function_tool
    def search(query: str, limit: int = 8) -> str:
        """Full-text keyword search over the entire wiki (BM25-ranked FTS5).

        Fast first step: returns candidate pages with snippets. Supports
        Chinese and English terms (CJK is bigram-indexed). Multi-word queries
        are ANDed (falls back to OR when nothing matches). Then verify by
        reading the actual pages with read_file / get_page_content.

        Args:
            query: Keywords, e.g. 'ETA 川普 豁免' or 'transformer attention'.
            limit: Max hits (default 8).
        """
        from openkb.fts import format_hits
        from openkb.fts import search as fts_search

        kb_dir = Path(wiki_root).parent
        try:
            return format_hits(fts_search(kb_dir, query, limit=limit))
        except Exception as exc:  # never break the agent loop on FTS issues
            return f"Full-text search unavailable ({exc}). Navigate via index.md instead."

    @function_tool
    def get_image(image_path: str) -> ToolOutputImage | ToolOutputText:
        """View an image from the wiki.

        Use when a question asks about a specific figure, chart, or diagram
        you'd need to see to answer accurately.

        Args:
            image_path: Image path as it appears in the content — either
                wiki-root-relative ('sources/images/doc/p1_img1.png') or
                note-relative as used in sources/ .md pages
                ('images/doc/p1_img1.png').
        """
        result = read_wiki_image(image_path, wiki_root)
        if result["type"] == "image":
            return ToolOutputImage(image_url=result["image_url"])
        return ToolOutputText(text=result["text"])

    @function_tool
    def list_directory(directory: str) -> str:
        """List all .md files in a wiki subdirectory.
        Use this when unsure which files exist before calling read_file.
        Args:
            directory: Subdirectory name, one of: summaries, concepts, entities, explorations.
        """
        from openkb.agent.tools import list_wiki_files

        return list_wiki_files(directory, wiki_root)

    from agents.model_settings import ModelSettings

    if bundle is not None:
        model_settings = {
            "parallel_tool_calls": (
                bundle.parallel_tool_calls if bundle.parallel_tool_calls_explicit else False
            ),
            "extra_headers": bundle.extra_headers or None,
            "extra_args": {"timeout": bundle.timeout} if bundle.timeout is not None else None,
        }
    else:
        model_settings = resolve_model_settings()

    return Agent(
        name="wiki-query",
        hooks=context_guard(model, bundle),
        instructions=instructions,
        tools=[search, read_file, read_files, list_directory, get_page_content, get_image],
        model=f"litellm/{rewrite_ollama_model(request_model(model, bundle))}",
        model_settings=ModelSettings(**model_settings),
    )


def _apart(before: list[str], text: str) -> str:
    """*text*, with an empty line in front if it would run into *before*.

    For the first text after a tool call: the model starts a new message there
    and writes no space of its own.
    """
    if before and not before[-1][-1].isspace() and not text[0].isspace():
        return "\n\n" + text
    return text


def _resolve_tool_call_id(raw_item: Any) -> str | None:
    """Resolve a tool call's correlation id exactly as the Agents SDK's
    ``ToolCallItem.call_id`` / ``ToolCallOutputItem.call_id`` property does:
    prefer ``call_id``, fall back to ``id``, dict-aware.

    The ChatCompletions/LiteLLM path emits only ``id`` (no ``call_id``) on the
    output item, so without the ``id`` fallback the key written on the
    ``tool_call`` side and the key read on the ``tool_call_output_item`` side
    disagree, ``pending_calls.pop`` misses, and the ``output/*.html`` artifact
    card silently never fires. Deriving the key with this one helper on BOTH
    sides keeps them aligned.
    """
    if isinstance(raw_item, dict):
        return raw_item.get("call_id") or raw_item.get("id")
    return getattr(raw_item, "call_id", None) or getattr(raw_item, "id", None)


async def iter_agent_response_events(
    agent: Agent,
    input_data: str | list[dict[str, Any]],
    *,
    max_turns: int = MAX_TURNS,
    run_config: Any = None,
    config: dict | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Yield non-TTY events for a streamed agent response.

    The CLI renders these events to stdout; the REST API serializes the same
    events as SSE. Events: ``{"event": "delta", "data": {"text": ...}}`` for
    each response-text delta, ``{"event": "tool_call", "data": {...}}`` for
    tool invocations, and a final ``{"event": "final", "data": {"answer": ...,
    "history": [...]}}`` carrying the complete answer and reusable Agents SDK
    history. When a streamed attempt fails and is retried (Ollama tool-name
    hallucination), ``{"event": "reset", "data": {"attempt": N, "reason":
    "retry"}}`` is yielded: every ``delta``/``tool_call`` before it belongs to
    the failed attempt and must be discarded by the receiver. The ``final``
    answer holds only the attempt that finished (#194).
    """
    from agents import RawResponsesStreamEvent, RunItemStreamEvent
    from openai.types.responses import ResponseTextDeltaEvent

    run_config = with_picture_messages(run_config)
    if is_ollama_backend(getattr(agent, "model", "")):
        result = run_streamed_with_retry(
            agent,
            input_data,
            max_turns=max_turns,
            run_config=run_config,
            config=config,
        )
    else:
        result = Runner.run_streamed(agent, input_data, max_turns=max_turns, run_config=run_config)
    collected: list[str] = []
    pending_calls: dict[str, tuple[str, str]] = {}
    after_tool = False

    async for event in result.stream_events():
        if isinstance(event, AttemptResetEvent):
            collected.clear()
            pending_calls.clear()
            yield {"event": "reset", "data": {"attempt": event.attempt, "reason": "retry"}}
        elif isinstance(event, RawResponsesStreamEvent):
            if isinstance(event.data, ResponseTextDeltaEvent):
                text = event.data.delta
                if text:
                    if after_tool:
                        text, after_tool = _apart(collected, text), False
                    collected.append(text)
                    yield {"event": "delta", "data": {"text": text}}
        elif isinstance(event, RunItemStreamEvent):
            item = event.item
            if item.type == "tool_call_item":
                after_tool = True
                raw_item = item.raw_item
                name = getattr(raw_item, "name", "?")
                arguments = getattr(raw_item, "arguments", "") or ""
                call_id = _resolve_tool_call_id(raw_item)
                if call_id:
                    pending_calls[call_id] = (name, arguments)
                yield {"event": "tool_call", "data": {"name": name, "arguments": arguments}}
            elif item.type == "tool_call_output_item":
                raw_item = item.raw_item
                call_id = _resolve_tool_call_id(raw_item)
                name, arguments = (
                    pending_calls.pop(call_id, ("", "")) if isinstance(call_id, str) else ("", "")
                )
                payload = artifact_event_from_write(
                    name, arguments, str(getattr(item, "output", "") or "")
                )
                if payload is not None:
                    yield {"event": "artifact", "data": payload}

    answer = "".join(collected).strip()
    if not answer:
        answer = (result.final_output or "").strip()
    yield {
        "event": "final",
        "data": {
            "answer": answer,
            "history": result.to_input_list(),
        },
    }


def build_chat_agent(
    kb_dir: Path,
    model: str,
    language: str = "en",
    bundle: "LlmCredentialBundle | None" = None,
) -> Agent:
    """Build the chat agent: query agent + a write tool restricted to
    ``<kb>/wiki/explorations/**`` and ``<kb>/output/**`` + a ``ShellTool``
    advertising locally-installed Anthropic-style skills.

    This is the variant used by the interactive ``openkb chat`` REPL so users
    can iterate on generated artifacts (e.g. ``output/skills/<name>/``) via
    natural-language follow-ups without giving the agent unrestricted write
    access to the wiki.

    Skill discovery: ``openkb/agent/skills.scan_local_skills`` looks in
    ``<kb>/skills/``, ``~/.openkb/skills/``, ``~/.claude/skills/`` for
    ``SKILL.md`` files. Any found skill is exposed to the agent via
    ``ShellTool.environment.skills`` so the model can ``cat`` the skill body
    and follow its instructions when the user's request matches.
    """
    wiki_root = str(kb_dir / "wiki")
    kb_root = str(kb_dir)
    base = build_query_agent(wiki_root, model, language=language, bundle=bundle)

    @function_tool
    def write_file(path: str, content: str) -> str:
        """Write a text file under the KB.

        Allowed paths (relative to KB root):
          * ``wiki/explorations/**`` — chat-derived notes.
          * ``output/**``            — generator artifacts (skills, etc.).

        Any other path is rejected. Parent directories are created.

        Args:
            path: File path relative to KB root
                (e.g. ``"output/skills/demo/SKILL.md"``).
            content: Full text content to write (overwrites if file exists).
        """
        return write_kb_file(path, content, kb_root)

    extra_tools: list = [write_file]
    skill_instructions_addendum = ""

    # Skill discovery via function tools. The agents SDK has a richer
    # ``ShellTool``+``ShellToolLocalSkill`` mechanism for this, but those
    # are OpenAI Responses-API hosted tools; LiteLLM routes through
    # ChatCompletions which rejects hosted tools. So we use plain
    # ``function_tool`` primitives that work with any LiteLLM-routed model.
    from openkb.agent.skills import scan_local_skills

    skills = scan_local_skills(kb_dir)
    skill_index = {s["name"]: s for s in skills}

    if skill_index:
        skill_list_text = _format_skill_list(skills)

        @function_tool
        def list_skills() -> str:
            """List skills available in this environment.

            Returns a text catalog of installed Anthropic-style skills.
            Each entry has a name and a one-line description; use the
            description to decide whether the skill matches the user's
            request, then call ``read_skill(name)`` to load its body.
            """
            return skill_list_text

        @function_tool
        def read_skill(name: str) -> str:
            """Read a skill's ``SKILL.md`` body.

            Call this once you've decided a skill matches the user's
            request. The returned text is the full skill instructions
            (frontmatter stripped). Follow it as your working method
            and write outputs via the ``write_file`` tool.

            Args:
                name: skill name as listed by ``list_skills``.
            """
            entry = skill_index.get(name)
            if entry is None:
                return f"Unknown skill: {name!r}. Call list_skills() to see available skills."
            md_path = Path(entry["path"]) / "SKILL.md"
            try:
                text = md_path.read_text(encoding="utf-8")
            except OSError as exc:
                return f"Could not read {md_path}: {exc}"
            # Strip frontmatter, return body only.
            from openkb.agent.skills import _parse_frontmatter

            _, body = _parse_frontmatter(text)
            return body

        extra_tools.extend([list_skills, read_skill])

        # Build the prompt addendum listing skill names + descriptions
        # right inside the system prompt so the model sees them up front
        # and knows what to look for, even before deciding to call
        # list_skills(). This is the difference between "agent
        # eventually discovers skills" and "agent treats skill use as
        # the default for matching requests".
        skill_lines = []
        for s in skills:
            desc_one_line = " ".join(s["description"].split())
            skill_lines.append(f"- **{s['name']}** — {desc_one_line}")
        skill_instructions_addendum = (
            "\n\n## Available skills\n\n"
            "The following Anthropic-style skill packages are installed in "
            "this environment. **When a user request matches a skill's "
            "description (e.g. 'make a deck', 'generate slides', 'draft a "
            "report'), you MUST call `read_skill(name)` to load that "
            "skill's full instructions and follow them strictly** — do not "
            "freestyle the output format if a skill covers it.\n\n"
            + "\n".join(skill_lines)
            + "\n\nIf no listed skill matches the request, proceed with "
            "your default tools."
        )

    new_instructions = (base.instructions or "") + skill_instructions_addendum
    return base.clone(
        tools=[*base.tools, *extra_tools],
        instructions=new_instructions,
    )


def _format_skill_list(skills: list[dict[str, str]]) -> str:
    """Render the skill catalog as a compact text block for the agent."""
    if not skills:
        return "No skills installed."
    lines = [f"{len(skills)} skill(s) available:\n"]
    for s in skills:
        lines.append(f"- {s['name']}")
        # Indent description; keep it one paragraph so the agent reads it fast.
        desc = " ".join(s["description"].split())
        lines.append(f"    {desc}")
    lines.append("\nTo use a skill, call read_skill(name) and follow its instructions.")
    return "\n".join(lines)


async def run_query(
    question: str,
    kb_dir: Path,
    model: str,
    stream: bool = False,
    *,
    run_config: Any = None,
    bundle: LlmCredentialBundle | None = None,
) -> str:
    """Run a Q&A query against the knowledge base.

    Args:
        question: The user's question.
        kb_dir: Root of the knowledge base.
        model: LLM model name.
        stream: If True, print response tokens to stdout as they arrive.

    Returns:
        The agent's final answer as a string.
    """
    import sys

    from agents import RawResponsesStreamEvent, RunItemStreamEvent
    from openai.types.responses import ResponseTextDeltaEvent

    from openkb.config import resolve_effective_config

    config = resolve_effective_config(kb_dir)[0]
    language: str = config.get("language", "en")

    wiki_root = str(kb_dir / "wiki")

    model = request_model(model, bundle)
    agent = build_query_agent(wiki_root, model, language=language, bundle=bundle)

    run_config = with_picture_messages(run_config)
    if not stream:
        if is_ollama_backend(model):
            result = await arun_with_retry(
                agent,
                question,
                max_turns=MAX_TURNS,
                run_config=run_config,
                config=config,
            )
        else:
            result = await Runner.run(agent, question, max_turns=MAX_TURNS, run_config=run_config)
        return result.final_output or ""

    import os

    use_color = sys.stdout.isatty() and not os.environ.get("NO_COLOR", "")

    from openkb.agent.chat import (
        _build_style,
        _fmt,
        _format_tool_line,
    )

    style = _build_style(use_color)

    last_was_text = False
    need_blank_before_text = False
    if is_ollama_backend(model):
        result = run_streamed_with_retry(
            agent,
            question,
            max_turns=MAX_TURNS,
            run_config=run_config,
            config=config,
        )
    else:
        result = Runner.run_streamed(agent, question, max_turns=MAX_TURNS, run_config=run_config)
    collected: list[str] = []
    try:
        async for event in result.stream_events():
            if isinstance(event, AttemptResetEvent):
                # The failed attempt's text is already on the terminal: mark
                # it as discarded and keep it out of the returned answer.
                collected.clear()
                sys.stdout.write(("\n" if last_was_text else "") + STREAM_RETRY_NOTICE + "\n")
                sys.stdout.flush()
                last_was_text = False
                need_blank_before_text = False
            elif isinstance(event, RawResponsesStreamEvent):
                if isinstance(event.data, ResponseTextDeltaEvent):
                    text = event.data.delta
                    if text:
                        collected.append(
                            _apart(collected, text) if need_blank_before_text else text
                        )
                        if need_blank_before_text:
                            sys.stdout.write("\n")
                            need_blank_before_text = False
                        last_was_text = True
                        sys.stdout.write(text)
                        sys.stdout.flush()
            elif isinstance(event, RunItemStreamEvent):
                item = event.item
                if item.type == "tool_call_item":
                    if last_was_text:
                        sys.stdout.write("\n")
                        sys.stdout.flush()
                        last_was_text = False
                    raw_item = item.raw_item
                    name = getattr(raw_item, "name", "?")
                    args = getattr(raw_item, "arguments", "") or ""
                    _fmt(style, ("class:tool", _format_tool_line(name, args) + "\n"))
                    need_blank_before_text = True
                elif item.type == "tool_call_output_item":
                    pass
    finally:
        print()
    return "".join(collected) if collected else result.final_output or ""


def build_run_config_from_bundle(model: str, bundle: "LlmCredentialBundle | None") -> Any:
    """Build an Agents-SDK `RunConfig` from a credential bundle.

    When *bundle* is `None` (CLI path), returns `None` so the runner falls
    back to the default provider (process-wide `litellm.api_key` / env vars).
    When a bundle is supplied, a dedicated `LitellmModel` instance is created
    with the per-KB `api_key` and `base_url` so concurrent requests on the
    shared event-loop thread never read each other's credentials.

    The model is passed to `LitellmModel` *verbatim* (e.g. ``openai/gpt-4o``)
    because `LitellmModel` feeds it straight to ``litellm.acompletion``. The
    ``litellm/`` prefix is an Agent-layer convention to select the backend and
    must NOT be added here -- doing so yields ``litellm/openai/...`` which
    litellm rejects as an unknown provider.
    """
    if bundle is None:
        return None
    from agents import ModelSettings, RunConfig
    from agents.extensions.models.litellm_model import LitellmModel

    route = llm_route(model, bundle)
    litellm_model = LitellmModel(
        model=rewrite_ollama_model(route.model),
        base_url=route.api_base,
        api_key=route.api_key,
    )
    # The settings of the agent stay; the runner adds these arguments to them.
    settings = ModelSettings(extra_args=route.extra) if route.extra else None
    return RunConfig(model=litellm_model, model_settings=settings)
