"""The multilingual benchmark, with a fake model and a fake clock (#468)."""

from __future__ import annotations

import subprocess

import pytest
import yaml

from benchmarks.document_pack import CORE, load_pack
from benchmarks.multilingual import (
    REFUSALS_KNOWN,
    THIRD_PARTY,
    Run,
    in_language,
    judge,
    plan,
    render_report,
    states,
)

PACK = load_pack()
SETTINGS = {
    "model": "fake",
    "provider": "ollama_chat",
    "context_length": 65536,
    "languages": ["en", "ru", "uk"],
    "harness_sha": "abc",
}
REFUSAL = {
    "English": "There is no information about it in the wiki.",
    "Russian": "В вики нет данных, и это не указано.",
    "Ukrainian": "У вікі немає даних, і це не вказано.",
}
SENTENCE = {
    "English": "It is {} and this is in the wiki.",
    "Russian": "Это {}, и это указано в вики.",
    "Ukrainian": "Це {}, і це вказано у вікі для всіх.",
}


class FakeOpenKB:
    """Stands in for the CLI: every command takes a minute on a fake clock."""

    def __init__(self, work):
        self.kb, self.now, self.commands, self.broken = work / "kb", 0.0, [], set()
        steps = plan(PACK, SETTINGS["languages"], work / "documents")
        self.expect = {s.question["q"]: s.question.get("expect") for s in steps if s.question}

    def clock(self):
        return self.now

    def config(self):
        return yaml.safe_load((self.kb / ".openkb" / "config.yaml").read_text(encoding="utf-8"))

    def execute(self, args, seconds):
        self.commands.append(args)
        if args[1] == "init":
            (self.kb / ".openkb").mkdir()
            (self.kb / ".openkb" / "config.yaml").write_text("model: fake\n", encoding="utf-8")
            return 0, ""
        if seconds < 60:
            self.now += seconds
            raise subprocess.TimeoutExpired(args, seconds)
        self.now += 60
        if args[-1] in self.broken:
            return 0, "progress " * 100 + "[ERROR] the model server is gone"
        if args[1] == "add":
            return 0, "[OK] added"
        language, expect = self.config()["language"], self.expect[args[2]]
        return 0, SENTENCE[language].format(" / ".join(expect)) if expect else REFUSAL[language]


@pytest.fixture
def openkb(tmp_path):
    return FakeOpenKB(tmp_path)


def _run(tmp_path, openkb, **settings):
    return Run(tmp_path, SETTINGS | settings, openkb.execute, openkb.clock)


def _statuses(run):
    parts = run.results()["parts"].values()
    return [row["status"] for p in parts for rows in p.values() for row in rows.values()]


def test_a_full_run_passes_and_records_its_settings(tmp_path, openkb):
    run = _run(tmp_path, openkb)
    run.go(90 * 60)
    results = run.results()
    assert results["complete"] and results["minutes"] == len(run.steps) == 25
    assert set(_statuses(run)) == {"ok", "pass"}
    assert openkb.config()["context_length"] == results["context_length"] == 65536
    assert "generation" not in openkb.config()
    report = render_report(results)
    assert "- sampling: not applied" in report
    assert "| core | 6 of 6 | 7 of 7 | 0 | 0 | 0 |" in report


def test_the_run_stops_at_the_limit_and_says_what_was_not_run(tmp_path, openkb):
    run = _run(tmp_path, openkb)
    run.go(14.5 * 60)
    results = run.results()
    assert openkb.now == 14.5 * 60
    assert not results["complete"]
    assert _statuses(run).count("not run") == 25 - 14
    report = render_report(results)
    assert "not complete" in report
    assert "| uk | 0 of 1 | 0 of 3 | 0 | 0 | 4 |" in report


def test_a_stopped_run_continues_without_repeating_anything(tmp_path, openkb):
    _run(tmp_path, openkb).go(10 * 60)
    first = len(openkb.commands)
    _run(tmp_path, openkb).go(10 * 60)
    assert len(openkb.commands) == first
    run = _run(tmp_path, openkb)
    run.go(90 * 60)
    assert run.results()["complete"] and run.results()["minutes"] == 25
    commands = [tuple(c) for c in openkb.commands]
    assert len(commands) == len(set(commands)) == 26


