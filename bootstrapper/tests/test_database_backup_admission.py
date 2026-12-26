"""Host backup admission, prepared restore-plan admission, the one-shot container guard, and CommandRunner launch and signal ownership."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import types
import uuid
from pathlib import Path

import pytest

from tests.test_cloudflared_backup_contracts import _backup_s3_env, _fake_s3_boundary
from tests.test_database_backup_repair_contracts import BACKUP_ENTRYPOINT, REPO, SNAPSHOTS, _module


@pytest.fixture
def host_backup_cli(tmp_path, monkeypatch, capsys):
    """Run the real CLI against a synthetic checkout and controlled boundaries."""
    module = _module()
    repo = tmp_path / "checkout"
    repo.mkdir()
    monkeypatch.setattr(module, "__file__", str(repo / "services/backup/database_orchestrator.py"))
    for key in tuple(os.environ):
        if key.startswith(("BACKUP_", "ATLAS_", "COMPOSE_", "NEO4J_", "WEAVIATE_")) or key in {"PROJECT_NAME", "GRAPH_DB_AUTH"}:
            monkeypatch.delenv(key)
    monkeypatch.setattr(sys, "argv", ["database_orchestrator.py", "backup"])
    state = types.SimpleNamespace(
        module=module, repo=repo, events=[], running=True, fail_backup=False,
        monkeypatch=monkeypatch, capsys=capsys,
    )
    _control_host_backup_boundaries(state, monkeypatch)
    return state


def _control_host_backup_boundaries(state, monkeypatch):
    module = state.module
    original_init = module.DatabaseCoordinator.__init__

    def lock(config, token, timeout):
        config.command_runner(token, timeout)
        module.pin_docker_selection(config.runner)
        module.docker_daemon_identity(config.runner)
        state.events.append(("lock",))
        return types.SimpleNamespace(
            acquire=lambda: state.events.append(("acquire",)),
            release=lambda: state.events.append(("release",)),
            poison=lambda reason: state.events.append(("poison", reason)),
        )

    def coordinator_init(coordinator, *args, **kwargs):
        state.events.append(("coordinator",))
        original_init(coordinator, *args, **kwargs)

    def unexpected_process(*args, **kwargs):
        raise AssertionError(f"unexpected real process: {args}")

    monkeypatch.setattr(module, "deployment_boundary", lock)
    monkeypatch.setattr(module.DatabaseCoordinator, "__init__", coordinator_init)
    monkeypatch.setattr(module.signal, "signal", lambda *_args: state.events.append(("signal",)))
    monkeypatch.setattr(module.subprocess, "run", unexpected_process)
    monkeypatch.setattr(module.subprocess, "Popen", unexpected_process)
    _control_host_backup_commands(state, monkeypatch)


def _control_host_backup_commands(state, monkeypatch):
    module = state.module

    def run(_runner, command, **kwargs):
        state.events.append(("command", command, kwargs))
        if command[:3] == ["docker", "compose", "stop"]:
            state.running = False
        elif command[:3] == ["docker", "compose", "up"]:
            state.running = True
        elif command[-1] == "/scripts/offline-backup.sh":
            (state.repo / "snapshot.dump").write_text("controlled snapshot", encoding="utf-8")
        elif command[-1] == "/scripts/backup-all.sh" and state.fail_backup:
            raise module.ContractError("controlled backup failure")
        output = "fake-daemon" if command[:2] == ["docker", "info"] else "default" if command[:3] == ["docker", "context", "show"] else ""
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(module.CommandRunner, "run", run)
    monkeypatch.setattr(module.CommandRunner, "_inspect_json", lambda *_args: None)
    monkeypatch.setattr(module.CommandRunner, "cleanup", lambda *_args, **_kw: state.events.append(("cleanup",)))
    monkeypatch.setattr(module.DatabaseCoordinator, "_service_state", lambda *_args: module.DatabaseServiceState(True, state.running, state.running))
    monkeypatch.setattr(module.DatabaseCoordinator, "prune_completed_database_snapshots", lambda *_args: state.events.append(("prune",)))


@pytest.mark.parametrize(("file_source", "exported_source"), [
    ("disabled", None), ("container", "disabled"), (None, None),
    ("", None), ("", ""), (None, "invalid"), ("localhost", None),
    ("CONTAINER", None), ("disabled", ""), ("container", ""),
])
def test_host_backup_rejects_unadmitted_source_before_any_boundary(
    host_backup_cli, file_source, exported_source,
):
    state = host_backup_cli
    if file_source is not None:
        (state.repo / ".env").write_text(f"BACKUP_SOURCE={file_source}\n", encoding="utf-8")
    if exported_source is not None:
        state.monkeypatch.setenv("BACKUP_SOURCE", exported_source)
    with pytest.raises(SystemExit) as raised:
        state.module._cli()
    assert raised.value.code == 64
    assert state.capsys.readouterr().err == (
        "database orchestrator: backup disabled; set BACKUP_SOURCE=container before running backup\n"
    )
    assert state.events == []
    assert state.running is True
    assert sorted(path.name for path in state.repo.iterdir()) == ([] if file_source is None else [".env"])
    assert "COMPOSE_PROJECT_NAME" not in os.environ
    assert "COMPOSE_FILE" not in os.environ


@pytest.mark.parametrize(("name", "value"), [
    ("PROJECT_NAME", "invalid project"),
    ("BACKUP_DATABASE_QUIESCE_TIMEOUT_SECONDS", "invalid"),
    ("BACKUP_COMMAND_TIMEOUT_SECONDS", "invalid"),
    ("NEO4J_GRAPH_DB_SOURCE", "invalid"),
])
def test_disabled_host_backup_precedes_irrelevant_configuration_errors(
    host_backup_cli, name, value,
):
    state = host_backup_cli
    (state.repo / ".env").write_text(f"BACKUP_SOURCE=disabled\n{name}={value}\n", encoding="utf-8")
    with pytest.raises(SystemExit) as raised:
        state.module._cli()
    assert raised.value.code == 64
    assert "backup disabled; set BACKUP_SOURCE=container" in state.capsys.readouterr().err
    assert state.events == []
    assert sorted(path.name for path in state.repo.iterdir()) == [".env"]
    assert "COMPOSE_PROJECT_NAME" not in os.environ
    assert "COMPOSE_FILE" not in os.environ


@pytest.mark.parametrize(("file_source", "exported_source"), [
    ("disabled", "container"), ("container", None),
])
@pytest.mark.parametrize("sources", [
    ("container", "container"), ("container", "disabled"),
    ("disabled", "container"), ("disabled", "disabled"),
])
def test_enabled_host_backup_preserves_source_plan_and_cleanup(
    host_backup_cli, file_source, exported_source, sources,
):
    state = host_backup_cli
    neo, weaviate = sources
    (state.repo / ".env").write_text(
        f"BACKUP_SOURCE={file_source}\nNEO4J_GRAPH_DB_SOURCE={neo}\nWEAVIATE_SOURCE={weaviate}\n",
        encoding="utf-8",
    )
    if exported_source is not None:
        state.monkeypatch.setenv("BACKUP_SOURCE", exported_source)
    with pytest.raises(SystemExit) as raised:
        state.module._cli()
    assert raised.value.code == 0
    commands = [event[1] for event in state.events if event[0] == "command"]
    _assert_enabled_backup_job_sources(commands, sources)
    _assert_enabled_neo4j_snapshot_lifecycle(state, commands, neo)
    assert state.events[-3:] == [("prune",), ("cleanup",), ("release",)]


def _assert_enabled_backup_job_sources(commands, sources):
    neo, weaviate = sources
    job = next(command for command in commands if command[-1] == "/scripts/backup-all.sh")
    assert f"BACKUP_NEO4J_SOURCE={neo}" in job
    assert f"BACKUP_WEAVIATE_SOURCE={weaviate}" in job
    assert "BACKUP_DATABASES=true" in job


def _assert_enabled_neo4j_snapshot_lifecycle(state, commands, neo):
    assert any(command[-1] == "/scripts/offline-backup.sh" for command in commands) == (neo == "container")
    assert sum(command[:3] == ["docker", "compose", "stop"] for command in commands) == (neo == "container")
    assert sum(command[:3] == ["docker", "compose", "up"] for command in commands) == (neo == "container")
    assert (state.repo / "snapshot.dump").exists() == (neo == "container")
    assert state.running is True


def test_enabled_host_backup_preserves_failure_cleanup(host_backup_cli):
    state = host_backup_cli
    state.monkeypatch.setenv("BACKUP_SOURCE", "container")
    state.fail_backup = True
    with pytest.raises(SystemExit) as raised:
        state.module._cli()
    assert raised.value.code == 64
    assert "controlled backup failure" in state.capsys.readouterr().err
    assert state.running is True
    # A failed run leaves its snapshots behind, so retention still runs (#1363).
    assert state.events[-3:] == [("prune",), ("cleanup",), ("release",)]


def test_host_restore_retains_its_existing_admission_with_disabled_backup_source(
    host_backup_cli, monkeypatch,
):
    state = host_backup_cli
    monkeypatch.setattr(sys, "argv", ["database_orchestrator.py", "restore"])
    monkeypatch.setenv("BACKUP_SOURCE", "disabled")
    monkeypatch.setenv("NEO4J_GRAPH_DB_SOURCE", "disabled")
    monkeypatch.setenv("WEAVIATE_SOURCE", "disabled")
    monkeypatch.setenv("BACKUP_RESTORE_MAINTENANCE_MODE", "confirmed")
    monkeypatch.setenv("BACKUP_TIMESTAMP", "20261021_010203")
    with pytest.raises(SystemExit) as raised:
        state.module._cli()
    assert raised.value.code == 0
    assert ("coordinator",) in state.events
    assert state.events[-2:] == [("cleanup",), ("release",)]


def test_restore_test_token_validation_still_precedes_env_file_read(
    host_backup_cli, monkeypatch, capsys,
):
    state = host_backup_cli
    monkeypatch.setattr(sys, "argv", ["database_orchestrator.py", "restore"])
    monkeypatch.setenv("ATLAS_DATABASE_BACKUP_TEST_TOKEN", "invalid")

    def unexpected_env_read(_repo):
        raise AssertionError("restore token must be checked before reading .env")

    monkeypatch.setattr(state.module, "_env_file_values", unexpected_env_read)
    with pytest.raises(SystemExit) as raised:
        state.module._cli()
    assert raised.value.code == 64
    assert "test token requires explicit live integration mode" in state.capsys.readouterr().err
    assert state.events == []


@pytest.mark.parametrize("source", [None, "", "disabled", "invalid", "CONTAINER"])
def test_container_entrypoint_independently_rejects_unadmitted_sources(tmp_path, source):
    trace = tmp_path / "tools.trace"
    snapshot = tmp_path / "snapshot.dump"
    for name in ("openssl", "setsid", "uname", "sha256sum", "mc", "timeout", "sh", "docker", "pg_dump", "pg_restore"):
        tool = tmp_path / name
        tool.write_text('#!/bin/sh\nprintf "%s\\n" "$0" >>"$TRACE"\nexit 97\n', encoding="utf-8")
        tool.chmod(0o755)
    target = tmp_path / "backup.sh"
    target.write_text('printf snapshot >"$SNAPSHOT"\n', encoding="utf-8")
    env = {"PATH": str(tmp_path), "TRACE": str(trace), "SNAPSHOT": str(snapshot), "BACKUP_COMMAND_TIMEOUT_SECONDS": "invalid"}
    if source is not None:
        env["BACKUP_SOURCE"] = source
    result = subprocess.run(["/bin/sh", str(BACKUP_ENTRYPOINT), str(target)], env=env, text=True, capture_output=True, check=False, timeout=5)
    assert result.returncode == 64
    assert result.stderr == "backup: disabled; set BACKUP_SOURCE=container before running backup or restore\n"
    assert not trace.exists()
    assert not snapshot.exists()


def _foreign_config_dir(tmp_path, case):
    """An MC_CONFIG_DIR the restore exit trap must never `rm -rf`."""
    if case == "unset":
        return None
    if case == "operator-dir":
        return tmp_path / "victim"
    # Matches the 32-character glob but carries a non-hex suffix. It must exist,
    # or `[ -d ]` rejects it and a broken hex check would go unnoticed.
    return Path("/tmp/atlas-restore-s3-" + uuid.uuid4().hex[:31] + "g")


@pytest.mark.parametrize("case", ["operator-dir", "unset", "non-hex-suffix"])
def test_prepared_restore_refuses_a_config_dir_its_exit_trap_would_delete(tmp_path, case):
    """ATLAS_BACKUP_S3_PREPARED=1 trusts MC_CONFIG_DIR only as the script's own temp dir."""
    victim = _foreign_config_dir(tmp_path, case)
    env = {"PATH": "/usr/bin:/bin", "SUPABASE_DB_USER": "u", "SUPABASE_DB_PASSWORD": "p",
           "SUPABASE_DB_NAME": "n", "ATLAS_BACKUP_S3_PREPARED": "1"}
    try:
        if victim is not None:
            victim.mkdir()
            (victim / "keep").write_text("operator data", encoding="utf-8")
            env["MC_CONFIG_DIR"] = str(victim)
        script = BACKUP_ENTRYPOINT.with_name("restore-postgres.sh")
        result = subprocess.run(["/bin/sh", str(script), "latest"], env=env, text=True,
                                capture_output=True, check=False, timeout=10)
        assert result.returncode == 64
        assert "prepared S3 client configuration is invalid" in result.stderr
        assert victim is None or (victim / "keep").is_file()
    finally:
        if victim is not None:
            shutil.rmtree(victim, ignore_errors=True)


