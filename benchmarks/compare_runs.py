"""Compare two ``results.json`` files from ``benchmarks/model_suite.py`` (#230).

A leaderboard run is only meaningful as a delta: the same task set, the same
model and settings, and at most one thing changed in between. This tool answers
the question a reviewer actually asks — *did the change move the scores the way
the fix predicts, or did unrelated items move too?*

Who may be blamed for a flip depends on the harness (the judge lives in it):

* harness identical: no flip can be attributed to the judge, so every item
  flip is unexpected;
* harness differs (or its SHA is unknown on either side): unanswerable flips
  are attributable to the judge change — a pipeline question marked
  ``unanswerable`` whose ``correct`` verdict changed, and an unanswerable canary
  whose ``refusal`` verdict changed with no invented detail on either side
  (``canary_verdict`` uses the same refusal markers). Everything else is
  unexpected.

``harness_sha`` is therefore reported and is not a comparability gate.

Usage::

    python benchmarks/compare_runs.py \\
        --baseline docs/local-llm/ollama/qwen3-14b-ctx32768/results.json \\
        --candidate runs/qwen3-14b-judge-fix/results.json \\
        --out runs/compare-qwen3-14b

Writes ``<out>/diff.json`` (machine-readable) and ``<out>/report.md``
(human-readable). Exit code is 0 unless ``--strict`` is given and the verdict
is anything but ``comparable``. The two input files are only read.

The vocabulary follows the suite's own groups: ``tools`` (tool-call
structure), ``pipeline`` (grounded queries, one unanswerable per language) and
``context_recall`` (control facts that must survive wiki generation). The
optional ``canary`` group (fictional entities; hallucination count) is compared
whenever either run carries it.

Two result schemas are read, in any combination. The single-pass schema keeps
``correct`` / ``grounded`` / ``latency_s`` on the item. The repeat schema
(``--repeat N``, #220) keeps only the stable verdict and a per-run count on the
item and moves everything else into ``runs``; there a flag counts as true when
it is true in every run and latency is the mean over runs.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GROUP_KEYS = ("tools", "pipeline", "context_recall")
# Shape version of diff.json. 2: pipeline item keys carry the full question text
# (1 cut them at 60 characters); "harness", "attribution_rule", "excused_changes",
# "coverage", "added_items", "added_groups", "inconsistent_groups", "run_counts"
# and "canary" were added; every "meta" row has "gate"; "scores" rows may carry
# "runs_passed"/"runs_total" and a "canary" row. No key of schema 1 was removed.
DIFF_SCHEMA = 2

# The canary group is optional: the published runs predate it.
CANARY = "canary"

# Field names as model_suite.py writes them. The verdict of a control fact is
# ``retained`` (never ``pass``); in the repeat schema the per-run count sits next
# to the verdict and the single-pass rows sit in ``runs``. Pinned against the
# suite's aggregation in tests/test_compare_runs.py (TestRepeatSchema).
ITEM_LIST = {
    "tools": "scenarios",
    "pipeline": "queries",
    "context_recall": "facts",
    CANARY: "questions",
}
VERDICT_FIELD = {"tools": "pass", "pipeline": "pass", "context_recall": "retained", CANARY: "pass"}
RUN_COUNT_FIELD = {
    "tools": "passed_runs",
    "pipeline": "passed_runs",
    "context_recall": "retained_runs",
    CANARY: "passed_runs",
}
RUNS_FIELD = "runs"

# Metadata that must match for a comparison to mean anything. A different model,
# context window, serving stack or sampling setup is a different series, not a
# delta. ``temperature`` / ``seed`` / ``repeat`` arrived with the repeat protocol:
# absent on both sides is a match (the published runs predate them), recorded on
# one side only is a difference. Not gated: ``api_base`` (masked before it is
# stored, so it says nothing), the label, and the harness SHA, which decides
# what a flip may be attributed to instead (see _harness).
_STRICT_META = ("model", "ctx", "provider", "temperature", "seed", "repeat")
# Kept per group and gated in the same way, see compare().
SAMPLING_FIELD = "sampling_applied"

HARNESS_RULE = {
    "identical": "harness identical: no flip can be attributed to the judge",
    "differs": "harness differs: unanswerable flips are attributable to the judge change",
    "unknown": (
        "harness SHA is unknown on at least one side, so it is treated as different: "
        "unanswerable flips are attributable to the judge change"
    ),
}


def _load(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "groups" not in data:
        raise SystemExit(f"{path}: not a model_suite results.json (no 'groups')")
    return data


def _rate(score: int, total: int) -> float:
    return round(100.0 * score / total, 1) if total else 0.0


def _score(groups: dict[str, Any], name: str) -> tuple[int, int]:
    group = groups.get(name) or {}
    return int(group.get("score") or 0), int(group.get("total") or 0)


def _score_row(groups: dict[str, Any], name: str) -> dict[str, Any]:
    score, total = _score(groups, name)
    row: dict[str, Any] = {"score": score, "total": total, "pct": _rate(score, total)}
    group = groups.get(name) or {}
    if isinstance(group.get("runs_total"), int):
        row["runs_passed"] = int(group.get("runs_passed") or 0)
        row["runs_total"] = group["runs_total"]
    return row


def _runs(row: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for r in row.get(RUNS_FIELD) or [] if isinstance(r, dict)]


def _every_run(row: dict[str, Any], field: str) -> bool:
    """The item's own value, else true only when true in every run."""
    if field in row:
        return bool(row[field])
    runs = _runs(row)
    return bool(runs) and all(bool(r.get(field)) for r in runs)


