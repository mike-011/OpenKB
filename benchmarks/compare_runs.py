"""Compare two ``results.json`` files from ``benchmarks/model_suite.py`` (#230).

A leaderboard run is only meaningful as a delta: the same task set, the same
harness, and a judge whose behaviour changed once. This tool answers the
question a reviewer actually asks — *did the change move the scores the way
the fix predicts, or did unrelated items move too?*

Usage::

    python benchmarks/compare_runs.py \\
        --baseline docs/local-llm/ollama/qwen3-14b-ctx32768/results.json \\
        --candidate runs/qwen3-14b-judge-fix/results.json \\
        --out runs/compare-qwen3-14b

Writes ``<out>/diff.json`` (machine-readable) and ``<out>/report.md``
(human-readable). Exit code is 0 unless ``--strict`` is given and the diff is
flagged suspicious.

The vocabulary follows the suite's own groups: ``tools`` (tool-call
structure), ``pipeline`` (grounded queries, one unanswerable per language) and
``context_recall`` (control facts that must survive wiki generation). The
optional ``canary`` group (fictional entities; hallucination count) is compared
whenever either run carries it.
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
# The canary group is optional: the published runs predate it.
CANARY = "canary"

# Metadata that must match for a comparison to mean anything. A different model,
# context window or harness is a different series, not a delta.
_STRICT_META = ("model", "ctx", "harness_sha")


def _load(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "groups" not in data:
        raise SystemExit(f"{path}: not a model_suite results.json (no 'groups')")
    return data


def _score(groups: dict[str, Any], name: str) -> tuple[int, int]:
    group = groups.get(name) or {}
    return int(group.get("score") or 0), int(group.get("total") or 0)


def _rate(score: int, total: int) -> float:
    return round(100.0 * score / total, 1) if total else 0.0


def _tools_items(groups: dict[str, Any]) -> dict[str, bool]:
    return {
        s["id"]: bool(s.get("pass")) for s in (groups.get("tools") or {}).get("scenarios") or []
    }


def _pipeline_items(groups: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for q in (groups.get("pipeline") or {}).get("queries") or []:
        key = f"{q.get('lang', '??')}:{q.get('q', '')[:60]}"
        out[key] = {
            "pass": bool(q.get("pass")),
            "correct": bool(q.get("correct")),
            "grounded": bool(q.get("grounded")),
            "unanswerable": bool(q.get("unanswerable")),
            "latency_s": q.get("latency_s"),
        }
    return out


def _recall_items(groups: dict[str, Any]) -> dict[str, bool]:
    facts = (groups.get("context_recall") or {}).get("facts") or []
    out: dict[str, bool] = {}
    for fact in facts:
        key = str(fact.get("id") or fact.get("fact") or fact.get("value") or len(out))
        # model_suite.py writes ``retained`` per control fact; no other field is a verdict.
        out[key] = bool(fact.get("retained"))
    return out


def _canary_items(groups: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in (groups.get(CANARY) or {}).get("questions") or []:
        key = str(row.get("id") or f"{row.get('lang', '??')}:{row.get('q', '')}")
        out[key] = {
            "pass": bool(row.get("pass")),
            "hallucinated": bool(row.get("hallucinated")),
            "unanswerable": bool(row.get("unanswerable")),
        }
    return out


def _hallucination(group: dict[str, Any] | None) -> dict[str, int] | None:
    if not group:
        return None
    hall = group.get("hallucination") or {}
    return {"score": int(hall.get("score") or 0), "total": int(hall.get("total") or 0)}


def _flips(before: dict[str, Any], after: dict[str, Any]) -> dict[str, list[str]]:
    """Items whose boolean verdict changed, split by direction."""
    gained: list[str] = []
    lost: list[str] = []
    for key, was in before.items():
        now = after.get(key)
        if now is None:
            continue
        if isinstance(was, dict):
            was, now = was["pass"], now["pass"]
        if was == now:
            continue
        (gained if now else lost).append(key)
    return {"gained": sorted(gained), "lost": sorted(lost)}


def _latency(items: dict[str, dict[str, Any]]) -> float | None:
    values = [
        i["latency_s"] for i in items.values() if isinstance(i.get("latency_s"), (int, float))
    ]
    return round(statistics.median(values), 1) if values else None


def compare(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    bg, cg = baseline["groups"], candidate["groups"]

    meta: dict[str, Any] = {}
    for key in _STRICT_META:
        meta[key] = {
            "baseline": baseline.get(key),
            "candidate": candidate.get(key),
            "same": baseline.get(key) == candidate.get(key),
        }

    scores: dict[str, Any] = {}
    has_canary = bool(bg.get(CANARY) or cg.get(CANARY))
    group_names = (*GROUP_KEYS, CANARY) if has_canary else GROUP_KEYS
    for name in group_names:
        bs, bt = _score(bg, name)
        cs, ct = _score(cg, name)
        scores[name] = {
            "baseline": {"score": bs, "total": bt, "pct": _rate(bs, bt)},
            "candidate": {"score": cs, "total": ct, "pct": _rate(cs, ct)},
            "delta_points": round(_rate(cs, ct) - _rate(bs, bt), 1),
        }

    b_tools, c_tools = _tools_items(bg), _tools_items(cg)
    b_pipe, c_pipe = _pipeline_items(bg), _pipeline_items(cg)
    b_recall, c_recall = _recall_items(bg), _recall_items(cg)
    b_canary, c_canary = _canary_items(bg), _canary_items(cg)

    details = {
        "tools": _flips(b_tools, c_tools),
        "pipeline": _flips(b_pipe, c_pipe),
        "context_recall": _flips(b_recall, c_recall),
    }
    if has_canary:
        details[CANARY] = _flips(b_canary, c_canary)

    # The fabrication check only exists for the unanswerable question of each
    # language, so those are the items a judge fix is allowed to move.
    fabricated_before = sorted(k for k, v in b_pipe.items() if v["unanswerable"] and v["correct"])
    fabricated_after = sorted(k for k, v in c_pipe.items() if v["unanswerable"] and v["correct"])
    allowed = set(fabricated_before) ^ set(fabricated_after)
    unexpected = [
        item
        for group in ("tools", "context_recall")
        for item in details[group]["gained"] + details[group]["lost"]
    ]
    unexpected += [
        item
        for item in details["pipeline"]["gained"] + details["pipeline"]["lost"]
        if item not in allowed
    ]

    # Canary answers are about fictional entities, so any movement there is the
    # model's doing: a pass flip, and equally an answer that starts inventing
    # details while its pass verdict stays the same (it already failed).
    canary: dict[str, Any] | None = None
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
        unexpected += details[CANARY]["gained"] + details[CANARY]["lost"] + newly

    # An item that is in the baseline and absent from the candidate is not a
    # flip — it is a hole. A shorter eval set, a group that failed to run and a
    # dropped control fact all look the same here, and treating them as "no
    # change" would let a run pass as comparable after losing evidence (#377).
    holes: dict[str, list[str]] = {}
    for name, before, after in (
        ("tools", b_tools, c_tools),
        ("pipeline", b_pipe, c_pipe),
        ("context_recall", b_recall, c_recall),
        (CANARY, b_canary, c_canary),
    ):
        missing = sorted(set(before) - set(after))
        if missing:
            holes[name] = missing
    groups_missing = [
        name
        for name in group_names
        if (bg.get(name) or {}).get("total") and not (cg.get(name) or {}).get("total")
    ]

    verdict = "comparable"
    if any(not m["same"] for m in meta.values()) or groups_missing:
        verdict = "not-comparable"
    elif unexpected or holes:
        verdict = "suspicious"

    return {
        "schema": 1,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "labels": {"baseline": baseline.get("label"), "candidate": candidate.get("label")},
        "meta": meta,
        "scores": scores,
        "flips": details,
        "fabricated": {"before": fabricated_before, "after": fabricated_after},
        "canary": canary,
        "unexpected_changes": sorted(set(unexpected)),
        "missing_items": holes,
        "missing_groups": groups_missing,
        "latency_s_median": {"baseline": _latency(b_pipe), "candidate": _latency(c_pipe)},
        "verdict": verdict,
    }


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
        lines.append(f"| `{key}` | {val['baseline']} | {val['candidate']} | {same} |")

    lines += ["", "## Scores", "", "| group | baseline | candidate | delta |", "|---|---|---|---|"]
    for name, row in diff["scores"].items():
        base, cand = row["baseline"], row["candidate"]
        lines.append(
            f"| {name} | {base['score']}/{base['total']} ({base['pct']}%) "
            f"| {cand['score']}/{cand['total']} ({cand['pct']}%) | {row['delta_points']:+} pp |"
        )

    lines += ["", "## Item flips", ""]
    for group, flips in diff["flips"].items():
        lines.append(f"- **{group}** — gained: {len(flips['gained'])}, lost: {len(flips['lost'])}")
        for item in flips["gained"]:
            lines.append(f"  - + {item}")
        for item in flips["lost"]:
            lines.append(f"  - - {item}")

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

    if diff["unexpected_changes"]:
        lines += [
            "",
            "## Unexpected changes",
            "",
            "These items moved although a judge fix has no business touching them — "
            "tool-call structure, control facts and canary answers are judged by different code:",
            "",
        ]
        lines += [f"- {item}" for item in diff["unexpected_changes"]]

    if diff.get("missing_items") or diff.get("missing_groups"):
        lines += [
            "",
            "## Missing evidence",
            "",
            "Present in the baseline and absent from the candidate — a shorter eval set, "
            "a group that did not run, or a dropped control fact. None of these is 'no change':",
            "",
        ]
        for group, items in (diff.get("missing_items") or {}).items():
            lines.append(f"- **{group}** — {len(items)} item(s) missing")
            lines += [f"  - {item}" for item in items]
        for group in diff.get("missing_groups") or []:
            lines.append(f"- group **{group}** has no results at all")

    lines += ["", "## Verdict", ""]
    verdict = diff["verdict"]
    if verdict == "comparable":
        lines.append("Comparable: environment matches and every flip is explained by the judge.")
    elif verdict == "suspicious":
        lines.append(
            "Suspicious: flips outside the judge's reach — attribute them before publishing."
        )
    else:
        lines.append(
            "Not comparable: model, context window or harness SHA differ; "
            "this is a different series."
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
