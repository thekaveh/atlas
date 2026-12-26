"""Stop a managed host's process group: SIGINT, then SIGKILL (#2277)."""

from __future__ import annotations

import os
import signal
import sys
import time

KILL_WAIT_ENV = "ATLAS_MANAGED_HOST_KILL_WAIT_SECONDS"
KILL_WAIT_DEFAULT_SECONDS = 5.0


def _post_sigkill_wait() -> float:
    try:
        value = float(os.environ.get(KILL_WAIT_ENV, "").strip())
    except ValueError:
        return KILL_WAIT_DEFAULT_SECONDS
    return value if 1.0 <= value <= 600.0 else KILL_WAIT_DEFAULT_SECONDS


def terminate_process_group(pid: int, *, alive, reap) -> bool:
    """SIGINT a managed process group, escalate to SIGKILL, report whether it is gone.

    ComfyUI-MPS and vLLM-Metal stop their host this way: 10 s for SIGINT to
    take, then 5 s after SIGKILL (ATLAS_MANAGED_HOST_KILL_WAIT_SECONDS, 1 to
    600). A stop that needed SIGKILL prints its timing. Blender MCP and the generic ManagedHostManager
    differ on purpose (SIGTERM first, 5 s window, see their own stop paths), and
    pin that difference in tests/test_managed_host_lifecycle_shared.py.

    ``alive`` and ``reap`` are the caller's own liveness and reap hooks, so the
    loop observes exactly what the rest of that manager's lifecycle observes.
    """
    started = time.monotonic()
    killed_at = None
    try:
        os.killpg(pid, signal.SIGINT)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            reap(pid)
            if not alive(pid):
                break
            time.sleep(0.2)
        else:
            os.killpg(pid, signal.SIGKILL)
            killed_at = time.monotonic() - started
            deadline = time.monotonic() + _post_sigkill_wait()
            while alive(pid) and time.monotonic() < deadline:
                reap(pid)
                time.sleep(0.1)
    except OSError:
        pass
    reap(pid)
    gone = not alive(pid)
    if killed_at is not None:
        print(
            f"terminate_process_group: SIGINT at 0.0 s, SIGKILL at {killed_at:.1f} s, "
            f"group {'gone' if gone else 'still alive'} at {time.monotonic() - started:.1f} s",
            file=sys.stderr, flush=True,
        )
    return gone
