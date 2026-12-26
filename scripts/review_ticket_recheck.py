"""Weekly re-check of open review tickets (#1301).

Reads a ``gh issue list`` JSON file and runs the filing-time linter
(``scripts/lint_review_ticket.py``) on every open ticket with an
``atlas-review:`` marker, with its evidence links resolved in this checkout.
It changes labels only, and never an issue's text:

- a ticket with an evidence link that no longer resolves gets
  ``review-quality:stale-evidence``, and loses it once every link resolves;
- with ``--backfill``, a ticket that fails the blocking bar also gets
  ``review-quality:needs-revision``. The filing-time workflow removes that one.

    python -m scripts.review_ticket_recheck --repo-root . --input issues.json --dry-run
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

from scripts import lint_review_ticket as linter

STALE = "review-quality:stale-evidence"
NEEDS_REVISION = "review-quality:needs-revision"
LABELS = {
    STALE: ("fbca04", "Evidence link in a review ticket no longer resolves"),
    NEEDS_REVISION: ("d93f0b", "Review ticket fails the #1246 minimum bar"),
}


def _changes(issue: dict, repo_root: Path, backfill: bool) -> dict[str, list[str]]:
    has = {label["name"] for label in issue.get("labels") or []}
    found = linter.lint(issue["body"], title=issue.get("title"), repo_root=repo_root)
    wanted = {STALE} if any(violation.rule == "E1" for violation in found) else set()
    if backfill and any(violation.blocking for violation in found):
        wanted.add(NEEDS_REVISION)
    return {"add": sorted(wanted - has), "remove": sorted((has & {STALE}) - wanted)}


def plan(issues: list[dict], repo_root: Path, backfill: bool = False) -> dict[int, dict[str, list[str]]]:
    """The label changes for each marked issue; an unmarked issue is not listed."""
    return {issue["number"]: _changes(issue, repo_root, backfill)
            for issue in issues if linter.MARKER.search(issue.get("body") or "")}


def _gh(*args: str) -> None:
    subprocess.run(["gh", *args], check=True, stdout=subprocess.DEVNULL)


def apply(changes: dict[int, dict[str, list[str]]]) -> None:
    for label in sorted({label for change in changes.values() for label in change["add"]}):
        color, description = LABELS[label]
        _gh("label", "create", label, "--color", color, "--description", description, "--force")
    for number, change in changes.items():
        for flag, labels in (("--add-label", change["add"]), ("--remove-label", change["remove"])):
            for label in labels:
                _gh("issue", "edit", str(number), flag, label)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo-root", type=Path, default=Path("."), help="the checkout the evidence must resolve in")
    parser.add_argument("--input", type=Path, required=True, help="gh issue list --json number,title,body,labels")
    parser.add_argument("--backfill", action="store_true", help=f"also add {NEEDS_REVISION}")
    parser.add_argument("--dry-run", action="store_true", help="print the changes and make none")
    args = parser.parse_args(argv)
    changes = plan(json.loads(args.input.read_text(encoding="utf-8")), args.repo_root, args.backfill)
    for number, change in changes.items():
        for sign, labels in (("+", change["add"]), ("-", change["remove"])):
            for label in labels:
                print(f"#{number} {sign}{label}")
    changed = sum(1 for change in changes.values() if change["add"] or change["remove"])
    print(f"{changed} of {len(changes)} marked tickets change{' (dry run)' if args.dry_run else ''}")
    if not args.dry_run:
        apply(changes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