def _signal_main_thread(sent):
    # pthread_sigmask masks only the calling thread. A process-directed kill
    # could reach a leftover worker thread from an earlier test instead.
    signal.pthread_kill(threading.main_thread().ident, sent)


def _launch_pid_exists(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _reap_launch_children(state):
    for pid in state.pids:
        try:
            reaped, _status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            continue
        if reaped:
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)
    assert not any(_launch_pid_exists(pid) for pid in state.pids)


@pytest.fixture
def launch_state(tmp_path, monkeypatch):
    module = _module()
    handled = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
    previous = {sig: signal.signal(sig, module._signal_as_exception) for sig in handled}
    state = types.SimpleNamespace(
        module=module, path=tmp_path, pids=[], sent=signal.SIGTERM, phase="none", fired=False, signals=None,
        mask=signal.pthread_sigmask(signal.SIG_BLOCK, []), handled=handled,
        runner=module.CommandRunner(token="e" * 32, timeout=2, scope="launch-test"),
    )
    original_fork = subprocess._fork_exec
    original_clock = module.time.monotonic

    def fork(*args, **kwargs):
        pid = original_fork(*args, **kwargs)
        state.pids.append(pid)
        if state.phase == "fork":
            for sent in state.signals or (state.sent,):
                _signal_main_thread(sent)
        return pid

    def clock():
        if state.phase == "runtime" and not state.fired:
            state.fired = True
            _signal_main_thread(state.sent)
        return original_clock()

    monkeypatch.setattr(subprocess, "_fork_exec", fork)
    monkeypatch.setattr(module.time, "monotonic", clock)
    try:
        yield state
    finally:
        state.phase = "none"
        try:
            _reap_launch_children(state)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def _assert_launch_environment_restored(state):
    assert all(signal.getsignal(sig) == state.module._signal_as_exception for sig in state.handled)
    assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == state.mask


