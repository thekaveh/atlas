"""Security and portability regressions for consumer-managed host processes."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import textwrap
import time
from contextlib import suppress
from pathlib import Path

import pytest
import yaml

from core.consumer_manifest import ConsumerManifestError, load_consumer_config
from core.endpoints_contract import build_export
from services import _listener_address_matches, legacy_process_start_identity
from services.blender_mcp_manager import BlenderMcpManager
from services import managed_host
from services.managed_host import (
    HealthProbe,
    HostProcessSpec,
    ManagedHostError,
    ManagedHostManager,
    VenvSpec,
)


def _spec(**overrides) -> HostProcessSpec:
    values = {"name": "safe-service", "command": ("python3", "-c", "pass"), "port": 8123}
    values.update(overrides)
    return HostProcessSpec(**values)


def _load(tmp_path: Path, service: dict):
    root = tmp_path / "consumer"
    (root / "app").mkdir(parents=True)
    manifest = root / "atlas.consumer.yml"
    manifest.write_text(
        yaml.safe_dump({"name": "consumer", "managed_host_services": [service]}),
        encoding="utf-8",
    )
    return load_consumer_config(tmp_path, explicit_paths=[str(manifest)])


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def test_remove_preserves_state_when_live_owner_survives_failed_stop(
    tmp_path, monkeypatch
):
    manager = ManagedHostManager(_spec(), tmp_path)
    manager.pid_file.write_text("999999\n", encoding="utf-8")

    class OwnedProcess:
        pid = 4242

        def poll(self):
            return None

    owned = OwnedProcess()
    manager._owned_process = owned
    manager._owned_group_pid = owned.pid
    monkeypatch.setattr(manager, "_signal", lambda *_args: False)
    monkeypatch.setattr(
        manager,
        "_managed_process_alive",
        lambda pid: pid == owned.pid,
    )

    with pytest.raises(ManagedHostError, match="refusing to remove"):
        manager.remove()

    assert manager.state_dir.exists()
    assert manager._owned_process is owned


def test_remove_preserves_leaderless_group_until_sweep_succeeds(
    tmp_path, monkeypatch
):
    manager = ManagedHostManager(_spec(), tmp_path)

    class ExitedProcess:
        pid = 4242

        def poll(self):
            return 0

    manager._owned_process = ExitedProcess()
    manager._owned_group_pid = 4242
    monkeypatch.setattr(manager, "_pid_alive", lambda _pid: False)
    monkeypatch.setattr(manager, "_group_survives", lambda _pid: True)
    sweep_succeeds = False
    monkeypatch.setattr(
        manager,
        "_sweep_orphaned_group",
        lambda _pid: sweep_succeeds,
    )
    monkeypatch.setattr(
        manager,
        "_managed_process_alive",
        lambda pid: pid == manager._owned_group_pid,
    )

    with pytest.raises(ManagedHostError, match="refusing to remove"):
        manager.remove()
    assert manager.state_dir.exists()
    assert manager._owned_group_pid == 4242

    sweep_succeeds = True
    manager.remove()
    assert not manager.state_dir.exists()
    assert manager._owned_group_pid is None


def test_workdir_relative_executable_passes_preflight_and_launches(tmp_path):
    workdir = tmp_path / "app"
    workdir.mkdir()
    script = workdir / "service"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    manager = ManagedHostManager(
        _spec(command=("./service",), workdir=workdir), tmp_path / "state"
    )
    result = manager.preflight()
    assert next(c for c in result.checks if c["name"] == "command")["status"] == "ok"
    manager.state_dir.mkdir(parents=True)
    assert manager._spawn().wait(timeout=5) == 0


def test_atlas_owned_environment_cannot_be_overridden(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_MANAGED_HOST_BIND", "inherited")
    manager = ManagedHostManager(
        _spec(
            env={
                "ATLAS_MANAGED_HOST_NAME": "spoofed",
                "ATLAS_MANAGED_HOST_PORT": "9999",
                "ATLAS_MANAGED_HOST_BIND": "0.0.0.0",
            }
        ),
        tmp_path,
    )
    child_env = manager._child_env()
    assert child_env["ATLAS_MANAGED_HOST_NAME"] == "safe-service"
    assert child_env["ATLAS_MANAGED_HOST_PORT"] == "8123"
    assert child_env["ATLAS_MANAGED_HOST_BIND"] == "127.0.0.1"


def test_loopback_declared_child_binding_wildcard_is_rejected_and_cleaned_up(tmp_path):
    port = _free_port()
    server = textwrap.dedent(
        """
        import http.server, sys
        http.server.ThreadingHTTPServer(
            ("0.0.0.0", int(sys.argv[1])), http.server.SimpleHTTPRequestHandler
        ).serve_forever()
        """
    )
    manager = ManagedHostManager(
        _spec(command=(sys.executable, "-c", server, str(port)), port=port),
        tmp_path / "state",
    )
    try:
        with pytest.raises(ManagedHostError, match="did not become healthy"):
            manager.start(wait_timeout=0.5)
    finally:
        pid = manager._read_pid()
        if not manager.stop() and pid is not None:
            with suppress(OSError):
                os.killpg(pid, signal.SIGKILL)
            deadline = time.monotonic() + 2
            while manager._pid_alive(pid) and time.monotonic() < deadline:
                time.sleep(0.02)
    assert not manager.pid_file.exists()
    assert not manager._port_in_use(timeout=0.1)


@pytest.mark.parametrize(
    ("actual", "declared", "matches"),
    [
        ("0.0.0.0", "127.0.0.1", False), ("*", "127.0.0.1", False),
        ("0.0.0.0", "0.0.0.0", True), ("::", "::1", False),
        ("*", "::1", False), ("::", "::", True),
    ],
)
def test_listener_wildcard_matches_only_a_declared_wildcard(actual, declared, matches):
    assert _listener_address_matches(actual, 6 if ":" in declared else 4, declared) is matches


@pytest.mark.parametrize("value", [True, False])
def test_allow_remote_accepts_only_real_yaml_booleans(tmp_path, value):
    spec = _load(
        tmp_path, {"name": "svc", "command": "app", "port": 9001, "allow_remote": value}
    ).managed_host_services[0]
    assert spec.allow_remote is value


@pytest.mark.parametrize("value", ["false", "true", 0, 1])
def test_allow_remote_rejects_non_boolean_values(tmp_path, value):
    with pytest.raises(ConsumerManifestError, match="allow_remote must be a boolean"):
        _load(
            tmp_path,
            {"name": "svc", "command": "app", "port": 9001, "allow_remote": value},
        )


@pytest.mark.parametrize("value", [True, False])
def test_venv_metal_accepts_only_real_yaml_booleans(tmp_path, value):
    spec = _load(
        tmp_path,
        {
            "name": "svc",
            "command": "app",
            "port": 9001,
            "venv": {"metal": value},
        },
    ).managed_host_services[0]
    assert spec.venv is not None
    assert spec.venv.metal is value


@pytest.mark.parametrize("value", ["false", "true", 0, 1])
def test_venv_metal_rejects_non_boolean_values(tmp_path, value):
    with pytest.raises(ConsumerManifestError, match=r"venv\.metal must be a boolean"):
        _load(
            tmp_path,
            {
                "name": "svc",
                "command": "app",
                "port": 9001,
                "venv": {"metal": value},
            },
        )


@pytest.mark.parametrize('port', [True, False, 8799.9, 8799.0, float('nan'), float('inf')])
def test_a_noninteger_managed_port_is_rejected_at_load(tmp_path, port):
    with pytest.raises(ConsumerManifestError, match='managed_host_services.*port') as error:
        _load(tmp_path, {'name': 'svc', 'command': 'app', 'port': port})
    assert 'atlas.consumer.yml' in str(error.value)

@pytest.mark.parametrize('port', [1, 65535, 8799, '8799'])
def test_a_managed_port_preserves_integer_values_and_exports(tmp_path, port):
    spec = _load(tmp_path, {'name': 'svc', 'command': 'app', 'port': port}).managed_host_services[0]
    assert spec.port == int(port)
    fields = {item.name: item.value for item in build_export({}, host_services=[spec])}
    assert fields[spec.endpoint_var] == f'tcp://127.0.0.1:{int(port)}'

@pytest.mark.parametrize('timeout', [-1, 0, True, False, float('nan'), float('inf'), float('-inf')])
def test_an_invalid_managed_health_timeout_is_rejected_at_load(tmp_path, timeout):
    with pytest.raises(ConsumerManifestError, match='managed_host_services.*timeout') as error:
        _load(tmp_path, {'name': 'svc', 'command': 'app', 'port': 8799, 'health': {'timeout': timeout}})
    assert 'atlas.consumer.yml' in str(error.value)

@pytest.mark.parametrize('timeout', [5, 0.25, '2.5'])
def test_a_positive_managed_health_timeout_preserves_numeric_values(tmp_path, timeout):
    spec = _load(tmp_path, {'name': 'svc', 'command': 'app', 'port': 8799, 'health': {'timeout': timeout}}).managed_host_services[0]
    assert spec.health.timeout == float(timeout)

@pytest.mark.parametrize('kind', ['tcp', 'http'])
@pytest.mark.parametrize('error_type', [ValueError, OverflowError])
def test_cli_health_reports_timeout_conversion_failure_as_unreachable(tmp_path, monkeypatch, kind, error_type):
    from click.testing import CliRunner
    import urllib.request
    import start
    spec = _load(tmp_path, {'name': 'svc', 'command': 'app', 'port': 8799, 'health': {'kind': kind, 'path': '/healthz', 'timeout': 1e+300}}).managed_host_services[0]
    manager = ManagedHostManager(spec, tmp_path / 'state')
    probes = []

    def no_connection(address, timeout, *_args, **_kwargs):
        probes.append((address, timeout))
        raise error_type('timeout cannot be represented by the platform')
    monkeypatch.setattr(start, '_managed_host_manager', lambda _name: manager)
    monkeypatch.setattr(socket, 'create_connection', no_connection)
    monkeypatch.setattr(urllib.request, '_opener', urllib.request.build_opener(urllib.request.ProxyHandler({})))
    result = CliRunner().invoke(start.managed_host_health_command, ['svc'])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert json.loads(result.output)['reachable'] is False
    assert probes == [(('127.0.0.1', 8799), 1e+300)]

@pytest.mark.parametrize('kind', ['tcp', 'http'])
def test_cli_health_preserves_successful_positive_timeout_probes(tmp_path, monkeypatch, kind):
    from click.testing import CliRunner
    import urllib.request
    import start
    spec = _load(tmp_path, {'name': 'svc', 'command': 'app', 'port': 8799, 'health': {'kind': kind, 'path': '/healthz', 'timeout': 0.25}}).managed_host_services[0]
    manager = ManagedHostManager(spec, tmp_path / 'state')
    probes = []

    class Response:

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def read(self, _limit):
            return b'{}'

        def getcode(self):
            return 200

    def connected(address, timeout):
        probes.append((address, timeout))
        return Response()
    monkeypatch.setattr(start, '_managed_host_manager', lambda _name: manager)
    monkeypatch.setattr(socket, 'create_connection', connected)
    monkeypatch.setattr(managed_host, '_open_local', connected)
    result = CliRunner().invoke(start.managed_host_health_command, ['svc'])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)['reachable'] is True
    expected = ('127.0.0.1', 8799) if kind == 'tcp' else 'http://127.0.0.1:8799/healthz'
    assert probes == [(expected, 0.25)]

@pytest.mark.parametrize("manager_kind", ["generic", "blender"])
def test_live_legacy_linux_identity_remains_owned_during_upgrade(
    tmp_path, manager_kind
):
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        manager = (
            ManagedHostManager(_spec(), tmp_path / "generic")
            if manager_kind == "generic"
            else BlenderMcpManager(tmp_path / "blender")
        )
        manager.state_dir.mkdir(parents=True, exist_ok=True)
        legacy = legacy_process_start_identity(process.pid)
        assert legacy and not legacy.startswith("linux-proc-start-v1:")
        manager.pid_file.write_text(
            f"{process.pid}\nstart_utc={legacy}\n", encoding="utf-8"
        )
        assert manager._pid_is_stranger(process.pid) is False
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)


@pytest.mark.parametrize("value", [None, ["A=B"], "A=B", 42])
def test_managed_host_env_must_be_a_mapping(tmp_path, value):
    with pytest.raises(ConsumerManifestError, match=r"\.env must be a mapping"):
        _load(tmp_path, {"name": "svc", "command": "app", "port": 9001, "env": value})


def test_managed_host_env_mapping_is_normalized(tmp_path):
    spec = _load(
        tmp_path,
        {"name": "svc", "command": "app", "port": 9001, "env": {"COUNT": 3}},
    ).managed_host_services[0]
    assert spec.env == {"COUNT": "3"}


@pytest.mark.parametrize(
    ("bind", "host"),
    [
        ("192.0.2.10", "192.0.2.10"), ("2001:db8::10", "[2001:db8::10]"),
        ("0.0.0.0", "127.0.0.1"), ("::", "[::1]"),
    ],
)
def test_managed_host_endpoints_advertise_a_reachable_host(bind, host):
    spec = _spec(bind=bind, allow_remote=True)
    expected = f"tcp://{host}:8123"
    assert ManagedHostManager(spec, "/tmp/unused-managed-host-state").endpoint() == expected
    fields = {field.name: field.value for field in build_export({}, host_services=[spec])}
    assert fields["ATLAS_SAFE_SERVICE_HOST_ENDPOINT"] == expected


@pytest.mark.parametrize(
    ("health", "expected"),
    [
        (HealthProbe(kind="http", path="/health"), "http://127.0.0.1:8123"),
        (HealthProbe(kind="tcp"), "tcp://127.0.0.1:8123"),
    ],
)
def test_endpoint_scheme_matches_the_declared_probe(health, expected):
    spec = _spec(health=health)
    fields = {field.name: field.value for field in build_export({}, host_services=[spec])}
    assert fields["ATLAS_SAFE_SERVICE_HOST_ENDPOINT"] == expected


def test_one_consumer_name_in_two_manifests_cannot_claim_one_service(tmp_path):
    """The owner is the consumer `name`, so two manifests sharing it used to
    pass the owner check and fight over one ~/.atlas/<name> state dir."""
    paths = []
    for folder, command in (("one", "app"), ("two", "other")):
        root = tmp_path / folder
        root.mkdir()
        manifest = root / "atlas.consumer.yml"
        manifest.write_text(yaml.safe_dump({
            "name": "same",
            "managed_host_services": [
                {"name": "svc", "command": command, "port": 9001},
            ],
        }), encoding="utf-8")
        paths.append(str(manifest))
    with pytest.raises(ConsumerManifestError, match="cannot be shared"):
        load_consumer_config(tmp_path, explicit_paths=paths)


def test_the_same_manifest_loaded_twice_declares_the_service_once(tmp_path):
    root = tmp_path / "daydreams"
    root.mkdir()
    manifest = root / "atlas.consumer.yml"
    manifest.write_text(yaml.safe_dump({
        "name": "daydreams",
        "managed_host_services": [{"name": "svc", "command": "app", "port": 9001}],
    }), encoding="utf-8")
    config = load_consumer_config(
        tmp_path, explicit_paths=[str(manifest), str(manifest)]
    )
    assert [spec.name for spec in config.managed_host_services] == ["svc"]


@pytest.mark.parametrize("update, clears", [(True, True), (False, False)])
def test_install_update_recreates_the_venv(tmp_path: Path, monkeypatch, update, clears):
    """`--update` is documented as "Recreate the venv": without --clear,
    venv keeps the old interpreter links and every removed package."""
    manager = ManagedHostManager(
        HostProcessSpec(
            name="venvsvc", command=("app",), port=8398,
            venv=VenvSpec(python=Path(sys.executable).name),
        ),
        state_dir=tmp_path / "venvsvc",
    )
    steps = []
    monkeypatch.setattr(
        manager, "_run_step", lambda argv, *, what: steps.append((what, argv))
    )
    monkeypatch.setattr(
        "services.managed_host.shutil.which", lambda _name: sys.executable
    )
    manager._install_venv(update=update)
    create = [argv for what, argv in steps if what == "venv create"]
    if update or not manager.venv_python.exists():
        assert ("--clear" in create[0]) is clears


@pytest.mark.parametrize("case", [
    (9877, "127.0.0.1", True), (9876, "localhost", True), (9876, "127.0.0.1", False),
])
def test_blender_mcp_restarts_when_its_port_or_bind_changed(tmp_path, monkeypatch, case):
    """It waited 45 s for the old process on the new port, then failed (#1361)."""
    import json

    import services.blender_mcp_manager as blender

    port, bind, restarts = case
    manager = BlenderMcpManager(tmp_path / "blender", port=port, bind=bind)
    manager.state_dir.mkdir(parents=True)
    manager.pid_file.write_text("999")
    (manager.state_dir / "blender-mcp.launch.json").write_text(
        json.dumps({"pid": 999, "port": 9876, "bind": "127.0.0.1"})
    )
    alive = {999}
    monkeypatch.setattr(BlenderMcpManager, "_pid_alive", lambda self, pid: pid in alive)
    monkeypatch.setattr(BlenderMcpManager, "_managed_process_alive", lambda self, pid: pid in alive)
    monkeypatch.setattr(BlenderMcpManager, "_pid_is_stranger", lambda self, pid: False)
    monkeypatch.setattr(BlenderMcpManager, "_port_in_use", lambda self: False)
    monkeypatch.setattr(BlenderMcpManager, "_stop_locked", lambda self: alive.clear() or True)
    monkeypatch.setattr(BlenderMcpManager, "blender_binary", lambda self: None)
    monkeypatch.setattr(blender, "await_owned_process_readiness", lambda *a: "reused")

    if restarts:
        with pytest.raises(blender.BlenderMcpError, match="no Blender install"):
            manager.start()  # stopped, then went on to relaunch
        assert not alive
    else:
        assert manager.start() == "reused" and alive == {999}
    # A bridge restarted for a new address is owned (and rolled back) by this run.
    alive.add(999)
    monkeypatch.setattr(BlenderMcpManager, "preflight", lambda self: type("Ok", (), {"ok": True})())
    monkeypatch.setattr(BlenderMcpManager, "_install_locked", lambda self: None)
    monkeypatch.setattr(BlenderMcpManager, "_start_locked", lambda self, _timeout: "status")
    assert manager.ensure_running() == ("status", restarts)


# ── managed Blender MCP: containers that run user code (#1378) ──────
# These sit here, not in test_blender_mcp_manager.py, because that module
# would cross the 600-logical-line ceiling in .maintenance.json.


def _blender(tmp_path: Path, **kw) -> BlenderMcpManager:
    return BlenderMcpManager(tmp_path / "state", port=19876, **kw)


def _reach_checks(manager: BlenderMcpManager, name: str) -> list[dict]:
    return [c for c in manager.preflight().checks if c["name"] == name]


@pytest.mark.parametrize("services", [("n8n",), ("JupyterHub",)])
def test_container_reach_refused_for_jupyterhub_or_n8n(tmp_path, services):
    from services.blender_mcp_manager import BlenderMcpError

    m = _blender(tmp_path, container_reach_services=services)
    checks = _reach_checks(m, "container-reach")
    assert len(checks) == 1 and checks[0]["status"] == "fail"
    assert services[0] in checks[0]["detail"] and m.preflight().status == "fail"
    with pytest.raises(BlenderMcpError, match="BLENDER_MCP_ALLOW_CONTAINER_REACH"):
        m.start()


@pytest.mark.parametrize("services", [("n8n",), ("JupyterHub",), ("JupyterHub", "n8n")])
def test_container_reach_override_downgrades_to_warning(tmp_path, services):
    m = _blender(tmp_path, container_reach_services=services, allow_container_reach=True)
    checks = _reach_checks(m, "container-reach")
    assert len(checks) == 1 and checks[0]["status"] == "warn"
    assert "BLENDER_MCP_ALLOW_CONTAINER_REACH=true" in checks[0]["detail"]


def test_container_reach_clear_when_no_service_enabled(tmp_path):
    m = _blender(tmp_path)
    checks = _reach_checks(m, "container-reach")
    assert len(checks) == 1 and checks[0]["status"] == "ok"
    assert _reach_checks(m, "container-reach-warn") == []


def test_container_reach_warns_but_does_not_refuse_for_open_webui(tmp_path, monkeypatch):
    import services

    m = _blender(tmp_path, container_warn_services=("Open WebUI",))
    warns = _reach_checks(m, "container-reach-warn")
    assert len(warns) == 1 and warns[0]["status"] == "warn" and "Open WebUI" in warns[0]["detail"]
    assert _reach_checks(m, "container-reach")[0]["status"] == "ok"

    class PastGuard(Exception):
        pass

    def past_guard(*_a, **_k):
        raise PastGuard

    # start() gets past both start guards: Open WebUI alone never refuses.
    monkeypatch.setattr(services, "refuse_untrusted_tracked_pid", past_guard)
    with pytest.raises(PastGuard):
        m.start()


def test_manager_from_env_collects_container_reach_services():
    from services.blender_mcp_manager import manager_from_env

    m = manager_from_env({"JUPYTERHUB_SOURCE": "container", "N8N_SOURCE": "disabled"})
    assert m.container_reach_services == ("JupyterHub",)
    m = manager_from_env({"JUPYTERHUB_SOURCE": "container", "N8N_SOURCE": "container"})
    assert m.container_reach_services == ("JupyterHub", "n8n") and not m.allow_container_reach
    m = manager_from_env({"N8N_SOURCE": "container", "BLENDER_MCP_ALLOW_CONTAINER_REACH": "true"})
    assert m.container_reach_services == ("n8n",) and m.allow_container_reach
    m = manager_from_env({})
    assert m.container_reach_services == () and m.container_warn_services == ()
    assert not m.allow_container_reach
    m = manager_from_env({"OPEN_WEB_UI_SOURCE": "container"})
    assert m.container_warn_services == ("Open WebUI",) and m.container_reach_services == ()
    assert manager_from_env({"OPEN_WEB_UI_SOURCE": "disabled"}).container_warn_services == ()


def test_pool_members_inherit_container_reach_fields(tmp_path):
    import services.blender_mcp_manager as bm

    base = _blender(
        tmp_path, container_reach_services=("JupyterHub", "n8n"), allow_container_reach=True,
        container_warn_services=("Open WebUI",),
    )
    member = bm._pool_member(base, 1)
    assert member.container_reach_services == ("JupyterHub", "n8n")
    assert member.allow_container_reach is True
    assert member.container_warn_services == ("Open WebUI",)


def _kernel_identity_fixture(tmp_path, monkeypatch, name, start_ticks=b"987654"):
    import services as services_package

    stat = tmp_path / "kernel-stat"
    stat.write_bytes(
        b"4242 (" + name + b") "
        + b" ".join([b"S", *([b"0"] * 18), start_ticks, *([b"0"] * 30)])
        + b"\n"
    )

    def proc_path(value):
        assert str(value) == "/proc/4242/stat"
        return stat

    monkeypatch.setattr(services_package, "Path", proc_path)
    monkeypatch.setattr(sys, "platform", "linux")
    return services_package._linux_process_start_identity


@pytest.mark.parametrize(
    "name",
    [b"atlas", "atlas-é".encode(), b"atlas\xff", ("a" * 14 + "é").encode()[:15]],
    ids=["ascii", "complete-unicode", "raw-name-byte", "clipped-unicode"],
)
def test_linux_identity_decodes_kernel_name_bytes(tmp_path, monkeypatch, name):
    probe = _kernel_identity_fixture(tmp_path, monkeypatch, name)
    assert probe(4242) == "linux-proc-start-v1:987654"


@pytest.mark.parametrize(
    "recorded_ticks, stranger", [("987654", False), ("987655", True)],
    ids=["same-owner", "reused-pid"],
)
def test_linux_ownership_uses_ticks_with_raw_name_bytes(
    tmp_path, monkeypatch, recorded_ticks, stranger,
):
    manager = ManagedHostManager(_spec(), tmp_path / "state")
    manager.state_dir.mkdir()
    manager.pid_file.write_text(
        f"4242\nstart_utc=linux-proc-start-v1:{recorded_ticks}\n", encoding="utf-8"
    )
    _kernel_identity_fixture(tmp_path, monkeypatch, b"worker\xff)")
    assert manager._pid_is_stranger(4242) is stranger


@pytest.mark.parametrize("start_ticks", [b"\xff", b"123\xff"])
def test_linux_identity_keeps_invalid_start_bytes_unknown(
    tmp_path, monkeypatch, start_ticks,
):
    probe = _kernel_identity_fixture(tmp_path, monkeypatch, b"atlas", start_ticks)
    assert probe(4242) is None


def _kernel_group_fixture(tmp_path, monkeypatch, name, group=b"4242"):
    import services as services_package

    proc = tmp_path / "proc"
    member = proc / "4242"
    member.mkdir(parents=True)
    member.joinpath("stat").write_bytes(
        b"4242 (" + name + b") "
        + b" ".join(
            [b"S", b"1", group, b"4242", *([b"0"] * 15), b"987654", *([b"0"] * 30)]
        )
        + b"\n"
    )
    member.joinpath("fd").mkdir()
    member.joinpath("fd", "3").symlink_to("socket:[111]")

    def proc_path(value):
        assert str(value) == "/proc"
        return proc

    monkeypatch.setattr(services_package, "Path", proc_path)
    monkeypatch.setattr(services_package, "_lsof_path", lambda: None)
    monkeypatch.setattr(
        services_package, "_linux_listening_socket_inodes", lambda *_args: {"111"}
    )
    monkeypatch.setattr(sys, "platform", "linux")
    return services_package, member


@pytest.mark.parametrize(
    "name",
    [b"atlas", "atlas-é".encode(), b"worker\xff)", ("a" * 14 + "é").encode()[:15]],
    ids=["ascii", "complete-unicode", "raw-name-byte", "clipped-unicode"],
)
def test_kernel_group_members_include_raw_name_bytes(tmp_path, monkeypatch, name):
    package, member = _kernel_group_fixture(tmp_path, monkeypatch, name)
    assert package._linux_process_group_members(4242) == [member]


@pytest.mark.parametrize("name", [b"worker\xff)", ("a" * 14 + "é").encode()[:15]])
@pytest.mark.parametrize(
    "socket_case", [("111", True), ("222", False)],
    ids=["owned-socket", "foreign-socket"],
)
def test_kernel_group_endpoint_ownership_with_raw_names(
    tmp_path, monkeypatch, name, socket_case,
):
    manager = ManagedHostManager(_spec(), tmp_path / "state")
    inode, owned = socket_case
    _package, member = _kernel_group_fixture(tmp_path, monkeypatch, name)
    fd = member.joinpath("fd", "3")
    fd.unlink()
    fd.symlink_to(f"socket:[{inode}]")
    assert manager._spawned_endpoint_owned(4242) is owned


@pytest.mark.parametrize("group", [b"4243", b"42\xff", b"bad"])
def test_kernel_group_foreign_or_invalid_ids_stay_unowned(
    tmp_path, monkeypatch, group,
):
    manager = ManagedHostManager(_spec(), tmp_path / "state")
    package, _member = _kernel_group_fixture(tmp_path, monkeypatch, b"worker\xff)", group)
    assert package._linux_process_group_members(4242) == []
    assert manager._spawned_endpoint_owned(4242) is False


def test_http_health_probe_skips_proxies_and_the_system_proxy_lookup(tmp_path, monkeypatch):
    """A local probe must not use HTTP_PROXY. urllib's system proxy lookup
    also started macOS SystemConfiguration threads that outlived the call,
    so a later os.fork() warned about a multi-threaded process (#1897)."""
    import http.server
    import threading
    import urllib.request

    from services.managed_host import HealthProbe, HostProcessSpec, ManagedHostManager

    def no_lookup():
        raise AssertionError("local probe consulted the system proxy settings")

    monkeypatch.setattr(urllib.request, "getproxies", no_lookup)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")  # discard port: nothing answers
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        spec = HostProcessSpec(name="probe", command=("true",), port=server.server_address[1],
                               health=HealthProbe(kind="http", path="/health"))
        result = ManagedHostManager(spec, tmp_path / "state").health(timeout=5)
    finally:
        server.shutdown()
        server.server_close()
    assert result["reachable"] is True and result["code"] == 200
