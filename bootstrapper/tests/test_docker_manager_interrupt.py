"""An interrupted bring-up must say the build may outlive it (#1001).

`docker compose up --build` drives BuildKit inside the Docker daemon, not in the
start.sh process tree. A build that completes after the abort creates containers
for a run the operator already abandoned — including services a later run
disabled — which is indistinguishable from Atlas ignoring a source toggle. The
reporter filed exactly that bug before the timestamps showed otherwise.
"""
from __future__ import annotations

import os
import signal
import subprocess
from types import SimpleNamespace

import pytest

from core.docker_manager import DockerManager
from core.process_runner import _CommandInterrupted


def _manager(messages: list[str]) -> DockerManager:
    manager = DockerManager.__new__(DockerManager)
    manager._on_command = messages.append  # type: ignore[attr-defined]
    return manager


def test_interrupt_report_names_the_daemon_and_the_project() -> None:
    messages: list[str] = []
    _manager(messages)._report_interrupted_compose("emporion")

    joined = "\n".join(messages)
    assert "Docker daemon" in joined
    assert "may still be running" in joined
    # The operator needs the exact filter, not a suggestion to "check docker".
    assert "com.docker.compose.project=emporion" in joined


def test_execute_compose_command_reports_then_propagates_the_interrupt(
    monkeypatch, tmp_path
) -> None:
    """The interrupt must still reach the caller; reporting is not swallowing."""
    messages: list[str] = []
    manager = _manager(messages)
    manager.root_dir = tmp_path  # type: ignore[attr-defined]
    manager.project_name_override = "atlas-test"  # type: ignore[attr-defined]
    monkeypatch.setattr(manager, "detect_docker_compose_command", lambda: "docker compose")
    monkeypatch.setattr(
        manager, "_validated_compose_file_args", lambda *a, **k: ([], False)
    )
    manager.config_parser = type(  # type: ignore[attr-defined]
        "_CP", (), {"env_file_exists": staticmethod(lambda: False)}
    )()

    def _interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("core.docker_manager.run_compose_child", _interrupted)

    with pytest.raises(KeyboardInterrupt):
        manager.execute_compose_command(["up", "-d"])

    assert any("may still be running" in message for message in messages)


def test_normal_completion_emits_no_interrupt_warning(monkeypatch, tmp_path) -> None:
    """The warning must not fire on an ordinary run, or it stops meaning anything."""
    messages: list[str] = []
    manager = _manager(messages)
    manager.root_dir = tmp_path  # type: ignore[attr-defined]
    manager.project_name_override = "atlas-test"  # type: ignore[attr-defined]
    monkeypatch.setattr(manager, "detect_docker_compose_command", lambda: "docker compose")
    monkeypatch.setattr(
        manager, "_validated_compose_file_args", lambda *a, **k: ([], False)
    )
    manager.config_parser = type(  # type: ignore[attr-defined]
        "_CP", (), {"env_file_exists": staticmethod(lambda: False)}
    )()
    monkeypatch.setattr("core.docker_manager.run_compose_child", lambda *a, **k: 0)

    assert manager.execute_compose_command(["up", "-d"]) == 0
    assert not any("may still be running" in message for message in messages)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["up", "-d", "--build"], True),
        (["up", "-d"], True),          # `up` builds a missing image without --build
        (["--profile", "prod", "build", "backend"], True),
        (["ps"], False),
        (["down"], False),
        (["restart", "n8n"], False),
        (["logs", "-f", "backend"], False),
    ],
)
def test_interrupt_warning_only_fires_where_a_build_could_be_running(
    monkeypatch, tmp_path, args, expected,
) -> None:
    """Ctrl+C on a `logs -f` detach is routine and starts no build.

    execute_compose_command is generic -- callers pass `ps`, `restart` and
    `logs -f` through it too. Claiming an image build may still be running there
    sends the operator hunting for something that never started, and a warning
    that fires on every interrupt stops carrying information.
    """
    messages: list[str] = []
    manager = _manager(messages)
    manager.root_dir = tmp_path  # type: ignore[attr-defined]
    manager.project_name_override = "atlas-test"  # type: ignore[attr-defined]
    monkeypatch.setattr(manager, "detect_docker_compose_command", lambda: "docker compose")
    monkeypatch.setattr(
        manager, "_validated_compose_file_args", lambda *a, **k: ([], False)
    )
    manager.config_parser = type(  # type: ignore[attr-defined]
        "_CP", (), {"env_file_exists": staticmethod(lambda: False)}
    )()

    def _interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("core.docker_manager.run_compose_child", _interrupted)

    with pytest.raises(KeyboardInterrupt):
        manager.execute_compose_command(args)

    warned = any("may still be running" in message for message in messages)
    assert warned is expected


