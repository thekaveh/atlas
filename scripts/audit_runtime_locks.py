"""Fail CI on unreviewed advisories in every repository runtime graph."""

from __future__ import annotations

import json
import re
import time
import tempfile
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from scripts.bounded_subprocess import (
    CommandLaunchError,
    CommandOutputTooLarge,
    CommandTimedOut,
    DEFAULT_TIMEOUT_SECONDS,
    redacted_failure,
    run_bounded,
)


ROOT = Path(__file__).resolve().parents[1]
_LOCAL_VERSION_RE = re.compile(r"^[A-Za-z0-9_.-]+==[^\s]+\+[^\s]+$")
COMMAND_TIMEOUT_SECONDS = DEFAULT_TIMEOUT_SECONDS
# `npm audit` contacts the registry for the whole dependency graph and takes
# just over four minutes for services/asset-worker/app, so the shared 300s
# default sits right on the edge and tips over on slower CI runners.
NPM_AUDIT_TIMEOUT_SECONDS = 900
_PIP_AUDIT_ATTEMPTS = 3
_NPM_AUDIT_ATTEMPTS = 3


@dataclass(frozen=True)
class AuditSpec:
    lock: str
    reviewed_advisories: frozenset[str] = frozenset()
    reviewed_local_versions: frozenset[str] = frozenset()
    display_name: str | None = None
    review_by: date | None = None
    marker_environments: tuple[dict[str, str], ...] = ()
    # Advisory groups reviewed on their own deadlines (#2336). Their IDs are also in
    # reviewed_advisories; review_by covers the rest.
    interim_reviews: tuple[tuple[frozenset[str], date], ...] = ()

    @property
    def interim_advisories(self) -> frozenset[str]:
        return frozenset().union(*(advisories for advisories, _ in self.interim_reviews))


_SYS_PLATFORM = {"Linux": "linux", "Darwin": "darwin", "Windows": "win32"}


def _cpython_marker_environment(
    system: str, machine: str, python_full: str
) -> dict[str, str]:
    """Return the PEP 508 marker environment of one CPython target."""
    return {
        "implementation_name": "cpython", "implementation_version": python_full,
        "os_name": "nt" if system == "Windows" else "posix", "platform_machine": machine,
        "platform_release": "", "platform_system": system, "platform_version": "",
        "python_full_version": python_full, "platform_python_implementation": "CPython",
        "python_version": ".".join(python_full.split(".")[:2]),
        "sys_platform": _SYS_PLATFORM.get(system, system.lower()),
    }


# Project the shipped LDR container, independently of pip-audit's interpreter.
_LDR_LINUX311_MARKER_ENVIRONMENTS = tuple(
    _cpython_marker_environment("Linux", machine, "3.11.15")
    for machine in ("x86_64", "aarch64")
)

# Plain locks carry no declared target, so a marker-gated pin (for example
# colorama under sys_platform == 'win32') would be dropped by pip-audit on the
# CI runner. Projecting over every platform Atlas ships keeps those pins audited.
_ALL_TARGET_MARKER_ENVIRONMENTS = tuple(
    _cpython_marker_environment(system, machine, "3.11.15")
    for system, machine in (
        ("Linux", "x86_64"), ("Linux", "aarch64"),
        ("Darwin", "arm64"), ("Windows", "AMD64"),
    )
)


