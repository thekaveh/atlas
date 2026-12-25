"""Consumer manifest schema helpers: the error type, top-level key validation and
small shape guards (#2293, PR 8 of the #1045 plan).

``core.consumer_manifest`` re-exports every name here, so existing importers keep
working. ``core.consumer_env`` imports from this module, never the reverse.
"""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping


class ConsumerManifestError(ValueError):
    """Raised when one or more consumer manifests are invalid."""


_CONSUMER_ALLOWED_TOP_LEVEL_KEYS = frozenset(
    {
        "name",
        "project_name",
        "profile",
        "profile_overrides",
        "brand",
        "env",
        "compose_overlays",
        "backend_plugins",
        "model_sidecars",
        "custom_nodes",
        "storage",
        "litellm_models",
        "litellm_key",
        "n8n_workflows",
        "rag_ingestion_profiles",
        "lightrag_query_profiles",
        "managed_host_services",
        "blender_mcp",
        "gateway_routes",
    }
)


# An environment variable name a manifest may reference (an `api_key_var`, or a
# conditional's `enabled_if_env`).
_LITELLM_ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def validate_top_level_keys(data: Mapping, origin: str) -> None:
    """Reject unknown or misspelled top-level keys before any block is read, so a
    misspelling is a clear error instead of a silently absent block (#649)."""
    unknown_top = {str(k) for k in data.keys()} - _CONSUMER_ALLOWED_TOP_LEVEL_KEYS
    if unknown_top:
        raise ConsumerManifestError(
            f"consumer manifest has unknown top-level key(s) {sorted(unknown_top)}; "
            f"allowed: {sorted(_CONSUMER_ALLOWED_TOP_LEVEL_KEYS)} ({origin})"
        )


def _manifest_project_name(value: Any, manifest_path: Path) -> str:
    """Validate ``project_name`` at load: an invalid name written to .env made
    ./stop.sh refuse to run until .env was edited by hand."""
    from core.config_parser import normalize_project_name  # noqa: PLC0415 - cycle

    try:
        return normalize_project_name(str(value))
    except ValueError as exc:
        raise ConsumerManifestError(f"project_name in {manifest_path}: {exc}") from exc


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _resolve_existing_file(base_dir: Path, raw_path: str, *, label: str) -> Path:
    path = Path(str(raw_path)).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    path = path.resolve()
    if not path.is_file():
        raise ConsumerManifestError(f"{label} does not exist or is not a file: {path}")
    return path


def _host_mapping(raw: Any, allowed: frozenset, *, label: str, origin: str) -> Mapping[str, Any]:
    """Shared shape guard: must be a mapping, may only use known keys."""
    if not isinstance(raw, Mapping):
        raise ConsumerManifestError(f"{label} must be a mapping ({origin})")
    unknown = {str(k) for k in raw.keys()} - allowed
    if unknown:
        raise ConsumerManifestError(
            f"{label} has unknown field(s) {sorted(unknown)}; "
            f"allowed: {sorted(allowed)} ({origin})"
        )
    return raw