def _finalize_launch_boundary(state, lock):
    coordinator = types.SimpleNamespace(poison_reason=None, runner=state.runner, boundary_state="pre-cutover")
    state.module.finalize_boundary_lock(lock, coordinator, retained=set())


@pytest.mark.parametrize("sent", (signal.SIGHUP, signal.SIGINT, signal.SIGTERM))
@pytest.mark.parametrize("input_text", (None, "payload"))
def test_command_launch_interruption_cleans_before_unlock(launch_state, sent, input_text):
    state = launch_state
    lock = state.module.OwnedFileLock(state.path / "boundary.lock", token=state.runner.token)
    lock.acquire()
    state.sent, state.phase = sent, "fork"
    with pytest.raises(state.module.SignalInterruption, match=f"received signal {sent}"):
        state.runner.run([sys.executable, "-c", "import time; time.sleep(30)"], input_text=input_text)
    assert not any(_launch_pid_exists(pid) for pid in state.pids)
    _assert_launch_environment_restored(state)
    _finalize_launch_boundary(state, lock)
    assert not lock.path.exists()
    assert state.runner.process_group_cleanup_failed is False


@pytest.mark.parametrize("input_text", (None, "payload"))
def test_runtime_interruption_keeps_existing_cleanup(launch_state, input_text):
    state = launch_state
    state.phase = "runtime"
    with pytest.raises(state.module.SignalInterruption, match="received signal 15"):
        state.runner.run([sys.executable, "-c", "import time; time.sleep(30)"], input_text=input_text)
    assert not any(_launch_pid_exists(pid) for pid in state.pids)
    _assert_launch_environment_restored(state)


