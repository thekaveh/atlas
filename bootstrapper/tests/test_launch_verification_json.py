"""#2332: the launch result reaches automation and a ctrl+q detach.

The ``--detach --json`` summary carries the verification result that
``core.launch_outcome`` states for both front ends, and leaving the TUI with
ctrl+q after a launch says that the services keep running.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from core import linear_startup
from core.launch_outcome import (
    FAILED, SKIPPED, UNVERIFIED, VERIFIED, ProbeOutcome, detached_health, verification_payload,
)
from ui.textual import integration
from ui.textual.screens.wizard_screen import WizardScreen

PORTS_OK = ProbeOutcome("ports", VERIFIED, "")
MODELS_SKIPPED = ProbeOutcome("comfyui-models", SKIPPED, "not this source")


def test_verification_payload_states_the_verdict_and_each_probe():
    payload = verification_payload([PORTS_OK, MODELS_SKIPPED], detached_health(True))
    assert payload == {
        "outcome": "verified",
        "health": {"status": VERIFIED, "detail": "every service running or healthy"},
        "probes": [
            {"name": "ports", "status": VERIFIED, "detail": ""},
            {"name": "comfyui-models", "status": SKIPPED, "detail": "not this source"},
        ],
    }
    raised = ProbeOutcome("ports", UNVERIFIED, "probe raised")
    assert verification_payload([raised], detached_health(True))["outcome"] == "unverified"
    assert verification_payload([PORTS_OK], detached_health(True), ["comfyui"])["outcome"] == "degraded"
    assert verification_payload([PORTS_OK], detached_health(False))["outcome"] == "failed"


def test_detached_json_summary_carries_the_verification_result(monkeypatch, capsys):
    import start as start_module

    starter = start_module.AtlasStarter()
    monkeypatch.setattr(starter, "_rendered_compose_services", lambda: {"backend": {}})
    row = {"Service": "backend", "ID": "b-1", "State": "running", "Health": "healthy",
           "Status": "Up 5 seconds (healthy)"}
    monkeypatch.setattr(starter.docker_manager, "compose_ps_json", lambda: ([row], None))

    assert starter.show_detached_status_summary(json_output=True, probes=[PORTS_OK]) is True
    payload = json.loads(capsys.readouterr().out)

    assert payload["ok"] is True and payload["services"][0]["service"] == "backend"
    assert payload["verification"]["outcome"] == "verified"
    assert payload["verification"]["probes"] == [{"name": "ports", "status": VERIFIED, "detail": ""}]


def test_the_headless_flow_hands_its_probe_outcomes_to_the_json_summary(monkeypatch):
    from tests.test_linear_startup import _FakeStarter, _options

    starter = _FakeStarter()
    monkeypatch.setattr(linear_startup, "warn_if_submodule_pin_drifted", lambda *_: None)
    assert linear_startup.run_linear_startup(starter, _options()) == 0
    assert [p.name for p in starter.summary_probes] == ["ports", "comfyui-models"]
    assert all(p.outcome != FAILED for p in starter.summary_probes)


def test_ctrl_q_after_a_launch_marks_a_detach_and_the_runner_says_so(monkeypatch, capsys):
    app = SimpleNamespace(exit=lambda: None, detached=False)
    monkeypatch.setattr(WizardScreen, "app", property(lambda _self: app))
    screen = WizardScreen(steps=[], services=[])
    try:
        screen._phase, screen._launch_detach_ready, screen._launch_succeeded = "launch", True, True
        screen.action_quit_wizard()
    finally:
        screen._close_launch_log_tee()
    assert app.detached is True

    runner = SimpleNamespace(run=lambda: None, detached=True)
    integration._run_app_with_process_cleanup(runner)
    assert capsys.readouterr().out.strip() == (
        "Detached — services keep running · configuration kept · no data deleted; "
        "./stop.sh stops them"
    )
