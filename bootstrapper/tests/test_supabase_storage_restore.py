"""Supabase Storage archive: signed manifest and validated restore (#1033).

The restore runs as ``sh restore-storage.sh`` against fixtures signed here with
the same HMAC-SHA256 that ``openssl dgst -mac HMAC`` computes. The module skips
unless the tools the script calls are on PATH.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "services" / "backup" / "init" / "scripts"
RESTORE = SCRIPTS / "restore-storage.sh"
BACKUP_ALL = SCRIPTS / "backup-all.sh"

KEY = "ab" * 32
DEPLOYMENT = "atlas-deployment-test"
TIMESTAMP = "20261214_000000"
BACKUP_ID = "0123456789abcdef0123456789abcdef"

pytestmark = pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("sh", "timeout", "sha256sum", "openssl", "tar", "gzip")),
    reason="needs sh, timeout, sha256sum, openssl, tar and gzip on PATH",
)


def _sign(payload: str) -> str:
    return hmac.new(bytes.fromhex(KEY), payload.encode(), hashlib.sha256).hexdigest()


def _signed(lines: list[str]) -> str:
    payload = "\n".join(lines) + "\n"
    return payload + f"hmac_sha256={_sign(payload)}\n"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree(root: Path) -> dict[str, bytes | None]:
    """Relative path to file bytes (None for a directory)."""
    out: dict[str, bytes | None] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        out[rel] = path.read_bytes() if path.is_file() else None
    return out


def _make_source(base: Path) -> Path:
    src = base / "source"
    (src / "bucket-a").mkdir(parents=True)
    (src / "bucket-b" / "nested").mkdir(parents=True)
    (src / "bucket-a" / "one.txt").write_bytes(b"first object\n")
    (src / "bucket-b" / "nested" / "two.bin").write_bytes(bytes(range(256)))
    return src


def _build_fixture(base: Path, options: dict | None = None) -> Path:
    opts = options or {}
    format_version = opts.get("format_version", "1")
    archive_sha = opts.get("archive_sha")
    corrupt_archive = opts.get("corrupt_archive", False)
    truncate = opts.get("truncate", False)
    manifest_hmac = opts.get("manifest_hmac")
    src = _make_source(base)
    fixture = base / "fixture"
    fixture.mkdir()
    archive = fixture / "supabase-storage.tar.gz"
    subprocess.run(["tar", "czf", str(archive), "-C", str(src), "."], check=True)
    data = archive.read_bytes()
    signed_sha = archive_sha or hashlib.sha256(data).hexdigest()
    if corrupt_archive:
        flipped = bytearray(data)
        flipped[len(flipped) // 2] ^= 0xFF
        archive.write_bytes(bytes(flipped))
    if truncate:
        archive.write_bytes(data[: len(data) // 2])
    manifest = _signed([
        f"format_version={format_version}",
        f"backup_timestamp={TIMESTAMP}",
        f"backup_id={BACKUP_ID}",
        f"deployment_id_hex={DEPLOYMENT.encode().hex()}",
        f"archive_sha256={signed_sha}",
        f"archive_bytes={len(data)}",
    ])
    if manifest_hmac is not None:
        manifest = manifest.rsplit("hmac_sha256=", 1)[0] + f"hmac_sha256={manifest_hmac}\n"
    (fixture / "supabase-storage.manifest").write_text(manifest, encoding="utf-8")
    completion = _signed([
        "completion_format=1",
        f"backup_timestamp={TIMESTAMP}",
        f"backup_id={BACKUP_ID}",
        "manifest_sha256=" + "0" * 64,
        "manifest_bytes=1",
        "dump_bytes=1",
        "tables_bytes=1",
        "objects_bytes=1",
    ])
    (fixture / "postgres.complete").write_text(completion, encoding="utf-8")
    return fixture


def _run(fixture: Path, target: Path, *, maintenance: str | None = "confirmed") -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ["PATH"],
        "BACKUP_TIMESTAMP": TIMESTAMP,
        "BACKUP_MANIFEST_HMAC_KEY": KEY,
        "BACKUP_DEPLOYMENT_ID": DEPLOYMENT,
        "BACKUP_STORAGE_RESTORE_LOCAL_DIR": str(fixture),
        "BACKUP_STORAGE_RESTORE_TARGET": str(target),
    }
    if maintenance is not None:
        env["BACKUP_RESTORE_MAINTENANCE_MODE"] = maintenance
    return subprocess.run(["sh", str(RESTORE)], env=env, capture_output=True, text=True, check=False)


def _empty_target(base: Path) -> Path:
    target = base / "target"
    target.mkdir()
    return target


def test_valid_archive_restores_identical_bytes(tmp_path: Path) -> None:
    fixture = _build_fixture(tmp_path)
    target = _empty_target(tmp_path)
    result = _run(fixture, target)
    assert result.returncode == 0, result.stderr
    expected = _tree(tmp_path / "source")
    actual = _tree(target)
    assert set(actual) == set(expected)
    for rel, data in expected.items():
        if data is not None:
            assert actual[rel] == data, rel


@pytest.mark.parametrize(
    "variant",
    [
        {"corrupt_archive": True},
        {"truncate": True},
        {"format_version": "2"},
    ],
    ids=["corrupt", "truncated", "unknown-format"],
)
def test_bad_archive_exits_nonzero_and_leaves_target_identical(tmp_path: Path, variant: dict) -> None:
    fixture = _build_fixture(tmp_path, variant)
    target = _empty_target(tmp_path)
    before = _tree(target)
    result = _run(fixture, target)
    assert result.returncode != 0
    assert _tree(target) == before
    assert not (target / ".atlas-restore-in-progress").exists()


def test_wrong_hmac_is_rejected_before_any_write(tmp_path: Path) -> None:
    fixture = _build_fixture(tmp_path, {"manifest_hmac": "0" * 64})
    target = _empty_target(tmp_path)
    result = _run(fixture, target)
    assert result.returncode == 65
    assert _tree(target) == {}


def test_mismatched_sha256_is_rejected_before_any_write(tmp_path: Path) -> None:
    fixture = _build_fixture(tmp_path, {"archive_sha": "0" * 64})
    target = _empty_target(tmp_path)
    result = _run(fixture, target)
    assert result.returncode == 65
    assert _tree(target) == {}


def test_interrupted_restore_rerun_yields_exact_tree(tmp_path: Path) -> None:
    fixture = _build_fixture(tmp_path)
    target = _empty_target(tmp_path)
    (target / ".atlas-restore-in-progress").write_text("", encoding="utf-8")
    (target / "partial.txt").write_bytes(b"left by an interrupted run")
    result = _run(fixture, target)
    assert result.returncode == 0, result.stderr
    expected = _tree(tmp_path / "source")
    assert _tree(target) == expected


def test_maintenance_flag_is_required_and_nothing_is_written(tmp_path: Path) -> None:
    fixture = _build_fixture(tmp_path)
    target = _empty_target(tmp_path)
    result = _run(fixture, target, maintenance=None)
    assert result.returncode == 64
    assert _tree(target) == {}
    result = _run(fixture, target, maintenance="yes")
    assert result.returncode == 64
    assert _tree(target) == {}


def test_backup_all_publishes_the_storage_manifest() -> None:
    text = BACKUP_ALL.read_text(encoding="utf-8")
    assert "supabase-storage.manifest.payload" in text
    assert "format_version=1" in text
    assert 'openssl dgst -sha256 -mac HMAC -macopt "hexkey:${BACKUP_MANIFEST_HMAC_KEY}" "$WORK/supabase-storage.manifest.payload"' in text
    assert "hmac_sha256=%s" in text
