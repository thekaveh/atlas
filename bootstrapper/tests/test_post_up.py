"""``core.post_up``: the steps after ``docker compose up`` (#1043)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from core.post_up import CANCELLED, REACTIVATE_N8N, VERIFY_INIT, PostUpResult, run_post_up


def _starter(calls, *, verify=True, n8n=True):
    def step(name, result):
        def run(*args):
            calls.append((name, *args))
            return result

        return run

    return SimpleNamespace(
        verify_one_shot_init_containers=step("verify", verify),
        _reactivate_n8n_if_needed=step("n8n", n8n),
        commit_managed_host_processes=step("commit", None),
    )


def test_success_runs_verify_then_n8n_then_commit():
    calls: list[tuple] = []
    assert run_post_up(_starter(calls)) == PostUpResult(True)
    assert calls == [("verify",), ("n8n",), ("commit",)]


@pytest.mark.parametrize(
    ("steps", "failed_step", "ran"),
    [
        ({"verify": False}, VERIFY_INIT, ["verify"]),
        ({"n8n": False}, REACTIVATE_N8N, ["verify", "n8n"]),
    ],
)
def test_a_failed_step_is_named_and_nothing_is_committed(steps, failed_step, ran):
    calls: list[tuple] = []
    assert run_post_up(_starter(calls, **steps)) == PostUpResult(False, failed_step)
    assert [name for name, *_ in calls] == ran


def test_the_line_sink_reaches_the_init_check_only_when_given():
    calls: list[tuple] = []

    def sink(*_args):
        pass

    run_post_up(_starter(calls), sink)
    assert calls[0] == ("verify", sink)

    # The linear flow passes no sink, so a no-argument stub must work.
    starter = _starter([])
    starter.verify_one_shot_init_containers = lambda: True
    assert run_post_up(starter).ok


def test_a_requested_cancel_leaves_the_managed_hosts_uncommitted():
    calls: list[tuple] = []
    result = run_post_up(_starter(calls), should_stop=lambda: True)
    assert result == PostUpResult(False, CANCELLED)
    assert ("commit",) not in calls


def test_a_tui_cancel_during_the_n8n_step_never_commits():
    """The worker thread outlives Ctrl+C. A commit there would clear the list
    the screen's rollback reads, and the managed hosts would stay running."""
    from ui.textual.screens.wizard_screen import _ThreadedComposeExecutor

    async def scenario():
        calls: list[tuple] = []
        loop = asyncio.get_running_loop()
        in_n8n = asyncio.Event()
        executor = _ThreadedComposeExecutor(SimpleNamespace(), loop, lambda *_a, **_k: None)
        starter = _starter(calls)

        def slow_n8n():
            loop.call_soon_threadsafe(in_n8n.set)
            assert executor._cancel_requested.wait(10)
            return True

        starter._reactivate_n8n_if_needed = slow_n8n
        task = asyncio.create_task(executor.run_in_thread(
            lambda: run_post_up(starter, should_stop=executor.cancel_requested)
        ))
        await in_n8n.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return calls

    assert asyncio.run(scenario()) == [("verify",)]


def test_both_front_ends_run_the_shared_steps_once_after_compose_up(monkeypatch):
    """Parity: neither front end keeps its own copy of these steps."""
    import start as start_module
    from tests.test_wizard_launch_outcomes import _run_tui
    from ui.textual.screens import wizard_screen

    seen: list[str] = []

    def recording(_starter, *_args, **_kwargs):
        seen.append("post-up")
        return PostUpResult(True)

    monkeypatch.setattr(start_module, "run_post_up", recording)
    monkeypatch.setattr(wizard_screen, "run_post_up", recording)

    starter = start_module.AtlasStarter()
    monkeypatch.setattr(starter, "docker_manager", SimpleNamespace(
        enabled_service_targets=lambda: ["backend"],
        prepare_build_args=lambda _cold, _targets: [],
        start_services=lambda **_kwargs: seen.append("up") or 0,
    ))
    assert starter.start_docker_services() is True
    assert seen == ["up", "post-up"]

    seen.clear()

    async def compose(args):
        seen.append(args[0])
        return 0

    codes, _statuses, succeeded = _run_tui("success", compose=compose)
    assert codes == [0] and succeeded is True
    assert seen[:2] == ["up", "post-up"] and seen.count("post-up") == 1


def test_the_tui_names_the_step_that_failed(monkeypatch):
    from tests.test_wizard_launch_outcomes import _run_tui
    from ui.textual.screens import wizard_screen

    for step, text in (
        (VERIFY_INIT, "Required init container failed"),
        (REACTIVATE_N8N, "n8n webhook reactivation failed"),
    ):
        monkeypatch.setattr(
            wizard_screen, "run_post_up", lambda *_a, step=step, **_k: PostUpResult(False, step)
        )
        codes, statuses, succeeded = _run_tui("success")
        assert codes == [1] and succeeded is False
        assert any(text in line for line in statuses)
