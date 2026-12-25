"""Steps that follow ``docker compose up``, shared by both front ends (#1043)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

VERIFY_INIT = "verify-init-containers"
REACTIVATE_N8N = "reactivate-n8n"
CANCELLED = "cancelled"


@dataclass(frozen=True)
class PostUpResult:
    ok: bool
    failed_step: str | None = None


def run_post_up(
    starter: Any,
    on_line: Callable[..., None] | None = None,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> PostUpResult:
    """Check the init containers, make n8n webhooks live, then commit the start.

    The commit gives up the right to roll back the managed hosts. The TUI runs
    this in a worker thread that outlives a Ctrl+C, so ``should_stop`` is read
    before the commit: a cancelled launch must still roll its hosts back.
    """
    verified = (
        starter.verify_one_shot_init_containers(on_line)
        if on_line
        else starter.verify_one_shot_init_containers()
    )
    if not verified:
        return PostUpResult(False, VERIFY_INIT)
    if not starter._reactivate_n8n_if_needed():
        return PostUpResult(False, REACTIVATE_N8N)
    if should_stop is not None and should_stop():
        return PostUpResult(False, CANCELLED)
    starter.commit_managed_host_processes()
    return PostUpResult(True)
