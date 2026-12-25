"""Multilingual benchmark: a shared core once, then one thin slice per language (#468).

Builds one knowledge base with the real ``openkb`` CLI and asks questions with
known answers. The core covers file formats, a long PDF and a rule that replaces
an older one. A slice is one page and three questions in one language.

The run stops at a time limit and reports what it did not reach. Started again
with the same work directory, it continues where it stopped.

    python -m benchmarks.multilingual --model mimo-v2.6:9b \\
        --api-base http://192.168.0.203:11434 --work ~/bench-work --out ~/bench-results
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

from benchmarks.document_pack import CORE, load_pack, write_documents
from benchmarks.model_suite import apply_sampling_config, harness_sha
from benchmarks.refusal import asserts_value, fold_answer, has_refusal
from benchmarks.scrub import mask_stored

THIRD_PARTY = Path(__file__).resolve().parent / "thirdparty"
# Languages whose refusals ``benchmarks/refusal.py`` knows; others bring their own.
REFUSALS_KNOWN = {"en", "ru", "uk", "pl"}

# Runs one CLI command within so many seconds; raises ``subprocess.TimeoutExpired``.
Execute = Callable[[list[str], float], tuple[int, str]]


@dataclass(frozen=True)
class Step:
    """One document to add (``question`` is ``None``) or one question to ask."""

    id: str
    part: str
    language: str
    path: Path | None = None
    question: dict[str, Any] | None = None


def plan(pack: dict[str, dict[str, Any]], languages: list[str], documents: Path) -> list[Step]:
    """All steps in order: the core, then each language with its own questions."""
    steps = []
    for code in [CORE, *languages]:
        part = pack[code]
        files = part.get("files", [])
        paths = [documents / f"{name}.md" for name in part["documents"]]
        paths += [THIRD_PARTY / entry["file"] for entry in files]
        questions = part["questions"] + [q for entry in files for q in entry["questions"]]
        language = part["language"]
        steps += [Step(f"{code}/{p.name}", code, language, path=p) for p in paths]
        steps += [
            Step(f"{code}/question {n}", code, language, question=q)
            for n, q in enumerate(questions, 1)
        ]
    return steps


def _fold(text: str) -> str:
    """Fold case, dashes and the ways to write a number: 2 747,13 = 2,747.13."""
    text = re.sub(r"[‐‑–—]", "-", fold_answer(text))
    text = re.sub(r"(?<=\d)[\s.,'](?=\d{3}(?!\d))", "", text)
    return re.sub(r"(?<=\d),(?=\d{1,2}(?!\d))", ".", text)


def states(answer: str, fact: str) -> bool:
    """True when *answer* contains *fact*, which may be the start of a word."""
    folded = _fold(fact)
    end = r"(?!\d)" if folded[-1].isdigit() else ""
    return re.search(rf"(?<!\w)(?<!\d\.){re.escape(folded)}{end}", _fold(answer)) is not None


def in_language(answer: str, language: str, pack: dict[str, dict[str, Any]]) -> bool | None:
    """Whether *answer* is in *language*; ``None`` when it is too short to tell."""
    words = re.findall(r"\w+", answer.lower())
    counts: dict[str, int] = {}
    for part in pack.values():
        if common := part.get("common_words"):
            counts[part["language"]] = sum(word in common for word in words)
    most = max(counts.values())
    return None if most < 2 else counts[language] == most


def judge(step: Step, answer: str, pack: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Score an answer without a judge model."""
    assert step.question is not None
    expected = step.question.get("expect")
    if expected:
        correct = all(states(answer, fact) for fact in expected)
    else:
        markers = pack[step.part].get("refusal", [])
        refused = has_refusal(answer) or any(fold_answer(m) in fold_answer(answer) for m in markers)
        correct = refused and not asserts_value(answer)
    language_ok = in_language(answer, step.language, pack)
    status = "pass" if correct and language_ok is not False else "fail"
    return {"status": status, "correct": correct, "language_ok": language_ok, "answer": answer}