def test_command_launch_failure_restores_handlers(launch_state):
    state = launch_state
    with pytest.raises(FileNotFoundError):
        state.runner.run([str(state.path / "missing-command")])
    assert not any(_launch_pid_exists(pid) for pid in state.pids)
    _assert_launch_environment_restored(state)
    assert state.runner.process_group_cleanup_failed is False


def test_command_child_inherits_original_signal_mask(launch_state):
    state = launch_state
    command = [sys.executable, "-c", "import json,signal; print(json.dumps(sorted(map(int,signal.pthread_sigmask(signal.SIG_BLOCK,[])))))"]
    result = state.runner.run(command)
    assert json.loads(result.stdout) == sorted(map(int, state.mask))
    assert result.args == command
    assert result.returncode == 0 and result.stderr == ""
    _assert_launch_environment_restored(state)


@pytest.mark.parametrize("input_text", (None, "payload"))
def test_command_timeout_keeps_command_identity(launch_state, input_text):
    state = launch_state
    command = [sys.executable, "-c", "import time; time.sleep(30)"]
    with pytest.raises(subprocess.TimeoutExpired) as captured:
        state.runner.run(command, timeout=1, input_text=input_text)
    assert captured.value.cmd == command
    assert not any(_launch_pid_exists(pid) for pid in state.pids)
    _assert_launch_environment_restored(state)


