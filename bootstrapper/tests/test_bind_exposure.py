"""Separate ingress and administrative binds (#1035)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from core import launch_plan
from core.bind_exposure import (
    ACK_VALUE,
    admin_bind_findings,
    doctor_check_bind_exposure,
    effective_binds,
    is_loopback_prefix,
    merged_env,
)

REPO = Path(__file__).resolve().parents[2]
INGRESS = {("kong-api-gateway", 8000), ("kong-api-gateway", 8443), ("open-web-ui", 8080)}


def _starter(**env):
    return SimpleNamespace(config_parser=SimpleNamespace(parse_env_file=lambda: dict(env)))


def _stage():
    return next(
        stage for stage in launch_plan.CONFIGURE_STAGES
        if stage.id == "assert-admin-bind-acknowledged"
    )


@pytest.mark.parametrize(
    ("prefix", "loopback"),
    [
        ("127.0.0.1:", True), ("localhost:", True), ("[::1]:", True), ("127.0.0.2:", True),
        ("", False), ("0.0.0.0:", False), ("[::]:", False), ("192.168.1.5:", False),
        ("nonsense", False),
    ],
)
def test_only_loopback_prefixes_are_loopback(prefix, loopback):
    assert is_loopback_prefix(prefix) is loopback


@pytest.mark.parametrize(
    ("env", "binds"),
    [
        ({}, ("127.0.0.1:", "127.0.0.1:")),
        ({"INGRESS_BIND_IP": "0.0.0.0:"}, ("0.0.0.0:", "127.0.0.1:")),
        # An existing LAN .env has no ingress variable: ingress follows it.
        ({"HOST_BIND_IP": "0.0.0.0:"}, ("0.0.0.0:", "0.0.0.0:")),
        ({"HOST_BIND_IP": "0.0.0.0:", "INGRESS_BIND_IP": ""}, ("0.0.0.0:", "0.0.0.0:")),
        ({"HOST_BIND_IP": ""}, ("", "")),
    ],
)
def test_the_binds_resolve_as_compose_resolves_them(env, binds):
    assert effective_binds(env) == binds


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"HOST_BIND_IP": "127.0.0.1:"},
        {"HOST_BIND_IP": "127.0.0.1:", "INGRESS_BIND_IP": "0.0.0.0:"},
        {"HOST_BIND_IP": "192.168.1.5:", "ADMIN_BIND_ACK": ACK_VALUE},
    ],
)
def test_a_safe_or_accepted_bind_starts(env):
    assert admin_bind_findings(env) == []
    assert launch_plan.run_stage(_stage(), _starter(**env), launch_plan.LaunchInputs()).ok


@pytest.mark.parametrize(
    "env",
    [
        {"HOST_BIND_IP": "192.168.1.5:"},
        {"HOST_BIND_IP": "0.0.0.0:"},
        {"HOST_BIND_IP": ""},
        {"HOST_BIND_IP": "0.0.0.0:", "ADMIN_BIND_ACK": "yes"},
        # Sharing ingress does not accept the administrative exposure.
        {"HOST_BIND_IP": "0.0.0.0:", "INGRESS_BIND_IP": "0.0.0.0:"},
    ],
)
def test_an_unaccepted_administrative_bind_stops_the_launch(env):
    [finding] = admin_bind_findings(env)
    assert "INGRESS_BIND_IP" in finding and f"ADMIN_BIND_ACK={ACK_VALUE}" in finding
    result = launch_plan.run_stage(_stage(), _starter(**env), launch_plan.LaunchInputs())
    assert (result.status, result.detail) == (launch_plan.FAILED, finding)
    assert doctor_check_bind_exposure(_starter(**env))["status"] == "fail"


def test_an_exported_value_wins_as_it_does_for_compose(monkeypatch):
    monkeypatch.setenv("HOST_BIND_IP", "0.0.0.0:")
    assert merged_env({"HOST_BIND_IP": "127.0.0.1:"})["HOST_BIND_IP"] == "0.0.0.0:"
    assert doctor_check_bind_exposure(_starter(HOST_BIND_IP="127.0.0.1:"))["status"] == "fail"


@pytest.mark.parametrize(
    ("env", "status", "text"),
    [
        ({}, "pass", "stays on loopback"),
        ({"INGRESS_BIND_IP": "0.0.0.0:"}, "pass", "Only Kong and Open WebUI"),
        ({"HOST_BIND_IP": "0.0.0.0:", "ADMIN_BIND_ACK": ACK_VALUE}, "warn", "accepted"),
    ],
)
def test_doctor_reports_the_exposure(env, status, text):
    row = doctor_check_bind_exposure(_starter(**env))
    assert (row["id"], row["status"]) == ("bind-exposure", status) and text in row["message"]


def test_the_check_runs_before_the_launch_changes_the_running_stack():
    ids = [stage.id for stage in launch_plan.CONFIGURE_STAGES]
    # After the profile, which can fill HOST_BIND_IP, and before the first
    # stage that touches managed hosts or ports.
    assert ids.index("apply-profile-overrides") < ids.index(_stage().id)
    assert ids.index(_stage().id) < ids.index("preflight-managed-hosts")


def _published(**binds):
    env = {key: value for key, value in os.environ.items() if key not in binds}
    rendered = subprocess.run(
        ["docker", "compose", "-f", "docker-compose.yml", "--env-file", ".env.example",
         "--profile", "*", "config"],
        cwd=REPO, env={**env, **binds}, capture_output=True, text=True, timeout=120,
    )
    assert rendered.returncode == 0, rendered.stderr
    return {
        (name, port["target"]): port.get("host_ip")
        for name, service in yaml.safe_load(rendered.stdout)["services"].items()
        for port in service.get("ports") or []
    }


@pytest.mark.usefixtures("throwaway_admin_secrets")
@pytest.mark.skipif(shutil.which("docker") is None, reason="docker not available")
def test_only_the_ingress_ports_follow_the_ingress_bind():
    ports = _published(INGRESS_BIND_IP="0.0.0.0:")
    assert {port for port, host in ports.items() if host == "0.0.0.0"} == INGRESS
    assert {host for port, host in ports.items() if port not in INGRESS} == {"127.0.0.1"}
    assert not {name for name, _target in ports} & {"supabase-studio", "supabase-meta", "supabase-auth"}


@pytest.mark.usefixtures("throwaway_admin_secrets")
@pytest.mark.skipif(shutil.which("docker") is None, reason="docker not available")
def test_an_existing_lan_env_still_shares_the_ingress_ports():
    ports = _published(HOST_BIND_IP="192.168.1.5:")
    assert {ports[port] for port in INGRESS} == {"192.168.1.5"}