# CVE-2026-126195 (ray 2.56.0, fixed in 2.57.0): ray.data.read_numpy() unpickles
# object-dtype .npy files. The Backend reaches Ray only through the Jobs REST API
# and never calls ray.data; JupyterHub notebooks are operator-run code. The client
# must match the rayproject/ray:2.56.0 cluster image, so the fix is the joint bump
# in #2334. The owner approved this time-boxed exception on 2026-12-09.
# PYSEC-2026-2447 (diskcache) has no fixed release: diskcache 5.6.3 is the newest
# published version, so nothing can be upgraded to. The mitigations recorded beside
# the ragas pin in requirements.txt cover it. PYSEC-2026-3046 (ragas) is fixed in
# ragas 0.4.4 and needs no exception.
# orjson PYSEC-2026-4403, -4404, -4405 and -4406 (#2336): no fixed release through
# 3.13.0, the latest. Owner-approved 30-day interim exception on 2026-12-10, with its
# own review date. Each lock lists only the IDs it reports; the orjson pin is
# recorded in the lock and asserted in test_runtime_lock_audit.py.
_ORJSON_INTERIM = frozenset({"PYSEC-2026-4403", "PYSEC-2026-4405", "PYSEC-2026-4406"})
_ORJSON_INTERIM_JUPYTERHUB = _ORJSON_INTERIM | {"PYSEC-2026-4404"}
_ORJSON_INTERIM_REVIEW_BY = date(2027, 1, 9)
# Pillow CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9): an ImageMath integer division or
# modulo of INT32_MIN by -1 raises a hardware exception and crashes the process. No
# fixed release exists; 13.0.0 is the newest. It is reachable only when ImageMath
# evaluates an untrusted mode-I image, and no Atlas code calls PIL.ImageMath
# (checked 2026-12-23); JupyterHub notebooks are operator-run code. The owner
# approved this time-boxed exception on 2026-12-23. It expires on 2027-01-22. Every
# audited lock that carries pillow lists it; the two uv projects do so in
# UV_PROJECT_EXCEPTIONS.
_PILLOW_INTERIM = frozenset({"CVE-2026-137940"})
_PILLOW_INTERIM_REVIEW_BY = date(2027, 1, 22)
# pypdf CVE-2026-150312 (GHSA-vxwm-8m4v-3m2w, fixed in 7.2.0): a crafted PDF can
# exhaust memory. neo4j-graphrag 1.24.0, the latest release, comes in through
# langchain-neo4j and requires pypdf<7.0.0. No Atlas file imports pypdf,
# langchain-neo4j or neo4j-graphrag. The owner approved this time-boxed exception for
# the two Backend locks on 2026-12-23. It expires on 2027-01-22, or ends earlier when
# a neo4j-graphrag release accepts pypdf 7.
_PYPDF_INTERIM = frozenset({"CVE-2026-150312"})
_PYPDF_INTERIM_REVIEW_BY = date(2027, 1, 22)
# transformers CVE-2026-145808 (GHSA-p9cj-vqc4-6qf6, fixed in 5.25.0): the
# `transformers serve` command lets a client load a model other than the pinned one.
# 5.25.0 needs huggingface-hub 2.4 or later. The datasets releases that accept it need
# pyarrow>=24, and Atlas pins pyarrow==23.0.1 for the lakehouse notebooks. Atlas never
# runs `transformers serve`, but a notebook user could start it by hand. The owner
# approved this time-boxed exception for the JupyterHub lock on 2026-12-23. It expires
# on 2027-02-12, or ends earlier with the pyarrow 24 move. Every other lock takes the
# 5.25.0 fix.
_TRANSFORMERS_INTERIM = frozenset({"CVE-2026-145808"})
_TRANSFORMERS_INTERIM_REVIEW_BY = date(2027, 2, 12)
AUDIT_SPECS = (
    AuditSpec(
        "services/backend/app/app/requirements-locked.txt",
        frozenset({"PYSEC-2026-2447", "CVE-2026-126195"})
        | _ORJSON_INTERIM
        | _PILLOW_INTERIM
        | _PYPDF_INTERIM,
        review_by=date(2027, 2, 9),
        interim_reviews=(
            (_ORJSON_INTERIM, _ORJSON_INTERIM_REVIEW_BY),
            (_PILLOW_INTERIM, _PILLOW_INTERIM_REVIEW_BY),
            (_PYPDF_INTERIM, _PYPDF_INTERIM_REVIEW_BY),
        ),
    ),
    AuditSpec("services/airflow/build/requirements-locked.txt"),
    AuditSpec(
        "services/mlflow/build/requirements-locked.txt",
        _PILLOW_INTERIM,
        review_by=_PILLOW_INTERIM_REVIEW_BY,
    ),
    AuditSpec(
        "services/jupyterhub/build/requirements-locked.txt",
        # PYSEC-2026-3552 (cryptography) and PYSEC-2026-3865 (mlflow) were
        # removed here once MLflow 3.16.0 widened its cryptography cap from <50
        # to <51: cryptography moves to 50.0.1, taking the PKCS#7 fix, and
        # mlflow 3.16.0 falls outside the AI Gateway advisory's affected range.
        # Both are now real fixes rather than unreachability arguments.
        # diskcache==5.6.3: PYSEC-2026-2447 has no fixed release; notebook 14
        # passes no cache backend, so Ragas never creates or reads a disk cache.
        # NLTK 3.10.4 routes the six model-artifact APIs through pathsec;
        # PYSEC-2026-3740 is fixed rather than retained as an exception.
        # Renewed by the owner on 2026-11-12 for 90 days; re-review by 2027-02-09.
        frozenset(
            {
                "PYSEC-2026-2447",
                "CVE-2026-126195",
            }
        )
        | _ORJSON_INTERIM_JUPYTERHUB
        | _PILLOW_INTERIM
        | _TRANSFORMERS_INTERIM,
        review_by=date(2027, 2, 9),
        interim_reviews=(
            (_ORJSON_INTERIM_JUPYTERHUB, _ORJSON_INTERIM_REVIEW_BY),
            (_PILLOW_INTERIM, _PILLOW_INTERIM_REVIEW_BY),
            (_TRANSFORMERS_INTERIM, _TRANSFORMERS_INTERIM_REVIEW_BY),
        ),
    ),
    AuditSpec(
        "services/parakeet/provider/gpu/requirements-locked.txt",
        # nemo-toolkit==3.0.0 still caps Lightning at <=2.4.0 and Hydra at
        # <=1.3.2; the lock resolves lightning==2.4.0 (PYSEC-2026-3624,
        # PYSEC-2026-3972) and hydra-core==1.3.2 (PYSEC-2026-3850, formerly
        # CVE-2026-68508), below their fixes. Re-verified 2026-09-10: hydra
        # 1.3.4 and lightning fixes are published but remain out of reach
        # behind those caps. pytorch-lightning is NOT capped by NeMo, so
        # PYSEC-2026-3967 was fixed by flooring it at 2.6.6 rather than
        # excepted. NeMo leaves
        # Transformers unconstrained. Atlas calls
        # only ASRModel.from_pretrained at transcribe.py:38 for the
        # operator-configured PARAKEET_MODEL. NeMo restore routes Hydra through
        # safe_instantiate's recursive target allowlist and bypasses Lightning
        # load_from_checkpoint; request payloads cannot choose or upload a model.
        # PYSEC-2026-4217 (fsspec 2024.12.0, fixed in 2026.6.0) and
        # PYSEC-2026-4221 (hydra-core 1.3.2, fixed in 1.3.6) sit behind the same
        # caps: Lightning 2.4.0 requires fsspec[http]<2026.0, and NeMo admits only
        # hydra-core>1.3,<=1.3.2. Their reachability is NOT proven; the owner
        # approved a time-boxed exception on 2026-10-29 instead of a red gate.
        # Renewed by the owner on 2026-11-12 for 90 days; re-review by 2027-02-09.
        frozenset(
            {
                "PYSEC-2026-3624",
                "PYSEC-2026-3850",
                "PYSEC-2026-3972",
                "PYSEC-2026-4217",
                "PYSEC-2026-4221",
            }
        )
        | _PILLOW_INTERIM,
        review_by=date(2027, 2, 9),
        interim_reviews=((_PILLOW_INTERIM, _PILLOW_INTERIM_REVIEW_BY),),
    ),
    AuditSpec("services/parakeet/provider/mlx/requirements-locked.txt"),
    AuditSpec(
        "bootstrapper/requirements-locked.txt",
        _PILLOW_INTERIM,
        review_by=_PILLOW_INTERIM_REVIEW_BY,
    ),
    AuditSpec("services/asset-baker/app/requirements-locked.txt"),
    AuditSpec("services/asset-baker/app/requirements-blender-locked.txt"),
    AuditSpec("services/asset-worker/app/requirements-locked.txt"),
    AuditSpec(
        "services/docling/provider/gpu/requirements-locked.txt",
        _PILLOW_INTERIM,
        review_by=_PILLOW_INTERIM_REVIEW_BY,
    ),
    AuditSpec("services/docling/provider/adapter/requirements-locked.txt"),
    AuditSpec("services/speech-gate/requirements-locked.txt"),
    AuditSpec("services/mcp-servers/runtime/requirements-locked.txt"),
    AuditSpec(
        "services/backend/app/app/requirements-test-locked.txt",
        frozenset({"PYSEC-2026-2447", "CVE-2026-126195"})
        | _ORJSON_INTERIM
        | _PILLOW_INTERIM
        | _PYPDF_INTERIM,
        review_by=date(2027, 2, 9),
        interim_reviews=(
            (_ORJSON_INTERIM, _ORJSON_INTERIM_REVIEW_BY),
            (_PILLOW_INTERIM, _PILLOW_INTERIM_REVIEW_BY),
            (_PYPDF_INTERIM, _PYPDF_INTERIM_REVIEW_BY),
        ),
    ),
    AuditSpec("services/mcp-servers/runtime/requirements-test-locked.txt"),
    AuditSpec("services/asset-worker/app/requirements-test-locked.txt"),
    AuditSpec(
        "services/local-deep-researcher/build/config/runtime-requirements.lock",
        _ORJSON_INTERIM,
        marker_environments=_LDR_LINUX311_MARKER_ENVIRONMENTS,
        interim_reviews=((_ORJSON_INTERIM, _ORJSON_INTERIM_REVIEW_BY),),
    ),
    AuditSpec("services/requirements-init-locked.txt"),
    AuditSpec("services/comfyui/custom-node-locks/instantid.txt"),
    AuditSpec("services/comfyui/custom-node-locks/gguf.txt"),
    AuditSpec("services/comfyui/custom-node-locks/certifi-overlay.txt"),
    AuditSpec(
        "services/comfyui/build/requirements-venv311-locked.txt",
        _PILLOW_INTERIM,
        reviewed_local_versions=frozenset(
            {"torch==2.14.0+cpu", "torchvision==0.29.0+cpu"}
        ),
        review_by=_PILLOW_INTERIM_REVIEW_BY,
    ),
    # Residual AI-Dock venvs in the ComfyUI image (#2108). Owner-approved 2026-11-25
    # as recommended. The fixes need Python 3.11+ (tornado 6.6+, soupsieve 4.x) or a
    # service-portal template port (starlette 1.x returns HTTP 500 on the portal).
    # Atlas publishes none of these ports, so exposure is in-container only.
    AuditSpec(
        "services/comfyui/build/requirements-api-locked.txt",
        frozenset({"CVE-2026-115927", "CVE-2026-116577", "CVE-2026-116578", "CVE-2026-126347"}),
        review_by=date(2027, 2, 9),
    ),
    AuditSpec(
        "services/comfyui/build/requirements-jupyter-locked.txt",
        frozenset(
            {
                "CVE-2026-115927",
                "CVE-2026-116577",
                "CVE-2026-116578",
                "CVE-2026-126190",
                "CVE-2026-126191",
                "CVE-2026-126193",
                "CVE-2026-126347",
            }
        ),
        review_by=date(2027, 2, 9),
    ),
    AuditSpec(
        "services/comfyui/build/requirements-python_310-locked.txt",
        frozenset({"CVE-2026-115927", "CVE-2026-116577", "CVE-2026-116578", "CVE-2026-126347"}),
        review_by=date(2027, 2, 9),
    ),
    AuditSpec(
        "services/comfyui/build/requirements-serviceportal-locked.txt",
        frozenset({"PYSEC-2026-161", "PYSEC-2026-2280", "PYSEC-2026-2281", "PYSEC-2026-248", "PYSEC-2026-249"}),
        review_by=date(2027, 2, 9),
    ),
)