def test_command_input_and_output_remain_literal(launch_state):
    state = launch_state
    result = state.runner.run([sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read())"], input_text="literal input\n")
    assert result.stdout == "literal input\n"
    assert result.stderr == "" and result.returncode == 0
    _assert_launch_environment_restored(state)


def test_command_launch_unproven_cleanup_preserves_lock(launch_state, monkeypatch):
    state = launch_state
    original_cleanup = state.module._terminate_owned_process_group

    def unproven(process):
        assert original_cleanup(process)
        return False

    monkeypatch.setattr(state.module, "_terminate_owned_process_group", unproven)
    lock = state.module.OwnedFileLock(state.path / "boundary.lock", token=state.runner.token)
    lock.acquire()
    state.phase = "fork"
    with pytest.raises(state.module.SignalInterruption, match="received signal 15"):
        state.runner.run([sys.executable, "-c", "import time; time.sleep(30)"])
    assert state.runner.process_group_cleanup_failed is True
    _finalize_launch_boundary(state, lock)
    assert "state=poisoned\n" in lock.path.read_text()
    _assert_launch_environment_restored(state)


def test_deferred_signal_precedes_later_popen_error(launch_state):
    state = launch_state
    state.phase = "fork"
    with pytest.raises(state.module.SignalInterruption, match="received signal 15"):
        state.runner.run([str(state.path / "missing-command")])
    assert not any(_launch_pid_exists(pid) for pid in state.pids)
    _assert_launch_environment_restored(state)


@pytest.mark.parametrize("earlier", ("body", "deferred"))
def test_launch_deferral_preserves_interruption_order(launch_state, monkeypatch, earlier):
    state = launch_state
    launch = state.module._RecoverySignalDeferral()
    original_mask = signal.pthread_sigmask
    fired = False

    def mask(how, values):
        nonlocal fired
        restored = signal.getsignal(signal.SIGTERM) == state.module._signal_as_exception
        if earlier == "body" and how == signal.SIG_SETMASK and restored and not fired:
            fired = True
            _signal_main_thread(signal.SIGTERM)
        return original_mask(how, values)

    monkeypatch.setattr(signal, "pthread_sigmask", mask)
    with pytest.raises(KeyboardInterrupt):
        with launch:
            if earlier == "deferred":
                _signal_main_thread(signal.SIGTERM)
            raise KeyboardInterrupt("body interruption")
    assert (launch.interruption is None) == (earlier == "body")
    assert launch.body_interruption_precedes_deferred == (earlier == "body")
    _assert_launch_environment_restored(state)


@pytest.mark.parametrize("signals", [(signal.SIGTERM,), (signal.SIGTERM, signal.SIGINT),
                                    (signal.SIGINT, signal.SIGTERM), (signal.SIGTERM, signal.SIGTERM)])
@pytest.mark.parametrize("input_text", (None, "payload"))
def test_command_launch_preserves_outer_recovery_owner(launch_state, signals, input_text):
    state = launch_state
    outer = state.module._RecoverySignalDeferral()
    state.phase, state.signals = "fork", signals
    with outer:
        result = state.runner.run([sys.executable, "-c", "print('compensation completed')"], input_text=input_text)
        assert result.stdout == "compensation completed\n"
    assert str(outer.interruption) == f"received signal {signals[0]}"
    assert result.returncode == 0 and result.stderr == ""
    assert not any(_launch_pid_exists(pid) for pid in state.pids)
    _assert_launch_environment_restored(state)


def test_command_launch_preserves_already_recorded_outer_signal(launch_state):
    state = launch_state
    outer = state.module._RecoverySignalDeferral()
    state.phase, state.signals = "fork", (signal.SIGINT,)
    with outer:
        _signal_main_thread(signal.SIGTERM)
        result = state.runner.run([sys.executable, "-c", "print('compensation completed')"])
    assert result.stdout == "compensation completed\n"
    assert str(outer.interruption) == "received signal 15"
    _assert_launch_environment_restored(state)


# --- prepared restore-plan admission ----------------------------------------
# parse_prepared_plan is the trust boundary between the in-container prepare
# step and the host restore that mounts /restore/<artifact_stage>. Each
# negative changes one field of a valid plan, so it reaches one branch.
_PLAN_TOKEN, _PLAN_TIMESTAMP, _PLAN_BACKUP_ID = "a" * 32, "20260830_010203", "b" * 32
_PLAN_SNAPSHOT = f"atlas-{_PLAN_TIMESTAMP}-{_PLAN_BACKUP_ID}"


def _restore_plan(**fields):
    values = {
        "backup_timestamp": _PLAN_TIMESTAMP, "restore_token": _PLAN_TOKEN,
        "backup_id": _PLAN_BACKUP_ID, "neo4j_state": "complete",
        "weaviate_state": "disabled", "artifact_stage": f"restore-{_PLAN_TOKEN}",
        "weaviate_snapshot_id": "disabled", **fields,
    }
    body = " ".join(f"{key}={value}" for key, value in values.items() if value is not None)
    return f"ATLAS_DATABASE_RESTORE_PLAN {body}\n"


@pytest.mark.parametrize(
    ("stdout", "message"),
    [
        pytest.param(_restore_plan(artifact_stage=f"restore-{'c' * 32}"), "invalid artifact stage", id="other-run-stage"),
        pytest.param(_restore_plan(artifact_stage="../escape"), "invalid artifact stage", id="escaping-stage"),
        pytest.param(_restore_plan() * 2, "exactly one plan marker", id="duplicate-marker"),
        pytest.param("prepared\n", "exactly one plan marker", id="missing-marker"),
        pytest.param(_restore_plan(weaviate_state="complete"), "invalid snapshot id", id="complete-without-snapshot"),
        pytest.param(_restore_plan(weaviate_snapshot_id=_PLAN_SNAPSHOT), "invalid snapshot id", id="disabled-with-snapshot"),
        pytest.param(_restore_plan(neo4j_state="partial"), "invalid state", id="partial-state"),
        pytest.param(_restore_plan(backup_timestamp="20260830_010204"), "identity correlation", id="other-timestamp"),
        pytest.param(_restore_plan(extra="1"), "exact plan fields", id="extra-field"),
        pytest.param(_restore_plan(weaviate_snapshot_id=None), "exact plan fields", id="missing-field"),
    ],
)
def test_prepared_plan_parser_rejects_each_uncorrelated_field(stdout, message):
    module = _module()
    with pytest.raises(module.ContractError, match=message):
        module.parse_prepared_plan(stdout, token=_PLAN_TOKEN, timestamp=_PLAN_TIMESTAMP)


def test_prepared_plan_parser_accepts_a_complete_weaviate_snapshot():
    module = _module()
    stdout = _restore_plan(weaviate_state="complete", weaviate_snapshot_id=_PLAN_SNAPSHOT)
    assert module.parse_prepared_plan(stdout, token=_PLAN_TOKEN, timestamp=_PLAN_TIMESTAMP) == {
        "backup_timestamp": _PLAN_TIMESTAMP, "restore_token": _PLAN_TOKEN,
        "backup_id": _PLAN_BACKUP_ID, "neo4j_state": "complete",
        "weaviate_state": "complete", "artifact_stage": f"restore-{_PLAN_TOKEN}",
        "weaviate_snapshot_id": _PLAN_SNAPSHOT,
    }


# --- local snapshot retention prune ------------------------------------------
# The orchestrator runs `database-snapshots.sh prune` after every backup job.
# It `rm -rf`s published sets beyond the newest N and failed sets beyond the
# newest N directories, so its ordering, pattern scope and refusals are pinned
# by running the real script on a relocated root.
_HEX_KEY = "must be exactly 64 lowercase hex characters"
_SNAPSHOT_SETS = tuple(f"2026010{day}_000000" for day in range(1, 6))
_PRUNE_ENV = {
    "BACKUP_DATABASE_SERVICES_QUIESCED": "true", "BACKUP_LOCAL_SNAPSHOT_RETENTION_COUNT": "3",
    "BACKUP_MANIFEST_HMAC_KEY": "c" * 64,
}


def _publish_local_set(root, timestamp, key="c" * 64):
    """Give both snapshot directories of one set the marker a published backup leaves."""
    payload = (
        "completion_format=1\nsnapshot_state=complete\n"
        f"backup_timestamp={timestamp}\nbackup_id={'b' * 32}\n"
        f"manifest_sha256={'0' * 64}\nmanifest_bytes=1\n"
    )
    signature = hmac.new(bytes.fromhex(key), payload.encode(), hashlib.sha256).hexdigest()
    neo4j = root / "neo4j" / timestamp
    (neo4j / "snapshot.metadata").write_text("snapshot_state=complete\n", encoding="utf-8")
    for directory in (neo4j, root / "weaviate" / f"atlas-{timestamp}-{'b' * 32}"):
        (directory / "publication.complete").write_text(
            f"{payload}hmac_sha256={signature}\n", encoding="utf-8"
        )


def _prune_fixture(tmp_path, published=_SNAPSHOT_SETS):
    root = tmp_path / "database-snapshots"
    # The script dispatches on its own file name, so the copy keeps it.
    script = tmp_path / "bin" / "database-snapshots.sh"
    script.parent.mkdir()
    script.write_text(
        SNAPSHOTS.read_text(encoding="utf-8").replace("/database-snapshots/", f"{root}/"),
        encoding="utf-8",
    )
    for name in _SNAPSHOT_SETS:
        (root / "neo4j" / name).mkdir(parents=True)
        (root / "weaviate" / f"atlas-{name}-{'b' * 32}").mkdir(parents=True)
    for name in published:
        _publish_local_set(root, name)
    (root / "neo4j" / "other").mkdir()
    (root / "neo4j" / "20260107_000000").write_text("a file, not a set\n", encoding="utf-8")
    (root / "weaviate" / "operator-notes").mkdir()
    return script, root


def _run_prune(script, env):
    return subprocess.run(
        ["sh", str(script), "prune"], env={"PATH": "/usr/bin:/bin", **env},
        text=True, capture_output=True, check=False, timeout=30,
    )


def _tree(root):
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


def test_local_snapshot_prune_keeps_only_the_newest_completed_sets(tmp_path):
    script, root = _prune_fixture(tmp_path)
    result = _run_prune(script, _PRUNE_ENV)
    assert result.returncode == 0, result.stderr
    _assert_local_sets(root, _SNAPSHOT_SETS[2:])


def _assert_local_sets(root, expected):
    assert sorted(path.name for path in (root / "neo4j").iterdir()) == [
        *expected, "20260107_000000", "other",
    ]
    assert sorted(path.name for path in (root / "weaviate").iterdir()) == [
        *(f"atlas-{name}-{'b' * 32}" for name in expected), "operator-notes",
    ]


def test_unpublished_sets_never_push_out_the_newest_published_set(tmp_path):
    """#1363: three failed runs after the last good backup pruned that backup."""
    script, root = _prune_fixture(tmp_path, published=_SNAPSHOT_SETS[1:2])
    result = _run_prune(script, _PRUNE_ENV)
    assert result.returncode == 0, result.stderr
    # 02 is published; 03 to 05 are the newest three; only 01 goes.
    _assert_local_sets(root, _SNAPSHOT_SETS[1:])


@pytest.mark.parametrize("case", [
    ({**_PRUNE_ENV, "BACKUP_DATABASE_SERVICES_QUIESCED": ""}, "must be quiesced"),
    ({**_PRUNE_ENV, "BACKUP_LOCAL_SNAPSHOT_RETENTION_COUNT": "0"}, "invalid count"),
    ({**_PRUNE_ENV, "BACKUP_LOCAL_SNAPSHOT_RETENTION_COUNT": "101"}, "at most 100"),
    ({**_PRUNE_ENV, "BACKUP_LOCAL_SNAPSHOT_RETENTION_COUNT": "1",
      "DATABASE_NEO4J_SNAPSHOT_ROOT": "/tmp/not-a-snapshot-root"}, "unsafe root"),
    # Without the key no marker verifies, so every set would look unpublished.
    ({**_PRUNE_ENV, "BACKUP_MANIFEST_HMAC_KEY": ""}, _HEX_KEY),
    ({**_PRUNE_ENV, "BACKUP_MANIFEST_HMAC_KEY": "c" * 63}, _HEX_KEY),
], ids=["not-quiesced", "zero", "over-100", "foreign-root", "no-key", "short-key"])
def test_local_snapshot_prune_refusals_remove_nothing(tmp_path, case):
    env, message = case
    script, root = _prune_fixture(tmp_path)
    before = _tree(root)
    result = _run_prune(script, env)
    assert result.returncode == 64, result.stderr
    assert message in result.stderr
    assert _tree(root) == before


# --- backup-all.sh producer refusals -----------------------------------------
# restore-postgres.sh refuses a backup whose key, deployment identity or
# inventories are invalid, so the producer must refuse it before publishing.
BACKUP_ALL = REPO / "services/backup/init/scripts/backup-all.sh"


@pytest.mark.parametrize("case", [
    ({"BACKUP_MANIFEST_HMAC_KEY": "A" * 64}, _HEX_KEY),
    ({"BACKUP_MANIFEST_HMAC_KEY": "a" * 63}, _HEX_KEY),
    ({"BACKUP_MANIFEST_HMAC_KEY": "g" * 64}, _HEX_KEY),
    ({"BACKUP_DEPLOYMENT_ID": "bad/id"}, "must use only letters, digits, dot, underscore, and hyphen"),
    ({"BACKUP_DEPLOYMENT_ID": "a" * 129}, "BACKUP_DEPLOYMENT_ID must be at most 128 characters"),
    ({"BACKUP_DATABASES": "yes"}, "BACKUP_DATABASES must be true or false"),
    ({"BACKUP_COMMAND_TIMEOUT_SECONDS": "01"}, "TIMEOUT_SECONDS must be a canonical positive integer"),
    ({"BACKUP_COMMAND_TIMEOUT_SECONDS": "86401"}, "TIMEOUT_SECONDS must be at most 86400"),
    ({"BACKUP_MAX_POSTGRES_DUMP_BYTES": "0"}, "DUMP_BYTES must be a canonical positive integer"),
    ({"BACKUP_MAX_POSTGRES_DUMP_BYTES": "1099511627777"}, "DUMP_BYTES must be at most 1099511627776"),
    ({"BACKUP_TIMESTAMP": "20260230_000000"}, "invalid backup timestamp: 20260230_000000"),
], ids=["key-uppercase", "key-short", "key-non-hex", "deployment-charset", "deployment-length",
        "databases-enum", "timeout-noncanonical", "timeout-max", "dump-cap-zero", "dump-cap-max",
        "timestamp-calendar"])
def test_backup_refuses_invalid_producer_inputs_before_s3(tmp_path, case):
    overrides, message = case
    trace, bin_dir = _fake_s3_boundary(tmp_path)
    # A valid external S3 configuration, so only the producer check can refuse
    # (local mode without credentials exits 64 first, for the wrong reason).
    # A UTF-8 locale: macOS /bin/sh (bash 3.2) collates a range like `a-f` to
    # include uppercase, so `key-uppercase` passed there while checks used ranges.
    env = {
        **_backup_s3_env(bin_dir, trace), "LC_ALL": "en_US.UTF-8", "BACKUP_S3_MODE": "external",
        "BACKUP_S3_ENDPOINT": "https://s3.example.test",
        "BACKUP_S3_ACCESS_KEY": "external-access", "BACKUP_S3_SECRET_KEY": "external-secret",
        **overrides,
    }
    result = subprocess.run(
        ["sh", str(BACKUP_ALL)], env=env, text=True, capture_output=True, check=False, timeout=30,
    )
    assert result.returncode == 64, result.stderr
    assert message in result.stderr
    assert not trace.exists()


def test_backup_hex_checks_list_their_characters():
    """Bracket ranges match by locale in bash 3.2, so hex checks spell out
    every character instead of using `0-9`, `a-f` or `A-F`."""
    scripts = sorted((REPO / "services/backup/init/scripts").glob("*.sh"))
    ranged = [
        f"{path.name}:{number}"
        for path in scripts
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if not line.lstrip().startswith("#")
        and re.search(r"\[!?[^]]*(?:a-f|A-F)[^]]*\]", line)
    ]
    assert scripts and ranged == []


def _backup_fragment(start: str, end: str) -> str:
    body = BACKUP_ALL.read_text(encoding="utf-8")
    first = body.index(start)
    return body[first:body.index(end, first) + len(end)]


@pytest.mark.parametrize("case", [
    ("postgres", "", "1/1 TABLE public t postgres\n", 1, "empty user-table inventory"),
    ("postgres", "7075626c6963\t74\n", "; Archive created\n;\n", 1, "empty archive object inventory"),
    ("postgres", "7075626c6963\t74\n", "; Archive created\n1; 1 TABLE public t postgres\n", 0, None),
    # Only a per-service database can be empty: its service was never used.
    ("postgres-mlflow", "", "; Archive created\n;\n", 0, None),
], ids=["no-tables", "no-objects", "both-present", "unused-service"])
def test_backup_refuses_empty_postgres_inventories(tmp_path, case):
    artifact, tables, listing, status, message = case
    (tmp_path / f"{artifact}.tables").write_text(tables, encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "pg_restore").write_text('#!/bin/sh\nprintf \'%s\' "$PG_RESTORE_LIST"\n', encoding="utf-8")
    (bin_dir / "pg_restore").chmod(0o755)
    fragment = _backup_fragment('table_count="$(run_bounded wc -l', "esac\n  database_name_hex=")
    result = subprocess.run(
        ["sh", "-c", 'set -eu\nrun_bounded() { "$@"; }\n' + fragment.removesuffix("database_name_hex=")],
        env={"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}", "WORK": str(tmp_path),
             "PG_RESTORE_LIST": listing, "dump_artifact": artifact},
        text=True, capture_output=True, check=False, timeout=10,
    )
    assert result.returncode == status, result.stderr
    if message:
        assert message in result.stderr
    else:
        assert result.stderr == ""


@pytest.mark.parametrize("case", [(4, 1), (3, 0)], ids=["over-cap", "at-cap"])
def test_backup_refuses_a_dump_over_the_configured_cap(tmp_path, case):
    size, status = case
    (tmp_path / "postgres.dump").write_bytes(b"x" * size)
    fragment = _backup_fragment('dump_bytes="$(run_bounded wc -c', "exceeds BACKUP_MAX_POSTGRES_DUMP_BYTES\" >&2; exit 1; }")
    result = subprocess.run(
        ["sh", "-c", 'set -eu\nrun_bounded() { "$@"; }\n' + fragment],
        env={"PATH": os.environ.get("PATH", ""), "WORK": str(tmp_path), "MAX_DUMP_BYTES": "3",
             "dump_artifact": "postgres"},
        text=True, capture_output=True, check=False, timeout=10,
    )
    assert result.returncode == status, result.stderr
    assert ("exceeds BACKUP_MAX_POSTGRES_DUMP_BYTES" in result.stderr) is bool(status)
