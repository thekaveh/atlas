"""BACKEND_CODE_MODE=image runs the Backend from its image, without a code bind (#1042)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from core.consumer_manifest import RAG_INGESTION_OVERLAY_PATH, render_rag_ingestion_overlay
from core.docker_manager import DockerManager

ROOT = Path(__file__).resolve().parents[2]
OVERLAY = "services/backend/compose.image.yml"


def _manager(tmp_path: Path, *env_lines: str) -> DockerManager:
    (tmp_path / "docker-compose.yml").write_text("include: []\n", encoding="utf-8")
    (tmp_path / ".env").write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    (tmp_path / "plugins").mkdir(exist_ok=True)
    return DockerManager(str(tmp_path))


@pytest.mark.parametrize("env_lines", [(), ("BACKEND_CODE_MODE=bind",), ("BACKEND_CODE_MODE=",)])
def test_bind_mode_adds_no_overlay(tmp_path: Path, env_lines: tuple[str, ...]) -> None:
    assert _manager(tmp_path, *env_lines)._compose_file_args() == ["-f", "docker-compose.yml"]


def test_image_mode_puts_its_overlay_before_every_other_overlay(tmp_path: Path) -> None:
    # `volumes: !override` drops every mount that an earlier file declared, so a
    # later position would also drop the mounts of generated and consumer overlays.
    manager = _manager(tmp_path, "BACKEND_CODE_MODE=image", "BACKEND_PLUGINS_DIR=./plugins")
    user = tmp_path / "services/_user/demo"
    user.mkdir(parents=True)
    (user / "compose.yml").write_text("services: {}\n", encoding="utf-8")

    assert manager._compose_file_args() == [
        "-f", "docker-compose.yml", "-f", OVERLAY, "-f", "services/_user/demo/compose.yml",
    ]


@pytest.mark.parametrize(
    ("env_lines", "message"),
    [
        (("BACKEND_CODE_MODE=baked",), "must be bind or image, got 'baked'"),
        (("BACKEND_CODE_MODE=image",), "needs one plugin root"),
        (("BACKEND_CODE_MODE=image", f"BACKEND_PLUGINS_DIR=./plugins{os.pathsep}./b"), "one plugin root"),
        (("BACKEND_CODE_MODE=image", "BACKEND_PLUGINS_DIR=./missing"), "is not a directory"),
    ],
    ids=["unknown-mode", "no-root", "two-roots", "missing-root"],
)
def test_a_configuration_that_image_mode_cannot_build_is_refused(
    tmp_path: Path, env_lines: tuple[str, ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _manager(tmp_path, *env_lines)._compose_file_args()


def _build_state(manager: DockerManager, monkeypatch) -> dict:
    monkeypatch.setattr(manager, "_current_build_config_digest", lambda: "config")
    monkeypatch.setattr(manager, "_current_source_commit", lambda: "commit")
    return manager._current_build_state()


def test_a_plugin_change_makes_the_image_stale(tmp_path: Path, monkeypatch) -> None:
    manager = _manager(tmp_path, "BACKEND_CODE_MODE=image", "BACKEND_PLUGINS_DIR=./plugins")
    plugin = tmp_path / "plugins/demo/__init__.py"
    plugin.parent.mkdir()
    plugin.write_text("VALUE = 1\n", encoding="utf-8")
    first = _build_state(manager, monkeypatch)
    cache = plugin.parent / "__pycache__"
    cache.mkdir()
    (cache / "demo.pyc").write_bytes(b"x")

    assert _build_state(manager, monkeypatch) == first
    plugin.write_text("VALUE = 2\n", encoding="utf-8")
    assert _build_state(manager, monkeypatch) != first


def test_bind_mode_keeps_the_recorded_build_state_shape(tmp_path: Path, monkeypatch) -> None:
    manager = _manager(tmp_path, "BACKEND_PLUGINS_DIR=./plugins")

    assert set(_build_state(manager, monkeypatch)) == {
        "version", "source_commit", "build_config_sha256", "targets",
    }


def _render(monkeypatch, *overlays: str) -> dict:
    monkeypatch.setenv("BACKEND_PLUGINS_DIR", "./bootstrapper/tests")
    files = [flag for name in ("docker-compose.yml", *overlays) for flag in ("-f", name)]
    result = subprocess.run(
        ["docker", "compose", "--env-file", ".env.example", *files, "config", "--format", "json"],
        cwd=ROOT, capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["services"]


def _mounts(service: dict) -> dict[str, tuple[str, bool]]:
    return {
        mount["target"]: (mount.get("source"), mount.get("read_only", False))
        for mount in service["volumes"]
    }


@pytest.mark.usefixtures("throwaway_admin_secrets")
@pytest.mark.parametrize("name", ["backend", "celery-worker"])
def test_image_mode_drops_only_the_code_bind(monkeypatch, name: str) -> None:
    bound = _mounts(_render(monkeypatch)[name])
    baked = _mounts(_render(monkeypatch, OVERLAY)[name])

    assert bound.pop("/app") == (str(ROOT / "services/backend/app/app"), False)
    assert baked == bound
    assert "/app/data" in baked


@pytest.mark.usefixtures("throwaway_admin_secrets")
def test_image_mode_builds_the_plugin_root_into_the_backend(monkeypatch) -> None:
    services = _render(monkeypatch, OVERLAY)

    build = services["backend"]["build"]
    assert build["target"] == "with-plugins"
    assert build["additional_contexts"] == {"plugins": str(ROOT / "bootstrapper/tests")}
    assert services["backend"]["environment"]["BACKEND_CODE_MODE"] == "image"
    assert "additional_contexts" not in services["celery-worker"]["build"]


@pytest.mark.usefixtures("throwaway_admin_secrets")
def test_image_mode_keeps_the_mounts_of_generated_overlays(monkeypatch, tmp_path: Path) -> None:
    generated = tmp_path / RAG_INGESTION_OVERLAY_PATH.name
    generated.write_text(render_rag_ingestion_overlay([]), encoding="utf-8")

    services = _render(monkeypatch, OVERLAY, str(generated))

    for name in ("backend", "celery-worker"):
        targets = _mounts(services[name])
        assert "/app" not in targets
        assert any(target.endswith("rag-ingestion-profiles.json") for target in targets)


def test_the_default_build_target_holds_no_plugins() -> None:
    dockerfile = (ROOT / "services/backend/app/Dockerfile").read_text(encoding="utf-8")
    stages = [line for line in dockerfile.splitlines() if line.startswith("FROM ")]

    # BuildKit skips a stage that the last one does not use.
    assert stages == [
        "FROM scratch AS plugins",
        "FROM ${BASE_IMAGE} AS runtime",
        "FROM runtime AS with-plugins",
        "FROM runtime",
    ]
    assert dockerfile.rstrip().endswith("FROM runtime")
