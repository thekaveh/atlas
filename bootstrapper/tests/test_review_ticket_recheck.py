"""The weekly re-check of open review tickets (#1301): labels only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from scripts import review_ticket_recheck as recheck
from tests.test_lint_review_ticket import BLOB, _ticket

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/review-ticket-recheck.yml"
UNWORKABLE = f"| [`start.py`]({BLOB}/start.py) | the flag parser |"  # R1: no line anchor


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "start.py").write_text("x = 1\n" * 20)
    return tmp_path


def _evidence(line=10, path="start.py"):
    return f"| [`{path}:{line}`]({BLOB}/{path}#L{line}) | the flag parser |"


def _issue(number, evidence=None, labels=(), body=None):
    return {"number": number, "title": "feat(x): y", "labels": [{"name": name} for name in labels],
            "body": _ticket(evidence or _evidence()) if body is None else body}


@pytest.mark.parametrize("dead", [_evidence(path="gone.py"), _evidence(line=99)])
def test_a_dead_link_adds_the_label_once(repo, dead):
    changes = recheck.plan([_issue(1, dead), _issue(2, dead, [recheck.STALE])], repo)
    assert changes == {1: {"add": [recheck.STALE], "remove": []}, 2: {"add": [], "remove": []}}


def test_valid_links_remove_the_label(repo):
    changes = recheck.plan([_issue(1, labels=[recheck.STALE, "area:docs"]), _issue(2)], repo)
    assert changes == {1: {"add": [], "remove": [recheck.STALE]}, 2: {"add": [], "remove": []}}


def test_an_issue_without_the_marker_is_left_alone(repo):
    unmarked = _ticket(_evidence(path="gone.py")).replace("atlas-review:", "atlas-other:")
    assert recheck.plan([_issue(1, body=unmarked), _issue(2, body=""), {"number": 3, "body": None}], repo) == {}


def test_backfill_adds_but_never_removes_needs_revision(repo):
    issues = [_issue(1, UNWORKABLE), _issue(2, labels=[recheck.NEEDS_REVISION])]
    assert recheck.plan(issues, repo)[1] == {"add": [], "remove": []}
    changes = recheck.plan(issues, repo, backfill=True)
    assert changes == {1: {"add": [recheck.NEEDS_REVISION], "remove": []}, 2: {"add": [], "remove": []}}


def test_main_changes_labels_and_nothing_else(repo, tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(recheck.subprocess, "run", lambda args, **_kwargs: calls.append(args))
    source = tmp_path / "issues.json"
    source.write_text(json.dumps([_issue(1, _evidence(path="gone.py")), _issue(2, labels=[recheck.STALE])]))
    args = ["--repo-root", str(repo), "--input", str(source)]

    assert recheck.main([*args, "--dry-run"]) == 0
    assert calls == []
    assert capsys.readouterr().out == (
        f"#1 +{recheck.STALE}\n#2 -{recheck.STALE}\n2 of 2 marked tickets change (dry run)\n")

    assert recheck.main(args) == 0
    assert [call[1:3] for call in calls] == [["label", "create"], ["issue", "edit"], ["issue", "edit"]]
    assert calls[1:] == [["gh", "issue", "edit", "1", "--add-label", recheck.STALE],
                         ["gh", "issue", "edit", "2", "--remove-label", recheck.STALE]]


def test_no_automation_edits_an_issue_body():
    for path in (WORKFLOW, ROOT / "scripts/review_ticket_recheck.py"):
        text = path.read_text(encoding="utf-8")
        for forbidden in ("--body", "-F body", "PATCH", "issue comment"):
            assert forbidden not in text, (path.name, forbidden)


def test_the_workflow_runs_weekly_and_by_hand_with_one_write_permission():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = workflow[True]  # YAML reads the key `on` as true
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert triggers["workflow_dispatch"]["inputs"]["backfill"]["default"] is False
    assert workflow["permissions"] == {"contents": "read", "issues": "write"}
    assert all("permissions" not in job for job in workflow["jobs"].values())