# Locks whose every pin also stands in an audited lock. The audit of that lock covers
# them, with the same reviewed exceptions, so they need no AuditSpec of their own. A pin
# that the audited lock does not hold fails the audit (#1041).
SUBSET_LOCKS = {
    "services/backend/app/app/requirements-core-locked.txt": (
        "services/backend/app/app/requirements-locked.txt"
    ),
}

UV_PROJECTS = (
    "bootstrapper",
    "services/docling/provider/localhost",
)

# uv exports are universal, but pip-audit drops every row whose marker is false
# on the CI runner. A project listed here is projected onto each named target
# and audited once per target, so a platform-only branch such as the Docling
# localhost provider's macOS SciPy is audited too. Each target applies the
# project's reviewed exceptions on its own, so an exception that matches no live
# finding on one target fails there as stale. A platform-only advisory therefore
# needs target-scoped exceptions before it can be reviewed here.
_DOCLING_LOCALHOST_PLATFORMS = (("Linux", "x86_64"), ("Linux", "aarch64"), ("Darwin", "arm64"))
_DOCLING_LOCALHOST_MARKER_ENVIRONMENTS = {
    f"{system.lower()}-{machine}": _cpython_marker_environment(system, machine, "3.11.15")
    for system, machine in _DOCLING_LOCALHOST_PLATFORMS
}
# The provider requires Python 3.11.5 (#2156 follow-up). Its lock has no 3.11.0-3.11.4
# fork, so the py3.11.4 targets and their soupsieve exception are gone.
UV_PROJECT_MARKER_ENVIRONMENTS: dict[str, dict[str, dict[str, str]]] = {
    "services/docling/provider/localhost": _DOCLING_LOCALHOST_MARKER_ENVIRONMENTS,
}

