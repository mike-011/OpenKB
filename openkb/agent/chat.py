"""Interactive multi-turn chat REPL for the OpenKB knowledge base.

Builds on the single-shot Q&A agent in ``openkb.agent.query`` and keeps
conversation state in ``ChatSession``. Uses prompt_toolkit for the input
line (history, editing, bottom toolbar) and streams responses directly to
stdout to preserve the existing ``query`` visual.
"""

from __future__ import annotations

import asyncio
import functools
import os
import re
import signal
import sys
import time
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Coroutine, ParamSpec, TypeVar

import portalocker
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion, PathCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.shortcuts import CompleteStyle, print_formatted_text
from prompt_toolkit.styles import Style

from openkb import frontmatter
from openkb.agent.chat_session import ChatSession, keep_unfinished_turn
from openkb.agent.query import (
    MAX_TURNS,
    STREAM_RETRY_NOTICE,
    build_chat_agent,
    iter_agent_response_events,
)
from openkb.config import LlmCredentialBundle
from openkb.error_logins import shown_error
from openkb.locks import atomic_write_text
from openkb.log import append_log
from openkb.safe_names import JOINERS, blank_unsafe

_STYLE_DICT: dict[str, str] = {
    "prompt": "bold #5fa0e0",
    "bottom-toolbar": "noreverse nobold #8a8a8a bg:default",
    "toolbar": "noreverse nobold #8a8a8a bg:default",
    "toolbar.session": "noreverse #8a8a8a bg:default bold",
    "header": "#8a8a8a",
    "header.title": "bold #5fa0e0",
    "tool": "#a8a8a8",
    "tool.name": "#a8a8a8 bold",
    "slash.ok": "ansigreen",
    "slash.help": "#8a8a8a",
    "error": "ansired bold",
    "resume.turn": "#5fa0e0",
    "resume.user": "bold",
    "resume.assistant": "#8a8a8a",
    # Completion menu — lightweight, no heavy background
    "completion-menu": "bg:default #8a8a8a",
    "completion-menu.completion": "bg:default #d0d0d0",
    "completion-menu.completion.current": "bg:#3a3a3a #ffffff bold",
    "completion-menu.meta.completion": "bg:default #6a6a6a",
    "completion-menu.meta.completion.current": "bg:#3a3a3a #8a8a8a",
}

_HELP_TEXT = (
    "Commands:\n"
    "  /exit          Exit (Ctrl-D also works)\n"
    "  /clear         Start a fresh session (current one is kept on disk)\n"
    "  /save [name]   Export transcript to wiki/explorations/\n"
    "  /status        Show knowledge base status\n"
    "  /list          List all documents in the knowledge base\n"
    "  /lint          Lint the knowledge base\n"
    "  /add <path>    Add a document or directory to the knowledge base\n"
    '  /skill new <name> "<intent>"   Compile a skill from the wiki\n'
    '  /deck new [--critique] [--skill <name>] <name> "<intent>"   Generate an HTML deck from the wiki\n'
    "  /critique <path-to-html>   Run html-critic skill on a file (CSS bugs, layout, self-containment)\n"
    "  /help          Show this"
)

_SIGINT_EXIT_WINDOW = 2.0

# The read-only tools whose calls are recorded into a chat turn's persisted
# trace. Mirrors the frontend's toolCallSource whitelist (chat.ts): these are
# the only tool reads the UI renders, and limiting the trace to them keeps a
# non-read tool's large arguments (e.g. write_file's full file `content`) out
# of the session JSON and off the restore wire.
_TRACE_READ_TOOLS = frozenset({"read_file", "get_page_content"})


def _use_color(force_off: bool) -> bool:
    if force_off:
        return False
    if os.environ.get("NO_COLOR", ""):
        return False
    if not sys.stdout.isatty():
        return False
    return True


def _build_style(use_color: bool) -> Style:
    return Style.from_dict(_STYLE_DICT if use_color else {})


def _fmt(style: Style, *fragments: tuple[str, str]) -> None:
    # prompt_toolkit's print_formatted_text constructs a Win32Output on
    # Windows that requires a real console handle, raising
    # NoConsoleScreenBufferError when stdout is a pipe, file, or captured
    # subprocess stream. Fall back to plain text when the output isn't a
    # usable console.
    if not _use_color(force_off=False):
        for _, text in fragments:
            sys.stdout.write(text)
        sys.stdout.flush()
        return
    print_formatted_text(FormattedText(list(fragments)), style=style, end="")


def _format_tool_line(name: str, args: str, width: int = 78) -> str:
    args = args or ""
    args = args.replace("\n", " ")
    base = f"  \u00b7 {name}({args})"
    if len(base) > width:
        base = base[: width - 1] + "\u2026"
    return base


