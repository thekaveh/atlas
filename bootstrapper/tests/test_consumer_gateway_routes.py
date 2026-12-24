"""#2164: a consumer manifest routes ``<name>.localhost`` to its own upstream.

The route always sits behind the dashboard basic-auth gate.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.config_parser import ConfigParser
from core.consumer_manifest import (
    ConsumerConfig,
    ConsumerManifestError,
    GatewayRoute,
    load_consumer_config,
)
from utils.kong_config_generator import KongConfigGenerator

ROOT = Path(__file__).resolve().parents[2]
VALID = "{name: shell, upstream_host: shell-web, upstream_port: 8090}"


def _manifest(directory: Path, routes: str, name: str = "demo") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "atlas.consumer.yml"
    path.write_text(f"name: {name}\ngateway_routes: {routes}\n", encoding="utf-8")
    return path


def _load(tmp_path: Path, *manifests: Path) -> ConsumerConfig:
    return load_consumer_config(tmp_path, explicit_paths=[str(path) for path in manifests])


def _render(monkeypatch: pytest.MonkeyPatch, *routes: GatewayRoute) -> list[dict]:
    parser = ConfigParser(str(ROOT))
    parser.env_file_path = ROOT / ".env.example"
    monkeypatch.setattr(
        parser, "load_consumer_config", lambda: ConsumerConfig(gateway_routes=routes)
    )
    return KongConfigGenerator(parser).generate_kong_config()["services"]


def test_routes_load_and_belong_to_their_consumer(tmp_path: Path) -> None:
    config = _load(tmp_path, _manifest(tmp_path / "a", f"[{VALID}]"))

    route = GatewayRoute("shell", "shell-web", 8090)
    assert config.gateway_routes == (route,)
    assert config.consumers[0].gateway_routes == (route,)
    assert route.host == "shell.localhost"


@pytest.mark.parametrize("empty", ["", "[]", "null"])
def test_an_empty_block_declares_no_route(tmp_path: Path, empty: str) -> None:
    assert _load(tmp_path, _manifest(tmp_path / "a", empty)).gateway_routes == ()


@pytest.mark.parametrize(
    ("routes", "message"),
    [
        ("{name: shell}", "must be a list"),
        ("[shell]", "must be a mapping"),
        ("[{name: Shell, upstream_host: web, upstream_port: 80}]", "name 'Shell' must be"),
        ("[{name: a.b, upstream_host: web, upstream_port: 80}]", "name 'a.b' must be"),
        ('[{name: "shell\\n", upstream_host: web, upstream_port: 80}]', "must be 1 to 41"),
        (f"[{{name: {'a' * 42}, upstream_host: web, upstream_port: 80}}]", "must be 1 to 41"),
        ("[{upstream_host: web, upstream_port: 80}]", "name '' must be"),
        ("[{name: mlflow, upstream_host: web, upstream_port: 80}]", "name 'mlflow' is taken"),
        ("[{name: shell, upstream_port: 80}]", "upstream_host must be"),
        ("[{name: shell, upstream_host: 'http://web', upstream_port: 80}]", "upstream_host must be"),
        ("[{name: shell, upstream_host: 'web:80', upstream_port: 80}]", "upstream_host must be"),
        ("[{name: shell, upstream_host: web/x, upstream_port: 80}]", "upstream_host must be"),
        ("[{name: shell, upstream_host: web}]", "upstream_port must be"),
        ("[{name: shell, upstream_host: web, upstream_port: 0}]", "upstream_port must be"),
        ("[{name: shell, upstream_host: web, upstream_port: 65536}]", "upstream_port must be"),
        ("[{name: shell, upstream_host: web, upstream_port: true}]", "upstream_port must be"),
        ("[{name: shell, upstream_host: web, upstream_port: '80'}]", "upstream_port must be"),
        (f"[{VALID}, {VALID}]", "duplicate gateway_routes name 'shell'"),
        ("[{name: shell, upstream_host: web, upstream_port: 80, plugins: []}]", "unknown field"),
    ],
)
def test_invalid_routes_are_refused(tmp_path: Path, routes: str, message: str) -> None:
    with pytest.raises(ConsumerManifestError, match=message):
        _load(tmp_path, _manifest(tmp_path / "a", routes))


def test_two_consumers_cannot_claim_one_name(tmp_path: Path) -> None:
    first = _manifest(tmp_path / "a", f"[{VALID}]", name="first")
    second = _manifest(tmp_path / "b", f"[{VALID}]", name="second")
    with pytest.raises(ConsumerManifestError, match="duplicate gateway_routes name 'shell'"):
        _load(tmp_path, first, second)


def test_a_route_renders_behind_the_dashboard_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    services = _render(monkeypatch, GatewayRoute("shell", "shell-web", 8090))

    service = next(service for service in services if service["name"] == "consumer-shell")
    assert service["url"] == "http://shell-web:8090/"
    assert service["routes"] == [
        {
            "name": "consumer-shell-all",
            "strip_path": False,
            "preserve_host": True,
            "hosts": ["shell.localhost"],
        }
    ]
    # The generator fills in the shared CORS origins after this step.
    cors, *gate = service["plugins"]
    assert cors["name"] == "cors"
    assert gate == [
        {"name": "basic-auth", "config": {"hide_credentials": True}},
        {"name": "acl", "config": {"allow": ["dashboard_user"]}},
    ]


def test_no_route_leaves_the_kong_config_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    names = [service["name"] for service in _render(monkeypatch)]
    assert [name for name in names if name.startswith("consumer-")] == []


def test_a_route_cannot_take_a_host_kong_already_serves(monkeypatch: pytest.MonkeyPatch) -> None:
    # The parser refuses a topology alias; this covers a host only Kong knows.
    with pytest.raises(ValueError, match="Kong already serves chat.localhost"):
        _render(monkeypatch, GatewayRoute("chat", "shell-web", 8090))