# Reviewed advisory exceptions for uv-managed projects, keyed by project path.
# Same contract as AuditSpec: every entry needs a rationale and a review
# deadline inside the 90-day horizon, and an entry that stops matching a live
# finding fails as a stale allowlist entry.
UV_PROJECT_EXCEPTIONS: dict[str, tuple[frozenset[str], date]] = {
    # The Docling localhost provider's transformers and accelerate entries
    # (PYSEC-2026-3929, PYSEC-2026-3804) were retired on 2026-10-01: its
    # pyproject now floors transformers>=5.25.0 and accelerate>=1.15.0, which
    # also clears CVE-2026-80047. Project-wide exceptions only; see
    # UV_TARGET_EXCEPTIONS for entries scoped to one marker target.
    #
    # Pillow CVE-2026-137940: see _PILLOW_INTERIM above.
    "bootstrapper": (_PILLOW_INTERIM, _PILLOW_INTERIM_REVIEW_BY),
    "services/docling/provider/localhost": (_PILLOW_INTERIM, _PILLOW_INTERIM_REVIEW_BY),
}

# Reviewed exceptions scoped to one marker target of a uv project, keyed by
# project path and then target label. An entry applies only to its own target,
# so a fork that exists on some targets does not make the others stale.
UV_TARGET_EXCEPTIONS: dict[str, dict[str, tuple[frozenset[str], date]]] = {
    # The Python 3.11.0-3.11.4 soupsieve fork and its owner exception (2026-11-14,
    # CVE-2026-126190/126191/126193) are retired: the provider now requires Python
    # 3.11.5, so soupsieve 4.1.3 resolves on every target.
    "services/docling/provider/localhost": {},
}

NPM_PROJECTS = (
    "services/asset-worker/app",
    "services/n8n/init/config",
)

# Reviewed npm advisory exceptions, keyed by project path, with the same
# contract as the pip ones: a review deadline inside the 90-day horizon, and an
# entry that stops matching a live finding fails as stale. npm audit reports
# each advisory as a GitHub advisory URL, so entries are GHSA ids.
NPM_PROJECT_EXCEPTIONS: dict[str, tuple[frozenset[str], date]] = {}

