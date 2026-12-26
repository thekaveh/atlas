"""Which local recovery copies retention may delete, and which it must keep."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import shutil
import subprocess

import pytest

from tests.test_database_backup_admission import (  # noqa: F401 - host_backup_cli is a fixture
    _PRUNE_ENV,
    _SNAPSHOT_SETS,
    _prune_fixture,
    _publish_local_set,
    _run_prune,
    host_backup_cli,
)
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


# --- which local snapshot sets count as published ----------------------------

_KEY = "c" * 64
_FAILED = tuple(f"202601{day:02d}_000000" for day in range(10, 19))


def _directories(root, database):
    return sorted(path.name for path in (root / database).iterdir() if path.is_dir())


def _snapshot_root(tmp_path, published, failed):
    script, root = _prune_fixture(tmp_path, published=())
    for database in ("neo4j", "weaviate"):
        shutil.rmtree(root / database)
    for name in (*published, *failed):
        (root / "neo4j" / name).mkdir(parents=True)
        (root / "weaviate" / f"atlas-{name}-{'b' * 32}").mkdir(parents=True)
    for name in published:
        _publish_local_set(root, name)
    return script, root


def test_a_long_run_of_failures_is_bounded_and_keeps_every_counted_set(tmp_path):
    script, root = _snapshot_root(tmp_path, _SNAPSHOT_SETS, _FAILED)
    assert _run_prune(script, _PRUNE_ENV).returncode == 0
    # The newest three published sets, and the newest three directories.
    assert _directories(root, "neo4j") == [*_SNAPSHOT_SETS[-3:], *_FAILED[-3:]]


def test_new_published_sets_push_out_the_directories_of_failed_runs(tmp_path):
    published = tuple(f"202602{day:02d}_000000" for day in (1, 2, 3))
    script, root = _snapshot_root(tmp_path, (*_SNAPSHOT_SETS, *published), _FAILED)
    assert _run_prune(script, _PRUNE_ENV).returncode == 0
    assert _directories(root, "neo4j") == list(published)
    assert _directories(root, "weaviate") == [f"atlas-{name}-{'b' * 32}" for name in published]


def _tamper_marker(root, name, case):
    neo4j = root / "neo4j" / name
    marker = neo4j / "publication.complete"
    if case == "other-key":
        _publish_local_set(root, name, key="d" * 64)
    elif case == "edited":
        marker.write_text(marker.read_text().replace("manifest_bytes=1", "manifest_bytes=2"))
    elif case == "extra-line":
        marker.write_text("note=1\n" + marker.read_text())
    elif case == "other-set":
        _publish_local_set(root, _SNAPSHOT_SETS[4])
        marker.write_text((root / "neo4j" / _SNAPSHOT_SETS[4] / marker.name).read_text())
    elif case == "partial-dump":
        (neo4j / "snapshot.metadata").write_text("snapshot_state=partial\n")
    elif case == "no-metadata":
        (neo4j / "snapshot.metadata").unlink()
    elif case == "symlink":
        target = root / "marker"
        marker.rename(target)
        marker.symlink_to(target)


@pytest.mark.parametrize("case", [
    "valid", "other-key", "edited", "extra-line", "other-set", "partial-dump", "no-metadata", "symlink",
])
def test_only_a_verified_marker_protects_a_set(tmp_path, case):
    oldest = _SNAPSHOT_SETS[0]
    script, root = _prune_fixture(tmp_path, published=(oldest,))
    _tamper_marker(root, oldest, case)
    result = _run_prune(script, _PRUNE_ENV)
    assert result.returncode == 0, result.stderr
    assert (root / "neo4j" / oldest).exists() is (case == "valid")


def test_the_marker_a_backup_writes_is_the_marker_retention_accepts(tmp_path):
    script, root = _snapshot_root(tmp_path, (), (_SNAPSHOT_SETS[0], *_FAILED[:3]))
    (root / "neo4j" / _SNAPSHOT_SETS[0] / "snapshot.metadata").write_text("snapshot_state=complete\n")
    work = tmp_path / "work"
    work.mkdir()
    capture = subprocess.run(
        ["sh", "-c", f'set -eu\n. "{script}"\nrun_bounded() {{ "$@"; }}\n'
         f"capture_database_snapshots '{work}' {_SNAPSHOT_SETS[0]} {'b' * 32}\n"
         f"mark_database_snapshots_published '{work}' {_SNAPSHOT_SETS[0]} {'b' * 32}\n"],
        env={**os.environ, "BACKUP_MANIFEST_HMAC_KEY": _KEY, "BACKUP_DEPLOYMENT_ID": "atlas-test",
             "BACKUP_NEO4J_SOURCE": "disabled", "BACKUP_WEAVIATE_SOURCE": "disabled"},
        text=True, capture_output=True, check=False, timeout=30,
    )
    assert capture.returncode == 0, capture.stderr
    assert _run_prune(script, _PRUNE_ENV).returncode == 0
    assert _directories(root, "neo4j") == [_SNAPSHOT_SETS[0], *_FAILED[:3]]
    assert _directories(root, "weaviate")[0] == f"atlas-{_SNAPSHOT_SETS[0]}-{'b' * 32}"


def test_failed_retention_after_a_failed_backup_keeps_the_backup_error(host_backup_cli):
    state = host_backup_cli
    state.monkeypatch.setenv("BACKUP_SOURCE", "container")
    state.fail_backup = True

    def fail(_coordinator):
        raise state.module.ContractError("controlled retention failure")

    state.monkeypatch.setattr(state.module.DatabaseCoordinator, "prune_completed_database_snapshots", fail)
    with pytest.raises(SystemExit) as raised:
        state.module._cli()
    assert raised.value.code == 64
    stderr = state.capsys.readouterr().err
    assert "database snapshot retention warning: controlled retention failure" in stderr
    assert stderr.splitlines()[-1] == "database orchestrator: controlled backup failure"


def test_an_interrupted_backup_does_not_start_retention(host_backup_cli):
    state = host_backup_cli
    state.monkeypatch.setenv("BACKUP_SOURCE", "container")
    run = state.module.CommandRunner.run

    def interrupted(runner, command, **kwargs):
        if command[-1] == "/scripts/backup-all.sh":
            raise state.module.SignalInterruption("received signal 15")
        return run(runner, command, **kwargs)

    state.monkeypatch.setattr(state.module.CommandRunner, "run", interrupted)
    with pytest.raises(SystemExit) as raised:
        state.module._cli()
    assert raised.value.code == 130
    assert ("prune",) not in state.events


@pytest.mark.parametrize(("neo4j", "local", "missing"), [
    (True, (), ["neo4j:5.26.31", "cr.weaviate.io/semitechnologies/weaviate:1.38.17", "alpine:3.24.4"]),
    (True, ("alpine", "cr.weaviate.io"), ["neo4j:5.26.31"]),
    (False, ("alpine", "cr.weaviate.io"), []),
    (True, ("alpine", "cr.weaviate.io", "neo4j"), []),
])
def test_a_restore_names_the_images_to_pull_before_it_starts(neo4j, local, missing):
    """The stack's Neo4j image is built, so its base is often not stored
    locally, and every restore helper runs with --pull=never."""
    module = _module()
    runner = module.CommandRunner(token="d" * 32, timeout=5, scope="scope")
    runner.run = lambda argv, **_kwargs: subprocess.CompletedProcess(
        argv, 0 if argv[-1].startswith(local or ("none",)) else 1, "", "")
    plan = module.source_plan("container" if neo4j else "disabled", "container")
    if not missing:
        module.require_restore_images(runner, plan)
        return
    with pytest.raises(module.ContractError) as failure:
        module.require_restore_images(runner, plan)
    assert [line.strip() for line in str(failure.value).splitlines()[1:]] == [f"docker pull {i}" for i in missing]
