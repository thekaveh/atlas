"""The #2336 orjson interim exception: pins and its own deadline.

The four orjson advisories (PYSEC-2026-4403 to -4406) have no fixed release through
3.13.0. The owner approved a 30-day exception on 2026-12-10, reviewed by 2027-01-09.
The shared lock-audit contract lives in test_runtime_lock_audit.py.
"""

from __future__ import annotations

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

    assert spec.interim_advisories == advisories
    assert spec.interim_advisories <= spec.reviewed_advisories
    assert spec.interim_review_by == date(2027, 1, 9)
    assert orjson_pin in (root / lock_path).read_text(encoding="utf-8")


def test_orjson_interim_review_expires_on_its_own_date(tmp_path: Path, monkeypatch) -> None:
    lock = tmp_path / "requirements-locked.txt"
    lock.write_text("orjson==3.11.9\n", encoding="utf-8")

    def time_out(*_args, **_kwargs):
        raise CommandTimedOut

    monkeypatch.setattr(audit_runtime_locks, "run_bounded", time_out)
    spec = audit_runtime_locks.AuditSpec(
        str(lock),
        frozenset({"PYSEC-2026-4403"}),
        review_by=date(2027, 2, 9),
        interim_advisories=frozenset({"PYSEC-2026-4403"}),
        interim_review_by=date(2027, 1, 9),
    )
    failures = audit_runtime_locks.audit_spec(
        spec, root=Path("/"), today=date(2027, 1, 9)
    )

    assert f"{lock}: advisory exception review expired on 2027-01-09" in failures
    assert not any("2027-02-09" in failure for failure in failures)
