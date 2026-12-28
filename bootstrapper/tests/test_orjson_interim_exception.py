"""Interim exceptions with their own deadlines: orjson (#2336), Pillow, pypdf.

The four orjson advisories (PYSEC-2026-4403 to -4406) have no fixed release through
3.13.0. The owner approved a 30-day exception on 2026-12-10, reviewed by 2027-01-09.
Pillow CVE-2026-137940 has no fixed release through 13.0.0. The owner approved a
time-boxed exception on 2026-12-23, which expires on 2027-01-22. On the same day the
owner approved pypdf CVE-2026-150312 (Backend, to 2027-01-22); a dependency cap blocks
each fix. The JupyterHub transformers exception for CVE-2026-145808 (to 2027-02-12) is
retired (#2431): transformers 5.27.1 and pyarrow 24.0.0 take the fix.
The shared lock-audit contract lives in test_runtime_lock_audit.py.
"""

from __future__ import annotations

import subprocess
from datetime import date
from pathlib import Path

import pytest

from scripts import audit_runtime_locks
from scripts.bounded_subprocess import CommandTimedOut
from tests.test_runtime_lock_audit import _runtime_audit_spec


@pytest.mark.parametrize(
    ("lock_path", "orjson_pin", "advisories"),
    (
        (
            "services/backend/app/app/requirements-locked.txt",
            "orjson==3.11.9",
            {"PYSEC-2026-4403", "PYSEC-2026-4405", "PYSEC-2026-4406"},
        ),
        (
            "services/backend/app/app/requirements-test-locked.txt",
            "orjson==3.11.9",
            {"PYSEC-2026-4403", "PYSEC-2026-4405", "PYSEC-2026-4406"},
        ),
        (
            "services/jupyterhub/build/requirements-locked.txt",
            "orjson==3.12.0",
            {"PYSEC-2026-4403", "PYSEC-2026-4404", "PYSEC-2026-4405", "PYSEC-2026-4406"},
        ),
        (
            "services/local-deep-researcher/build/config/runtime-requirements.lock",
            "orjson==3.11.7",
            {"PYSEC-2026-4403", "PYSEC-2026-4405", "PYSEC-2026-4406"},
        ),
    ),
)
def test_orjson_interim_exception_names_exact_version_and_its_own_deadline(
    lock_path: str, orjson_pin: str, advisories: set[str]
) -> None:
    # #2336: the four orjson advisories have no fixed release through 3.13.0. Each
    # lock lists only the IDs it reports, on the interim 2027-01-09 deadline.
    root = Path(audit_runtime_locks.__file__).parents[1]
    spec = _runtime_audit_spec(lock_path)

    assert (frozenset(advisories), date(2027, 1, 9)) in spec.interim_reviews
    assert spec.interim_advisories <= spec.reviewed_advisories
    assert orjson_pin in (root / lock_path).read_text(encoding="utf-8")


def test_orjson_interim_review_expires_on_its_own_date(tmp_path: Path, monkeypatch) -> None:
    lock = tmp_path / "requirements-locked.txt"
    lock.write_text("orjson==3.11.9\n", encoding="utf-8")

    def time_out(*_args, **_kwargs):
        raise CommandTimedOut

    monkeypatch.setattr(audit_runtime_locks, "run_bounded", time_out)
    spec = audit_runtime_locks.AuditSpec(
        str(lock),
        frozenset({"PYSEC-2026-4403", "CVE-2026-137940"}),
        review_by=date(2027, 2, 9),
        interim_reviews=(
            (frozenset({"PYSEC-2026-4403"}), date(2027, 1, 9)),
            (frozenset({"CVE-2026-137940"}), date(2027, 1, 22)),
        ),
    )
    failures = audit_runtime_locks.audit_spec(
        spec, root=Path("/"), today=date(2027, 1, 9)
    )

    assert f"{lock}: advisory exception review expired on 2027-01-09" in failures
    assert not any("2027-02-09" in failure for failure in failures)
    # The Pillow group is still inside its own, later deadline on that date.
    assert not any("2027-01-22" in failure for failure in failures)
    later = audit_runtime_locks.audit_spec(
        spec, root=Path("/"), today=date(2027, 1, 22)
    )
    assert f"{lock}: advisory exception review expired on 2027-01-22" in later