def test_time_is_counted_when_the_user_stops_the_run(tmp_path, openkb):
    def interrupted(args, seconds):
        if args[1] == "add":
            openkb.now += 30
            raise KeyboardInterrupt
        return openkb.execute(args, seconds)

    with pytest.raises(KeyboardInterrupt):
        Run(tmp_path, SETTINGS, interrupted, openkb.clock).go(90 * 60)
    run = _run(tmp_path, openkb)
    assert run.spent == 30 and set(_statuses(run)) == {"not run"}


def test_a_step_that_broke_is_reported_and_tried_again(tmp_path, openkb):
    question = PACK["ru"]["questions"][0]["q"]
    openkb.broken.add(question)
    run = _run(tmp_path, openkb)
    run.go(90 * 60)
    assert _statuses(run).count("error") == 1
    report = render_report(run.results())
    assert "ru/question 1, broke" in report and "the model server is gone" in report
    openkb.broken.clear()
    run = _run(tmp_path, openkb)
    run.go(90 * 60)
    assert openkb.commands[-1] == ["openkb", "query", question]
    assert _statuses(run).count("error") == 0


def test_a_work_directory_of_other_settings_is_refused(tmp_path, openkb):
    _run(tmp_path, openkb).go(60)
    with pytest.raises(SystemExit, match="other settings"):
        _run(tmp_path, openkb, context_length=8192)


@pytest.mark.parametrize(
    ("answer", "fact", "expected"),
    [
        ("Port **8461**.", "8461", True),
        ("Port 18461", "8461", False),
        ("Port 84610", "8461", False),
        ("Total: 2,747.13", "2 747,13", True),
        ("Итого 2747,13 ₸", "2 747,13", True),
        ("Владелец — Невилл Аршавина", "Аршавин", True),
        ("2–4 days", "2-4", True),
        ("46.9 g", "46,9", True),
        ("version 1.14", "14", False),
    ],
)
def test_facts_are_found_in_the_ways_they_are_written(answer, fact, expected):
    assert states(answer, fact) is expected


def test_language_of_an_answer():
    for language, text in REFUSAL.items():
        assert in_language(text, language, PACK) is True
    assert in_language(REFUSAL["English"], "Russian", PACK) is False
    assert in_language(REFUSAL["Russian"], "Ukrainian", PACK) is False
    assert in_language("8461", "Russian", PACK) is None


def test_a_right_answer_in_the_wrong_language_and_an_invented_one_fail(tmp_path):
    steps = {s.id: s for s in plan(PACK, ["ru"], tmp_path)}
    row = judge(steps["ru/question 2"], "It is 14 days and this is in the policy.", PACK)
    assert (row["status"], row["correct"], row["language_ok"]) == ("fail", True, False)
    assert judge(steps["ru/question 3"], "Это стоит 500 рублей в месяц.", PACK)["status"] == "fail"


def test_a_language_can_bring_its_own_refusal(tmp_path):
    part = {
        "language": "German",
        "documents": {"dienst": "Text"},
        "common_words": ["der", "die", "das", "ist", "es", "keine", "zu", "nicht"],
        "refusal": ["keine angaben"],
        "questions": [{"kind": "unanswerable", "q": "Was kostet der Dienst?"}],
    }
    pack = PACK | {"de": part}
    step = plan(pack, ["de"], tmp_path)[-1]
    assert judge(step, "Es gibt keine Angaben zu den Kosten.", pack)["status"] == "pass"


@pytest.mark.parametrize("code", [code for code in PACK if code != CORE])
def test_every_language_can_be_scored(code):
    words = PACK[code]["common_words"]
    assert len(words) >= 10 and all(isinstance(w, str) and w == w.lower() for w in words)
    assert code in REFUSALS_KNOWN or PACK[code]["refusal"]


def test_core_files_have_the_expected_answers():
    listed = yaml.safe_load((THIRD_PARTY / "documents.yaml").read_text(encoding="utf-8"))
    known = {d["file"]: d["questions"] for d in listed["documents"]}
    for entry in PACK[CORE]["files"]:
        questions = {q["q"]: q for q in known[entry["file"]]}
        for question in entry["questions"]:
            original = questions[question["q"]]
            answers = original.get("expect") or [original["options"][original["answer"]]]
            for fact, answer in zip(question["expect"], answers, strict=True):
                assert states(answer, fact)