# Every runtime dependency manifest must be represented here, either directly
# or by the exact compiled lock that constrains its installation. The inventory
# test makes adding an unaudited dependency graph a CI failure.
AUDITED_RUNTIME_MANIFESTS = frozenset(
    {
        "bootstrapper/pyproject.toml",
        "bootstrapper/requirements-locked.txt",
        "bootstrapper/uv.lock",
        "services/airflow/build/requirements.txt",
        "services/airflow/build/requirements-locked.txt",
        "services/asset-baker/app/requirements.txt",
        "services/asset-baker/app/requirements-locked.txt",
        "services/asset-baker/app/requirements-blender.txt",
        "services/asset-baker/app/requirements-blender-locked.txt",
        "services/asset-worker/app/requirements-test.txt",
        "services/asset-worker/app/requirements-test-locked.txt",
        "services/asset-worker/app/package-lock.json",
        "services/asset-worker/app/package.json",
        "services/asset-worker/app/requirements.txt",
        "services/asset-worker/app/requirements-locked.txt",
        "services/backend/app/app/requirements.txt",
        "services/backend/app/app/requirements-core.txt",
        "services/backend/app/app/requirements-core-locked.txt",
        "services/backend/app/app/requirements-dev.txt",
        "services/backend/app/app/requirements-locked.txt",
        "services/backend/app/app/requirements-test.txt",
        "services/backend/app/app/requirements-test-locked.txt",
        "services/docling/provider/gpu/requirements.txt",
        "services/docling/provider/gpu/requirements-locked.txt",
        "services/docling/provider/adapter/requirements.txt",
        "services/docling/provider/adapter/requirements-locked.txt",
        "services/docling/provider/localhost/pyproject.toml",
        "services/docling/provider/localhost/uv.lock",
        "services/jupyterhub/build/requirements.txt",
        "services/jupyterhub/build/requirements-locked.txt",
        "services/mlflow/build/requirements.txt",
        "services/mlflow/build/requirements-locked.txt",
        "services/speech-gate/requirements.txt",
        "services/speech-gate/requirements-locked.txt",
        "services/local-deep-researcher/build/config/runtime-requirements.lock",
        "services/local-deep-researcher/locks/runtime-pyproject.toml",
        "services/local-deep-researcher/locks/runtime.uv.lock",
        "services/mcp-servers/runtime/requirements.txt",
        "services/mcp-servers/runtime/requirements-locked.txt",
        "services/mcp-servers/runtime/requirements-test.txt",
        "services/mcp-servers/runtime/requirements-test-locked.txt",
        "services/requirements-init-locked.txt",
        "services/comfyui/custom-node-locks/instantid.in",
        "services/comfyui/custom-node-locks/instantid.txt",
        "services/comfyui/custom-node-locks/gguf.in",
        "services/comfyui/custom-node-locks/gguf.txt",
        "services/comfyui/build/requirements-venv311-locked.txt",
        "services/comfyui/build/requirements-api-locked.txt",
        "services/comfyui/build/requirements-jupyter-locked.txt",
        "services/comfyui/build/requirements-python_310-locked.txt",
        "services/comfyui/build/requirements-serviceportal-locked.txt",
        "services/n8n/init/config/package-lock.json",
        "services/n8n/init/config/package.json",
        "services/parakeet/provider/gpu/requirements.txt",
        "services/parakeet/provider/gpu/requirements-locked.txt",
        "services/parakeet/provider/mlx/requirements.txt",
        "services/parakeet/provider/mlx/requirements-locked.txt",
    }
)


def discover_runtime_manifests(root: Path = ROOT) -> frozenset[str]:
    found: set[str] = set()
    for base in (root / "bootstrapper", root / "services"):
        for path in base.rglob("*"):
            relative = path.relative_to(root)
            if (
                not path.is_file()
                or any(part.startswith(".") for part in relative.parts)
                or "site-packages" in relative.parts
            ):
                continue
            if (
                path.name in {"pyproject.toml", "uv.lock", "package.json", "package-lock.json"}
                or (path.name.startswith("requirements") and path.suffix == ".txt")
            ):
                found.add(relative.as_posix())
    nonstandard = {
        "services/local-deep-researcher/build/config/runtime-requirements.lock",
        "services/local-deep-researcher/locks/runtime-pyproject.toml",
        "services/local-deep-researcher/locks/runtime.uv.lock",
        "services/comfyui/custom-node-locks/instantid.in",
        "services/comfyui/custom-node-locks/instantid.txt",
        "services/comfyui/custom-node-locks/gguf.in",
        "services/comfyui/custom-node-locks/gguf.txt",
    }
    found.update(path for path in nonstandard if (root / path).is_file())
    return frozenset(found)


def _public_requirements(lock: Path) -> tuple[str, frozenset[str]]:
    """Omit local-version wheels that public vulnerability APIs cannot query."""
    public: list[str] = []
    local_versions: set[str] = set()
    for line in lock.read_text(encoding="utf-8").splitlines(keepends=True):
        requirement = line.strip()
        if _LOCAL_VERSION_RE.fullmatch(requirement):
            local_versions.add(requirement)
        else:
            public.append(line)
    return "".join(public), frozenset(local_versions)


def _review_deadline_failures(
    display_name: str,
    reviewed: frozenset[str],
    review_by: date | None,
    today: date | None = None,
) -> list[str]:
    if not reviewed:
        return []
    review_date = today or date.today()
    if review_by is None:
        return [f"{display_name}: advisory exceptions lack a review deadline"]
    if review_by <= review_date:
        return [
            f"{display_name}: advisory exception review expired on "
            f"{review_by.isoformat()}"
        ]
    if (review_by - review_date).days > 90:
        return [f"{display_name}: advisory exception review horizon exceeds 90 days"]
    return []


def _requirement_blocks(text: str):
    """Read complete exported requirement/hash blocks without changing the lock."""
    parts: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        continued = line.endswith("\\")
        parts.append(line[:-1].rstrip() if continued else line)
        if not continued:
            yield " ".join(parts)
            parts = []
    if parts:
        raise ValueError("unterminated requirement block")


