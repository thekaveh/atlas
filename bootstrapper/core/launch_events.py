"""Launch events and the sink that receives them (#2291, #2284).

This module imports no view code, so both front ends can use it.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
import sys
import time
from typing import Callable

POLL_INTERVAL_SECONDS = 5.0
POLL_LIMIT_SECONDS = 600.0
_WORST_FIRST = ("unhealthy", "pending", "running", "healthy")


@dataclass(frozen=True)
class LaunchEvent:
    """One thing that happened during a launch.

    ``log`` carries ``message``, ``level`` and ``source``. ``service-health``
    carries ``service`` (a row's display name) and its observed ``health``:
    ``pending``, ``running``, ``healthy`` or ``unhealthy``.
    """

    kind: str
    message: str = ""
    level: str = "info"  # info | ok | warn | error | dim
    source: str = "pipeline"
    service: str = ""
    health: str = ""


LaunchEventSink = Callable[[LaunchEvent], None]


class SinkWriter:
    """File-like object that turns each whole line into a ``log`` event."""

    def __init__(self, sink: LaunchEventSink, *, source: str, level: str) -> None:
        self._sink = sink
        self._source = source
        self._level = level
        self._buf = ""

    def _emit(self, line: str) -> None:
        self._sink(LaunchEvent("log", line, self._level, self._source))

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, _, self._buf = self._buf.partition("\n")
            line = line.rstrip("\r")
            if line.strip():
                self._emit(line)
        return len(text)

    def flush(self) -> None:
        # Blank text stays buffered: it can be the indent of the next write.
        if self._buf.strip():
            self._emit(self._buf)
            self._buf = ""

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        raise OSError("SinkWriter has no fileno")


@contextlib.contextmanager
def route_prints(sink: LaunchEventSink) -> Iterator[None]:
    """Send every ``print()`` in the block to ``sink``, then restore both streams.

    The block can end after the app that owns the terminal has put its own
    streams back. A stream that is no longer ours is left alone.
    """
    out = SinkWriter(sink, source="pipeline", level="info")
    err = SinkWriter(sink, source="pipeline", level="warn")
    stdout, stderr = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    try:
        yield
    finally:
        if sys.stdout is out:
            sys.stdout = stdout
        if sys.stderr is err:
            sys.stderr = stderr


def _container_health(ps_row: dict) -> str | None:
    """Health of one ``docker compose ps`` row; None for a finished one-shot."""
    state = str(ps_row.get("State") or "").lower()
    health = str(ps_row.get("Health") or "").lower()
    if state == "exited":
        return None if ps_row.get("ExitCode") in (0, "0") else "unhealthy"
    if health == "unhealthy" or state in ("dead", "restarting"):
        return "unhealthy"
    if state == "running":
        return "healthy" if health == "healthy" else "running"
    return "pending"


def health_events(ps_rows: list[dict], row_containers: dict[str, tuple[str, ...]]) -> list[LaunchEvent]:
    """One ``service-health`` event per row: the worst health of its containers.

    A row whose containers have all exited is ``pending``: a stopped service
    can also exit with code 0.
    """
    events = []
    for name, containers in row_containers.items():
        values = {_container_health(r) for r in ps_rows if r.get("Service") in containers}
        health = next((w for w in _WORST_FIRST if w in values), "pending")
        events.append(LaunchEvent("service-health", service=name, health=health))
    return events


def apply_health_event(rows, event: LaunchEvent) -> None:
    for row in rows:
        if row.name == event.service:
            row.health = event.health


def build_row_containers(services_root: Path, rows) -> dict[str, tuple[str, ...]]:
    """Map each container-backed row to the Compose services that serve it.

    A source such as ``speaches-container-cpu`` names the manifest that serves
    it, which can differ from the one that owns the row. A row without any
    container is left out, so its health stays unknown.
    """
    from services.manifests import load_manifests
    from services.topology import get_topology

    containers = {m.name: tuple(m.containers) for m in load_manifests(services_root)}
    manifest_of = {r.display_name: r.manifest for r in get_topology(services_root).rows}
    result = {}
    for row in rows:
        engine, is_container, _ = (row.source or "").partition("container")
        if row.off_track or not is_container:
            continue
        names = containers.get(engine.rstrip("-")) or containers.get(manifest_of.get(row.name, ""))
        if names:
            result[row.name] = names
    return result


async def poll_service_health(fetch, row_containers, sink: LaunchEventSink) -> None:
    """Publish ``service-health`` events until every row is healthy or the limit passes."""
    last: dict[str, str] = {}
    deadline = time.monotonic() + POLL_LIMIT_SECONDS
    while row_containers and time.monotonic() < deadline:
        ps_rows, error = await fetch()
        for event in ([] if error else health_events(ps_rows, row_containers)):
            if last.get(event.service) != event.health:
                last[event.service] = event.health
                sink(event)
        if all(last.get(name) == "healthy" for name in row_containers):
            return
        await asyncio.sleep(POLL_INTERVAL_SECONDS)


async def watch_service_health(manager, rows, run_in_thread, sink: LaunchEventSink) -> None:
    """Observe the health of ``rows`` for the screen that shows them.

    The health column is only a display. An error here becomes a log line and
    never the result of a launch whose containers started.
    """
    try:
        services_root = Path(manager.root_dir) / "services"
        row_containers = await run_in_thread(lambda: build_row_containers(services_root, rows))
        await poll_service_health(lambda: run_in_thread(manager.compose_ps_json), row_containers, sink)
    except Exception as exc:  # noqa: BLE001
        sink(LaunchEvent("log", f"Service health is not shown: {type(exc).__name__}: {exc}", "warn"))
