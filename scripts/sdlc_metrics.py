"""Print how long pull requests wait and how often CI runs are lost (#1148).

    python3 scripts/sdlc_metrics.py            # the last day
    python3 scripts/sdlc_metrics.py --days 7

Needs the ``gh`` command, signed in. It only reads: one request for 25 pull requests or
100 runs, and one or two for each cancelled run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from statistics import median

from verdict_label import READY, gh, verdicts

_PULLS = """
query($search: String!, $endCursor: String) {
  search(query: $search, type: ISSUE, first: 25, after: $endCursor) {
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest {
      number mergedAt
      reviews(last: 100) { nodes { author { login } submittedAt state body } }
      comments(last: 100) { nodes { author { login } createdAt body } }
    } }
  }
}
"""


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def pulls(search: str) -> list[dict]:
    out = gh(
        *("api", "graphql", "--paginate", "--slurp"),
        *("-f", f"query={_PULLS}", "-f", f"search={search}"),
    )
    return [node for page in json.loads(out) for node in page["data"]["search"]["nodes"]]


def ready_since(pull: dict, owner: str) -> datetime | None:
    """Since when *pull* is ready: the first such verdict after the last other one.

    A second look after a small change does not start the time again.
    """
    entries = [
        {
            "user": node["author"],
            "submitted_at": node.get("submittedAt") or node.get("createdAt"),
            "state": node.get("state"),
            "body": node["body"],
        }
        for node in pull["reviews"]["nodes"] + pull["comments"]["nodes"]
    ]
    since = None
    for when, label in verdicts(entries, owner):
        if pull["mergedAt"] and when > pull["mergedAt"]:
            break
        since = (since or when) if label == READY else None
    return _time(since) if since else None


def runs(repository: str, start: datetime) -> list[dict]:
    """The finished runs of the workflow CI for pull requests and pushes since *start*."""
    found, day = {}, start
    while day.date() <= datetime.now(UTC).date():  # GitHub gives at most 1000 runs a search
        path = f"repos/{repository}/actions/workflows/ci.yml/runs?created={day:%Y-%m-%d}"
        pages = json.loads(gh("api", "--paginate", "--slurp", f"{path}&per_page=100"))
        for run in (run for page in pages for run in page["workflow_runs"]):
            if run["status"] == "completed" and _time(run["created_at"]) >= start:
                found[run["id"]] = run
        day += timedelta(days=1)
    return list(found.values())


def cut_off(repository: str, run: dict) -> list[str]:
    """The names of the jobs of a cancelled *run* that were stopped by their time limit."""
    jobs = json.loads(gh("api", f"repos/{repository}/actions/runs/{run['id']}/jobs?per_page=100"))
    names = []
    for job in jobs["jobs"]:
        if job["conclusion"] != "cancelled" or not job["started_at"]:
            continue
        lasted = _time(job["completed_at"]) - _time(job["started_at"])
        if lasted < timedelta(minutes=5):  # no limit is shorter: a newer run replaced it
            continue
        notes = json.loads(gh("api", f"repos/{repository}/check-runs/{job['id']}/annotations"))
        if any("exceeded the maximum execution time" in note["message"] for note in notes):
            names.append(job["name"])
    return names


def _hours(spans: list[timedelta]) -> str:
    if not spans:
        return "–"
    hours = [span.total_seconds() / 3600 for span in spans]
    return f"{median(hours):.1f} h (longest {max(hours):.1f} h)"


def report(repository: str, days: int) -> str:
    now = datetime.now(UTC)
    start, owner = now - timedelta(days=days), repository.partition("/")[0]
    base = f"repo:{repository} is:pr"
    waiting = [ready_since(pull, owner) for pull in pulls(f"{base} is:open draft:false")]
    merged = pulls(f"{base} merged:>={start:%Y-%m-%dT%H:%M:%SZ}")
    waited = [
        _time(pull["mergedAt"]) - since for pull in merged if (since := ready_since(pull, owner))
    ]
    checked = runs(repository, start)
    ends = Counter(run["conclusion"] for run in checked)
    cancelled = [run for run in checked if run["conclusion"] == "cancelled"]
    with ThreadPoolExecutor(8) as pool:
        lost = list(pool.map(lambda run: cut_off(repository, run), cancelled))
    jobs = Counter(name for names in lost for name in names)
    again = [run for run in checked if run["run_attempt"] > 1]
    rows = [
        ("Pull requests merged", len(merged)),
        ("Time from the verdict to the merge, median", _hours(waited)),
        ("Ready and waiting now", sum(1 for since in waiting if since)),
        ("They wait, median", _hours([now - since for since in waiting if since])),
        ("CI runs", f"{len(checked)}, green {ends['success']}, red {ends['failure']}"),
        ("CI runs replaced by a newer one", sum(1 for names in lost if not names)),
        ("CI runs cut off by a time limit", sum(1 for names in lost if names)),
        ("Jobs that were cut off", ", ".join(f"{n} {c}×" for n, c in jobs.most_common()) or "–"),
        ("CI runs started again", sum(run["run_attempt"] - 1 for run in again)),
        (
            "Unstable: green at a repeat, same commit",
            sum(1 for run in again if run["conclusion"] == "success"),
        ),
    ]
    title = "the last day" if days == 1 else f"the last {days} days"
    lines = [f"**{title.capitalize()}** (until {now:%Y-%m-%d %H:%M} UTC)", "", "| | |", "|---|---|"]
    return "\n".join(lines + [f"| {name} | {value} |" for name, value in rows])


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--days", type=int, default=1)
    days = parser.parse_args(argv).days
    if days < 1:
        parser.error("--days must be 1 or more")
    print(report(os.environ.get("GITHUB_REPOSITORY", "mike-011/OpenKB"), days))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