def _extract_preview(text: str, limit: int = 150) -> str:
    text = " ".join((text or "").strip().split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "\u2026"


def _openkb_version() -> str:
    from openkb.version import version_string

    return version_string()


def _display_kb_dir(kb_dir: Path) -> str:
    home = str(Path.home())
    s = str(kb_dir)
    if s == home:
        return "~"
    if s.startswith(home + "/"):
        return "~" + s[len(home) :]
    return s


def _print_header(session: ChatSession, kb_dir: Path, style: Style) -> None:
    disp_dir = _display_kb_dir(kb_dir)
    version = _openkb_version()
    version_suffix = f" {version}\n" if version else "\n"
    print()
    _fmt(
        style,
        ("class:header.title", "OpenKB Chat"),
        ("class:header", version_suffix),
    )
    _fmt(
        style,
        (
            "class:header",
            f"{disp_dir} \u00b7 {session.model} \u00b7 session {session.id}\n",
        ),
    )
    _fmt(
        style,
        (
            "class:header",
            "Type /help for commands, Ctrl-D to exit, Ctrl-C to abort current response.\n",
        ),
    )
    print()


def _print_resume_view(session: ChatSession, style: Style) -> None:
    from openkb.agent.chat_session import unfinished_note

    turns = list(zip(session.user_turns, session.assistant_texts))
    if not turns:
        return
    total = len(turns)
    if total > 5:
        omitted = total - 5
        _fmt(
            style,
            ("class:header", f"... {omitted} earlier turn(s) omitted\n"),
        )
        turns = turns[-5:]
        start = omitted + 1
    else:
        start = 1

    _fmt(
        style,
        ("class:header", f"Resumed session  {total} turn(s)\n"),
    )
    for i, (u, a) in enumerate(turns, start):
        _fmt(
            style,
            ("class:resume.turn", f"[{i}] "),
            ("class:resume.user", f">>> {u}\n"),
        )
        if a:
            preview = _extract_preview(a, 180)
            extra = ""
            if len(a) > len(preview):
                extra = f"  ({len(a)} chars)"
            _fmt(
                style,
                ("class:resume.turn", f"[{i}] "),
                ("class:resume.assistant", f"    {preview}{extra}\n"),
            )
        if note := unfinished_note(session, i - 1):
            _fmt(style, ("class:resume.turn", f"[{i}]     ({note})\n"))
    print()


def _bottom_toolbar(session: ChatSession) -> FormattedText:
    return FormattedText(
        [
            ("class:toolbar", " session "),
            ("class:toolbar.session", session.id),
            (
                "class:toolbar",
                f"  {session.turn_count} turn(s)  {session.model} ",
            ),
        ]
    )


_SLASH_COMMANDS: list[tuple[str, str]] = [
    ("/exit", "Exit (Ctrl-D also works)"),
    ("/quit", "Exit (alias)"),
    ("/help", "Show available commands"),
    ("/clear", "Start a fresh session"),
    ("/save", "Export transcript to wiki/explorations/"),
    ("/status", "Show knowledge base status"),
    ("/list", "List all documents"),
    ("/lint", "Lint the knowledge base"),
    ("/add", "Add a document or directory"),
    ("/skill", 'Compile a skill (try `/skill new <name> "intent"`)'),
    ("/deck", 'Generate a deck (try `/deck new <name> "intent"`)'),
    ("/critique", "Run html-critic skill on a file (e.g. `/critique output/decks/foo/index.html`)"),
]


class _ChatCompleter(Completer):
    """Complete slash commands and file paths after /add."""

    def __init__(self) -> None:
        self._path_completer = PathCompleter(expanduser=True)

    def get_completions(self, document: Document, complete_event: Any) -> Any:
        text = document.text_before_cursor

        # After "/add ", complete file paths (skip dotfiles)
        if text.lstrip().lower().startswith("/add "):
            path_text = text.lstrip()[5:]
            # Strip leading quote so PathCompleter resolves the real path
            quote_char = ""
            if path_text and path_text[0] in ("'", '"'):
                quote_char = path_text[0]
                path_text = path_text[1:]
            path_doc = Document(path_text, len(path_text))
            for c in self._path_completer.get_completions(path_doc, complete_event):
                # Hide dotfiles unless the user explicitly typed a dot
                basename = c.text.lstrip("/")
                if basename.startswith(".") and not path_text.rpartition("/")[2].startswith("."):
                    continue
                # Append closing quote for files; skip for directories so
                # the user can keep navigating into subdirectories.
                if quote_char and not c.text.endswith("/"):
                    comp_text = c.text + quote_char
                else:
                    comp_text = c.text
                yield Completion(
                    comp_text,
                    start_position=c.start_position,
                    display=c.display,
                    display_meta=c.display_meta,
                )
            return

        # Complete slash commands with descriptions
        if text.startswith("/"):
            for cmd, desc in _SLASH_COMMANDS:
                if cmd.startswith(text.lower()):
                    yield Completion(cmd, start_position=-len(text), display_meta=desc)


def _make_prompt_session(
    session: ChatSession, style: Style, use_color: bool, kb_dir: Path
) -> PromptSession:
    from prompt_toolkit.filters import has_completions
    from prompt_toolkit.key_binding import KeyBindings

    kb = KeyBindings()

    @kb.add("tab", filter=has_completions)
    def _accept_completion(event: Any) -> None:
        """Tab accepts the current completion (like zsh), not cycle."""
        buf = event.current_buffer
        state = buf.complete_state
        if not state:
            return
        # Only one candidate or already selected — accept immediately
        if state.current_completion:
            buf.apply_completion(state.current_completion)
        elif len(state.completions) == 1:
            buf.apply_completion(state.completions[0])
        else:
            # Multiple candidates, nothing selected — highlight first
            buf.go_to_completion(0)

    @kb.add("tab", filter=~has_completions)
    def _trigger_completion(event: Any) -> None:
        """Tab triggers completion when menu is not open."""
        buf = event.current_buffer
        buf.start_completion()

    from openkb.login_links import login_free_history

    history_path = kb_dir / ".openkb" / "chat_history"
    return PromptSession(
        message=FormattedText([("class:prompt", ">>> ")]),
        style=style,
        completer=_ChatCompleter(),
        complete_style=CompleteStyle.MULTI_COLUMN,
        complete_while_typing=False,
        key_bindings=kb,
        history=login_free_history(history_path),
        bottom_toolbar=(lambda: _bottom_toolbar(session)) if use_color else None,
    )


_P = ParamSpec("_P")
_T = TypeVar("_T")


def _stops_on_ctrl_c(
    func: Callable[_P, Coroutine[Any, Any, _T]],
) -> Callable[_P, Coroutine[Any, Any, _T]]:
    """Make Ctrl-C stop only ``func`` and raise ``KeyboardInterrupt`` to its caller.

    ``asyncio.run`` answers Ctrl-C by cancelling the main task, which is the
    whole chat (#559). So ``func`` gets its own task, and Ctrl-C cancels that
    one. A second Ctrl-C, when the task does not stop, ends the program.
    """

    @functools.wraps(func)
    async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        loop = asyncio.get_running_loop()
        task = loop.create_task(func(*args, **kwargs))
        pressed = False

        def on_ctrl_c(signum: int, frame: Any) -> None:
            nonlocal pressed
            if pressed:
                raise KeyboardInterrupt
            pressed = True
            loop.call_soon_threadsafe(task.cancel)

        previous = signal.signal(signal.SIGINT, on_ctrl_c)
        try:
            return await task
        except asyncio.CancelledError:
            if pressed:
                raise KeyboardInterrupt from None
            raise
        finally:
            signal.signal(signal.SIGINT, previous)

    return wrapper


def _make_rich_console() -> Any:
    from rich.console import Console

    return Console()


@_stops_on_ctrl_c
async def _run_turn(
    agent: Any,
    session: ChatSession,
    user_input: str,
    style: Style,
    *,
    use_color: bool = True,
    config: dict | None = None,
) -> None:
    """Run one agent turn with streaming output and persist the new history.

    Takes the same way to the model as the web chat, which knows how to deal
    with Ollama (#558), and like it keeps a turn that is stopped or fails (#865).
    """
    print()
    last_was_text = False
    need_blank_before_text = False

    def turn() -> AsyncIterator[dict[str, Any]]:
        return iter_chat_turn_events(agent, session, user_input, config=config)

    try:
        async for event in keep_unfinished_turn(turn, session, user_input):
            kind, data = event["event"], event["data"]
            if kind == "delta":
                text = data["text"]
                if need_blank_before_text:
                    # One empty line after the tool line, however the text starts.
                    text = "\n" + text.lstrip("\n")
                    need_blank_before_text = False
                last_was_text = True
                sys.stdout.write(text)
                sys.stdout.flush()
            elif kind in ("tool_call", "reset"):
                if last_was_text:
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    last_was_text = False
                line = (
                    _format_tool_line(data["name"], data["arguments"])
                    if kind == "tool_call"
                    else STREAM_RETRY_NOTICE
                )
                _fmt(style, ("class:tool", line + "\n"))
                need_blank_before_text = kind == "tool_call"
    finally:
        print()


def _session_of(transcript: Path) -> object:
    """The id of the chat that a saved transcript belongs to, if any."""
    return frontmatter.parse(transcript.read_text("utf-8", "replace")).get("session")


def _save_transcript(kb_dir: Path, session: ChatSession, name: str | None) -> Path:
    from openkb.lint import WikiLinks

    explore_dir = kb_dir / "wiki" / "explorations"
    explore_dir.mkdir(parents=True, exist_ok=True)

    base = name or session.title or (session.user_turns[0] if session.user_turns else session.id)
    words = blank_unsafe(base.lower(), european_as_before=True)
    slug = re.sub(r"[ _-]+", "-", words).strip("-")[:60].rstrip(JOINERS) or session.id
    date = session.created_at[:10].replace("-", "")
    path = explore_dir / f"{slug}-{date}.md"
    # Saving again updates this chat's own file; any other file stays (#562).
    counter = 1
    while path.exists() and _session_of(path) != session.id:
        path = explore_dir / f"{slug}-{date}-{counter}.md"
        counter += 1

    # Strip ghost wikilinks from assistant responses (the agent's
    # instructions encourage [[wikilinks]] but it can reference pages
    # that don't exist on disk). User turns are written verbatim — they
    # represent intentional user input, not LLM hallucination.
    # Read the page names once and reuse them for every turn.
    links = WikiLinks(kb_dir / "wiki")

    lines: list[str] = [
        "---",
        f'session: "{session.id}"',
        f'model: "{session.model}"',
        f'created: "{session.created_at}"',
        "---",
        "",
        f"# Chat transcript  {session.title or session.id}",
        "",
    ]
    from openkb.agent.chat_session import answers_with_notes

    for i, (u, a) in enumerate(zip(session.user_turns, answers_with_notes(session)), 1):
        lines.append(f"## [{i}] {u}")
        lines.append("")
        if a:
            cleaned_a, _ = links.clean(a)
            lines.append(cleaned_a)
        else:
            lines.append("_(no response recorded)_")
        lines.append("")

    atomic_write_text(path, "\n".join(lines))
    return path


async def _add_in_thread(
    path: Path, kb_dir: Path, style: Style
) -> tuple[Any, str | None, str | None]:
    """Add one file; return the outcome, ``too_long_text()`` and ``refused_address()``."""
    from openkb.add_failure import refused_address, too_long_text
    from openkb.cli import add_single_file

    try:
        return await asyncio.to_thread(
            lambda: (add_single_file(path, kb_dir), too_long_text(), refused_address())
        )
    except asyncio.CancelledError:
        # A thread cannot be stopped: the document is finished behind the prompt.
        _fmt(
            style, ("class:slash.help", f"\n{path.name} is still being added in the background.\n")
        )
        raise


async def _run_add(arg: str, kb_dir: Path, style: Style) -> bool:
    """Add a document or directory to the knowledge base from the chat REPL.

    Returns True when at least one document was ingested (the KB catalog
    changed and the caller should rebuild the agent).
    """
    from openkb.cli import (
        SUPPORTED_EXTENSIONS,
        _delete_if_auto_cleanup_enabled,
        _files_to_add,
        _FolderAdd,
        _hidden_note,
    )
    from openkb.config import resolve_effective_config
    from openkb.url_ingest import LOGIN_IN_LINK, has_login, hide_login

    if has_login(arg):  # the message below would show the password
        _fmt(style, ("class:error", f"{LOGIN_IN_LINK}\n"))
        return False

    target = Path(arg).expanduser()
    if not target.is_absolute():
        target = Path.cwd() / target
    target = target.resolve()

    if not target.exists():
        _fmt(style, ("class:error", f"Path does not exist: {hide_login(arg)}\n"))
        return False

    config = resolve_effective_config(kb_dir)[0]
    if target.is_dir():
        files, hidden = _files_to_add(target, kb_dir)
        if hidden:
            _fmt(style, ("class:slash.help", f"{_hidden_note(hidden)}\n"))
        if not files:
            _fmt(style, ("class:error", f"No supported files found in {arg}.\n"))
            return False
        total = len(files)
        _fmt(style, ("class:slash.help", f"Found {total} supported file(s) in {arg}.\n"))
        folder_add = _FolderAdd(kb_dir, config)
        for i, f in enumerate(files, 1):
            _fmt(style, ("class:slash.help", f"\n[{i}/{total}] "))
            outcome, too_long, refused = await _add_in_thread(f, kb_dir, style)
            await asyncio.to_thread(folder_add.record, f, outcome, too_long)
            if folder_add.stops(refused, total - i):
                break
        summary = await asyncio.to_thread(folder_add.finish)
        _fmt(style, ("class:slash.help", f"\n\n{summary}\n"))
        return True
    else:
        if target.suffix.lower() not in SUPPORTED_EXTENSIONS:
            _fmt(style, ("class:error", f"Unsupported file type: {target.suffix}\n"))
            return False
        outcome, *_ = await _add_in_thread(target, kb_dir, style)
        await asyncio.to_thread(_delete_if_auto_cleanup_enabled, target, outcome, config, kb_dir)
        return True


async def _handle_slash_skill(arg: str, kb_dir: Path, style: Style) -> None:
    """Dispatch ``/skill new <name> "<intent>"`` and any future skill subcommands."""
    import shlex

    try:
        parts = shlex.split(arg) if arg else []
    except ValueError as exc:
        _fmt(style, ("class:error", f"[ERROR] Could not parse: {exc}\n"))
        return
    if not parts:
        _fmt(style, ("class:error", 'Usage: /skill new <name> "<intent>"\n'))
        return

    sub = parts[0].lower()
    if sub != "new":
        _fmt(style, ("class:error", f"Unknown skill subcommand: {sub}. Try /skill new.\n"))
        return

    if len(parts) < 3:
        _fmt(style, ("class:error", 'Usage: /skill new <name> "<intent>"\n'))
        return

    name = parts[1]
    intent = " ".join(parts[2:])

    # Use the same safety gates as the CLI (name validation, wiki dir,
    # wiki content). Chat doesn't have a -y flag, so existing skills
    # block with a clear instruction to delete first.
    from openkb.cli import _preflight_skill_new

    err = _preflight_skill_new(kb_dir, name)
    if err:
        _fmt(style, ("class:error", f"[ERROR] {err}\n"))
        return

    from openkb.skill import skill_dir

    target = skill_dir(kb_dir, name)
    if target.exists():
        _fmt(
            style,
            (
                "class:error",
                f"[ERROR] output/skills/{name}/ already exists. Remove it first "
                f"with `rm -rf output/skills/{name}` and re-run.\n",
            ),
        )
        return

    # Load model from KB config
    from openkb.config import DEFAULT_CONFIG, resolve_effective_config

    config = resolve_effective_config(kb_dir)[0]
    model = config.get("model", DEFAULT_CONFIG["model"])

    from openkb.skill.generator import Generator

    _fmt(style, ("class:slash.help", f"Compiling skill '{name}'...\n"))
    gen = Generator(
        target_type="skill",
        name=name,
        intent=intent,
        kb_dir=kb_dir,
        model=model,
    )
    try:
        await gen.run()
    except RuntimeError as exc:
        _fmt(style, ("class:error", f"[ERROR] {shown_error(exc)}\n"))
        return

    # Surface validation issues from Generator.run. Unlike the CLI
    # (which exits 1 on validation errors), chat is interactive — print
    # issues inline and continue so the user can inspect and iterate.
    result = gen.validation
    if result is not None and (result.errors or result.warnings):
        _fmt(style, ("class:error", "[WARN] Validation found issues:\n"))
        for err in result.errors:
            _fmt(style, ("class:error", f"  ERROR:   {err}\n"))
        for warn in result.warnings:
            _fmt(style, ("class:error", f"  WARN:    {warn}\n"))
        _fmt(
            style,
            (
                "class:slash.help",
                f"Run `openkb skill validate {name}` to re-check, or "
                f"`openkb skill rollback {name}` to revert.\n",
            ),
        )

    _fmt(style, ("class:slash.ok", f"Saved: output/skills/{name}/\n"))
    _fmt(
        style,
        (
            "class:slash.help",
            f"Iterate: ask follow-up questions in this chat and the agent can "
            f"edit files under output/skills/{name}/ directly.\n",
        ),
    )


async def _handle_slash_deck(arg: str, kb_dir: Path, style: Style) -> None:
    """Dispatch ``/deck new [--critique] <name> "<intent>"``.

    Mirrors :func:`_handle_slash_skill`: validates the name, runs the
    same wiki preflight gate, refuses to overwrite an existing deck
    (chat has no ``-y`` flag), then invokes ``Generator(target_type="deck")``.
    """
    import shlex

    try:
        parts = shlex.split(arg) if arg else []
    except ValueError as exc:
        _fmt(style, ("class:error", f"[ERROR] Could not parse: {exc}\n"))
        return
    if not parts:
        _fmt(style, ("class:error", 'Usage: /deck new [--critique] <name> "<intent>"\n'))
        return

    sub = parts[0].lower()
    if sub != "new":
        _fmt(style, ("class:error", f"Unknown deck subcommand: {sub}. Try /deck new.\n"))
        return

    # Parse optional --critique flag and --skill <name> option. Both can
    # appear anywhere among the remaining tokens.
    rest = parts[1:]
    critique = False
    skill_name: str | None = None
    filtered: list[str] = []
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--critique":
            critique = True
        elif tok == "--skill" and i + 1 < len(rest):
            skill_name = rest[i + 1]
            i += 1
        elif tok.startswith("--skill="):
            skill_name = tok.split("=", 1)[1]
        else:
            filtered.append(tok)
        i += 1

    if len(filtered) < 2:
        _fmt(
            style,
            ("class:error", 'Usage: /deck new [--critique] [--skill <skill>] <name> "<intent>"\n'),
        )
        return

    name = filtered[0]
    intent = " ".join(filtered[1:])

    # Reuse the shared safety gates from the CLI (name validation,
    # wiki dir, wiki content). Chat has no -y flag, so existing decks
    # block with a clear instruction to delete first.
    from openkb.cli import _preflight_skill_new

    err = _preflight_skill_new(kb_dir, name)
    if err:
        # Reword "Skill name" → "Deck name" so error matches the command.
        err = err.replace("Skill name", "Deck name")
        _fmt(style, ("class:error", f"[ERROR] {err}\n"))
        return

    from openkb.deck import deck_dir

    target = deck_dir(kb_dir, name)
    if target.exists():
        _fmt(
            style,
            (
                "class:error",
                f"[ERROR] output/decks/{name}/ already exists. Remove it first "
                f"with `rm -rf output/decks/{name}` and re-run.\n",
            ),
        )
        return

    # Load model from KB config
    from openkb.config import DEFAULT_CONFIG, resolve_effective_config

    config = resolve_effective_config(kb_dir)[0]
    model = config.get("model", DEFAULT_CONFIG["model"])

    from openkb.deck.creator import DEFAULT_DECK_SKILL
    from openkb.skill.generator import Generator

    skill_label = skill_name if skill_name else f"{DEFAULT_DECK_SKILL} (default)"
    _fmt(
        style,
        ("class:slash.help", f"Generating deck '{name}' via skill {skill_label}...\n"),
    )
    gen = Generator(
        target_type="deck",
        name=name,
        intent=intent,
        kb_dir=kb_dir,
        model=model,
        critique=critique,
        skill_name=skill_name,
    )
    try:
        await gen.run()
    except RuntimeError as exc:
        _fmt(style, ("class:error", f"[ERROR] {shown_error(exc)}\n"))
        return

    # Surface validation issues from Generator.run. Unlike the CLI
    # (which exits 1 on validation errors), chat is interactive — print
    # issues inline and continue so the user can inspect and iterate.
    result = gen.validation
    if result is not None and (result.errors or result.warnings):
        _fmt(style, ("class:error", "[WARN] Validation found issues:\n"))
        for err in result.errors:
            _fmt(style, ("class:error", f"  ERROR:   {err}\n"))
        for warn in result.warnings:
            _fmt(style, ("class:error", f"  WARN:    {warn}\n"))

    _fmt(style, ("class:slash.ok", f"Saved: output/decks/{name}/index.html\n"))
    _fmt(
        style,
        (
            "class:slash.help",
            f"Iterate: ask follow-up questions in this chat and the agent can "
            f"edit files under output/decks/{name}/ directly.\n",
        ),
    )


@_stops_on_ctrl_c
async def _handle_slash(
    cmd: str,
    kb_dir: Path,
    session: ChatSession,
    style: Style,
) -> str | None:
    """Return ``"exit"`` to end the REPL, ``"new_session"`` to swap sessions,
    ``"rebuild_agent"`` to rebuild the agent with a fresh catalog (after a
    successful ``/add``), or ``None`` to continue with the current session."""
    parts = cmd.split(maxsplit=1)
    head = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    # Strip surrounding quotes (user may type /add '/path/to file')
    if len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in ("'", '"'):
        arg = arg[1:-1]
    elif arg and arg[0] in ("'", '"'):
        arg = arg[1:]

    if head in ("/exit", "/quit"):
        return "exit"

    if head == "/help":
        _fmt(style, ("class:slash.help", _HELP_TEXT + "\n"))
        return None

    if head == "/clear":
        old_id = session.id
        _fmt(
            style,
            ("class:slash.ok", f"Started new session (previous: {old_id})\n"),
        )
        return "new_session"

    if head == "/save":
        from openkb.login_links import without_logins

        arg = without_logins(arg)  # it becomes the file name (#888)
        if not session.user_turns:
            _fmt(style, ("class:error", "Nothing to save yet.\n"))
            return None
        from openkb.locks import kb_lock

        try:
            with kb_lock(kb_dir / ".openkb", exclusive=True, timeout=_SAVE_WAIT_SECONDS):
                path = _save_transcript(kb_dir, session, arg or None)
        except _KB_BUSY_ERRORS:
            _fmt(style, ("class:error", _KB_BUSY_MESSAGE))
            return None
        except portalocker.LockException as exc:
            _fmt(style, ("class:error", f"Nothing was saved; cannot lock the folder: {exc}\n"))
            return None
        _fmt(style, ("class:slash.ok", f"Saved to {path}\n"))
        return None

    if head == "/status":
        from openkb.cli import print_status
        from openkb.locks import kb_read_lock

        with kb_read_lock(kb_dir / ".openkb"):
            print_status(kb_dir)
        return None

    if head == "/list":
        from openkb.cli import print_list
        from openkb.locks import kb_read_lock

        with kb_read_lock(kb_dir / ".openkb"):
            print_list(kb_dir)
        return None

    if head == "/lint":
        from openkb.cli import run_lint

        await run_lint(kb_dir)
        return None

    if head == "/add":
        if not arg:
            _fmt(style, ("class:error", "Usage: /add <path>\n"))
            return None
        added = await _run_add(arg, kb_dir, style)
        return "rebuild_agent" if added else None

    if head == "/skill":
        await _handle_slash_skill(arg, kb_dir, style)
        return None

    if head == "/deck":
        await _handle_slash_deck(arg, kb_dir, style)
        return None

    if head == "/critique":
        await _handle_slash_critique(arg, kb_dir, style)
        return None

    _fmt(
        style,
        ("class:error", f"Unknown command: {head}. Try /help.\n"),
    )
    return None


def _deck_of(path: Path, kb_dir: Path) -> str | None:
    """The name of the deck whose ``index.html`` is ``path``; not of a saved version.

    Give the path as the user typed it: a deck folder that is a link belongs to
    the deck too, and its target is somewhere else (#877).
    """
    from openkb.deck import decks_root

    if path.name != "index.html" or path.parent.parent.resolve() != decks_root(kb_dir).resolve():
        return None
    return None if path.parent.name.endswith("-workspace") else path.parent.name


async def _handle_slash_critique(arg: str, kb_dir: Path, style: Style) -> None:
    """``/critique <path>`` — run the openkb-html-critic skill on a file.

    The skill reads the HTML, fixes CSS specificity bugs / missing nav /
    self-containment violations, and writes the corrected file back. It
    will not touch slide content (numbers, names, quotes).

    A deck of this KB goes through :func:`openkb.deck.creator.critique_deck`:
    the result is checked and the version from before is saved.
    """
    path = arg.strip()
    if not path:
        _fmt(
            style,
            ("class:slash.help", "Usage: /critique <path-to-html>\n"),
        )
        return

    typed = kb_dir / path  # an absolute path stays as it is
    target = typed.resolve() if not Path(path).is_absolute() else typed
    if not target.is_file():
        _fmt(style, ("class:error", f"[ERROR] File not found: {path}\n"))
        return

    from openkb.agent.skill_runner import (
        SkillNotFoundError,
        run_skill,
    )
    from openkb.config import DEFAULT_CONFIG, resolve_effective_config
    from openkb.deck.creator import critique_deck

    config = resolve_effective_config(kb_dir)[0]
    model = config.get("model", DEFAULT_CONFIG["model"])

    # Path passed to the skill is relative to kb_dir (the agent's cwd
    # conceptually). The skill's read_file/write_file tools operate
    # under wiki/ and output/ scopes — give it the relative form so
    # write_kb_file resolves correctly.
    try:
        rel = target.relative_to(kb_dir)
        rel_str = str(rel)
    except ValueError:
        # Outside KB — pass absolute, write tool will reject, but read
        # may still work for a critique-only diagnostic.
        rel_str = str(target)

    _fmt(style, ("class:slash.ok", f"Critiquing {rel_str}...\n"))

    try:
        if deck_name := _deck_of(target, kb_dir) or _deck_of(typed, kb_dir):
            saved = await critique_deck(kb_dir=kb_dir, deck_name=deck_name, model=model)
            if saved is None:
                _fmt(style, ("class:slash.ok", "The critic found nothing to change.\n"))
            else:
                _fmt(style, ("class:slash.ok", f"Previous version: {saved.relative_to(kb_dir)}\n"))
            return
        await run_skill(
            skill_name="openkb-html-critic",
            intent=f"Critique and patch the HTML file at: {rel_str}",
            kb_dir=kb_dir,
            model=model,
            max_turns=40,
            output_file=target,
        )
    except SkillNotFoundError as exc:
        _fmt(style, ("class:error", f"[ERROR] {shown_error(exc)}\n"))
        return
    except RuntimeError as exc:
        _fmt(style, ("class:error", f"[ERROR] {shown_error(exc)}\n"))
        return

    _fmt(style, ("class:slash.ok", f"Critique pass complete: {rel_str}\n"))


def build_chat_session_agent(
    kb_dir: Path,
    session: ChatSession,
    bundle: "LlmCredentialBundle | None" = None,
) -> Any:
    """Build the write- and skill-capable agent for one chat session (REST ``/chat``).

    Thin wrapper that resolves language from the session/config and delegates
    to ``build_chat_agent`` with the session's model. Kept in chat.py (not
    query.py) so the query module's ``build_chat_agent`` signature stays
    unchanged for the CLI; the API uses this session-aware variant instead.
    """
    from openkb.config import resolve_effective_config

    config = resolve_effective_config(kb_dir)[0]
    language = session.language or config.get("language", "en")
    return build_chat_agent(kb_dir, session.model, language=language, bundle=bundle)


async def iter_chat_turn_events(
    agent: Any,
    session: ChatSession,
    user_input: str,
    *,
    run_config: Any = None,
    config: dict | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Yield non-TTY events for one chat turn and persist the final turn.

    Used by the REST ``/chat`` SSE stream: forwards delta/tool_call/reset events
    from ``iter_agent_response_events`` unchanged, and on the final event records
    the turn into the session (history + counts) before re-emitting it with
    ``session_id``/``turn_count``.
    """
    new_input = session.history + [{"role": "user", "content": user_input}]

    # Accumulate the ordered, interleaved trace (narration text + tool reads) in
    # SSE arrival order, mirroring the frontend's live fold, so a RESTORED turn
    # renders step-by-step identically instead of collapsing to one text block.
    # Persisted per turn via record_turn(trace=...). Only READ tools go into the
    # trace (see _TRACE_READ_TOOLS): they are all the frontend renders, and
    # recording a non-read tool like write_file would persist its full `content`
    # argument (the whole generated file) into the session JSON and ship it to
    # the browser on restore only to be dropped — the same large-payload waste
    # the `final` frame already avoids by stripping history.
    trace: list[dict[str, Any]] = []

    async for event in iter_agent_response_events(
        agent, new_input, max_turns=MAX_TURNS, run_config=run_config, config=config
    ):
        kind = event["event"]
        if kind == "delta":
            text = event["data"].get("text", "")
            if text:
                if trace and trace[-1].get("kind") == "text":
                    trace[-1]["text"] += text
                else:
                    trace.append({"kind": "text", "text": text})
            yield event
            continue
        if kind == "tool_call":
            d = event["data"]
            # Record only read-tool calls (the frontend renders nothing else);
            # this keeps write_file's large `content` argument out of the
            # persisted trace and off the restore wire.
            if d.get("name") in _TRACE_READ_TOOLS:
                trace.append(
                    {"kind": "tool", "name": d.get("name"), "arguments": d.get("arguments")}
                )
            yield event
            continue
        if kind == "reset":
            # A streamed attempt failed and is being retried (#194): nothing
            # it narrated or read belongs to the turn that gets persisted.
            trace.clear()
        if kind != "final":
            yield event
            continue

        data = event["data"]
        answer = data["answer"]
        # If the model streamed no *substantive* text (answer came from
        # final_output, or the only streamed deltas were whitespace like " " /
        # "\n"), ensure the answer still lands in the trace so the restored turn
        # is not empty. A whitespace-only delta creates a text step, so guarding
        # on mere presence of a text step would wrongly treat that empty step as
        # the answer; require a text step with non-whitespace content instead.
        if answer and not any(s.get("kind") == "text" and s.get("text", "").strip() for s in trace):
            trace.append({"kind": "text", "text": answer})
        session.record_turn(user_input, answer, data["history"], trace=trace)
        yield {
            "event": "final",
            "data": {
                "answer": answer,
                "session_id": session.id,
                "turn_count": session.turn_count,
            },
        }


# A question must not wait for a running add (#606). Only the line in log.md
# needs the lock, so it gets a short wait and is written later if the knowledge
# base is busy: with the next question, or when the chat ends.
_LOG_WAIT_SECONDS = 0.3
_EXIT_LOG_WAIT_SECONDS = 3.0
_SAVE_WAIT_SECONDS = 5.0
# Other lock errors, as on a file system without locks, do not mean "busy".
_KB_BUSY_ERRORS = (TimeoutError, portalocker.AlreadyLocked)
_KB_BUSY_MESSAGE = (
    "The knowledge base is busy (a document is being added or removed). "
    "Nothing was saved; try /save again in a moment.\n"
)


def _log_questions(kb_dir: Path, pending: list[str], *, timeout: float) -> None:
    """Write the waiting questions to ``log.md``; keep them if the KB is busy."""
    if not pending:
        return
    from openkb.locks import kb_lock

    try:
        with kb_lock(kb_dir / ".openkb", exclusive=True, timeout=timeout):
            while pending:
                append_log(kb_dir / "wiki", "query", pending[0])
                pending.pop(0)
    except (TimeoutError, portalocker.LockException):
        pass  # they stay in ``pending``; run_chat names what is left at the end


def _log_rest(kb_dir: Path, pending: list[str], *, use_color: bool) -> None:
    """Write the last questions when the chat ends; name those that stay out (#606).

    Ctrl+C ends the wait, not the message. ``asyncio.run`` turns the first one
    into a cancelled task, the second one into ``KeyboardInterrupt``.
    """
    try:
        _log_questions(kb_dir, pending, timeout=_LOG_WAIT_SECONDS)
        if not pending:
            return
        busy = "The knowledge base is busy; waiting to save the question log...\n"
        _fmt(_build_style(use_color), ("class:error", busy))
        task = asyncio.current_task()
        deadline = time.monotonic() + _EXIT_LOG_WAIT_SECONDS
        while pending and time.monotonic() < deadline and not (task and task.cancelling()):
            _log_questions(kb_dir, pending, timeout=0.1)
    except KeyboardInterrupt:
        pass
    if not pending:
        return
    lines = "".join(f"  {' '.join(question.split())}\n" for question in pending)
    text = (
        "These questions could not be written to wiki/log.md, because the knowledge base "
        f"is still busy or cannot be locked:\n{lines}"
        "The answered ones are kept in the chat itself; see: openkb chat --list\n"
    )
    _fmt(_build_style(use_color), ("class:error", text))


async def run_chat(
    kb_dir: Path,
    session: ChatSession,
    *,
    no_color: bool = False,
) -> None:
    """Run the chat REPL against ``session`` until the user exits."""
    pending_log: list[str] = []
    try:
        await _chat_loop(kb_dir, session, pending_log, no_color=no_color)
    finally:
        use_color = _use_color(force_off=no_color)
        _log_rest(kb_dir, pending_log, use_color=use_color)
    _fmt(_build_style(use_color), ("class:header", "\nBye. Thanks for using OpenKB.\n\n"))


async def _chat_loop(
    kb_dir: Path,
    session: ChatSession,
    pending_log: list[str],
    *,
    no_color: bool = False,
) -> None:
    from openkb.config import resolve_effective_config

    use_color = _use_color(force_off=no_color)
    style = _build_style(use_color)

    config = resolve_effective_config(kb_dir)[0]
    language = session.language or config.get("language", "en")
    agent = build_chat_agent(kb_dir, session.model, language=language)

    _print_header(session, kb_dir, style)
    if session.turn_count > 0:
        _print_resume_view(session, style)

    prompt_session = _make_prompt_session(session, style, use_color, kb_dir)

    last_sigint = 0.0

    while True:
        try:
            user_input = await prompt_session.prompt_async()
            last_sigint = 0.0
        except KeyboardInterrupt:
            now = time.monotonic()
            if last_sigint and (now - last_sigint) < _SIGINT_EXIT_WINDOW:
                return
            last_sigint = now
            _fmt(style, ("class:header", "\n(Press Ctrl-C again to exit)\n"))
            continue
        except EOFError:
            return

        user_input = (user_input or "").strip()
        if not user_input:
            continue

        if user_input.startswith("/"):
            try:
                action = await _handle_slash(user_input, kb_dir, session, style)
            except KeyboardInterrupt:
                _fmt(style, ("class:error", "\n[aborted]\n"))
                continue
            if action == "exit":
                return
            if action == "new_session":
                session = ChatSession.new(kb_dir, session.model, session.language)
                agent = build_chat_agent(kb_dir, session.model, language=language)
                prompt_session = _make_prompt_session(session, style, use_color, kb_dir)
            elif action == "rebuild_agent":
                # /add changed the wiki: rebuild so the pre-loaded catalog in
                # the system prompt is not stale (#199). Session history lives
                # in ``session``, so the conversation continues seamlessly.
                agent = build_chat_agent(kb_dir, session.model, language=language)
            continue

        pending_log.append(user_input)
        _log_questions(kb_dir, pending_log, timeout=_LOG_WAIT_SECONDS)
        try:
            await _run_turn(agent, session, user_input, style, use_color=use_color, config=config)
        except KeyboardInterrupt:
            _fmt(style, ("class:error", "\n[aborted]\n"))
        except Exception as exc:
            _fmt(style, ("class:error", f"[ERROR] {shown_error(exc)}\n"))
