"""BACKEND_PACKS selects the full or the core Backend build (#1041)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts import audit_runtime_locks, check_runtime_locks, container_security

ROOT = Path(__file__).resolve().parents[2]
APP = "services/backend/app/app"
CORE_LOCK = f"{APP}/requirements-core-locked.txt"
FULL_LOCK = f"{APP}/requirements-locked.txt"


def _runs() -> list[str]:
    lines = (ROOT / "services/backend/app/Dockerfile").read_text(encoding="utf-8").splitlines()
    return [
        line
        for line in container_security._dockerfile_logical_lines(lines)
        if line.startswith("RUN ")
    ]


def test_the_core_lock_is_checked_for_drift() -> None:
    assert (
        check_runtime_locks.RuntimeLock(f"{APP}/requirements-core.txt", CORE_LOCK, "3.12")
        in check_runtime_locks.RUNTIME_LOCKS
    )


def test_the_core_lock_is_audited_through_the_full_lock() -> None:
    assert audit_runtime_locks.SUBSET_LOCKS == {CORE_LOCK: FULL_LOCK}
    assert FULL_LOCK in {spec.lock for spec in audit_runtime_locks.AUDIT_SPECS}
    assert audit_runtime_locks.subset_lock_failures(CORE_LOCK, FULL_LOCK) == []


def test_a_core_pin_outside_the_audited_lock_fails_the_audit(tmp_path: Path) -> None:
    (tmp_path / "full.txt").write_text("a==1\nb==2\n", encoding="utf-8")
    (tmp_path / "core.txt").write_text("a==1\nb==3\nc==1\n", encoding="utf-8")

    assert audit_runtime_locks.subset_lock_failures("core.txt", "full.txt", root=tmp_path) == [
        "core.txt: pins that full.txt does not hold, so no audit covers them: b==3, c==1"
    ]


def test_the_install_step_accepts_only_full_and_core() -> None:
    install = next(run for run in _runs() if "-r requirements.txt" in run)

    assert "cp requirements-core.txt requirements.txt" in install
    assert "cp requirements-core-locked.txt requirements-locked.txt" in install
    assert "BACKEND_PACKS must be full or core" in install
    assert install.index("requirements-core.txt") < install.index("-r requirements.txt")


@pytest.mark.parametrize(("packs", "flag"), [("full", "--require"), ("core", "--forbid")])
def test_the_build_checks_the_packs_it_installed(tmp_path: Path, packs: str, flag: str) -> None:
    smoke = next(run for run in _runs() if "pack_smoke" in run).removeprefix("RUN ")
    python = tmp_path / "python"
    python.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    python.chmod(0o755)

    result = subprocess.run(
        ["sh", "-c", smoke],
        env={"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "BACKEND_PACKS": packs},
        capture_output=True, text=True, timeout=30, check=True,
    )

    assert result.stdout == f"-m pack_smoke {flag} ray,eval,ml\n"


@pytest.mark.parametrize(
    ("service", "container"), [("backend", "backend"), ("celery", "celery-worker")]
)
def test_both_backend_images_take_the_variant_from_the_env_file(service: str, container: str) -> None:
    compose = yaml.safe_load((ROOT / f"services/{service}/compose.yml").read_text(encoding="utf-8"))

    assert compose["services"][container]["build"]["args"]["BACKEND_PACKS"] == "${BACKEND_PACKS:-full}"


def test_full_is_the_default_variant() -> None:
    assert "\nBACKEND_PACKS=full\n" in (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "\nARG BACKEND_PACKS=full\n" in (
        ROOT / "services/backend/app/Dockerfile"
    ).read_text(encoding="utf-8")
