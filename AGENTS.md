# AGENTS.md — OpenKB map for coding agents

OpenKB compiles raw documents into an interlinked wiki knowledge base using
LLMs (vectorless retrieval via PageIndex). This repo is developed **agent-first**:
humans steer, agents execute. Optimize changes for agent legibility.

## Read next
- `docs/golden-principles.md` — mechanical rules to follow (enforced where possible); includes the change discipline: ticket → tests → docs → commit → evidence.
- `docs/internal/superpowers/{specs,plans}/` — design history & plans *(maintainer-local, not in git)*.
- `README.md` — user-facing overview and commands.

## Branch & release flow
- `main` is stable and moves only at a release; `dev` is the integration branch. Feature work branches off `dev` and returns to `dev`.
- Both branches are protected: no direct pushes, a pull request is mandatory, the `check` and `web` checks must be green on the same revision, the branch must not be behind its target, and history stays linear.
- The only merge method is **squash**. Rebase on GitHub is banned — it rewrites commit hashes and splits history into parallel lines. Rebasing locally is fine.
- Only the owner merges. Green CI is not permission. Auto-merge is disabled.
- Every change needs a ticket (`Refs #N` / `Fixes #N` in the commit body). The full rules, including release and hotfix, live in `CONTRIBUTING.md`.
- Work is tracked on the project board — https://github.com/users/mike-011/projects/6/views/1 — not in chat. Read the board to see what is ready, in progress, in review or on hold.

## Dev commands
- Install: `pip install -e ".[dev]"`  (or `uv sync --extra dev` — plain `uv sync` skips the dev tools)
- Run CLI: `openkb <command>`  (entry point: `openkb.cli:cli`)
- Test: `pytest`
- Lint/format/types: `ruff check .` · `ruff format .` · `mypy openkb`

## Module map (openkb/)
- `cli.py` — Click CLI entry point & command wiring *(large; see tech-debt).*
- `config/` — config package:
  - `constants.py` — DEFAULT_CONFIG, DEFAULT_ENTITY_TYPES
  - `paths.py` — config directory paths (GLOBAL_CONFIG_DIR, etc.)
  - `main.py` — loading/layering (load_config, load_global_config,
    resolve_effective_config, register_kb, etc.)
  - `resolvers.py` — typed resolve_* accessors and credential bundle
  - `runtime.py` — process-wide LiteLLM state helpers (set_extra_headers,
    get_extra_headers, set_timeout, get_timeout, set_parallel_tool_calls,
    get_parallel_tool_calls)
  - `__init__.py` — re-exports all public names for backward compatibility
- `converter.py` — document → markdown conversion (markitdown).
- `url_ingest.py` — fetch & ingest URLs (trafilatura).
- `source_cmd.py` — `openkb source` remote bindings (S3).
- `connectors/` — list, download, and sync a remote prefix through `add_single_file` (S3, Google Drive, OneDrive).
- `api_connectors_router.py` — REST mirror of `openkb source`.
- `images.py` — figure/image extraction & handling.
- `indexer.py` — PageIndex tree indexing for long docs.
- `mutation.py` — crash-safe, serial KB mutations.
- `locks.py` — atomic writes / file locking (`atomic_write_text`, portalocker).
- `state.py` — run/session state tracking.
- `frontmatter.py` — YAML frontmatter round-trip (OKF).
- `schema.py` — page/content schema constants & helpers.
- `lint.py` — structural wiki lint (broken links, orphans, index sync).
- `tree_renderer.py`, `visualize.py`, `watcher.py` — rendering / graph / file watch.
- `agent/compiler.py` — LLM wiki compiler *(large; see tech-debt)*.
- `agent/linter.py` — semantic (LLM) wiki lint (contradictions, gaps, staleness).
- `agent/chat.py`, `agent/chat_session.py` — chat over the wiki *(chat.py large)*.
- `agent/query.py` — one-off query generator.
- `agent/tools.py` — shared wiki read/write tool functions used by query/linter (and by chat indirectly via `query.build_chat_agent`).
- `agent/skills.py`, `agent/skill_runner.py`, `skill/` — Skill Factory.
- `deck/`, `templates/`, `prompts/` — deck output, templates, prompt assets.

## Hard invariants
- Deps are pinned **exactly** (supply-chain caution). Vet before bumping.
- Wiki writes go through `locks.py` / `mutation.py` (never ad-hoc).
- Modules stay < 800 lines (`tests/test_file_size.py`); grandfathered files are in tech-debt.
- Keep this file a short map — put depth in `docs/`.
