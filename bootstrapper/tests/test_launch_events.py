"""``core.launch_events`` and the Compose-executor seam (#2291, #2284)."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from core import launch_events
from core.docker_manager import DockerManager
from core.launch_events import LaunchEvent, SinkWriter, route_prints


def _writer():
    events: list[LaunchEvent] = []
    return events, SinkWriter(events.append, source="pipeline", level="info")


def test_a_write_is_split_into_whole_lines():
    events, writer = _writer()
    assert writer.write("one\ntwo\r\n\n   \nthr") == len("one\ntwo\r\n\n   \nthr")
    assert [event.message for event in events] == ["one", "two"]
    writer.write("ee\n")
    assert events[-1] == LaunchEvent("log", "three", "info", "pipeline")


def test_flush_emits_a_partial_line_once_and_keeps_an_indent():
    events, writer = _writer()
    writer.write("  ")
    writer.flush()
    assert events == []
    writer.write("indented")
    writer.flush()
    writer.flush()
    assert [event.message for event in events] == ["  indented"]


def test_the_writer_is_not_a_terminal():
    _events, writer = _writer()
    assert writer.isatty() is False
    with pytest.raises(OSError):
        writer.fileno()


@pytest.mark.parametrize("fails", [False, True])
def test_route_prints_restores_both_streams(fails):
    events: list[LaunchEvent] = []
    before = sys.stdout, sys.stderr
    try:
        with route_prints(events.append):
            print("to stdout")
            print("to stderr", file=sys.stderr)
            if fails:
                raise RuntimeError("launch crashed")
    except RuntimeError:
        assert fails
    assert (sys.stdout, sys.stderr) == before
    assert [(event.message, event.level) for event in events] == [
        ("to stdout", "info"), ("to stderr", "warn"),
    ]


def test_an_app_that_exits_first_keeps_the_terminal_it_put_back(capsys):
    """Ctrl+Q ends the Textual app, which restores the terminal streams, before
    the launch worker leaves its capture. The worker then put the dead app's
    capture back, and the "Detached" line was printed to nowhere (#2332)."""
    terminal, app_capture = sys.stdout, io.StringIO()
    try:
        sys.stdout = app_capture  # the app starts
        capture = route_prints(lambda _event: None)
        capture.__enter__()  # the launch worker starts
        sys.stdout = terminal  # the app exits
        capture.__exit__(None, None, None)  # the worker is cancelled
        assert sys.stdout is terminal
    finally:
        sys.stdout = terminal


def test_the_compose_executor_runs_commands_until_it_is_unset(tmp_path, monkeypatch):
    manager = DockerManager(str(tmp_path))
    calls: list[tuple] = []

    def executor(args, use_env_file=True, project_name=None):
        calls.append((args, use_env_file, project_name))
        return 7

    manager.set_compose_executor(executor)
    assert manager.execute_compose_command(["ps"], use_env_file=False, project_name="p") == 7
    assert calls == [(["ps"], False, "p")]

    manager.set_compose_executor(None)
    monkeypatch.setattr(manager, "detect_docker_compose_command", lambda: "docker compose")

    def refuse(*_args):
        raise RuntimeError("the default path ran")

    monkeypatch.setattr(manager, "_validated_compose_file_args", refuse)
    assert manager.execute_compose_command(["ps"]) == 1
    assert len(calls) == 1


def test_a_tui_launch_logs_prints_and_gives_both_seams_back(monkeypatch):
    from tests.test_wizard_launch_outcomes import _Docker, _Starter, _run_tui
    from ui.textual.screens.wizard_screen import WizardScreen

    logged: list[tuple[str, str]] = []
    real = WizardScreen._safe_log

    def recording(self, msg, *args, **kwargs):
        logged.append((msg, kwargs.get("level", "info")))
        return real(self, msg, *args, **kwargs)

    monkeypatch.setattr(WizardScreen, "_safe_log", recording)
    executors: list[object] = []
    monkeypatch.setattr(_Docker, "set_compose_executor", lambda _self, value: executors.append(value))

    class Printing(_Starter):
        def generate_kong_configuration(self):
            print("a helper printed this")
            print("and warned", file=sys.stderr)
            return True

    before = sys.stdout, sys.stderr
    codes, _statuses, succeeded = _run_tui("success", Printing("success"))
    assert codes == [0] and succeeded is True
    assert ("a helper printed this", "info") in logged and ("and warned", "warn") in logged
    assert (sys.stdout, sys.stderr) == before
    assert callable(executors[0]) and executors[1:] == [None]


# ─── Observed service health (#2284) ─────────────────────────────────

SERVICES = Path(__file__).resolve().parents[2] / "services"


def _ps(service, state="running", health="", exit_code=0):
    return {"Service": service, "State": state, "Health": health, "ExitCode": exit_code}


@pytest.mark.parametrize(("ps_rows", "expected"), [
    ([_ps("web")], "running"),
    ([_ps("web", health="starting")], "running"),
    ([_ps("web", health="healthy")], "healthy"),
    ([_ps("web", health="unhealthy")], "unhealthy"),
    ([_ps("web", state="restarting")], "unhealthy"),
    ([_ps("web", state="exited", exit_code=1)], "unhealthy"),
    ([_ps("web", state="created")], "pending"),
    ([_ps("other", health="healthy")], "pending"),
    ([_ps("web", state="exited")], "pending"),  # stopped cleanly, so not healthy
    # A finished one-shot counts for nothing; the worst container wins.
    ([_ps("web", health="healthy"), _ps("web-init", state="exited")], "healthy"),
    ([_ps("web", health="healthy"), _ps("web-init", state="exited", exit_code=2)], "unhealthy"),
    ([_ps("web", health="healthy"), _ps("web-init")], "running"),
])
def test_a_row_shows_the_worst_health_of_its_containers(ps_rows, expected):
    (event,) = launch_events.health_events(ps_rows, {"Web": ("web", "web-init")})
    assert event == LaunchEvent("service-health", service="Web", health=expected)


def test_an_event_changes_only_its_own_row():
    rows = [SimpleNamespace(name="Web", health="unknown"), SimpleNamespace(name="DB", health="unknown")]
    launch_events.apply_health_event(rows, LaunchEvent("service-health", service="Web", health="healthy"))
    assert [row.health for row in rows] == ["healthy", "unknown"]


def _poll(monkeypatch, answers, limit=1.0):
    monkeypatch.setattr(launch_events, "POLL_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(launch_events, "POLL_LIMIT_SECONDS", limit)
    events, remaining = [], list(answers)

    async def fetch():
        return remaining.pop(0) if len(remaining) > 1 else remaining[0]

    asyncio.run(launch_events.poll_service_health(fetch, {"Web": ("web",)}, events.append))
    return [event.health for event in events], remaining


def test_the_poll_reports_each_change_once_and_stops_when_all_are_healthy(monkeypatch):
    healthy = ([_ps("web", health="healthy")], None)
    seen, remaining = _poll(monkeypatch, [
        ([], None), ([_ps("web")], None), ([_ps("web")], None),
        ([], "docker compose ps failed"), healthy, ([], "polled again"),
    ])
    assert seen == ["pending", "running", "healthy"]  # the failed read changed nothing
    assert remaining == [([], "polled again")]


def test_the_poll_stops_at_its_limit(monkeypatch):
    seen, _remaining = _poll(monkeypatch, [([_ps("web")], None)], limit=0.05)
    assert seen == ["running"]


def _row(name, source, off_track=False):
    return SimpleNamespace(name=name, source=source, off_track=off_track)


def test_rows_map_to_the_containers_that_serve_them():
    result = launch_events.build_row_containers(SERVICES, [
        _row("LLM Engine", "ollama-container-cpu"),
        _row("Redis", "container"),
        _row("STT Provider", "speaches-container-cpu"),  # not the row's own manifest
        _row("TTS Provider", "speaches-container-cpu"),  # its manifest has no container
        _row("ComfyUI", "localhost"),
        _row("n8n", "disabled"),
        _row("Weaviate", "container", off_track=True),
        _row("No Such Row", "container"),
    ])
    assert "ollama" in result.pop("LLM Engine")
    assert "redis" in result.pop("Redis")
    assert result == {"STT Provider": ("speaches",), "TTS Provider": ("speaches",)}


def test_a_health_error_is_a_warning_and_not_a_failed_launch(monkeypatch):
    """A screen worker that raises marks the whole launch as failed."""
    events: list[LaunchEvent] = []

    async def run_in_thread(_fn):
        raise RuntimeError("no daemon")

    asyncio.run(launch_events.watch_service_health(
        SimpleNamespace(root_dir=SERVICES.parent), [], run_in_thread, events.append,
    ))
    assert [(event.kind, event.level) for event in events] == [("log", "warn")]
    assert "no daemon" in events[0].message


def test_the_watch_reads_compose_and_reports_health():
    events: list[LaunchEvent] = []
    manager = SimpleNamespace(
        root_dir=SERVICES.parent, compose_ps_json=lambda: ([_ps("redis", health="healthy")], None),
    )

    async def run_in_thread(fn):
        return fn()

    asyncio.run(launch_events.watch_service_health(
        manager, [_row("Redis", "container")], run_in_thread, events.append,
    ))
    assert events == [LaunchEvent("service-health", service="Redis", health="healthy")]