def _any_run(row: dict[str, Any], field: str) -> bool:
    if field in row:
        return bool(row[field])
    return any(bool(r.get(field)) for r in _runs(row))


def _mean_latency(row: dict[str, Any]) -> float | None:
    own = row.get("latency_s")
    if isinstance(own, (int, float)):
        return float(own)
    values = [r["latency_s"] for r in _runs(row) if isinstance(r.get("latency_s"), (int, float))]
    return statistics.fmean(values) if values else None


def _run_count(row: dict[str, Any], group: str) -> list[int] | None:
    """``[passed, repeat]`` for a repeat-schema item, ``None`` for a single pass."""
    runs = _runs(row)
    if not runs:
        return None
    passed = row.get(RUN_COUNT_FIELD[group])
    if not isinstance(passed, int):
        passed = sum(1 for r in runs if r.get(VERDICT_FIELD[group]))
    return [passed, len(runs)]


def _item_key(row: dict[str, Any], group: str, position: int) -> str:
    """Identity of an item across two runs.

    A pipeline question has no id, so its key is the language plus the FULL
    question text: a truncated key merges two questions with a long shared
    prefix, and the later one silently replaces the earlier.
    """
    if group == "pipeline":
        return f"{row.get('lang', '??')}:{row.get('q', '')}"
    if group == CANARY:
        return str(row.get("id") or f"{row.get('lang', '??')}:{row.get('q', '')}")
    return str(row.get("id") or position)


def _items(groups: dict[str, Any], group: str) -> dict[str, dict[str, Any]]:
    """Every item of one group as ``key -> {pass, runs, ...}``, for either schema."""
    out: dict[str, dict[str, Any]] = {}
    for position, row in enumerate((groups.get(group) or {}).get(ITEM_LIST[group]) or []):
        item: dict[str, Any] = {
            "pass": _every_run(row, VERDICT_FIELD[group]),
            "runs": _run_count(row, group),
        }
        if group == "pipeline":
            item["correct"] = _every_run(row, "correct")
            item["grounded"] = _every_run(row, "grounded")
            item["unanswerable"] = bool(row.get("unanswerable"))
            item["latency_s"] = _mean_latency(row)
        elif group == CANARY:
            item["hallucinated"] = _any_run(row, "hallucinated")
            item["unanswerable"] = bool(row.get("unanswerable"))
            item["refusal"] = _every_run(row, "refusal")
            item["fabricated"] = _any_run(row, "fabricated")
        key = base = _item_key(row, group, position)
        occurrence = 1
        while key in out:  # the same key twice in one run: keep both, in order
            occurrence += 1
            key = f"{base} #{occurrence}"
        out[key] = item
    return out


def _hallucination(group: dict[str, Any] | None) -> dict[str, int] | None:
    if not group:
        return None
    hall = group.get("hallucination") or {}
    return {"score": int(hall.get("score") or 0), "total": int(hall.get("total") or 0)}