def _pinned_requirement(block: str) -> tuple[Requirement, str]:
    parts = re.split(r"\s+--hash=", block)
    if any(not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", item) for item in parts[1:]):
        raise ValueError("invalid requirement hash")
    requirement = Requirement(parts[0])
    bounds = list(requirement.specifier)
    if requirement.url or len(bounds) != 1 or bounds[0].operator != "==":
        raise ValueError("requirement is not an exact pin")
    # These contexts have no kernel, extras or dependency-group selection.
    if requirement.marker and re.search(
        r"\b(platform_release|platform_version|extra|extras|dependency_groups)\b",
        str(requirement.marker),
    ):
        raise ValueError("unsupported marker context")
    return requirement, str(Version(bounds[0].version))


def _has_markers(text: str) -> bool:
    """Return True when any requirement line carries a PEP 508 marker."""
    return any(";" in block for block in _requirement_blocks(text))


def _project_requirements(text: str, environments: tuple[dict[str, str], ...]):
    selected: dict[str, str] = {}
    for block in _requirement_blocks(text):
        requirement, version = _pinned_requirement(block)
        if requirement.marker and not any(
            requirement.marker.evaluate(environment) for environment in environments
        ):
            continue
        name = canonicalize_name(requirement.name)
        if name in selected and selected[name] != version:
            raise ValueError("conflicting selected requirement versions")
        selected[name] = version
    return "".join(f"{name}=={version}\n" for name, version in selected.items()), frozenset(selected.items())


def _reported_pairs(payload: dict) -> frozenset[tuple[str, str]]:
    dependencies = payload["dependencies"]
    if not isinstance(dependencies, list):
        raise ValueError("dependencies are not a list")
    pairs: set[tuple[str, str]] = set()
    for dependency in dependencies:
        pair = _reported_pair(dependency)
        if pair in pairs:
            raise ValueError("duplicate reported dependency")
        pairs.add(pair)
    return frozenset(pairs)


def _reported_pair(dependency: dict) -> tuple[str, str]:
    if not isinstance(dependency, dict) or "skip_reason" in dependency:
        raise ValueError("dependency was not collected")
    name, version = dependency["name"], dependency["version"]
    if not isinstance(name, str) or not isinstance(version, str):
        raise ValueError("invalid dependency identity")
    if not isinstance(dependency.get("vulns"), list):
        raise ValueError("missing vulnerability results")
    return canonicalize_name(name, validate=True), str(Version(version))


def _coverage_failures(display_name: str, expected: frozenset, payload: dict) -> list[str]:
    try:
        reported = _reported_pairs(payload)
    except (KeyError, TypeError, ValueError):
        return [f"{display_name}: invalid pip-audit dependency coverage (details redacted)"]
    if reported != expected:
        return [
            f"{display_name}: incomplete pip-audit dependency coverage: "
            f"{len(expected - reported)} missing, {len(reported - expected)} unexpected"
        ]
    return []


def _spec_deadline_failures(
    spec: AuditSpec, display_name: str, today: date | None
) -> list[str]:
    """Interim advisories keep their own deadlines; the rest use review_by (#2336)."""
    failures = _review_deadline_failures(
        display_name,
        spec.reviewed_advisories - spec.interim_advisories,
        spec.review_by,
        today,
    )
    for advisories, review_by in spec.interim_reviews:
        failures += _review_deadline_failures(display_name, advisories, review_by, today)
    return failures


def audit_spec(
    spec: AuditSpec, *, root: Path = ROOT, today: date | None = None
) -> list[str]:
    lock = root / spec.lock
    display_name = spec.display_name or spec.lock
    public_requirements, local_versions = _public_requirements(lock)
    failures = _spec_deadline_failures(spec, display_name, today)
    unexpected_local = sorted(local_versions - spec.reviewed_local_versions)
    if unexpected_local:
        failures.append(
            f"{display_name}: unreviewed local-version exclusions: "
            f"{', '.join(unexpected_local)}"
        )
    stale_local = sorted(spec.reviewed_local_versions - local_versions)
    if stale_local:
        failures.append(
            f"{display_name}: stale local-version exclusions: {', '.join(stale_local)}"
        )
    expected = None
    # A declared target projects its own environments. A plain spec projects over
    # every shipped platform only when it carries a marker; unmarked locks keep
    # the direct path, so their audit input and coverage check are unchanged.
    try:
        environments = spec.marker_environments
        if not environments and _has_markers(public_requirements):
            environments = _ALL_TARGET_MARKER_ENVIRONMENTS
        if environments:
            public_requirements, expected = _project_requirements(
                public_requirements, environments
            )
    except ValueError:
        return failures + [f"{display_name}: invalid marker projection (details redacted)"]
    payload, audit_failures = _pip_audit_report(
        display_name, public_requirements, root=root
    )
    if payload is None:
        return failures + audit_failures
    if expected is not None:
        coverage_failures = _coverage_failures(display_name, expected, payload)
        if coverage_failures:
            return failures + coverage_failures
    found = {
        str(vulnerability["id"])
        for dependency in payload.get("dependencies", [])
        for vulnerability in dependency.get("vulns", [])
    }
    unexpected = sorted(found - spec.reviewed_advisories)
    if unexpected:
        failures.append(f"{display_name}: unreviewed advisories: {', '.join(unexpected)}")
    stale = sorted(spec.reviewed_advisories - found)
    if stale:
        failures.append(f"{display_name}: stale allowlist entries: {', '.join(stale)}")
    if not failures:
        suffix = f" ({len(found)} reviewed exception(s))" if found else ""
        print(f"PASS {display_name}{suffix}")
    return failures


def _pip_audit_report(
    display_name: str,
    public_requirements: str,
    *,
    root: Path = ROOT,
) -> tuple[dict | None, list[str]]:
    """Run pip-audit for one lock, retrying only a silent transient failure.

    pip-audit resolves advisories over the network, and a PyPI or OSV hiccup on
    shared CI egress surfaces as an ordinary exit code with *empty* stdout --
    reported downstream as unparseable JSON even though the lock is fine.
    Retrying only that case keeps the gate meaningful: a real vulnerability set,
    a non-empty malformed payload, a bad exit code, and a timeout each still
    fail on the first attempt.
    """
    for attempt in range(1, _PIP_AUDIT_ATTEMPTS + 1):
        payload, failures, empty = _pip_audit_report_once(
            display_name, public_requirements, root=root
        )
        if not empty:
            return payload, failures
        if attempt < _PIP_AUDIT_ATTEMPTS:
            time.sleep(attempt * 5)
    return None, [_pip_audit_empty_failure(display_name)]


def _pip_audit_empty_failure(display_name: str) -> str:
    return f"{display_name}: pip-audit returned no report (details redacted)"


def _pip_audit_report_once(
    display_name: str,
    public_requirements: str,
    *,
    root: Path = ROOT,
) -> tuple[dict | None, list[str], bool]:
    """Return ``(payload, failures, empty)`` for a single pip-audit attempt."""
    with tempfile.TemporaryDirectory(prefix="atlas-pip-audit-") as raw_temp:
        audit_input = Path(raw_temp) / "requirements.txt"
        audit_input.write_text(public_requirements, encoding="utf-8")
        try:
            result = run_bounded(
                [
                    "pip-audit", "-r", str(audit_input), "--no-deps", "--disable-pip",
                    "--strict", "--format", "json",
                ],
                cwd=root,
                timeout_seconds=COMMAND_TIMEOUT_SECONDS,
            )
        except CommandTimedOut:
            return None, [
                f"{display_name}: pip-audit timed out after "
                f"{COMMAND_TIMEOUT_SECONDS} seconds"
            ], False
        except (CommandLaunchError, CommandOutputTooLarge):
            return None, [
                f"{display_name}: pip-audit could not complete "
                "(subprocess details redacted)"
            ], False
    if result.returncode not in {0, 1}:
        return None, [
            redacted_failure(f"{display_name}: pip-audit", result.returncode)
        ], False
    if not result.stdout.strip():
        return None, [_pip_audit_empty_failure(display_name)], True
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        return None, [f"{display_name}: invalid pip-audit JSON: {exc}"], False
    if not isinstance(payload, dict):
        return None, [
            f"{display_name}: invalid pip-audit JSON: report is not an object"
        ], False
    return payload, [], False


def audit_uv_project(project: str, *, root: Path = ROOT) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="atlas-uv-export-") as raw_temp:
        lock = Path(raw_temp) / "requirements-locked.txt"
        try:
            result = run_bounded(
                [
                    "uv", "export", "--project", str(root / project), "--locked",
                    "--no-hashes", "--no-emit-project", "--output-file", str(lock),
                ],
                cwd=root,
                timeout_seconds=COMMAND_TIMEOUT_SECONDS,
            )
        except CommandTimedOut:
            return [
                f"{project}: uv export timed out after "
                f"{COMMAND_TIMEOUT_SECONDS} seconds"
            ]
        except (CommandLaunchError, CommandOutputTooLarge):
            return [
                f"{project}: uv export could not complete "
                "(subprocess details redacted)"
            ]
        if result.returncode != 0:
            return [redacted_failure(f"{project}: uv export", result.returncode)]
        reviewed, review_by = UV_PROJECT_EXCEPTIONS.get(
            project, (frozenset(), None)
        )
        return _audit_uv_export(
            project,
            AuditSpec(
                str(lock),
                reviewed,
                display_name=f"{project}/uv.lock",
                review_by=review_by,
            ),
        )


