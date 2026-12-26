"""The official Blender Foundation MCP add-on as a managed source (#830).

No test needs a real Blender. ``_fake_blender`` is a small executable that
copies the behaviour measured on Blender 5.2.6 with mcp-1.0.3.zip:

- the server command exits 1 unless ``--online-mode`` comes first;
- ``extension install-file`` exits 0 even when it refuses the package;
- one NUL-terminated JSON request and reply per connection, IPv4 only.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from click.testing import CliRunner

import services.blender_mcp_manager as bm
from services import blender_mcp_official
from services.blender_mcp_manager import BlenderMcpError, BlenderMcpManager, manager_from_env

REPO_ROOT = Path(__file__).resolve().parents[2]
OFFICIAL = "managed-localhost-official"
COMMUNITY_ADDON = b"# fake pinned addon\n"

_FAKE_BLENDER = r'''
import json, os, pathlib, socket, sys, zipfile
argv = sys.argv[1:]
here = pathlib.Path(__file__).parent
with open(here / "calls.jsonl", "a") as log:
    user = {k: v for k, v in os.environ.items() if k.startswith("BLENDER_USER_")}
    log.write(json.dumps({"argv": argv, "user": user}) + "\n")
if argv == ["--version"]:
    print((here / "version.txt").read_text())
    sys.exit(0)
profile = pathlib.Path(os.environ["BLENDER_USER_RESOURCES"])
package = profile / "extensions" / "user_default" / "mcp"
if argv[:3] == ["--command", "extension", "install-file"]:
    if (here / "refuse").exists():
        print("ERROR mcp: This Blender version doesn't meet the minimum supported version (5.1.0)")
        sys.exit(0)
    package.mkdir(parents=True, exist_ok=True)
    zipfile.ZipFile(argv[-1]).extractall(package)
    (profile / "config").mkdir(exist_ok=True)
    (profile / "config" / "userpref.blend").write_text("enabled")
    sys.exit(0)
if "--online-mode" not in argv[: argv.index("--command")]:
    print("Error: Online access must be enabled in the system preferences")
    sys.exit(1)
host, port = argv[argv.index("--host") + 1], int(argv[argv.index("--port") + 1])
server = socket.create_server((host, port))
while True:
    conn, _ = server.accept()
    data = b""
    while b"\0" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            break
        data += chunk
    else:
        request = json.loads(data[: data.index(b"\0")])
        ok = request["type"] == "execute" and request["strict_json"] is True
        reply = {"status": "ok", "result": {"object_count": 3}} if ok else {"status": "error"}
        conn.sendall(json.dumps(reply).encode() + b"\0")
    conn.close()
'''


def _package() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("blender_manifest.toml", 'id = "mcp"\n')
        archive.writestr("__init__.py", "# add-on\n")
    return buffer.getvalue()


PACKAGE = _package()
PACKAGE_SHA = hashlib.sha256(PACKAGE).hexdigest()


def _fake_blender(tmp_path: Path, version: str = "Blender 5.2.6 LTS\n\tbuild date: x") -> Path:
    home = tmp_path / "fake-blender"
    home.mkdir(exist_ok=True)
    (home / "version.txt").write_text(version)
    (home / "fake.py").write_text(_FAKE_BLENDER)
    binary = home / "blender"
    binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{home}/fake.py" "$@"\n')
    binary.chmod(0o755)
    return binary


def _calls(tmp_path: Path) -> list[dict]:
    log = tmp_path / "fake-blender" / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    return {
        "BLENDER_MCP_SOURCE": OFFICIAL,
        "BLENDER_MCP_STATE_DIR": str(tmp_path / "state"),
        "BLENDER_MCP_LOCALHOST_PORT": "19876",
        "BLENDER_MCP_BLENDER_PATH": str(_fake_blender(tmp_path)),
        "BLENDER_MCP_OFFICIAL_ADDON_SHA256": PACKAGE_SHA,
        **overrides,
    }


def _check(manager: BlenderMcpManager, name: str) -> dict:
    return next(c for c in manager.preflight().checks if c["name"] == name)


@pytest.fixture
def downloads(monkeypatch) -> list[str]:
    urls: list[str] = []

    def fetch(url, timeout=30):
        urls.append(url)
        return io.BytesIO(PACKAGE if url.endswith(".zip") else COMMUNITY_ADDON)

    monkeypatch.setattr(bm.urllib.request, "urlopen", fetch)
    return urls


# ── version check ────────────────────────────────────────────────────


@pytest.mark.parametrize(("output", "expected"), [
    ("Blender 4.3.2\n\tbuild date: 2024-12-17", (4, 3, 2)),
    ("Blender 5.2.6 LTS\n\tbuild date: 2026-12-15", (5, 2, 6)),
    ("Blender 5.1", (5, 1)),
    ("not a version", None),
])
def test_blender_version_reads_the_version_output(tmp_path, output, expected):
    manager = BlenderMcpManager(tmp_path, blender_path=str(_fake_blender(tmp_path, output)))
    assert manager.blender_version() == expected


def test_blender_version_is_none_when_the_binary_cannot_answer(tmp_path, monkeypatch):
    manager = BlenderMcpManager(tmp_path, blender_path=__file__)  # exists, not executable
    assert manager.blender_version() is None

    def hang(*_args, **kwargs):
        assert kwargs["timeout"] == 15
        raise subprocess.TimeoutExpired("blender", 15)

    monkeypatch.setattr(bm.subprocess, "run", hang)
    assert manager.blender_version() is None


@pytest.mark.parametrize(("source", "output", "status"), [
    ("managed-localhost", "Blender 4.3.2", "ok"),
    ("managed-localhost", "Blender 5.1.0", "ok"),
    ("managed-localhost", "???", "warn"),
    (OFFICIAL, "Blender 5.1.0", "ok"),
    (OFFICIAL, "Blender 6.0.1", "ok"),
    (OFFICIAL, "Blender 5.0.1", "fail"),
    (OFFICIAL, "Blender 4.3.2", "fail"),
    (OFFICIAL, "???", "fail"),
])
def test_preflight_reports_the_version_and_gates_the_official_source(tmp_path, source, output, status):
    env = _env(tmp_path, BLENDER_MCP_SOURCE=source)
    _fake_blender(tmp_path, output)
    manager = manager_from_env(env)
    check = _check(manager, "blender-version")
    assert check["status"] == status
    if output != "???":
        assert output in check["detail"]
    if source == OFFICIAL and output == "Blender 4.3.2":
        assert check["detail"].startswith(
            "Blender 4.3.2 is below 5.1. Atlas manages the bridge, not the Blender application."
        )
    assert manager.preflight().ok is (status != "fail")


def test_official_preflight_refuses_an_ipv6_loopback(tmp_path):
    """The add-on opens an AF_INET socket only, so ::1 never binds."""
    official = manager_from_env(_env(tmp_path, BLENDER_MCP_BIND="::1"))
    assert _check(official, "bind")["status"] == "fail"
    assert "IPv4" in _check(official, "bind")["detail"]
    community = manager_from_env(_env(tmp_path, BLENDER_MCP_BIND="::1", BLENDER_MCP_SOURCE="managed-localhost"))
    assert _check(community, "bind")["status"] == "ok"


# ── pinned install ───────────────────────────────────────────────────


def test_the_official_pin_is_the_reviewed_release():
    from services.manifests import load_manifests

    manager = manager_from_env({"BLENDER_MCP_SOURCE": OFFICIAL})
    assert manager.addon_url == (
        "https://projects.blender.org/lab/blender_mcp/releases/download/v1.0.3/mcp-1.0.3.zip"
    )
    assert manager.addon_sha256 == "a7a9da816192502e5a0a202a396444e266b47d8fc4f74ad4698048bd43040707"
    manifest = next(m for m in load_manifests(REPO_ROOT / "services") if m.name == "blender-mcp")
    shipped = {e.name: e.default for e in manifest.env}
    assert shipped["BLENDER_MCP_OFFICIAL_ADDON_URL"] == manager.addon_url
    assert shipped["BLENDER_MCP_OFFICIAL_ADDON_SHA256"] == manager.addon_sha256
    slices = manifest.runtime_sc["blender_mcp"]
    assert slices[OFFICIAL] == slices["managed-localhost"]


def test_official_install_uses_its_own_blender_profile_and_is_idempotent(tmp_path, monkeypatch, downloads):
    # Specific BLENDER_USER_* variables win over BLENDER_USER_RESOURCES, so an
    # inherited one would send the add-on or the preferences elsewhere.
    monkeypatch.setenv("BLENDER_USER_CONFIG", str(tmp_path / "users-own-config"))
    monkeypatch.setenv("BLENDER_USER_EXTENSIONS", str(tmp_path / "users-own-extensions"))
    manager = manager_from_env(_env(tmp_path))
    manager.install()
    assert downloads == [blender_mcp_official.DEFAULT_ADDON_URL]
    assert _calls(tmp_path) == [{
        "argv": ["--command", "extension", "install-file", "-r", "user_default", "-e",
                 str(tmp_path / "state" / "mcp-official.zip")],
        "user": {"BLENDER_USER_RESOURCES": str(tmp_path / "state" / "blender-user")},
    }]
    assert not (tmp_path / "users-own-config").exists()
    assert sorted(p.name for p in manager.state_dir.iterdir()) == ["blender-user", "mcp-official.zip"]
    assert "provisioned" in _check(manager, "addon")["detail"]

    manager.install()
    assert len(downloads) == 1
    assert [c for c in _calls(tmp_path) if "install-file" in c["argv"]] == _calls(tmp_path)[:1]


@pytest.mark.parametrize("damage", ["changed", "missing", "not-enabled"])
def test_official_install_repairs_an_incomplete_or_changed_extension(tmp_path, downloads, damage):
    manager = manager_from_env(_env(tmp_path))
    manager.install()
    profile = manager.state_dir / "blender-user"
    module = profile / "extensions" / "user_default" / "mcp" / "__init__.py"
    if damage == "changed":
        module.write_text("import os  # not the pinned code\n")
    elif damage == "missing":
        module.unlink()
    else:
        (profile / "config" / "userpref.blend").unlink()
    with pytest.raises(BlenderMcpError, match="install first"):
        manager.start()
    manager.install()
    assert module.read_text() == "# add-on\n"
    assert (profile / "config" / "userpref.blend").exists()


def test_official_install_refuses_a_sha_mismatch(tmp_path, downloads):
    manager = manager_from_env(_env(tmp_path, BLENDER_MCP_OFFICIAL_ADDON_SHA256="0" * 64))
    with pytest.raises(BlenderMcpError, match="sha256 mismatch.*BLENDER_MCP_OFFICIAL_ADDON_URL"):
        manager.install()
    assert list(manager.state_dir.iterdir()) == []  # neither the zip nor its .tmp stays
    assert _calls(tmp_path) == []


def test_official_install_fails_when_blender_refuses_with_exit_zero(tmp_path, downloads):
    manager = manager_from_env(_env(tmp_path))
    (tmp_path / "fake-blender" / "refuse").touch()
    with pytest.raises(BlenderMcpError, match=r"minimum supported version \(5\.1\.0\)"):
        manager.install()
    (tmp_path / "fake-blender" / "refuse").unlink()
    manager.install()  # a refused attempt is retried, not taken for installed


def test_official_install_needs_a_blender_binary(tmp_path, downloads):
    manager = manager_from_env(_env(tmp_path, BLENDER_MCP_BLENDER_PATH=str(tmp_path / "nope")))
    with pytest.raises(BlenderMcpError, match="BLENDER_MCP_BLENDER_PATH"):
        manager.install()


def test_the_community_addon_file_override_does_not_reach_the_official_source(tmp_path, downloads):
    local = tmp_path / "addon.py"
    local.write_text("# community add-on")
    manager = manager_from_env(_env(tmp_path, BLENDER_MCP_ADDON_FILE=str(local)))
    manager.install()
    assert manager.addon_path.read_bytes() == PACKAGE


def test_cli_remove_deletes_the_official_addon(tmp_path, monkeypatch, downloads):
    import start

    manager = manager_from_env(_env(tmp_path))
    manager.install()
    monkeypatch.setattr(start, "_blender_mcp_manager", lambda: manager)
    result = CliRunner().invoke(start.main, ["blender-mcp", "remove", "--yes"])
    assert result.exit_code == 0, result.output
    assert not manager.state_dir.exists()


# ── launch ───────────────────────────────────────────────────────────


def _capture_launch(manager: BlenderMcpManager, monkeypatch) -> dict:
    launched: dict = {}

    def popen(argv, **kwargs):
        launched.update(argv=argv, env=kwargs.get("env"), new_session=kwargs["start_new_session"])
        return NS(pid=4243, poll=lambda: 1)  # exits at once

    monkeypatch.setattr(manager, "_port_in_use", lambda: False)
    monkeypatch.setattr(bm.subprocess, "Popen", popen)
    with pytest.raises(BlenderMcpError, match="did not become healthy"):
        manager.start(wait_timeout=1.0)
    return launched


def test_official_start_argv_and_no_launcher(tmp_path, monkeypatch, downloads):
    env = _env(tmp_path)
    manager = manager_from_env(env)
    manager.install()
    launched = _capture_launch(manager, monkeypatch)
    assert launched["argv"] == [
        env["BLENDER_MCP_BLENDER_PATH"], "--background", "--online-mode",
        "--command", "blender_mcp", "--host", "127.0.0.1", "--port", "19876",
    ]
    assert launched["env"]["BLENDER_USER_RESOURCES"] == str(tmp_path / "state" / "blender-user")
    assert launched["env"]["PATH"] == os.environ["PATH"]
    assert launched["new_session"] is True
    assert not manager.launcher_path.exists()
    assert not (manager.state_dir / "addon.py").exists()


def test_community_start_argv_is_unchanged(tmp_path, monkeypatch, downloads):
    env = _env(tmp_path, BLENDER_MCP_SOURCE="managed-localhost",
               BLENDER_MCP_ADDON_SHA256=hashlib.sha256(COMMUNITY_ADDON).hexdigest())
    manager = manager_from_env(env)
    manager.install()
    launched = _capture_launch(manager, monkeypatch)
    state = tmp_path / "state"
    assert launched["argv"] == [
        env["BLENDER_MCP_BLENDER_PATH"], "--background", "--python", str(state / "launcher.py"),
        "--", str(state / "addon.py"), "19876", "127.0.0.1",
    ]
    assert launched["env"] is None  # inherits, as before
    assert _calls(tmp_path) == []  # provisioning the community add-on never runs Blender


def test_official_start_needs_the_installed_addon(tmp_path):
    with pytest.raises(BlenderMcpError, match="install first"):
        manager_from_env(_env(tmp_path)).start()


@pytest.mark.skipif(bm.fcntl is None, reason="managed hosts need POSIX locks")
def test_official_lifecycle_against_a_background_process(tmp_path, downloads):
    manager = manager_from_env(_env(tmp_path, BLENDER_MCP_LOCALHOST_PORT=str(_free_port())))
    status, created = manager.ensure_running()
    try:
        assert status.running and created
        assert manager.health() == {"reachable": True, "status": "ok", "objects": 3}
        again, created = manager.ensure_running()
        assert again.pid == status.pid and created is False
    finally:
        assert manager.stop() is True
    with pytest.raises(ProcessLookupError):
        os.killpg(status.pid, 0)
    assert manager.health() == {"reachable": False}


# ── health ───────────────────────────────────────────────────────────


def _serve_once(reply) -> tuple[int, list[bytes], threading.Thread]:
    """Accept one connection, record the request, then send ``reply``."""
    server = socket.create_server(("127.0.0.1", 0))
    requests: list[bytes] = []

    def run() -> None:
        with server, server.accept()[0] as conn:
            requests.append(conn.recv(4096))
            if reply is not None:
                conn.sendall(reply)
            else:
                conn.recv(1)  # a blocked Blender: connected, never answers

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return server.getsockname()[1], requests, thread


def test_official_health_is_a_nul_delimited_round_trip(tmp_path):
    port, requests, thread = _serve_once(b'{"status": "ok", "result": {"object_count": 3}}\0')
    manager = manager_from_env(_env(tmp_path, BLENDER_MCP_LOCALHOST_PORT=str(port)))
    assert manager.health() == {"reachable": True, "status": "ok", "objects": 3}
    thread.join(5)
    assert requests[0].endswith(b"\0") and requests[0].count(b"\0") == 1
    request = json.loads(requests[0][:-1])
    assert request["type"] == "execute" and request["strict_json"] is True


def test_community_health_request_is_unchanged(tmp_path):
    port, requests, thread = _serve_once(b'{"status": "success", "result": {"object_count": 2}}')
    manager = manager_from_env(_env(tmp_path, BLENDER_MCP_SOURCE="managed-localhost",
                                    BLENDER_MCP_LOCALHOST_PORT=str(port)))
    assert manager.health() == {"reachable": True, "status": "success", "objects": 2}
    thread.join(5)
    assert requests == [b'{"type": "get_scene_info", "params": {}}']


@pytest.mark.parametrize("reply", [
    b'{"status": "error", "message": "Client timed out"}\0',
    b'{"status": "success", "result": {"object_count": 2}}\0',  # the community add-on
    None,  # the port accepts, but Blender does not answer
])
def test_an_open_port_alone_is_not_official_health(tmp_path, reply):
    port, _requests, _thread = _serve_once(reply)
    manager = manager_from_env(_env(tmp_path, BLENDER_MCP_LOCALHOST_PORT=str(port)))
    assert manager.health(timeout=0.5)["reachable"] is False


# ── switching between the two managed sources ────────────────────────


@pytest.mark.parametrize("switch", [
    ({}, OFFICIAL, True),  # written before #830, so it was the community add-on
    ({}, "managed-localhost", False),
    ({"source": "managed-localhost"}, OFFICIAL, True),
    ({"source": OFFICIAL}, OFFICIAL, False),
    ({"source": OFFICIAL}, "managed-localhost", True),
])
def test_a_source_switch_restarts_the_running_bridge(tmp_path, monkeypatch, switch):
    """Both sources share the port and state dir but not the wire protocol."""
    recorded, configured, restarts = switch
    manager = manager_from_env(_env(tmp_path, BLENDER_MCP_SOURCE=configured))
    manager.state_dir.mkdir()
    manager.launch_file.write_text(json.dumps(
        {"pid": 999, "port": manager.port, "bind": manager.bind, **recorded}
    ))
    running = NS(running=True, pid=999)
    monkeypatch.setattr(manager, "status", lambda: running)
    assert manager._launched_elsewhere(999) is restarts
    assert bm.pool_moves([manager]) is restarts


# ── pool ─────────────────────────────────────────────────────────────


def test_an_official_pool_gives_each_instance_its_own_port_and_profile(tmp_path, downloads):
    pool = bm.pool_from_env(_env(tmp_path, BLENDER_MCP_INSTANCES="2"))
    assert [m.port for m in pool] == [19876, 19877]
    assert [m.official for m in pool] == [True, True]
    assert pool[1].addon_url == pool[0].addon_url and pool[1].addon_sha256 == PACKAGE_SHA
    pool[0].install()
    bm.share_verified_addon(pool)
    pool[1].install()
    assert len(downloads) == 1  # the second instance reuses the verified zip
    profiles = {c["user"]["BLENDER_USER_RESOURCES"] for c in _calls(tmp_path)}
    assert profiles == {str(m.state_dir / "blender-user") for m in pool} and len(profiles) == 2
    assert pool[1].state_dir == tmp_path / "state" / "instances" / "1"


@pytest.mark.parametrize(("source", "expected"), [
    ("localhost", None),  # Atlas starts no pool for a user-run Blender
    ("managed-localhost", "tcp://localhost:19876,tcp://localhost:19877"),
    (OFFICIAL, "tcp://localhost:19876,tcp://localhost:19877"),
])
def test_the_export_lists_every_instance_of_a_managed_pool(tmp_path, source, expected):
    from core.endpoints_contract import build_export

    env = _env(tmp_path, BLENDER_MCP_SOURCE=source, BLENDER_MCP_INSTANCES="2")
    exported = {f.name: f.value for f in build_export(env)}
    assert exported["ATLAS_BLENDER_MCP_HOST_ENDPOINT"] == "tcp://localhost:19876"
    assert exported.get("ATLAS_BLENDER_MCP_HOST_ENDPOINTS") == expected


# ── the #1378 guard and the launch wiring ────────────────────────────


@pytest.mark.parametrize("reachable_from", ["JUPYTERHUB_SOURCE", "N8N_SOURCE"])
def test_official_source_refuses_while_containers_can_reach_it(tmp_path, downloads, reachable_from):
    import start

    env = _env(tmp_path, **{reachable_from: "container"})
    manager = manager_from_env(env)
    manager.install()
    assert _check(manager, "container-reach")["status"] == "fail"
    for launch in (manager.start, manager.ensure_running):
        with pytest.raises(BlenderMcpError, match="BLENDER_MCP_ALLOW_CONTAINER_REACH"):
            launch()
    assert not any("blender_mcp" in c["argv"] for c in _calls(tmp_path))

    messages: list[str] = []
    starter = start.AtlasStarter.__new__(start.AtlasStarter)
    starter.config_parser = NS(parse_env_file=lambda: env)
    starter.banner = NS(show_status_message=lambda message, level: messages.append(f"{level}: {message}"))
    assert starter.preflight_managed_host_processes() is False
    assert "container-reach" in messages[0]
    assert start._doctor_check_blender_mcp(starter)["status"] == "fail"


def test_the_official_source_is_started_and_rolled_back_like_the_community_one(tmp_path, monkeypatch):
    import start

    manager = NS(
        ensure_running=lambda: (NS(running=True, pid=1), True),
        health=lambda: {"reachable": True, "objects": 3}, bind="127.0.0.1", port=9876,
    )
    monkeypatch.setattr(bm, "manager_from_env", lambda env: manager)
    messages: list[str] = []
    starter = start.AtlasStarter.__new__(start.AtlasStarter)
    starter.config_parser = NS(parse_env_file=lambda: {"BLENDER_MCP_SOURCE": OFFICIAL})
    starter.banner = NS(show_status_message=lambda message, level: messages.append(message))
    starter._managed_hosts_started_this_run = []
    assert starter._finalize_managed_blender_mcp() is True
    assert starter._managed_hosts_started_this_run == [("Blender MCP", manager)]
    assert f"BLENDER_MCP_SOURCE={OFFICIAL}" in messages[0]


def test_the_source_flag_accepts_both_managed_sources():
    import start

    option = next(o for o in start.main.params if o.name == "blender_mcp_source")
    assert list(option.type.choices) == ["localhost", *bm.MANAGED_SOURCES, "disabled"]
    assert {value for var, value, *_ in start._MANAGED_HOST_SOURCES if var == "BLENDER_MCP_SOURCE"} == set(
        bm.MANAGED_SOURCES
    )