def _flips(
    before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]
) -> dict[str, list[str]]:
    """Items on both sides whose verdict changed, split by direction."""
    gained: list[str] = []
    lost: list[str] = []
    for key, was in before.items():
        now = after.get(key)
        if now is None or was["pass"] == now["pass"]:
            continue
        (gained if now["pass"] else lost).append(key)
    return {"gained": sorted(gained), "lost": sorted(lost)}


def _run_counts(
    before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]]
) -> dict[str, dict[str, list[int] | None]]:
    """Per-run counts of shared items that flipped or whose count moved."""
    out: dict[str, dict[str, list[int] | None]] = {}
    for key in sorted(set(before) & set(after)):
        was, now = before[key], after[key]
        if was["runs"] is None and now["runs"] is None:
            continue
        if was["pass"] != now["pass"] or was["runs"] != now["runs"]:
            out[key] = {"baseline": was["runs"], "candidate": now["runs"]}
    return out


def _harness(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Both harness SHAs and whether the judge could have changed between the runs."""
    b, c = baseline.get("harness_sha"), candidate.get("harness_sha")
    # model_suite.harness_sha() writes "unknown" when git cannot be asked.
    known = all(isinstance(sha, str) and sha and sha != "unknown" for sha in (b, c))
    state = "unknown" if not known else ("identical" if b == c else "differs")
    return {"baseline": b, "candidate": c, "state": state}


def _judge_explainable(group: str, was: dict[str, Any] | None, now: dict[str, Any] | None) -> bool:
    """Could a change to the refusal check alone have moved this item?

    Only the unanswerable items are judged by the refusal markers: a pipeline
    question through ``correct``, a canary through ``refusal``. A canary that
    invents a detail on either side is judged by the fixture-fact allowlist,
    which is different code, so that is never the refusal check.
    """
    if was is None or now is None or not (was.get("unanswerable") and now.get("unanswerable")):
        return False
    if group == "pipeline":
        return bool(was["correct"] != now["correct"])
    if group == CANARY:
        return was["refusal"] != now["refusal"] and not (was["fabricated"] or now["fabricated"])
    return False


def _latency(items: dict[str, dict[str, Any]]) -> float | None:
    values = [
        i["latency_s"] for i in items.values() if isinstance(i.get("latency_s"), (int, float))
    ]
    return round(statistics.median(values), 1) if values else None


def compare(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    bg, cg = baseline["groups"], candidate["groups"]

    harness = _harness(baseline, candidate)
    meta: dict[str, Any] = {}
    for key in (*_STRICT_META, "harness_sha"):
        meta[key] = {
            "baseline": baseline.get(key),
            "candidate": candidate.get(key),
            "same": (key in baseline) == (key in candidate)
            and baseline.get(key) == candidate.get(key),
            "gate": key in _STRICT_META,
        }

    scores: dict[str, Any] = {}
    has_canary = bool(bg.get(CANARY) or cg.get(CANARY))
    group_names = (*GROUP_KEYS, CANARY) if has_canary else GROUP_KEYS
    # Which requests of a group got the pins (#389). The pins alone do not tell:
    # the pipeline queries lost theirs with #668 while the header stayed the same.
    for name in group_names:
        base_group, cand_group = bg.get(name) or {}, cg.get(name) or {}
        was, now = (group.get(SAMPLING_FIELD) for group in (base_group, cand_group))
        if base_group and cand_group and (was or now):
            meta[f"{name}.{SAMPLING_FIELD}"] = {
                "baseline": was,
                "candidate": now,
                "same": was == now,
                "gate": True,
            }
    for name in group_names:
        base, cand = _score_row(bg, name), _score_row(cg, name)
        scores[name] = {
            "baseline": base,
            "candidate": cand,
            "delta_points": round(cand["pct"] - base["pct"], 1),
        }

    b_tools, c_tools = _items(bg, "tools"), _items(cg, "tools")
    b_pipe, c_pipe = _items(bg, "pipeline"), _items(cg, "pipeline")
    b_recall, c_recall = _items(bg, "context_recall"), _items(cg, "context_recall")
    b_canary, c_canary = _items(bg, CANARY), _items(cg, CANARY)
    pairs = {
        "tools": (b_tools, c_tools),
        "pipeline": (b_pipe, c_pipe),
        "context_recall": (b_recall, c_recall),
        CANARY: (b_canary, c_canary),
    }

    details = {
        "tools": _flips(b_tools, c_tools),
        "pipeline": _flips(b_pipe, c_pipe),
        "context_recall": _flips(b_recall, c_recall),
    }
    if has_canary:
        details[CANARY] = _flips(b_canary, c_canary)

    # "Scored correct" on an unanswerable question is what the refusal check decides.
    fabricated_before = sorted(k for k, v in b_pipe.items() if v["unanswerable"] and v["correct"])
    fabricated_after = sorted(k for k, v in c_pipe.items() if v["unanswerable"] and v["correct"])

    # Canary: besides pass flips, an answer that starts inventing details while
    # its pass verdict stays the same (it already failed) is a change too.
    canary: dict[str, Any] | None = None
    changed: dict[str, list[str]] = {
        name: flips["gained"] + flips["lost"] for name, flips in details.items()
    }
    if has_canary:
        shared = sorted(set(b_canary) & set(c_canary))
        newly = [
            k for k in shared if c_canary[k]["hallucinated"] and not b_canary[k]["hallucinated"]
        ]
        cleared = [
            k for k in shared if b_canary[k]["hallucinated"] and not c_canary[k]["hallucinated"]
        ]
        canary = {
            "hallucination": {
                "baseline": _hallucination(bg.get(CANARY)),
                "candidate": _hallucination(cg.get(CANARY)),
                "newly_hallucinated": newly,
                "no_longer_hallucinated": cleared,
            }
        }
        changed[CANARY] = changed[CANARY] + newly

    # Attribution (the rule in the module docstring). With an identical harness
    # the judge did not change, so nothing is excused.
    judge_may_differ = harness["state"] != "identical"
    excused: list[str] = []
    unexpected: list[str] = []
    for name, items in changed.items():
        before, after = pairs[name]
        for item in items:
            explained = judge_may_differ and _judge_explainable(
                name, before.get(item), after.get(item)
            )
            (excused if explained else unexpected).append(item)

    # An item on one side only is not a flip — it is a hole in the coverage. A
    # shorter eval set, a group that failed to run and a dropped control fact all
    # look the same here, and treating them as "no change" would let a run pass
    # as comparable after losing evidence (#377). An item only the candidate has
    # changes the group's denominator, so it is named as well.
    holes: dict[str, list[str]] = {}
    added: dict[str, list[str]] = {}
    coverage: dict[str, dict[str, int]] = {}
    groups_missing: list[str] = []
    groups_added: list[str] = []
    for name in group_names:
        before, after = pairs[name]
        missing = sorted(set(before) - set(after))
        extra = sorted(set(after) - set(before))
        if missing:
            holes[name] = missing
        if extra:
            added[name] = extra
        coverage[name] = {
            "baseline": len(before),
            "candidate": len(after),
            "shared": len(set(before) & set(after)),
            "missing": len(missing),
            "added": len(extra),
        }
        in_baseline = bool(before) or bool(_score(bg, name)[1])
        in_candidate = bool(after) or bool(_score(cg, name)[1])
        if in_baseline and not in_candidate:
            groups_missing.append(name)
        elif in_candidate and not in_baseline:
            groups_added.append(name)

    # Verdict for a changed item set. A group the baseline has and the candidate
    # lacks is a different series (not-comparable). Single items missing or added
    # inside a group both runs have leave the shared items comparable but make the
    # group score a different fraction, so they are "suspicious". A group only the
    # candidate has loses nothing and is reported without changing the verdict.
    partial = {
        group: items
        for part in (holes, added)
        for group, items in part.items()
        if group not in groups_missing and group not in groups_added
    }

    # A group score the items do not add up to means this reader and the file
    # disagree about a field (a renamed verdict field reads as "false" everywhere
    # and hides every flip), or the file was edited. Either way the item diff
    # cannot be trusted to be complete.
    inconsistent: dict[str, dict[str, dict[str, int]]] = {}
    for name in group_names:
        for side, groups, read in zip(("baseline", "candidate"), (bg, cg), pairs[name]):
            if not read or "score" not in (groups.get(name) or {}):
                continue
            passing = sum(1 for entry in read.values() if entry["pass"])
            score = _score(groups, name)[0]
            if passing != score:
                inconsistent.setdefault(name, {})[side] = {
                    "score": score,
                    "items_passing": passing,
                }

    verdict = "comparable"
    if any(m["gate"] and not m["same"] for m in meta.values()) or groups_missing:
        verdict = "not-comparable"
    elif unexpected or partial or inconsistent:
        verdict = "suspicious"

    return {
        "schema": DIFF_SCHEMA,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "labels": {"baseline": baseline.get("label"), "candidate": candidate.get("label")},
        "meta": meta,
        "harness": harness,
        "attribution_rule": HARNESS_RULE[harness["state"]],
        "scores": scores,
        "flips": details,
        "fabricated": {"before": fabricated_before, "after": fabricated_after},
        "run_counts": {
            name: counts for name in group_names if (counts := _run_counts(*pairs[name]))
        },
        "canary": canary,
        "excused_changes": sorted(set(excused)),
        "unexpected_changes": sorted(set(unexpected)),
        "coverage": coverage,
        "missing_items": holes,
        "missing_groups": groups_missing,
        "added_items": added,
        "added_groups": groups_added,
        "inconsistent_groups": inconsistent,
        "latency_s_median": {"baseline": _latency(b_pipe), "candidate": _latency(c_pipe)},
        "verdict": verdict,
    }


def _cell(side: dict[str, Any]) -> str:
    text = f"{side['score']}/{side['total']} ({side['pct']}%)"
    if "runs_total" in side:
        text += f", runs {side['runs_passed']}/{side['runs_total']}"
    return text


def _runs_note(counts: dict[str, list[int] | None] | None) -> str:
    """`` (runs 3/3 -> 1/3)`` for an item that carries per-run counts."""
    if not counts:
        return ""

    def one(side: list[int] | None) -> str:
        return f"{side[0]}/{side[1]}" if side else "single pass"

    return f" (runs {one(counts['baseline'])} -> {one(counts['candidate'])})"


def _render(diff: dict[str, Any]) -> str:
    b, c = diff["labels"]["baseline"], diff["labels"]["candidate"]
    lines = [
        f"# Comparison: `{b}` -> `{c}`",
        "",
        f"Generated {diff['generated_utc']}. Verdict: **{diff['verdict']}**",
        "",
        "## Environment",
        "",
        "| field | baseline | candidate | same |",
        "|---|---|---|---|",
    ]
    for key, val in diff["meta"].items():
        same = "yes" if val["same"] else "**no**"
        if not val["gate"]:
            same += " (reported, not a gate)"
        base, cand = (
            "not recorded" if val[side] is None else val[side] for side in ("baseline", "candidate")
        )
        lines.append(f"| `{key}` | {base} | {cand} | {same} |")
    lines += ["", f"Attribution rule — {diff['attribution_rule']}."]

    lines += ["", "## Scores", "", "| group | baseline | candidate | delta |", "|---|---|---|---|"]
    for name, row in diff["scores"].items():
        lines.append(
            f"| {name} | {_cell(row['baseline'])} | {_cell(row['candidate'])} "
            f"| {row['delta_points']:+} pp |"
        )

    lines += ["", "## Item flips", ""]
    for group, flips in diff["flips"].items():
        lines.append(f"- **{group}** — gained: {len(flips['gained'])}, lost: {len(flips['lost'])}")
        counts = diff["run_counts"].get(group, {})
        for item in flips["gained"]:
            lines.append(f"  - + {item}{_runs_note(counts.get(item))}")
        for item in flips["lost"]:
            lines.append(f"  - - {item}{_runs_note(counts.get(item))}")
        moved = [k for k in counts if k not in flips["gained"] and k not in flips["lost"]]
        for item in moved:
            lines.append(f"  - no flip, run count moved: {item}{_runs_note(counts[item])}")

    fab = diff["fabricated"]
    lines += [
        "",
        "## Fabrication check (the unanswerable questions)",
        "",
        f"- scored correct before: {len(fab['before'])}",
        f"- scored correct after: {len(fab['after'])}",
    ]
    for item in fab["before"]:
        if item not in fab["after"]:
            lines.append(f"  - no longer accepted: {item}")
    for item in fab["after"]:
        if item not in fab["before"]:
            lines.append(f"  - newly accepted: {item}")

    canary = diff.get("canary")
    if canary:
        hall = canary["hallucination"]

        def count(side: dict[str, int] | None) -> str:
            return f"{side['score']}/{side['total']}" if side else "not run"

        lines += [
            "",
            "## Canary (fictional entities)",
            "",
            f"- hallucinated answers: {count(hall['baseline'])} -> {count(hall['candidate'])} "
            "(lower is better)",
        ]
        lines += [f"  - newly hallucinated: {item}" for item in hall["newly_hallucinated"]]
        lines += [f"  - no longer hallucinated: {item}" for item in hall["no_longer_hallucinated"]]

    if diff["excused_changes"]:
        lines += [
            "",
            "## Changes attributable to the judge",
            "",
            f"{diff['attribution_rule'][0].upper()}{diff['attribution_rule'][1:]}. "
            "These are unanswerable items whose refusal verdict changed:",
            "",
        ]
        lines += [f"- {item}" for item in diff["excused_changes"]]

    if diff["unexpected_changes"]:
        lines += [
            "",
            "## Unexpected changes",
            "",
            f"{diff['attribution_rule'][0].upper()}{diff['attribution_rule'][1:]}. "
            "These items moved and the judge does not explain it:",
            "",
        ]
        lines += [f"- {item}" for item in diff["unexpected_changes"]]

    lines += ["", "## Coverage", ""]
    for group, cov in diff["coverage"].items():
        lines.append(
            f"- **{group}** — baseline {cov['baseline']}, candidate {cov['candidate']}, "
            f"in both {cov['shared']}"
        )
    if diff["missing_items"] or diff["missing_groups"]:
        lines += [
            "",
            "Present in the baseline and absent from the candidate — a shorter eval set, "
            "a group that did not run, or a dropped control fact. None of these is 'no change':",
            "",
        ]
        for group in diff["missing_groups"]:
            lines.append(f"- group **{group}** has no results at all in the candidate")
        for group, items in diff["missing_items"].items():
            lines.append(f"- **{group}** — {len(items)} item(s) missing")
            lines += [f"  - {item}" for item in items]
    if diff["added_items"] or diff["added_groups"]:
        lines += [
            "",
            "Present only in the candidate — the group score is a different fraction:",
            "",
        ]
        for group in diff["added_groups"]:
            lines.append(f"- group **{group}** is only in the candidate (nothing to compare)")
        for group, items in diff["added_items"].items():
            lines.append(f"- **{group}** — {len(items)} item(s) only in the candidate")
            lines += [f"  - {item}" for item in items]

    if diff["inconsistent_groups"]:
        lines += [
            "",
            "## Score and items disagree",
            "",
            "The group score is not the number of items read as passing, so the item "
            "diff may be incomplete (a renamed field, or an edited file):",
            "",
        ]
        for group, sides in diff["inconsistent_groups"].items():
            for side, val in sides.items():
                lines.append(
                    f"- **{group}** ({side}) — score {val['score']}, "
                    f"but {val['items_passing']} item(s) read as passing"
                )

    lines += ["", "## Verdict", ""]
    verdict = diff["verdict"]
    if verdict == "comparable":
        lines.append(
            "Comparable: model, provider and settings match, the item sets match, "
            f"and no change is left unexplained ({diff['attribution_rule']})."
        )
    elif verdict == "suspicious":
        lines.append(
            f"Suspicious: changes the judge does not explain ({diff['attribution_rule']}), "
            "items present on one side only, or a score that disagrees with its items — "
            "attribute them before publishing."
        )
    else:
        lines.append(
            "Not comparable: model, context window, provider or sampling settings "
            "(temperature, seed, repeat, or the requests they are sent with) differ, or "
            "a group of the baseline has no results in the candidate; this is a "
            "different series."
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diff two model_suite results.json files")
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--out", type=Path, help="directory for diff.json and report.md")
    parser.add_argument(
        "--strict", action="store_true", help="exit 1 when the verdict is not 'comparable'"
    )
    args = parser.parse_args(argv)

    diff = compare(_load(args.baseline), _load(args.candidate))
    report = _render(diff)

    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "diff.json").write_text(
            json.dumps(diff, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        (args.out / "report.md").write_text(report, encoding="utf-8")
        print(f"wrote {args.out / 'diff.json'} and {args.out / 'report.md'}")
    else:
        print(report)

    return 1 if args.strict and diff["verdict"] != "comparable" else 0


if __name__ == "__main__":
    sys.exit(main())
