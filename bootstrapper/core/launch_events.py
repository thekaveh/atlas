"""Launch events and the sink that receives them (#2291).

This module imports no view code, so both front ends can use it.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from dataclasses import dataclass
import sys
from typing import Callable


@dataclass(frozen=True)
class LaunchEvent:
    """One thing that happened during a launch. ``kind`` is ``log`` for now."""

    kind: str
    message: str = ""
    level: str = "info"  # info | ok | warn | error | dim
    source: str = "pipeline"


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
