"""Which local recovery copies retention may delete, and which it must keep."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import subprocess

import pytest

from tests.test_database_backup_repair_contracts import _module
from tests.test_database_backup_resource_and_rollback_guards import _cutover_coordinator


WEEK_SECONDS = 7 * 86400


def _created(days: float) -> str:
    stamp = datetime.now(timezone.utc) - timedelta(days=days)
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _rollback_runner(module, volumes: dict[str, str]):
    """A runner whose Docker knows these Neo4j rollback volumes: owner -> CreatedAt."""
    runner = module.CommandRunner(token="d" * 32, timeout=5, scope="scope")
    names = {f"atlas-db-neo4j-rollback-{owner}": owner for owner in volumes}
    removed: list[str] = []

    def record(name: str) -> str:
        labels = {
            module.OWNER_LABEL: names[name], module.SCOPE_LABEL: "scope",
            module.ROLE_LABEL: "neo4j-rollback",
        }
        return json.dumps([{"Name": name, "CreatedAt": volumes[names[name]], "Labels": labels}])

    def run(command, **_kwargs):
        def done(code, text=""):
            return subprocess.CompletedProcess(command, code, text, "")

        if command[:3] == ["docker", "volume", "ls"]:
            return done(0, "\n".join(names) if command[-1].endswith("=neo4j-rollback") else "")
        if command[:3] == ["docker", "volume", "inspect"]:
            return done(1) if command[-1] in removed else done(0, record(command[-1]))
        assert command[:3] == ["docker", "volume", "rm"], command
        removed.append(command[-1])
        return done(0)

    runner.run = run
    return runner, removed


@pytest.mark.parametrize("case", [
    (_created(1), WEEK_SECONDS, False),
    (_created(10), WEEK_SECONDS, True),
    (_created(1), 0, True),
    ("2020-01-01T10:00:00+02:00", WEEK_SECONDS, True),
    ("2020-01-01T10:00:00", WEEK_SECONDS, True),
    ("not a date", WEEK_SECONDS, False),
    ("not a date", 0, True),
], ids=["young-kept", "old-removed", "guard-off", "old-with-offset", "old-without-zone",
        "unknown-age-kept", "unknown-age-guard-off"])
def test_rollback_pruning_respects_the_minimum_age(capsys, case):
    created, min_age_seconds, expected = case
    module = _module()
    candidate = f"atlas-db-neo4j-rollback-{'a' * 32}"
    # The newest volume sorts first, so the candidate is beyond keep=1.
    runner, removed = _rollback_runner(module, {"e" * 32: "zzzz", "a" * 32: created})

    runner.prune_retained_rollbacks(set(), keep=1, min_age_seconds=min_age_seconds)

    assert removed == ([candidate] if expected else [])
    notice = f"keeping rollback volume {candidate}"
    assert (notice in capsys.readouterr().err) is not expected


@pytest.mark.parametrize(("value", "seconds"), [
    (None, WEEK_SECONDS), ("0", 0), ("1", 86400), ("365", 365 * 86400),
])
def test_restore_passes_the_configured_minimum_age_to_pruning(monkeypatch, value, seconds):
    monkeypatch.delenv("BACKUP_LOCAL_ROLLBACK_MIN_AGE_DAYS", raising=False)
    module = _module()
    coordinator, _contents, _running = _cutover_coordinator(module, "never")
    coordinator.env_values = {} if value is None else {"BACKUP_LOCAL_ROLLBACK_MIN_AGE_DAYS": value}
    calls: list[dict] = []
    coordinator.runner.prune_retained_rollbacks = lambda _retained, **kwargs: calls.append(kwargs)

    coordinator.cutover()

    assert [call["min_age_seconds"] for call in calls] == [seconds]


@pytest.mark.parametrize("value", ["366", "07", "-1", "week", "1.5"])
def test_invalid_minimum_age_prunes_nothing_and_keeps_the_restore(monkeypatch, capsys, value):
    monkeypatch.setenv("BACKUP_LOCAL_ROLLBACK_MIN_AGE_DAYS", value)
    module = _module()
    coordinator, contents, _running = _cutover_coordinator(module, "never")
    calls: list[dict] = []
    coordinator.runner.prune_retained_rollbacks = lambda _retained, **kwargs: calls.append(kwargs)

    coordinator.cutover()

    assert calls == []
    assert contents["neo-live"] == "neo-new"
    assert "BACKUP_LOCAL_ROLLBACK_MIN_AGE_DAYS must be a canonical integer from 0 to 365" in capsys.readouterr().err