_PILLOW = frozenset({"CVE-2026-137940"})
_PILLOW_EXPIRY = date(2027, 1, 22)


def _deadline_of(spec: audit_runtime_locks.AuditSpec, advisory: str) -> date | None:
    """Return the deadline that applies to one reviewed advisory."""
    for advisories, review_by in spec.interim_reviews:
        if advisory in advisories:
            return review_by
    return spec.review_by


def test_every_audited_lock_with_pillow_carries_the_time_boxed_exception() -> None:
    root = Path(audit_runtime_locks.__file__).parents[1]
    carrying = set()
    for spec in audit_runtime_locks.AUDIT_SPECS:
        has_pillow = "\npillow==13.0.0\n" in f"\n{(root / spec.lock).read_text(encoding='utf-8')}"
        assert has_pillow == (_PILLOW <= spec.reviewed_advisories), spec.lock
        if has_pillow:
            carrying.add(spec.lock)
            assert _deadline_of(spec, "CVE-2026-137940") == _PILLOW_EXPIRY, spec.lock
    assert "services/backend/app/app/requirements-locked.txt" in carrying
    assert audit_runtime_locks.UV_PROJECT_EXCEPTIONS == {
        project: (_PILLOW, _PILLOW_EXPIRY) for project in audit_runtime_locks.UV_PROJECTS
    }


@pytest.mark.parametrize(
    ("advisory", "expiry", "locks", "pins"),
    (
        (
            "CVE-2026-150312",
            date(2027, 1, 22),
            {
                "services/backend/app/app/requirements-locked.txt",
                "services/backend/app/app/requirements-test-locked.txt",
            },
            ("pypdf==6.21.4", "neo4j-graphrag==1.18.0", "langchain-neo4j==0.11.0"),
        ),
    ),
)
def test_capped_fixes_are_excepted_only_where_the_cap_applies(
    advisory: str, expiry: date, locks: set[str], pins: tuple[str, ...]
) -> None:
    # Each pin is the vulnerable package or a link in the chain that holds it back.
    root = Path(audit_runtime_locks.__file__).parents[1]
    specs = [s for s in audit_runtime_locks.AUDIT_SPECS if advisory in s.reviewed_advisories]

    assert {spec.lock for spec in specs} == locks
    for spec in specs:
        assert _deadline_of(spec, advisory) == expiry
        locked = (root / spec.lock).read_text(encoding="utf-8").splitlines()
        assert set(pins) <= set(locked), spec.lock


def test_transformers_cve_2026_145808_is_fixed_not_excepted() -> None:
    # #2431: transformers 5.27.1 and pyarrow 24.0.0 replace the JupyterHub exception.
    root = Path(audit_runtime_locks.__file__).parents[1]
    assert not [
        spec.lock for spec in audit_runtime_locks.AUDIT_SPECS
        if "CVE-2026-145808" in spec.reviewed_advisories
        or "CVE-2026-145808" in spec.interim_advisories
    ]
    locked = (root / "services/jupyterhub/build/requirements-locked.txt").read_text(
        encoding="utf-8"
    ).splitlines()
    assert "transformers==5.27.1" in locked
    assert "pyarrow==24.0.0" in locked


def test_no_atlas_code_imports_the_pypdf_chain() -> None:
    root = Path(audit_runtime_locks.__file__).parents[1]
    imports = subprocess.run(
        ["git", "grep", "-lE", r"(from|import) +(pypdf|langchain_neo4j|neo4j_graphrag)\b",
         "--", "*.py", "*.ipynb"],
        cwd=root, capture_output=True, text=True, check=False,
    )
    assert (imports.returncode, imports.stdout) == (1, "")


def test_no_atlas_code_calls_pillow_imagemath() -> None:
    # The exception's reason: only ImageMath evaluating untrusted input is affected.
    root = Path(audit_runtime_locks.__file__).parents[1]
    tracked = subprocess.run(
        ["git", "grep", "-l", "ImageMath", "--", "*.py", "*.ipynb"],
        cwd=root, capture_output=True, text=True, check=True,
    )
    assert set(tracked.stdout.split()) == {
        "bootstrapper/tests/test_orjson_interim_exception.py",
        "scripts/audit_runtime_locks.py",
    }
