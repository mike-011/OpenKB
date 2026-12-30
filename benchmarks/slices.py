"""Run the model suite in slices: stored steps, a time budget, retries (#1042).

A run is a list of named steps, ``<group>/<pass>/<step>``: ``tools/1/t06-list``,
``pipeline/2/add``, ``canary/3/c03-en-dambldor``. ``Steps.run`` does a step once
and keeps its result. With a work folder the results are in ``state.json`` and
the knowledge base of each pass stays on disk, so a later start goes on with the
first step that has no result. Nothing here judges an answer or counts a score.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import re
import shutil
import signal
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import portalocker

from openkb.locks import atomic_write_text, flock

try:  # package import, or a script in this folder: see model_suite.py
    from benchmarks.scrub import mask_stored
except ImportError:
    from scrub import mask_stored  # type: ignore[no-redef]

VERSION = 1  # of state.json
STATE, LOCK = "state.json", "lock"
# Seconds before the second and the third attempt after a transient error.
RETRY_PAUSES = (30.0, 120.0)

# The server was not reached at all, so the model was not asked.
_UNREACHABLE = (
    r"connection (?:error|refused)|econnrefused|cannot connect|connect call failed"
    r"|no route to host|name or service not known|name resolution"
)
UNREACHABLE_RE = re.compile(_UNREACHABLE, re.IGNORECASE)
# "timed out after 3600 s" is the limit of the suite for one command (``_run_cli``):
# an hour was enough, it is not tried again.
TRANSIENT_RE = re.compile(
    rf"{_UNREACHABLE}|connection (?:reset|aborted)|econnreset|server disconnected"
    r"|remote end closed|bad ?gateway|service ?unavailable|gateway ?time-?out"
    r"|(?:error|code|status)\D{0,8}50[234]\b|timeout|timed out(?! after \d+ s\b)",
    re.IGNORECASE,
)

# Errors of a server that is down for a while. A timeout is not one of them: the
# model can be too slow for a document, and that is a result.
OUTAGE_RE = re.compile(
    rf"{_UNREACHABLE}|connection (?:reset|aborted)|econnreset|server disconnected"
    r"|remote end closed|bad ?gateway|service ?unavailable"
    r"|(?:error|code|status)\D{0,8}50[23]\b",
    re.IGNORECASE,
)

# A step returns its result and, when it failed, the text of the error.
Do = Callable[[], tuple[dict[str, Any], "str | None"]]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def code_fingerprint(root: Path) -> str:
    """Changes with the suite, with OpenKB CE and with its pinned dependencies."""
    files = [root / "pyproject.toml", root / "uv.lock", *(root / "benchmarks").glob("*.py")]
    files += [
        path
        for path in (root / "openkb").rglob("*")
        if path.is_file() and not {"__pycache__", "web"} & set(path.relative_to(root).parts)
    ]
    digest = hashlib.sha256()
    for path in sorted(files):
        if path.exists():
            digest.update(f"{path.relative_to(root).as_posix()}\0".encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()[:16]


def tree_fingerprint(folder: Path, *, without: str) -> str:
    """Changes with every file below *folder*, except those named *without*."""
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.name != without:
            digest.update(f"{path.relative_to(folder).as_posix()}\0".encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()[:16]


def _under(name: str, selector: str) -> bool:
    return name == selector or name.startswith(f"{selector}/")


def _test(name: str) -> str:
    """The test of a step, the same in every pass: ``canary/c03-en-dambldor``."""
    group, _, step = name.split("/")
    return f"{group}/{step}"


class Steps:
    """The results of the steps of one run; in memory when there is no *folder*."""

    def __init__(
        self,
        folder: Path | None = None,
        state: dict[str, Any] | None = None,
        *,
        only: Iterable[str] = (),
        max_seconds: float | None = None,
        pauses: tuple[float, ...] = (),
        stop_when_unreachable: bool = False,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        say: Callable[[str], None] = lambda line: None,
    ) -> None:
        self.folder = folder
        self.state = state if state is not None else new_state({})
        self.only = tuple(only)
        self.max_seconds, self.pauses = max_seconds, pauses
        self.stop_when_unreachable = stop_when_unreachable
        self.clock, self.sleep, self.say = clock, sleep, say
        self.started = clock()
        self.open: set[str] = set()  # asked for in this start, and still without a result
        self.stopped: str | None = None  # why no further step is started
        self.failed = False  # stopped by a fault, not by the time budget
        self._server_down = False

    # --- what there is to do

    def done(self, name: str) -> bool:
        return name in self.state["rows"]

    def keeps(self, name: str) -> bool:
        """False for a test that was dropped from this run."""
        return _test(name) not in self.state["dropped"]

    def drop(self, tests: Iterable[str]) -> None:
        """Leave *tests* out of the run from now on. Their results stay in the state."""
        self.state["dropped"] = sorted({*self.state["dropped"], *tests})
        self._save()

    def redo_errors(self) -> list[str]:
        """Open the steps again that ended with an error of the connection (#1044).

        With an ``add`` all steps of its pass that build on it are opened too.
        The stored errors stay, and the count of attempts begins anew. It does no
        step: a command that is given again and again would never end.
        """
        names = {
            name
            for name, entry in self.state["retries"].items()
            if self.done(name)
            and self.keeps(name)
            and self._selected(name)
            and not entry["answered"]
        }
        passes = {name.split("/")[1] for name in names if name.endswith("/add")}
        for number in passes:
            if self.folder is not None and not (self.folder / f"pass-{number}" / "kb").is_dir():
                raise SystemExit(f"the knowledge base of pass {number} is gone: nothing is changed")
        for name in self.state["rows"]:
            group, number, step = name.split("/")
            if number in passes and group != "tools" and step != "init":
                names.add(name)
        for name in names:
            del self.state["rows"][name]
            if entry := self.state["retries"].get(name):
                entry["answered"], entry["used"] = False, 0
        self._save()
        return sorted(names)

    def set_base(self, number: int, base: str | None) -> None:
        """Remember what the wiki of a pass is; ``None`` while an ``add`` changes it."""
        self.state["bases"][str(number)] = base
        self._save()

    def wants(self, names: Iterable[str]) -> bool:
        """Whether this start still has to do one of *names*."""
        return self.stopped is None and any(
            not self.done(name) and self._selected(name) for name in names
        )

    def is_open(self, group: str) -> bool:
        return any(_under(name, group) for name in self.open)

    def _selected(self, name: str) -> bool:
        return not self.only or any(_under(name, selector) for selector in self.only)

    # --- doing it

    def halt(self, reason: str, *, failed: bool = True) -> None:
        """Start no further step. Stored results can still be read."""
        self.stopped, self.failed = reason, failed

    def _time_up(self) -> bool:
        if self.max_seconds is None or self.clock() - self.started < self.max_seconds:
            return False
        self.halt(f"the time budget of {self.max_seconds:g} s is used up", failed=False)
        return True

    def run(
        self,
        name: str,
        do: Do,
        *,
        needed: bool = False,
        asks: bool = True,
        others_build_on_it: bool = False,
    ) -> dict[str, Any] | None:
        """The result of a step: the stored one, or a new one; ``None`` if left open.

        *needed* is for a step that a selected step builds on, ``asks=False`` for
        one that does not use the model server and so says nothing about it. When
        *others_build_on_it*, a server that is down stops the run: the steps after
        it would be judged on half of the documents (#1044).
        """
        if self.done(name):
            return self.state["rows"][name]
        self.open.add(name)
        if self.stopped or not (needed or self._selected(name)) or self._time_up():
            return None
        self.state["running"] = name
        self._save()
        row, error = self._attempts(name, do, others_build_on_it) if asks else do()
        self.state["running"] = None
        if row is None:
            self._save()
            return None
        self.open.discard(name)
        # Masked before it is stored: the state then holds no address of a server.
        self.state["rows"][name] = mask_stored(row)
        self.state["finished_utc"] = utc_now()
        self._save()
        minutes = (self.clock() - self.started) / 60
        self.say(f"[{minutes:.0f} min] {name}: {'error' if error else 'done'}")
        return self.state["rows"][name]

    def _attempts(
        self, name: str, do: Do, others_build_on_it: bool
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Do a step, again after a transient error. Every such error is kept.

        The limit counts the attempts of all starts together, so a step that fails
        every time gets its error stored and does not stay open for ever.
        """
        attempts = len(self.pauses) + 1
        for pause in (*self.pauses, None):
            row, error = do()
            if not self.pauses:
                return row, error
            if error is None or TRANSIENT_RE.search(error) is None:
                self._server_down = False
                if name in self.state["retries"]:
                    self.state["retries"][name]["answered"] = error is None
                return row, error
            kept = self.state["retries"].setdefault(name, {"errors": [], "used": 0})
            kept["errors"].append(mask_stored(error[:300]))
            kept["answered"] = False
            # An outage uses up no attempt of a step that others build on.
            outage = others_build_on_it and OUTAGE_RE.search(error) is not None
            kept["used"] += not outage
            self._save()
            # Nobody was asked: no error of the model, so the step waits for the next start.
            wait = self.stop_when_unreachable and UNREACHABLE_RE.search(error) is not None
            used_up = not outage and kept["used"] >= attempts * (2 if wait else 1)
            # A server that is down costs the pauses once, not at every step.
            if used_up or (self._server_down and not wait and not others_build_on_it):
                self._server_down = True
                return row, error
            if pause is None:
                fault = "cannot be reached" if UNREACHABLE_RE.search(error) else "does not work"
                self.halt(f"the model server {fault} ({name}: {kept['errors'][-1]})")
            if pause is None or self._time_up():
                return None, error
            self.say(f"{name}: {kept['errors'][-1]} - next attempt in {pause:g} s")
            self.sleep(pause)
        raise AssertionError("the last attempt always returns")

    @contextlib.contextmanager
    def pass_folder(self, number: int) -> Iterator[Path]:
        """The folder of a pass. It stays on disk when the run has a work folder."""
        if self.folder is None:
            with tempfile.TemporaryDirectory(prefix="openkb-bench-") as temporary:
                yield Path(temporary)
        else:
            path = self.folder / f"pass-{number}"
            path.mkdir(exist_ok=True)
            yield path

    # --- what the report says about the way here

    def history(self) -> dict[str, Any]:
        """Keys for ``results.json``; empty for a run without incidents."""
        retries = {
            name: {"errors": entry["errors"], "answered": entry["answered"]}
            for name, entry in self.state["retries"].items()
            if self.done(name)
            and self.keeps(name)
            and (entry["answered"] or len(entry["errors"]) > 1)
        }
        # An interrupted question is asked again from the start. An interrupted or
        # repeated ``add`` goes on, so its time covers only the last part.
        stopped = {*self.state["interrupted"], *self.state["retries"]}
        adds = sorted(name for name in stopped if name.endswith("/add") and self.done(name))
        found = {
            "retries": retries,
            "interrupted_adds": adds,
            "dropped": self.state["dropped"],
        }
        return {key: value for key, value in found.items() if value}

    def _save(self) -> None:
        if self.folder is not None:
            text = json.dumps(self.state, ensure_ascii=False, indent=1)
            atomic_write_text(self.folder / STATE, text)


def new_state(settings: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": VERSION,
        "settings": settings,
        "started_utc": utc_now(),
        "finished_utc": None,
        "running": None,  # the step that a killed run was at
        "interrupted": [],
        "retries": {},
        "dropped": [],
        "bases": {},  # number of the pass -> what its wiki was after ``add``
        "rows": {},
    }


def _load(folder: Path, settings: dict[str, Any]) -> dict[str, Any]:
    path = folder / STATE
    if not path.exists():
        if any(entry.name != LOCK for entry in folder.iterdir()):
            raise SystemExit(f"{folder} is not empty and has no {STATE}: use another --work folder")
        return new_state(settings)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        version, stored = state["version"], state["settings"]
        if version == VERSION:
            for key, empty in new_state({}).items():
                if isinstance(empty, (dict, list)) and not isinstance(state[key], type(empty)):
                    raise TypeError(key)
                state[key]  # a KeyError when it is missing
            if not all(isinstance(row, dict) for row in state["rows"].values()):
                raise TypeError("rows")
            for entry in state["retries"].values():
                if not (isinstance(entry["errors"], list) and isinstance(entry["used"], int)):
                    raise TypeError("retries")
                entry["answered"]
    except (ValueError, KeyError, TypeError) as exc:
        raise SystemExit(f"{path} cannot be read ({exc!r}): use another --work folder") from exc
    if version != VERSION:
        raise SystemExit(f"{path} has version {version}, this suite writes {VERSION}")
    if changed := [key for key in settings if stored.get(key) != settings[key]]:
        lines = [f"  {key}: {stored.get(key)} -> {settings[key]}" for key in changed]
        raise SystemExit(
            f"{folder} belongs to another run, and results of two runs are never mixed:\n"
            + "\n".join(lines)
            + "\nRun it with the same settings and code, or use another --work folder."
        )
    if state["running"]:
        state["interrupted"] = sorted({*state["interrupted"], state["running"]})
        state["running"] = None
    return state


@contextlib.contextmanager
def open_work(folder: Path, settings: dict[str, Any], **options: Any) -> Iterator[Steps]:
    """The steps stored in *folder*, for one process at a time.

    Refuses a folder of a run with other *settings*. The system frees the lock
    when the process ends, also when it is killed.
    """
    folder = folder.resolve()  # the commands run in another folder
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / LOCK).open("a") as handle:
        try:
            flock(handle, exclusive=True, timeout=0)
        except portalocker.LockException as exc:
            raise SystemExit(f"{folder} is in use by another run") from exc
        steps = Steps(folder, _load(folder, settings), **options)
        steps._save()
        yield steps


def fresh_folder(path: Path) -> Path:
    """An empty folder at *path*; what a stopped attempt left there is removed."""
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def check_selection(selected: Iterable[str], known: Iterable[str], flag: str) -> None:
    """Refuse a name that no step has: it would silently select nothing."""
    names = list(known)
    for selector in selected:
        if not any(_under(name, selector) for name in names):
            raise SystemExit(f"{flag}: no step {selector!r}; --list shows the steps of the run")


def split_names(text: str) -> set[str]:
    return {name.strip().strip("/") for name in text.split(",") if name.strip()}


def positive_seconds(text: str) -> int:
    """Argparse type for ``--max-seconds``."""
    seconds = int(text)
    if seconds < 1:
        raise argparse.ArgumentTypeError("the time budget must be at least 1 second")
    return seconds


@contextlib.contextmanager
def sigterm_as_ctrl_c() -> Iterator[None]:
    """End on SIGTERM as on Ctrl-C, which also ends the running ``openkb`` command."""
    if threading.current_thread() is not threading.main_thread():
        yield  # only the main thread may set a handler
        return
    before = signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


def history_lines(results: dict[str, Any]) -> list[str]:
    """What happened on the way, when something did (#1042)."""
    lines = []
    if retries := results.get("retries"):
        answered = sum(entry["answered"] for entry in retries.values())
        lines.append(
            f"- **Retried after a connection error or a timeout**: {len(retries)} steps, "
            f"{answered} of them got an answer: {', '.join(retries)}"
        )
    if adds := results.get("interrupted_adds"):
        lines.append(
            f"- **Interrupted or repeated, and continued**: {', '.join(adds)}; "
            "the time of `add` covers only the last part"
        )
    if dropped := results.get("dropped"):
        lines.append(f"- **Tests left out of this run**: {', '.join(dropped)}")
    return lines