def _audit_uv_export(project: str, spec: AuditSpec) -> list[str]:
    """Audit one exported uv lock, once per declared marker target."""
    environments = UV_PROJECT_MARKER_ENVIRONMENTS.get(project)
    if not environments:
        return audit_spec(spec, root=Path("/"))
    failures: list[str] = []
    target_exceptions = UV_TARGET_EXCEPTIONS.get(project, {})
    for label, environment in environments.items():
        reviewed, review_by = target_exceptions.get(
            label, (spec.reviewed_advisories, spec.review_by)
        )
        target = replace(
            spec,
            display_name=f"{spec.display_name} [{label}]",
            marker_environments=(environment,),
            reviewed_advisories=reviewed,
            review_by=review_by,
        )
        failures.extend(audit_spec(target, root=Path("/")))
    return failures


def audit_npm_project(project: str, *, root: Path = ROOT) -> list[str]:
    """Audit one npm project, retrying only transient registry failures.

    `npm audit` resolves the advisory set over the network, and shared CI egress
    draws registry errors that have nothing to do with the lock under audit —
    observed on two different projects across consecutive runs while both audit
    clean locally. Retrying that one case keeps the gate meaningful: a real
    vulnerability count, a malformed response, and a timeout all still fail on
    the first attempt.
    """
    for attempt in range(1, _NPM_AUDIT_ATTEMPTS + 1):
        failures = _audit_npm_project_once(project, root=root)
        if failures != [_npm_registry_failure(project)]:
            return failures
        if attempt < _NPM_AUDIT_ATTEMPTS:
            time.sleep(attempt * 5)
    return [_npm_registry_failure(project)]


