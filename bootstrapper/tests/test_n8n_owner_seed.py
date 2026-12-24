"""Atlas seeds the n8n owner account from .env (#1380).

The plain password reaches only ``n8n-init``, which stores a bcrypt hash on the
``n8n-data`` volume. n8n reads that file at every start.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from utils.key_generator import KeyGenerator

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "services/n8n/init/scripts"
HASH_FILE = "/home/node/.n8n/atlas-owner-password.hash"


def _generator(tmp_path: Path, line: str) -> KeyGenerator:
    (tmp_path / ".env").write_text(line + "\n", encoding="utf-8")
    return KeyGenerator(str(tmp_path))


def _environment(container: str) -> dict:
    compose = yaml.safe_load((ROOT / "services/n8n/compose.yml").read_text(encoding="utf-8"))
    return compose["services"][container]["environment"]


def test_generator_keeps_an_existing_owner_password(tmp_path):
    generator = _generator(tmp_path, "N8N_OWNER_PASSWORD=keepme")
    assert generator.generate_missing_keys()["N8N_OWNER_PASSWORD"]
    assert generator.get_current_env_value("N8N_OWNER_PASSWORD") == "keepme"


def test_generator_fills_an_empty_owner_password(tmp_path):
    generator = _generator(tmp_path, "N8N_OWNER_PASSWORD=")
    assert generator.generate_missing_keys()["N8N_OWNER_PASSWORD"]
    password = generator.get_current_env_value("N8N_OWNER_PASSWORD")
    assert password
    generator.generate_missing_keys()
    assert generator.get_current_env_value("N8N_OWNER_PASSWORD") == password


def test_compose_passes_the_plain_password_only_to_n8n_init():
    assert "N8N_OWNER_PASSWORD" in _environment("n8n-init")
    assert "N8N_OWNER_PASSWORD" not in _environment("n8n")
    assert "N8N_OWNER_PASSWORD" not in _environment("n8n-worker")
    assert _environment("n8n")["N8N_INSTANCE_OWNER_PASSWORD_HASH_FILE"] == HASH_FILE


def test_hash_script_exits_on_an_empty_password():
    node = shutil.which("node")
    if not node:
        pytest.skip("hashing the owner password requires node")
    env = {key: value for key, value in os.environ.items() if key != "N8N_OWNER_PASSWORD"}
    result = subprocess.run(
        [node, str(SCRIPTS / "hash-owner-password.js")],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 1
    assert "N8N_OWNER_PASSWORD is empty" in result.stderr


def _run_init(tmp_path: Path, managed: str | None) -> tuple[Path, bool]:
    """Run init-n8n.sh on temporary paths with a fake node and package install."""
    volume, scripts, fake_bin = tmp_path / "volume", tmp_path / "scripts", tmp_path / "bin"
    for directory in (volume, scripts, fake_bin):
        directory.mkdir()
    called = tmp_path / "node-called"
    for path, body in (
        (scripts / "install-nodes.sh", "exit 0"),
        (fake_bin / "node", f'printf "%s" "$*" > "{called}"'),
    ):
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
    hash_file = volume / "atlas-owner-password.hash"
    hash_file.write_text("stale-hash", encoding="utf-8")
    source = (SCRIPTS / "init-n8n.sh").read_text(encoding="utf-8")
    script = tmp_path / "init-n8n.sh"
    script.write_text(
        source.replace("/home/node/.n8n", str(volume)).replace("/scripts/", f"{scripts}/"),
        encoding="utf-8",
    )
    env = {"PATH": f"{fake_bin}:{os.defpath}"}
    if managed is not None:
        env["N8N_OWNER_MANAGED"] = managed
    subprocess.run(["/bin/sh", str(script)], env=env, timeout=30, check=True, capture_output=True)
    return hash_file, called.exists()


# n8n accepts "true" in any case and "1", so n8n-init must read them the same way.
@pytest.mark.parametrize("managed", [None, "true", "TRUE", "1"])
def test_init_hashes_the_password_when_atlas_manages_the_owner(tmp_path, managed):
    _hash_file, hashed = _run_init(tmp_path, managed)
    assert hashed


def test_init_stores_no_hash_when_the_owner_is_not_managed(tmp_path):
    # n8n opens the file even when it is not managing the owner, and exits
    # with ENOENT when it is missing, so an empty file must stay.
    hash_file, hashed = _run_init(tmp_path, "false")
    assert not hashed
    assert hash_file.read_text(encoding="utf-8") == ""
