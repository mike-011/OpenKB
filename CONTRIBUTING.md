# What this repository is

This is a public fork of VectifyAI's OpenKB, maintained here as **OpenKB CE** — the edition built by systems administrators. Upstream has not changed since 22 July 2026, so everything that appeared after that date was made here. Two consequences follow. The good one: there is no upstream locomotive to chase, we set the pace ourselves. The bad one: upstream security fixes and dependency updates no longer arrive — everything of that kind has to be done by hand.

The repository is public, which means every commit is visible to the entire internet, history included. Tokens, internal addresses and hostnames belong in GitHub secrets — never in code, configuration or ticket text. **Tracking your own sensitive data is your own responsibility; nobody else will catch it for you. May the Force be with you.**

# Branch model

The repository has three kinds of branches. `main` is stable: it moves only at a release, when we decide that what has accumulated in `dev` is ready to ship. `dev` is the integration branch: all work lands here and meets other work here. Short-lived branches cover a single task — `feat/`, `fix/`, `ci/`, `docs/`, `test/`. They live exactly until the merge and are deleted automatically; there is nothing to clean up by hand.

The direction is always the same: a task branches off `dev` and returns to `dev`. Nothing reaches `main` directly — only through `dev` at release time.

# Hard rules

Both long-lived branches are protected identically, and the protection is set up so that nobody bypasses it — the repository owner included. A direct push to `main` or `dev` is rejected by the server: every change goes through a pull request.

A pull request can be merged only when three conditions hold at once. The `check` and `web` checks are green and refer to the same revision being merged. The branch is not behind its target — it contains all of the target's latest commits. And the history stays linear.

There is exactly one merge method — **squash**. It turns the whole branch into a single commit on the target, so history reads as a list of tasks rather than a maze. Rebase on GitHub is forbidden: it recreates commits with new hashes and splits history into two parallel lines. Locally, do whatever you like — rewrite, squash, split; none of that reaches the server.

And the main rule: **only the repository owner merges**. Green checks are not permission, only a precondition. An agent or an outside contributor prepares the pull request and waits. Auto-merge is disabled — a pull request never merges itself.

# Change discipline

Every change starts with a ticket. No ticket, no change. This is not bureaucracy but a way of not losing the reason something was done: the issue body carries the problem, the scope, the acceptance criteria and — always — how to verify it.

Tickets live on the project board — [OpenKB CE by sysadmins](https://github.com/users/mike-011/projects/6/views/1). That board is where the state of the work is visible at a glance: a ticket moves from **Backlog** to **Ready**, then **In progress**, **In review** and **Done**, and steps aside into **On hold** when it is deliberately parked. If you want to know what is happening in the project right now, read the board, not the chat.

The body records the current state and every decision settled in the comments. It gets rewritten as work progresses, so that a person opening the issue a month later sees the whole picture — instead of digging through a list of comments. Discussion, questions and intermediate findings live in the comments: they are chronological and nobody edits them after the fact.

Every change brings evidence. Not "done" but "done, here is the proof": which tests were added and how they failed before the fix, what the linter said, which commit had green CI. When tests are impossible, say so explicitly and explain why.

Commits are conventional, one meaning per commit: `feat`, `fix`, `docs`, `ci`, `test`, `chore`, with a scope in parentheses and the ticket referenced in the body.

And last, about honesty. If a check was not run, we say so. Admitting a gap beats passing the desired for the verified.

On sensitive data specifically: the value goes into neither the body nor a comment. Write the category and the place — "an internal address, found in issue such-and-such" — and keep the value to yourself. The #105 incident was exactly this.

# If you found a problem

Found a bug, a hole or something sloppy — open a ticket. Do not fix it silently: the ticket is the only place where a finding is neither lost nor forgotten a month later.

Describe what is wrong, where exactly, and what it risks. If you know how to fix it, propose the fix — but do not mix the finding with the repair. Fix it separately: cut a branch, follow the usual flow, and reference the finding's ticket in the pull request description. That way it is visible who found the issue and who fixed it, and both credits stay intact.

# Working locally

Everything installs with one command: `uv sync --extra dev`. A plain `uv sync` will not do — it skips the development tools, and the linter and test runner then cannot be found.

Before every push, three things: `ruff check .` and `ruff format --check .` for style, `mypy openkb` for types, `pytest` for tests. If you touch one area, run it narrowly — `pytest tests/test_notify.py` instead of the whole suite.

The frontend pins every npm dependency to an exact version in `frontend/package.json` — the same supply-chain rule as the Python side, enforced by `tests/test_dependency_policy.py` (a range specifier like `^` or `~` fails the test). Bump a pin only for a vetted reason, run `npm install` in `frontend` to refresh `package-lock.json`, and keep `npm run audit:prod` at zero production advisories — CI enforces the same command. One `overrides` entry keeps mermaid's nested katex on the app's vetted version, because mermaid 11.x declares a katex range whose line is itself vulnerable.

The browser end-to-end tests live in `frontend` and run through Playwright. They are the slowest, so locally they are run on purpose, and the full set is left to CI.

# Review

Review is not a syntax check — CI does that. Review answers the question CI cannot ask: does this solve the right problem, and will it create problems later.

Four things are worth looking at. Does the code solve the task stated in the ticket — not a neighbouring one, not a broader one. Is there evidence: tests failed before the fix and went green after. Is there leftover debris — debug output, commented-out code, temporary files. And are there secrets, internal addresses or other people's names in the changes.

Findings go into the pull request comments, one comment per finding: what is wrong, where exactly, what it risks and what is proposed. Not "bad", but "line such-and-such does not check an empty response; an empty value will crash".

An approval means "I looked and I stand behind what I saw". If you did not check something, say so in a comment. That is normal and honest.

# Release and hotfix

A release is the moment `dev` moves to `main`. First a pull request from `dev` to `main` — the only kind of pull request that moves the stable branch. After it merges, an annotated tag goes onto the head of `main`, and that tag is pushed to the server.

The version is read from the tag, not from a file. In `pyproject.toml` the version is declared dynamic, and the build tool derives it from the tag name. The tag is therefore not decoration — it is the version number of the built package.

Publishing to PyPI is disabled on purpose: the `openkb` name there belongs to upstream, and a fork cannot publish under it. The publish workflow runs manually only and comes back to life after the package is renamed.

A published release cannot be edited afterwards — release immutability is enabled on this repository. So always work through a draft: create the release as a draft, write the description, attach the assets, check it — and only then publish. Everything stays editable until **Publish release** is pressed; after that it does not.

And about the release itself: its notes are not a dump of every commit, but a short coherent description of what changed for the user. The full list is already in the history and in the pull requests.

A hotfix is the single exception to "nothing reaches `main` except through `dev`". When the stable branch breaks, a branch is cut from `main`, fixed, merged into `main` with a tag — and must be brought back into `dev` as the same change. Otherwise the branches drift apart and the next release drags the already-fixed bug back in.

# Language and pace

Everything in this repository is in English: tickets, pull requests, commits, documentation. That way any contributor and any agent can read it, whatever their native language.

And about pace. There are no deadlines here. This is not a job but a contribution: you do it when you have the time and the connection. If you missed a date, then there was no date.