def _npm_registry_failure(project: str) -> str:
    return f"{project}: npm audit registry request failed (details redacted)"


def _audit_npm_project_once(project: str, *, root: Path = ROOT) -> list[str]:
    try:
        result = run_bounded(
            ["npm", "audit", "--package-lock-only", "--omit=dev", "--json"],
            cwd=root / project,
            timeout_seconds=NPM_AUDIT_TIMEOUT_SECONDS,
        )
    except CommandTimedOut:
        return [
            f"{project}: npm audit timed out after "
            f"{NPM_AUDIT_TIMEOUT_SECONDS} seconds"
        ]
    except (CommandLaunchError, CommandOutputTooLarge):
        return [
            f"{project}: npm audit could not complete "
            "(subprocess details redacted)"
        ]
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        return [f"{project}: invalid npm audit JSON: {exc}"]
    if result.returncode not in {0, 1}:
        return [redacted_failure(f"{project}: npm audit", result.returncode)]
    if payload.get("error"):
        return [_npm_registry_failure(project)]
    metadata = payload.get("metadata")
    vulnerabilities = metadata.get("vulnerabilities") if isinstance(metadata, dict) else None
    if not isinstance(vulnerabilities, dict) or not isinstance(
        vulnerabilities.get("total"), int
    ):
        return [f"{project}: npm audit response omitted vulnerability totals"]
    total = vulnerabilities["total"]
    if result.returncode == 1 and total == 0:
        return [f"{project}: npm audit exited 1 without reported vulnerabilities"]
    return _npm_finding_failures(project, payload, total)


def _npm_advisory_ids(payload: dict) -> frozenset[str]:
    vulnerabilities = payload.get("vulnerabilities")
    if not isinstance(vulnerabilities, dict):
        return frozenset()
    return frozenset(
        via["url"].rstrip("/").rsplit("/", 1)[-1]
        for entry in vulnerabilities.values()
        if isinstance(entry, dict)
        for via in entry.get("via", [])
        if isinstance(via, dict) and isinstance(via.get("url"), str)
    )


def _npm_finding_failures(
    project: str, payload: dict, total: int, *, today: date | None = None
) -> list[str]:
    reviewed, review_by = NPM_PROJECT_EXCEPTIONS.get(project, (frozenset(), None))
    failures = _review_deadline_failures(project, reviewed, review_by, today)
    found = _npm_advisory_ids(payload) if total else frozenset()
    if total and not found:
        failures.append(f"{project}: npm audit found {total} vulnerability(s)")
    unexpected = sorted(found - reviewed)
    if unexpected:
        failures.append(f"{project}: unreviewed advisories: {', '.join(unexpected)}")
    stale = sorted(reviewed - found)
    if stale:
        failures.append(f"{project}: stale allowlist entries: {', '.join(stale)}")
    if not failures:
        suffix = f" ({len(found)} reviewed exception(s))" if found else ""
        print(f"PASS {project}/package-lock.json{suffix}")
    return failures


def subset_lock_failures(lock: str, audited_lock: str, *, root: Path = ROOT) -> list[str]:
    """Fail when a lock holds a pin that its audited lock does not."""
    pins, audited = (
        {line.strip() for line in (root / path).read_text(encoding="utf-8").splitlines()}
        for path in (lock, audited_lock)
    )
    uncovered = sorted(pins - audited)
    if uncovered:
        return [
            f"{lock}: pins that {audited_lock} does not hold, so no audit covers them: "
            f"{', '.join(uncovered)}"
        ]
    print(f"PASS {lock} (every pin is audited in {audited_lock})")
    return []


def main() -> int:
    failures: list[str] = []
    missing = sorted(discover_runtime_manifests() - AUDITED_RUNTIME_MANIFESTS)
    stale = sorted(AUDITED_RUNTIME_MANIFESTS - discover_runtime_manifests())
    if missing:
        failures.append(f"unaudited runtime manifests: {', '.join(missing)}")
    if stale:
        failures.append(f"stale runtime manifest inventory: {', '.join(stale)}")
    failures.extend(f for spec in AUDIT_SPECS for f in audit_spec(spec))
    failures.extend(f for pair in SUBSET_LOCKS.items() for f in subset_lock_failures(*pair))
    failures.extend(f for project in UV_PROJECTS for f in audit_uv_project(project))
    failures.extend(f for project in NPM_PROJECTS for f in audit_npm_project(project))
    if failures:
        print("\n".join(f"FAIL {failure}" for failure in failures))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