def test_command_interrupted_reports_then_propagates(monkeypatch, tmp_path) -> None:
    """A SIGTERM-driven ``_CommandInterrupted`` warns exactly like Ctrl+C (#2258)."""
    messages: list[str] = []
    manager = _manager(messages)
    manager.root_dir = tmp_path  # type: ignore[attr-defined]
    manager.project_name_override = "atlas-test"  # type: ignore[attr-defined]
    monkeypatch.setattr(manager, "detect_docker_compose_command", lambda: "docker compose")
    monkeypatch.setattr(manager, "_validated_compose_file_args", lambda *a, **k: ([], False))
    manager.config_parser = type(  # type: ignore[attr-defined]
        "_CP", (), {"env_file_exists": staticmethod(lambda: False)}
    )()

    def _terminated(*_args, **_kwargs):
        raise _CommandInterrupted(signal.SIGTERM)

    monkeypatch.setattr("core.docker_manager.run_compose_child", _terminated)

    with pytest.raises(_CommandInterrupted):
        manager.execute_compose_command(["up", "-d"])

    assert any("may still be running" in message for message in messages)


def test_interrupted_compose_warning_names_build_subcommands_only() -> None:
    """The TUI cancel path asks for this text; it is ``None`` where no build ran (#2258)."""
    manager = _manager([])

    warning = manager.interrupted_compose_warning(["up", "-d"], "emporion")

    assert warning is not None and "com.docker.compose.project=emporion" in warning
    assert manager.interrupted_compose_warning(["ps"], "p") is None


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")
def test_interrupted_compose_child_signals_its_group_then_kills_after_the_grace(monkeypatch) -> None:
    """Ctrl+C reaches compose as one group signal, then SIGKILL if it outlives the grace (#2258)."""
    from utils import system

    events: list[tuple] = []
    popen_kwargs: dict = {}

    class _Proc:
        pid = 4242
        waits = 0

        def wait(self, timeout=None):
            self.waits += 1
            events.append(("wait", timeout))
            if self.waits == 1:
                raise KeyboardInterrupt
            if timeout is not None:
                raise subprocess.TimeoutExpired("docker", timeout)
            return -9

    def _popen(_cmd, **kwargs):
        popen_kwargs.update(kwargs)
        return _Proc()

    fake_subprocess = SimpleNamespace(
        Popen=_popen, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired,
    )
    monkeypatch.setattr(system, "subprocess", fake_subprocess)
    monkeypatch.setattr(system, "compose_env", lambda _cmd: {})
    monkeypatch.setattr(system.os, "killpg", lambda pid, sig: events.append(("killpg", pid, sig)))

    with pytest.raises(KeyboardInterrupt):
        system.run_compose_child(["docker", "compose", "up", "--build"], "/tmp")

    assert popen_kwargs["start_new_session"] is True
    assert events == [
        ("wait", None),
        ("killpg", 4242, system.COMPOSE_INTERRUPT_SIGNAL),
        ("wait", system.COMPOSE_INTERRUPT_GRACE_SECONDS),
        ("killpg", 4242, signal.SIGKILL),
        ("wait", None),
    ]


def test_tui_grace_is_the_measured_compose_interrupt_grace() -> None:
    """The TUI process-tree stop and the terminal compose stop share one grace (#2258)."""
    from ui.textual.screens import wizard_screen
    from utils.system import COMPOSE_INTERRUPT_GRACE_SECONDS

    assert wizard_screen._PROCESS_TERMINATION_GRACE_SECONDS == COMPOSE_INTERRUPT_GRACE_SECONDS
