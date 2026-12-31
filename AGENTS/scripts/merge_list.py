"""List the open pull requests by what is missing until the merge (#1177).

    python3 AGENTS/scripts/merge_list.py

READY means: the latest verdict of a reviewer of record is "ready to merge" and is about the
present head, the checks are green, there is no conflict, and it is no draft. A pull request
that contains the commits of another one is listed after it. Changes nothing on GitHub; it fetches the branches of the clone.

"reviewed by its own account" is a warning: for files that run in CI, change what is installed,
the sign-in or the rules, the golden principles ask for another reviewer. The script does not
know which files those are.
"""

from __future__ import annotations

import work


def missing(pull: dict) -> list[str]:
    """What is missing until the merge; nothing for a pull request that is ready."""
    reasons = []
    label, current = work.verdict(pull)
    if label is None:
        reasons.append("no review")
    elif not current:
        reasons.append("changed after the review")
    elif label != work.READY:
        reasons.append("needs changes")
    if pull["mergeable"] == "CONFLICTING":
        reasons.append("conflict")
    elif pull["mergeable"] == "UNKNOWN":
        reasons.append("GitHub is still looking for conflicts, run this again")
    checks = pull["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
    state = checks["state"] if checks else "MISSING"
    if state != "SUCCESS":
        reasons.append(f"checks: {state.lower()}")
    if pull["isDraft"]:
        reasons.append("draft")
    return reasons


def contains(upper: dict, lower: dict) -> bool:
    """Whether the branch of *upper* was built on the branch of *lower*."""
    heads = lower["headRefOid"], upper["headRefOid"]
    return heads[0] != heads[1] and not work.git("merge-base", "--is-ancestor", *heads).returncode


def in_order(pulls: list[dict]) -> list[tuple[dict, list[int]]]:
    """Each pull request with the numbers of those that go in before it."""
    below = {
        pull["number"]: [other["number"] for other in pulls if contains(pull, other)]
        for pull in pulls
    }
    # What contains another one contains also all that this one contains, so it has more.
    ordered = sorted(pulls, key=lambda pull: (len(below[pull["number"]]), pull["number"]))
    return [(pull, below[pull["number"]]) for pull in ordered]


def main() -> int:
    for pull, below in in_order(work.fetch(issues=False)[1]):
        own = " (reviewed by its own account)" if work.own_review(pull) else ""
        after = f" (after {', '.join(f'#{number}' for number in below)})" if below else ""
        state = "; ".join(missing(pull)) or "READY"
        print(f"#{pull['number']:<5} {state}{own}{after} | {pull['title']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