class Run:
    """The steps of one run, their results, and the time spent so far."""

    def __init__(
        self,
        work: Path,
        settings: dict[str, Any],
        execute: Execute,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.kb = work / "kb"
        self.settings, self.execute, self.clock = settings, execute, clock
        self.state_path = work / "state.json"
        self.rows: dict[str, dict[str, Any]] = {}
        self.spent = 0.0
        if self.state_path.exists():
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            if state["settings"] != settings:
                raise SystemExit(
                    f"{work} belongs to a run with other settings: {state['settings']}. "
                    "Use another --work directory."
                )
            self.rows, self.spent = state["rows"], state["spent_s"]
        self.pack = load_pack()
        self.steps = plan(self.pack, settings["languages"], work / "documents")
        write_documents(self.pack, work / "documents")

    def _save(self) -> None:
        state = {"settings": self.settings, "spent_s": self.spent, "rows": self.rows}
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.state_path)

    def _configure(self, language: str) -> None:
        """Set the language, the context length and the sampling of the next step."""
        path = self.kb / ".openkb" / "config.yaml"
        config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        config |= {"language": language, "context_length": self.settings["context_length"]}
        path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
        apply_sampling_config(self.kb, self.settings["provider"], self.settings["seed"])

    def _do(self, step: Step, seconds: float) -> dict[str, Any]:
        if not (self.kb / ".openkb" / "config.yaml").exists():
            self.kb.mkdir(parents=True, exist_ok=True)
            name = f"{self.settings['provider']}/{self.settings['model']}"
            code, output = self.execute(
                ["openkb", "init", "-m", name, "-l", step.language], seconds
            )
            if code:
                raise SystemExit(f"openkb init failed: {output}")
        self._configure(step.language)
        if step.question is None:
            code, output = self.execute(["openkb", "add", str(step.path)], seconds)
            ok = code == 0 and "[ERROR]" not in output
            return {"status": "ok"} if ok else {"status": "error", "output": output[-2000:]}
        code, output = self.execute(["openkb", "query", step.question["q"]], seconds)
        if code or "[ERROR]" in output or not output.strip():
            return {"status": "error", "output": output[-2000:]}
        return judge(step, output.strip(), self.pack)

    def go(self, limit_s: float) -> None:
        """Do the open steps; stop at the limit. Steps that broke are tried again."""
        for step in self.steps:
            if self.rows.get(step.id, {}).get("status", "error") != "error":
                continue
            if self.spent >= limit_s:
                return
            started = self.clock()
            row = None
            try:
                row = self._do(step, limit_s - self.spent)
            except subprocess.TimeoutExpired:
                pass
            finally:
                # Also when the user stops the run: the time was spent.
                seconds = self.clock() - started
                self.spent += seconds
                if row is not None:
                    self.rows[step.id] = row | {"seconds": round(seconds, 1)}
                self._save()
            if row is None:
                return
            print(f"[{self.spent / 60:.0f} min] {step.id}: {row['status']}", flush=True)

    def results(self) -> dict[str, Any]:
        """Everything the report needs; steps without a row are ``not run``."""
        parts: dict[str, Any] = {}
        for step in self.steps:
            row = self.rows.get(step.id, {"status": "not run"})
            if step.question is not None:
                row = {"kind": step.question["kind"], "question": step.question["q"], **row}
            group = "documents" if step.question is None else "questions"
            part = parts.setdefault(step.part, {"documents": {}, "questions": {}})
            part[group][step.id] = row
        return {
            **self.settings,
            "minutes": round(self.spent / 60, 1),
            "complete": all(self.rows.get(s.id, {}).get("status") for s in self.steps),
            "parts": parts,
        }


def _count(rows: dict[str, dict[str, Any]], status: str) -> int:
    return sum(row["status"] == status for row in rows.values())


def render_report(results: dict[str, Any]) -> str:
    """The results as Markdown."""
    head = "complete" if results["complete"] else "**not complete**: the time limit was reached"
    lines = [
        f"# Multilingual benchmark: {results['model']}",
        "",
        f"- Run: {head}, {results['minutes']} minutes",
        f"- Context length: {results['context_length']} tokens; seed: {results['seed']}",
        f"- OpenKB: {results['harness_sha']}",
        "",
        "| Part | Documents added | Questions passed | Wrong | Broke | Not run |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for name, part in results["parts"].items():
        documents, questions = part["documents"], part["questions"]
        every = documents | questions
        lines.append(
            f"| {name} | {_count(documents, 'ok')} of {len(documents)} "
            f"| {_count(questions, 'pass')} of {len(questions)} | {_count(questions, 'fail')} "
            f"| {_count(every, 'error')} | {_count(every, 'not run')} |"
        )
    lines += ["", "## Not passed", ""]
    for part in results["parts"].values():
        for step, row in (part["documents"] | part["questions"]).items():
            if row["status"] in ("fail", "error"):
                if row["status"] == "error":  # the message is at the end of the output
                    reason, text = "broke", " ".join(row["output"].split())[-300:]
                else:
                    reason = "wrong answer" if not row["correct"] else "wrong language"
                    text = " ".join(row["answer"].split())[:300]
                lines.append(f"- {step}, {reason}: {row.get('question', '')} → {text}")
    return "\n".join(lines) + "\n"


def _cli(kb: Path, provider: str, api_base: str) -> Execute:
    env = {"LLM_API_KEY": "bench-key", **os.environ}
    base = api_base.rstrip("/")
    if provider == "ollama_chat":
        env["OLLAMA_API_BASE"] = base
    else:
        env["OPENAI_API_BASE"] = f"{base}/v1"

    def execute(args: list[str], seconds: float) -> tuple[int, str]:
        done = subprocess.run(
            args,
            cwd=kb,
            env=env,
            input="\n",
            capture_output=True,
            text=True,
            timeout=seconds,
        )
        return done.returncode, done.stdout

    return execute


def main(argv: list[str] | None = None) -> None:
    known = [code for code in load_pack() if code != CORE]
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--model", required=True)
    parser.add_argument("--provider", default="ollama_chat", choices=["ollama_chat", "openai"])
    parser.add_argument("--api-base", required=True)
    parser.add_argument("--work", required=True, type=Path, help="kept between runs")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--languages", default=",".join(known), help="default: %(default)s")
    parser.add_argument("--context-length", type=int, default=65536)
    parser.add_argument("--limit-minutes", type=float, default=90)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)
    languages = args.languages.split(",")
    if unknown := set(languages) - set(known):
        parser.error(f"no document pack for: {', '.join(sorted(unknown))}")

    settings = {
        "model": args.model,
        "provider": args.provider,
        "context_length": args.context_length,
        "seed": args.seed,
        "languages": languages,
        "harness_sha": harness_sha(),
    }
    work = args.work.expanduser().resolve()
    work.mkdir(parents=True, exist_ok=True)
    run = Run(work, settings, _cli(work / "kb", args.provider, args.api_base))
    run.go(args.limit_minutes * 60)
    results = mask_stored(run.results())
    out = args.out.expanduser()
    out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(results, ensure_ascii=False, indent=2)
    (out / "results.json").write_text(text + "\n", encoding="utf-8")
    report = render_report(results)
    (out / "report.md").write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
