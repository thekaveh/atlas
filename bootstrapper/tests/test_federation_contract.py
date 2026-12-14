"""Federation contract (#1062): the document, its rejection table and the fixtures.

A small reference validator implements the contract's rules. The test parses the
rejection table from docs/strategy/federation-contract.md and checks that each
fixture gives its expected result. No transport is involved.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CONTRACT = REPO / "docs" / "strategy" / "federation-contract.md"
FIXTURES = REPO / "bootstrapper" / "tests" / "fixtures" / "federation" / "cases.json"
REJECTION_CASES = {"unauthorized", "revoked", "expired", "version-incompatible"}
ARTIFACT_FIELDS = ("uri", "sha256", "expires_at", "authorization")


def _rejection_table() -> dict[str, str]:
    lines = CONTRACT.read_text(encoding="utf-8").splitlines()
    start = lines.index("| Case | Result |")
    rows: dict[str, str] = {}
    for line in lines[start + 2:]:
        if not line.startswith("|"):
            break
        case, result = (cell.strip() for cell in line.strip("|").split("|", 1))
        rows[case] = result
    return rows


def _validate(case: dict) -> str:
    if case.get("kind") == "artifact":
        missing = [f for f in ARTIFACT_FIELDS if not case["artifact"].get(f)]
        return "rejected" if missing else "accepted"
    peer = case["peer"]
    if not peer["authorized"]:
        return "rejected: unauthorized"
    if peer["revoked"]:
        return "rejected: revoked"
    if peer["lease_expires_at"] <= peer["now"]:
        return "rejected: expired"
    if peer["contract_version"] != "1":
        return "rejected: version-incompatible"
    if case.get("event") == "timeout":
        return "reconcile-before-retry"
    return "accepted"


def _fixtures() -> list[dict]:
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


def test_rejection_table_has_one_row_per_case() -> None:
    table = _rejection_table()
    assert set(table) == REJECTION_CASES
    for case, result in table.items():
        assert result.startswith("rejected: " + case), case


@pytest.mark.parametrize("case", sorted(REJECTION_CASES))
def test_each_rejection_case_has_a_passing_fixture(case: str) -> None:
    fixtures = [f for f in _fixtures() if f["case"] == case]
    assert len(fixtures) == 1
    assert _validate(fixtures[0]) == fixtures[0]["expected"] == f"rejected: {case}"


@pytest.mark.parametrize("fixture", _fixtures(), ids=lambda f: f["case"])
def test_every_fixture_gives_its_expected_result(fixture: dict) -> None:
    assert _validate(fixture) == fixture["expected"]


def test_accept_then_timeout_reconciles_before_retry() -> None:
    timeout = next(f for f in _fixtures() if f["case"] == "accept-then-timeout")
    assert _validate(timeout) == "reconcile-before-retry"
    text = CONTRACT.read_text(encoding="utf-8")
    assert "query the remote job by its id before any retry" in text or "queries the remote job by its id before any retry" in text


def test_artifact_references_require_three_fields_and_authorization() -> None:
    artifacts = [f for f in _fixtures() if f.get("kind") == "artifact"]
    assert len(artifacts) == 3
    for fixture in artifacts:
        assert _validate(fixture) == "rejected"
    text = CONTRACT.read_text(encoding="utf-8")
    for field in ARTIFACT_FIELDS:
        assert f"`{field}`" in text


def test_document_names_the_first_unit_and_forbids_replication() -> None:
    text = CONTRACT.read_text(encoding="utf-8")
    assert "tei-reranker" in text
    assert "database replication" in text
    assert "single owner" in text or "single owner of each job's state" in text or "single owner of every job's state" in text
    assert "advertises no credentials" in text
