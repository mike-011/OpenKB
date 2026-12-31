# What this repository is

This is a public fork of VectifyAI's OpenKB, maintained here as **OpenKB CE** — the edition built by systems administrators. Upstream has not changed since 22 July 2026, so everything that appeared after that date was made here. Two consequences follow. The good one: there is no upstream locomotive to chase, we set the pace ourselves. The bad one: upstream security fixes and dependency updates no longer arrive — everything of that kind has to be done by hand.

The repository is public, which means every commit is visible to the entire internet, history included. Tokens, internal addresses and hostnames belong in GitHub secrets — never in code, configuration or ticket text. **Tracking your own sensitive data is your own responsibility; nobody else will catch it for you. May the Force be with you.**

# Branch model

The repository has three kinds of branches. `main` is stable: it moves only at a release, when we decide that what has accumulated in `dev` is ready to ship. `dev` is the integration branch: all work lands here and meets other work here. Short-lived branches cover a single task and are prefixed with its [commit type](docs/golden-principles.md#commit-types) — `feat/`, `fix/`, `docs/`, `chore/` and so on. They live exactly until the merge and are deleted automatically; there is nothing to clean up by hand.

The direction is always the same: a task branches off `dev` and returns to `dev`. Work does not go to `main` directly — it gets there through `dev`, at release time ([Release and hotfix](#release-and-hotfix)).

# Hard rules

Both long-lived branches are protected identically, and the protection is set up so that nobody bypasses it — the repository owner included. A direct push to `main` or `dev` is rejected by the server: every change goes through a pull request. The one exception is the release push to `main`, for which the owner opens the protection and closes it again.

A pull request can be merged when the `check`, `web`, `container-smoke` and `web-e2e` checks are green and the history stays linear. Ordinary work keeps it that way. The only merge commits are those that bring `main` into `dev`, made by the owner: the alignment for 0.7.0 (#999), the merge back after a hotfix, and the update of the alignment branch from `dev` (`6eb3f9c53`), which came in with the same pull request.

On `main` the checks must be green on the merge result — the merge of the branch with the target as the target stands at that moment; a green run against an older base is not evidence — and the branch must not be behind its target: it contains all of the target's latest commits.

`dev` does not require a branch to be up to date since 2026-12-31 (#1145): a green run against an older base is accepted there, so the integrator merges `dev` in batches — a dry run on the batch first, then the batch, then the green run on the `dev` push before the next batch — [golden principles](docs/golden-principles.md#integration-batches).

The quick checks — commit lint, `actionlint`, `ruff check` and `ruff format --check` — run first, in the CI job `changes`. When one fails on a pull request, `check` is red at once and the other jobs show “skipped”: repair it and push again. On a push to `dev` or `main` and on a manual run everything runs, and `check` is red at its end.

A pull request that changes only documentation gets a short run: the commit lint, `ruff` and the tests that read documents (`pytest -m docs`), less than a minute in all. The other jobs show "skipped", which counts as passed. Documentation here means Markdown files in the root, the rules and helper scripts of the agents in `AGENTS/` (`.md` and `.py` — they are not product code), Markdown and pictures in `docs/`, Markdown in `examples/`, and `LICENSE`; the rule is in `scripts/ci_changes.py`. One other file in the same pull request brings the full run back, and so does a base other than `dev` or `main`. A new test that reads such a document goes on the list in `tests/document_tests.py`.

The jobs `python 3.11` and `python 3.13` import every module on each pull request with code. They run the full test suite only when the pull request changes the build (for example `pyproject.toml`, `uv.lock`, `.github/`, `scripts/` or a `conftest.py`; the list is in `scripts/ci_changes.py`), and every push to `dev` and `main` always runs it.

The merge result is checked once more after the merge: every push to `dev` and `main` runs the checks on the branch it landed on, and that run is the evidence that the merge held. If it comes back red, the branch is repaired forward at once — before anything else merges into it, and before it is released.

A pull request has exactly one merge method — **squash**. It turns the whole branch into a single commit on the target, so history reads as a list of tasks rather than a maze. Rebase on GitHub is forbidden: it recreates commits with new hashes and splits history into two parallel lines. Locally, do whatever you like — rewrite, squash, split; none of that reaches the server. The only exception to squash is a merge that brings `main` into `dev` — the alignment for 0.7.0 and the merge back after a hotfix: that takes a true merge commit ([Release and hotfix](#release-and-hotfix)).

And the main rule: **who merges depends on the class of the change** ([golden principles](docs/golden-principles.md#autonomy-classes)). Tests, documentation, CI infrastructure and UI fixes against the design contract may be merged by their author once the conditions of that class are met. Everything else waits for the repository owner: there, green checks are not permission, only a precondition. An outside contributor always prepares the pull request and waits. Auto-merge is disabled — a pull request never merges itself.

# Change discipline

Every change starts with a ticket. No ticket, no change. This is not bureaucracy but a way of not losing the reason something was done: the issue body carries the problem, the scope, the acceptance criteria and — always — how to verify it.

Tickets are GitHub issues, and the maintainers track them on the project board — [OpenKB CE by sysadmins](https://github.com/users/mike-011/projects/6/views/1). That board is where the state of the work is visible at a glance: a ticket moves from **Backlog** to **Ready**, then **In progress**, **In review** and **Done**, and steps aside into **On hold** when it is deliberately parked. If you have access to the board, read it, not the chat, to know what is happening right now. It is private planning tooling: outside contributors cannot see it, and for them the [issues](https://github.com/mike-011/OpenKB/issues) and pull requests are the public view ([golden principles](docs/golden-principles.md#public-repo-private-planning-board)).

The body records the current state and every decision settled in the comments. It gets rewritten as work progresses, so that a person opening the issue a month later sees the whole picture — instead of digging through a list of comments. Discussion, questions and intermediate findings live in the comments: they are chronological and nobody edits them after the fact.

Every change brings evidence. Not "done" but "done, here is the proof": which tests were added and how they failed before the fix, what the linter said, which commit had green CI. When tests are impossible, say so explicitly and explain why.

Commits are conventional, one meaning per commit: the subject reads `type(scope)?: description` and the message body carries `Refs #N` (the ticket stays open) or `Fixes #N` (it closes). The allowed types and where the reference must land are defined once, in [golden principles](docs/golden-principles.md#commit-types). Both rules are checked mechanically in CI on every pull request (`scripts/commit_lint.py`): a non-conventional subject cannot land anywhere, and a missing ticket reference cannot land anywhere except the dependency pull requests — the one exception from [Dependency updates](#dependency-updates), where the pull request itself is the record. The same script runs again on every push to `dev` and `main`, against the commit that actually landed: the squash message is editable in the merge dialog, so keep the `Refs #N` / `Fixes #N` lines in it. A pull request into `main` (a hotfix) carries the squashed dependency commits of `dev`; there, as on push, a commit authored by `dependabot[bot]` needs no ticket reference, while every other commit still does. Commits that are already on `main` are not checked again in a pull request (`--ignore-reachable origin/main`): a true merge of `main` into `dev` brings them along, and their messages cannot be rewritten.
This applies to every file, README and docs included: a README edit is a change like any other — ticket first, then a branch and a pull request through the usual review. There is no edit small enough to skip the flow; two ticketless README commits with free-form subjects are exactly why the rule is now enforced (see #164).

The pull request names its ticket as well: either as a `(#N)` suffix of the title — `fix(bench): report the scope honestly (#219)` — or as `Refs #N` / `Fixes #N` in the description. The title follows the same `type(scope)?: description` shape as a commit subject, a `!` before the colon marks a breaking change, and `refs` / `fixes` are accepted in any letter case. Two gates check all of this and share one rule set: `scripts/commit_lint.py` runs first and defines the rules, `tests/test_message_lint.py` imports them — it restates none — and adds the pull request's ticket and the language check from [Language and pace](#language-and-pace). A `(#N)` at the end of a commit subject is not a ticket reference: after a squash it is the pull request number, so a commit carries its ticket in the body.

And last, about honesty. If a check was not run, we say so. Admitting a gap beats passing the desired for the verified.

On sensitive data specifically: the value goes into neither the body nor a comment. Write the category and the place — "an internal address, found in issue such-and-such" — and keep the value to yourself. The #105 incident was exactly this.

# Estimates

A maintainer who takes a task, or gives it to somebody, estimates it first. Whoever only reports a problem does not need to. An estimate shows which tasks a cheap model can do, and what a release will cost. It is a guess: an error of 15 minutes or half a million tokens is fine, and nobody is measured by it.

| Difficulty | Meaning | Who may take it |
| --- | --- | --- |
| Trivial | a mechanical change by a ready list of places | a cheap model, then a check |
| Easy | one clear change in one or two files, with a test | a cheap model, then a check |
| Medium | several files; the neighbouring code must be understood | a working model |
| Hard | shared mechanisms or the data of users | a strong model and an independent review |
| Extreme | migrations, locks, security, architecture: a mistake breaks the knowledge bases of users | a strong model, and not before the owner's decision |

Difficulty says how hard it is to get right; it is a field of the issue. **Size** (XS to XL) says how much work it is, and **Estimate** is the time in minutes; both are fields of the board, as is **Cost** in USD. A rename in 400 files is XL and Trivial, three lines in the locks are XS and Extreme.

Estimate the task as a whole, not file by file. Guess the difficulty (the hardest part decides), the minutes and the million tokens, and let the script count. A range counts as its average. Paste its table under **Estimate** in the ticket, set the fields to the same values, and write the actual numbers next to it when the ticket is closed, if your tool shows them.

```bash
python3 scripts/estimate.py Medium 60-120 7 anthropic
```

The last word is a service (`anthropic`, `grok`, `ollama`) or a model as [OpenRouter](https://openrouter.ai/models) names it. The cost is always the public price there on the day of the estimate, also when the work runs on a subscription, so that tasks can be compared. The board adds up the field **Cost**, also over prices of different days. The tokens stand only in the text of the ticket. The start and target dates of the board are not used. A question or a request without code needs no estimate, only a priority.

# Definition of Ready and Done

A ticket is **ready** to be taken when:

- it says what the goal is, when it is done, and how to verify that — the fields of the **Task** template;
- nothing in **Blockers** is still open, and no decision is missing;
- it has an estimate, and all fields of the board are filled: Status, Priority, Difficulty, Size, Estimate and Cost. A question or a request without code needs only a status and a priority.

A ticket is **done** when:

- every line of "Done when" is met, or the ticket says why one was dropped and who decided it;
- the pull request is merged, with its tests, documentation and evidence, after the review below;
- what was found on the way has a ticket of its own;
- the card is in **Done**, and the actual numbers stand next to the estimate if the tool shows them.

# If you found a problem

Found a bug, a hole or something sloppy — open a ticket. Do not fix it silently: the ticket is the only place where a finding is neither lost nor forgotten a month later. Blank issues are disabled: every ticket starts from the **Task** template; free text, as from `openkb feedback`, comes in through **Feedback**. The one exception is a vulnerability or a leaked secret — that is never a public ticket, it goes to the private form described in [SECURITY.md](SECURITY.md).

Describe what is wrong, where exactly, and what it risks. If you know how to fix it, propose the fix — but do not mix the finding with the repair. Fix it separately: cut a branch, follow the usual flow, and reference the finding's ticket in the pull request description. That way it is visible who found the issue and who fixed it, and both credits stay intact.

# Working locally

**Supported Python: 3.11–3.13** (matching the `pyproject.toml` classifiers and `requires-python = ">=3.11,<3.14"`).

Everything installs with one command: `uv sync --extra dev --extra api --python 3.12`. A plain `uv sync` will not do — it skips the development tools, and the linter and test runner then cannot be found. The `api` extra is no decoration either: the REST tests import `fastapi`, which lives there, and without it `pytest` stops at collection before it has run anything.

Before every push, four things: `ruff check .` and `ruff format --check .` for style, `mypy openkb` for types, `pytest` for tests, and `python scripts/commit_lint.py --range origin/dev..HEAD --ignore-reachable origin/main` for your commit messages (the same gate CI runs). In a single-branch clone, first get that branch with `git fetch origin main:refs/remotes/origin/main`. If you touch one area, run it narrowly — `pytest tests/test_notify.py` instead of the whole suite. The whole suite is much faster in four processes, as CI runs it: `pytest -n 4 --dist worksteal`.

Mutation testing runs weekly on `dev` (`.github/workflows/mutation.yml`) and only reports: a surviving mutant is a line that no test would miss. Locally: `uv sync --extra dev --extra api --extra mutation`, then `mutmut run "openkb.locks*"` for one module and `mutmut browse` for the results. A full run takes over an hour.

The browser end-to-end tests live in `frontend` and run through Playwright. They are the slowest, so locally they are run on purpose, and the full set is left to CI.

## Runs with a real model

The unit tests need no model and no key, and it stays that way: they use fakes. `tests/conftest.py` takes care of it: a test does not see the keys and provider addresses of your environment, and one that tries to reach another machine fails and names the host. Only the live tests are left alone: `-m live`, also joined to other marks with `and`, as in `-m "live and not contract"`. Some checks do need a real model: trying a fix by hand, comparing two versions of a dependency, a live test. For these, take a **cheap and fast model**, not the one you use for your own work. The subscriptions of the team are small, and a compile of one long document can be several hundred calls.

The guard works inside Python, so it has blind spots. Do not rely on it in these cases:

- A child process that is not Python (`curl`), and a Python child that does not load the guard from the `PYTHONPATH` of the test: `python -I`, `python -E`, `python -S`, `env={}`, a `PYTHONPATH` of its own that leaves out the old value, or another `sitecustomize.py` in front of it. Such a child is not stopped. Pass `{**os.environ, ...}` and add to `PYTHONPATH` instead of replacing it.
- A Python child that gets the `PYTHONPATH` of the test but not its `NETWORK_GUARD_LOG` is stopped, but nobody notices if it hides the error.
- A checkout in a path with a colon: the children do not find the guard.
- A library that opens connections in compiled code, and code that uses `_socket` directly.
- The host name of your own machine. It may be looked up, so it can reach a DNS server if your hosts file lacks it.
- A thread that outlives its test. It is refused, but the next test gets the blame, and after the last test nobody does. Join your threads.
- A key that a module or session fixture puts into the environment is removed before the first test. Set it in a fixture of the test.

`localhost` must stand in your hosts file; the guard refuses it otherwise, because the lookup would go to a DNS server.

The default is the Gemma 4 family on Ollama ([model page](https://ollama.com/library/gemma4)):

| Where | Model in `.openkb/config.yaml` | Note |
| --- | --- | --- |
| Local Ollama | `ollama_chat/gemma4:12b` | Runs on one consumer GPU. |
| Ollama cloud | `ollama_chat/gemma4:31b` | The cloud does not offer the 12b size. Set `OLLAMA_API_BASE=https://ollama.com` and `OLLAMA_API_KEY` in the environment. |

Rules:

- Use a throwaway knowledge base in a temporary folder, never a real one.
- Keep the key out of the repository, the ticket and the pull request; read it from the environment.
- Ollama cloud refuses requests above its limit of parallel calls. Set `concurrency` in the config to a small number (8 is a good start) before a long document.
- Take a larger model only when the check is about that model, and say so in the pull request: which model, and why the small one was not enough.
- Write down what the run cost: number of calls, tokens and time. The next person can then judge whether a repeat is worth it.

# Dependency updates

The frontend pins every npm dependency to an exact version in `frontend/package.json` — the same supply-chain rule as the Python side, enforced by `tests/test_dependency_policy.py` (a range specifier like `^` or `~` fails the test). Bump a pin only for a vetted reason, run `npm install` in `frontend` to refresh `package-lock.json`, and keep `npm run audit:prod` at zero production advisories — CI enforces the same command. One `overrides` entry keeps mermaid's nested katex on the app's vetted version, because mermaid 11.x declares a katex range whose line is itself vulnerable. Every pin, override or lock entry raised by hand — rather than by a resolver or a Dependabot pull request — is recorded with its advisory in [`docs/dependency-pins.md`](docs/dependency-pins.md); the same test fails on an override that is not named there.

Upstream stopped moving in July 2026, so dependency fixes no longer arrive on their own. Dependabot fills that gap. Everything it opens targets `dev`, never `main`: work lands on `dev`, and only a release promotes it.

The configuration is `.github/dependabot.yml` and it is commented line by line — each block says why it looks the way it does. If you change a group there, change this section too, otherwise the two drift apart.

Dependabot reads that file from `main`, the default branch: a change to it has no effect until it is there. It gets there with the next release; a change that cannot wait is a [hotfix](#release-and-hotfix).

Some packages cannot move one at a time, because an exact pin on a neighbour forbids it:

- `boto3` and `botocore` have their own group and arrive together.
- `pageindex`, `openai`, `openai-agents` and `litellm` depend on each other's versions, as do `fastapi` and `starlette`. When Dependabot cannot move one of them alone, they are bumped by hand, in one pull request per coupled set: change the pins in `pyproject.toml` together, run `uv lock` and the tests, and for `fastapi` repeat the boot check in [`docs/dependency-pins.md`](docs/dependency-pins.md).

Three kinds of pull request arrive, and they are handled differently.

**A grouped update** — weekly, one per ecosystem: Python dependencies, frontend runtime libraries, frontend tooling, the GitHub Actions the workflows use, and the base images of the `Dockerfile` (after these, the `Container` workflow must be green). It carries minor and patch versions only. Read the list in the body, merge it on its own — never mixed with a feature, never two groups in one sitting — then start the application and use it: open the workbench, add a document, ask a question. Green checks prove that nothing we test broke. They do not prove that nothing changed.

**A major version** — deliberately not grouped, because this is where breaking changes live. Read the changelog for the parts we actually use, decide, and it is entirely acceptable to close it with a comment explaining why it waits.

**A security update** — one per vulnerable package, opened immediately, bypassing both the groups and the open pull request limit. Each carries its advisory identifier in the body. These are worth taking quickly, but "quickly" still means starting the application before merging, and writing in the ticket why if something blocks them.

**Tickets.** Dependency pull requests are the one exception to the ticket rule from Change discipline: the pull request itself is the record. Both message gates in CI know this — the workflow computes the exemption once, from the pull request author, and hands the same value to each — and enforce only the subject rule on them. Its body carries the advisory identifiers, the changelog and the diff, and a ticket would only duplicate them — thirteen bot pull requests in one run would become thirteen tickets that live and die with them. A ticket appears when there is a decision to make rather than a merge to perform: postponing an update, reverting one, or untangling a breakage. At that point there is something to discuss and somewhere to discuss it.

One rule overrides the rest: never during a freeze before a release. A dependency surprise at that moment cannot be untangled from the release itself, and the release stops being a known quantity.

# Review

Review is not a syntax check — CI does that. Review answers the question CI cannot ask: does this solve the right problem, and will it create problems later.

Four things are worth looking at. Does the code solve the task stated in the ticket — not a neighbouring one, not a broader one. Is there evidence: tests failed before the fix and went green after. Is there leftover debris — debug output, commented-out code, temporary files. And are there secrets, internal addresses or other people's names in the changes.

Then read the diff once more with the [security checklist](docs/golden-principles.md#security-checklist). It takes a minute for most changes. The files in `.github/CODEOWNERS` — workflows, dependencies, sign-in, the rules — also need the approval of the repository owner.

Findings go into the pull request comments, one comment per finding: what is wrong, where exactly, what it risks and what is proposed. Not "bad", but "line such-and-such does not check an empty response; an empty value will crash".

An approval means "I looked and I stand behind what I saw". If you did not check something, say so in a comment. That is normal and honest.

The summary of the CI job `check` lists added lines that need a reason: code from text, a new process, a network call, a new host, unreadable data, a binary file. Understand each of them before you approve. Most are fine, and an empty list proves nothing. The same list for a branch: `python3 scripts/risky_lines.py origin/dev HEAD`.

# Release and hotfix

A release is the moment `dev` moves to `main`. There is no release pull request: the repository owner moves `main` to the head of `dev` by a fast-forward push. No new commit is created, so both branches stay on one history.

1. CI is green on the exact commit of `dev` that is going to be released.
2. The owner opens the protection, so that `main` accepts a direct push.
3. The owner fetches, checks that `origin/dev` is still that commit, and runs `git push origin origin/dev:main`.
4. An annotated tag goes onto that commit, and the tag is pushed to the server. A pushed tag is not moved.
5. The owner closes the protection again.

**Never squash `dev` into `main`.** A squash creates a commit on `main` that `dev` does not have, and the two branches part: before 0.7.0 this had grown into 12 conflicting files. The history was aligned once for 0.7.0, by a true merge of `main` into `dev` (#999).

The version is read from the tag, not from a file. In `pyproject.toml` the version is declared dynamic, and the build tool derives it from the tag name. The tag is therefore not decoration — it is the version number of the built package.

The release files are built from a fresh checkout of the tag, never in a working folder, so that nothing of yours gets into them. For the tag `v0.8.0`:

```bash
git worktree add ../openkb-ce-release v0.8.0 && cd ../openkb-ce-release
(cd frontend && npm ci && npm run build)        # the web interface, openkb/web
python scripts/stamp_build.py --channel stable
python -m build                                 # `pip install build==1.6.1`
python scripts/check_sdist.py dist/*.tar.gz     # must end with exit code 0
```

The last step compares the source archive with git and fails when it holds a file that is not in git and that the build did not make. Do not attach the files in that case. A warning lists tracked files that are missing from the archive: a new kind of file has to be named in the `include` list of the sdist in `pyproject.toml`.

Publishing to PyPI is disabled on purpose: the `openkb` name there belongs to upstream, and a fork cannot publish under it. The publish workflow runs manually only and comes back to life after the package is renamed.

A published release cannot be edited afterwards — release immutability is enabled on this repository. So always work through a draft: create the release as a draft, write the description, attach the assets, check it — and only then publish. Everything stays editable until **Publish release** is pressed; after that it does not.

And about the release itself: its notes are not a dump of every commit, but a short coherent description of what changed for the user. The full list is already in the history and in the pull requests.

A hotfix is the one change that reaches `main` without coming from `dev`. When the stable branch breaks, a branch is cut from `main`, fixed, merged into `main` with a tag. Afterwards `main` is merged back into `dev` once, with a true merge commit: a branch is cut from `dev`, `origin/main` is merged into it, and its pull request into `dev` is merged with **Create a merge commit**. For that moment the owner allows merge commits and switches the linear history rule off on `dev`, then switches both back. Do not bring the fix over as the same change by a squash: `dev` would still not have the commit of `main`, and the next fast-forward would be refused. The next release push carries that merge commit, so for that push the owner switches the linear history rule off on `main`, then on again.

# Project name

The project is **OpenKB CE by sysadmins**. In documentation, tickets, pull requests and commit messages write **OpenKB CE** (or `OpenKB_CE` where a space does not fit), never plain "OpenKB": plain "OpenKB" is the upstream project of VectifyAI, and mixing the two is exactly the confusion this rule prevents. Plain "OpenKB" stays correct only where the text really means upstream.

The names in the code do not change: the command `openkb`, the Python package `openkb`, the `OPENKB_*` environment variables, the `.openkb/` folder and the repository name `mike-011/OpenKB` stay as they are. Do not rename them to follow this rule. Older text that still says "OpenKB" is corrected when it is touched anyway, not in a sweep of its own. The rule was set in #636.

# Language and pace

Everything in this repository is in English: tickets, pull requests, commits, documentation. That way any contributor and any agent can read it, whatever their native language.

For commit messages and pull request titles the rule has a mechanical proxy in CI (`tests/test_message_lint.py`): a letter from a non-Latin script — Cyrillic, Greek, CJK and so on — fails. "English" does not mean "ASCII only": Latin letters with diacritics pass, so a quoted loanword or a place name is fine, and the trailer lines that carry a person's name (`Co-authored-by:`, `Signed-off-by:`, `Reviewed-by:`) are not checked at all — a name is spelled the way its owner spells it.

The rule dates from the contribution flow itself — written down in #142 (`7c09aef`) and shipped in v0.5.1 (`f17f5e9`, #143), December 2026 — and governs what comes next, not what came before. The commit subjects of 24 November 2026 (`d9733f1`, `b039f6b`, `a797106`, `3ccacf9`) are in Russian and predate the rule; `85bc6b8` from the same series was flagged as partly affected. It is all recorded as accepted in #167: rewriting history to translate four subjects would break every hash after them, and the rule was never meant to reach backwards.

And about pace. There are no deadlines here. This is not a job but a contribution: you do it when you have the time and the connection. If you missed a date, then there was no date.
