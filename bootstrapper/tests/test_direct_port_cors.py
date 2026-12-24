"""#1407: only local browser origins may read the direct Prometheus and MinIO ports."""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
_PROMETHEUS_FLAG = "--web.cors.origin="
_MINIO_VAR = "MINIO_API_CORS_ALLOW_ORIGIN"
_LOCAL_ORIGINS = (
    "http://localhost:3000",
    "http://127.0.0.1:63000",
    "http://grafana.localhost:63000",
    "https://localhost",
)
_FOREIGN_ORIGINS = (
    "http://evil.example",
    "https://evil.example:63000",
    "http://localhost.evil.example",
    "http://127.0.0.1.evil.example:80",
    "http://evillocalhost:80",
    "null",
)


def _service(path: str, name: str) -> dict:
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["services"][name]


def _minio_default() -> str:
    value = _service("services/minio/compose.yml", "minio")["environment"][_MINIO_VAR]
    prefix = f"${{{_MINIO_VAR}:-"
    assert value.startswith(prefix) and value.endswith("}")
    return value[len(prefix):-1]


def test_prometheus_command_restricts_cors() -> None:
    command = [str(arg) for arg in _service("services/prometheus/compose.yml", "prometheus")["command"]]
    flags = [arg.removeprefix(_PROMETHEUS_FLAG) for arg in command if arg.startswith(_PROMETHEUS_FLAG)]
    assert len(flags) == 1, "without the flag Prometheus answers every origin with *"
    # Prometheus compiles the value as ^(?:VALUE)$, so fullmatch is the same test.
    allowed = [origin for origin in _LOCAL_ORIGINS + _FOREIGN_ORIGINS if re.fullmatch(flags[0], origin)]
    assert allowed == list(_LOCAL_ORIGINS)
    assert not any(arg.startswith("--web.enable-lifecycle") for arg in command)


def test_minio_cors_has_no_wildcard_entry() -> None:
    entries = _minio_default().split(",")
    # An empty value means "*" to the server, and an empty entry stops its start.
    assert "*" not in entries and "" not in entries
    assert all("localhost" in entry or "127.0.0.1" in entry for entry in entries)
    # The server matches `*` and `?` like fnmatch; no entry uses `[`.
    allowed = [
        origin for origin in _LOCAL_ORIGINS + _FOREIGN_ORIGINS
        if any(fnmatchcase(origin, entry) for entry in entries)
    ]
    assert allowed == list(_LOCAL_ORIGINS)


def test_minio_cors_manifest_default_matches_compose() -> None:
    manifest = yaml.safe_load((ROOT / "services/minio/service.yml").read_text(encoding="utf-8"))
    declared = {row["name"]: row.get("default") for row in manifest["env"]}
    assert declared[_MINIO_VAR] == _minio_default()
