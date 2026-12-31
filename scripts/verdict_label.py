"""Show the verdict of a pull request as a label (#1140).

``verdict: ready to merge`` or ``verdict: needs changes``, never both; without a verdict
none. What counts as a verdict is written in ``docs/golden-principles.md#review-verdict``.
Run by ``.github/workflows/verdict-label.yml``, and by hand for all open pull requests:

    python3 scripts/verdict_label.py --all
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

REVIEWERS = {"paskoaleks1986-prog", "paleroyal33-cmd"}
LABELS = {
    "## Review: ready to merge": "verdict: ready to merge",
    "## Review: needs changes": "verdict: needs changes",
}
READY, CHANGES = LABELS.values()


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def verdicts(entries: list[dict], owner: str) -> list[tuple[str, str]]:
    """Time and label of each verdict in *entries*, the reviews and comments, by time."""
    found = []
    for entry in entries:
        login = (entry.get("user") or {}).get("login")
        when = entry.get("submitted_at") or entry.get("created_at") or ""
        state = entry.get("state")
        if state in ("PENDING", "DISMISSED"):
            continue
        first = (entry.get("body") or "").strip().partition("\n")[0].strip()
        if login == owner and state in ("APPROVED", "CHANGES_REQUESTED"):
            found.append((when, READY if state == "APPROVED" else CHANGES))
        elif login in REVIEWERS and first in LABELS:
            found.append((when, LABELS[first]))
    return sorted(found)


def verdict(entries: list[dict], owner: str) -> str | None:
    """The label for the latest verdict in *entries*."""
    found = verdicts(entries, owner)
    return found[-1][1] if found else None


def update(number: int, repository: str) -> str:
    """Set the label of pull request *number*, take the other away, and say what it is."""

    def pages(path: str) -> list[dict]:
        text = gh("api", "--paginate", "--slurp", f"repos/{repository}/{path}?per_page=100")
        return [entry for page in json.loads(text) for entry in page]

    entries = pages(f"pulls/{number}/reviews") + pages(f"issues/{number}/comments")
    label = verdict(entries, repository.partition("/")[0])
    present = {entry["name"] for entry in pages(f"issues/{number}/labels")}
    change = []
    if label and label not in present:
        change += ["--add-label", label]
    for other in present & {READY, CHANGES} - {label}:
        change += ["--remove-label", other]
    if change:
        gh("pr", "edit", str(number), "-R", repository, *change)
    return f"#{number}: {label or 'no verdict'}{' (changed)' if change else ''}"


def main(argv: list[str]) -> int:
    repository = os.environ.get("GITHUB_REPOSITORY", "mike-011/OpenKB")
    for name, color in ((READY, "0e8a16"), (CHANGES, "d93f0b")):
        gh("label", "create", name, "-R", repository, "--color", color, "--force")
    if argv == ["--all"]:
        listed = gh("pr", "list", "-R", repository, "-L", "500", "--json", "number")
        numbers = [entry["number"] for entry in json.loads(listed)]
    else:
        numbers = [int(number) for number in argv]
    failed = False
    for number in numbers:
        try:
            print(update(number, repository))
        except subprocess.CalledProcessError as exc:  # the others have their turn
            print(f"#{number}: {exc.stderr.strip()}")
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
