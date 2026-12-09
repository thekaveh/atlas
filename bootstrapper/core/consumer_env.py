"""Consumer manifest ``env:`` handling: the ``env.file`` overlay, ``env.values``
pins and reasons, and the conditional value form (#2293, PR 8 of the #1045 plan).

``core.consumer_manifest`` re-exports every name here, so existing importers keep
working.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from core.consumer_schema import (
    _LITELLM_ENV_VAR_RE,
    ConsumerManifestError,
    _as_list,
    _host_mapping,
    _manifest_project_name,
    _resolve_existing_file,
)
from utils.atomic_write import assert_safe_env_assignment, decode_env_assignment, env_lines


def _read_env_overlay(path: Path) -> dict[str, str]:
    env_vars: dict[str, str] = {}
    # `env_lines`, not `splitlines()`. This is the one `.env`-format reader that
    # ingests an externally-supplied file, and it runs BEFORE
    # `assert_safe_env_assignment` — so splitting on the eight separators the
    # canonical reader ignores let `env: {file: ...}` smuggle in an assignment
    # that the byte-identical value under `env: {values: ...}` is rejected for.
    # Same manifest, same bytes, opposite outcomes. It also silently truncated a
    # legitimate secret containing one of them to its prefix.
    try:
        # utf-8-sig, as the canonical reader: a BOM became part of the first
        # key and failed the whole manifest.
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        # Every neighbouring failure mode here is a clean ConsumerManifestError;
        # this one escaped as a raw traceback out of `./start.sh`.
        raise ConsumerManifestError(
            f"env.file {path} is not valid UTF-8 ({exc})"
        ) from exc
    for line_number, line in enumerate(env_lines(text), 1):
        try:
            assignment = decode_env_assignment(line, origin=f"{path}:{line_number}")
        except ValueError as exc:
            raise ConsumerManifestError(str(exc)) from None
        if assignment is not None:
            key, value = assignment
            env_vars[key] = value
    return env_vars


def _set_scalar(
    env: dict[str, str],
    origins: dict[str, str],
    key: str,
    value: Any,
    origin: str,
) -> None:
    # Both the key and the value are attacker-controlled here: a consumer
    # manifest can come from a third-party repo that vendors Atlas. `.env` is
    # line-oriented and resolved last-wins, and entries are emitted as
    # `KEY=VALUE`, so a newline on either side appends a further assignment
    # that beats the real one — a YAML block scalar is the natural way to write
    # one by accident. `assert_safe_env_assignment` is the single
    # implementation of that check, shared with every `.env` writer so the
    # parse boundary and the write boundaries cannot drift apart; it is
    # re-raised here as a manifest error so the author gets the origin.
    if key == "PROJECT_NAME":
        # Every route, not just `project_name:`: an invalid name reaching
        # .env through env.values or env.file made ./stop.sh refuse to run.
        value = _manifest_project_name(value, Path(origin))
    try:
        rendered = assert_safe_env_assignment(key, value)
    except ValueError as exc:
        raise ConsumerManifestError(f"{exc} ({origin})") from exc
    if key in env and env[key] != rendered:
        raise ConsumerManifestError(
            f"{key} has conflicting consumer manifest values: "
            f"{origins[key]}, {origin}"
        )
    env[key] = rendered
    origins[key] = origin


_CONDITIONAL_ENV_KEYS = frozenset({"enabled_if_env", "then", "else"})


def _env_pin(key: str, value: Any, manifest_path: Path) -> tuple[Any, str | None]:
    if not isinstance(value, Mapping) or not {"value", "reason"}.intersection(value):
        return value, None
    if "value" not in value or set(value) - {"value", "reason"}:
        raise ConsumerManifestError(
            f"env.values['{key}'] requires {{value: SCALAR, reason?: TEXT}} in {manifest_path}"
        )
    if isinstance(value["value"], (Mapping, list, tuple, set)):
        raise ConsumerManifestError(f"env.values['{key}'].value must be a scalar in {manifest_path}")
    return value["value"], _env_pin_reason(key, value, manifest_path)


def _env_pin_reason(key: str, value: Mapping, manifest_path: Path) -> str | None:
    reason = value.get("reason")
    if "reason" in value and (
        not isinstance(reason, str) or not reason.strip()
        or any(separator in reason for separator in "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")
    ):
        raise ConsumerManifestError(
            f"env.values['{key}'].reason must be non-empty single-line text in {manifest_path}"
        )
    return reason.strip() if reason is not None else None


def _set_env_reason(reasons: dict[str, str], key: str, reason: str | None) -> None:
    reasons.pop(key, None)
    if reason is not None:
        reasons[key] = reason


def _env_text(value: Any) -> Any:
    """``.env`` spelling of a YAML scalar. YAML 1.1 reads ``yes``/``on``/``true``
    as booleans, and ``str(True)`` wrote ``True``, which shell scripts checking
    ``true|false`` (e.g. BACKUP_DATABASES) reject. Quote other values whose
    YAML type would change their text (``0755``, ``1.10``, ``12:30``)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def _resolve_env_value(key: str, value: Any, manifest_path: Path) -> Any:
    """Resolve a consumer ``env.values`` entry that may be a **key-gated
    conditional** form, so a consumer can enable a paid provider iff its key is
    present without a wrapper script (#722):

        env:
          values:
            FAL_SOURCE:
              enabled_if_env: FAL_API_KEY   # env var name (required)
              then: enabled                 # value when set+non-empty (default "enabled")
              else: disabled                # value when unset/empty (required)

    Scalars pass through unchanged. The gate reads ``os.environ`` at load time
    (matching the shell-invocation semantics the wrapper used).
    """
    if not isinstance(value, Mapping):
        return value  # scalar; _set_scalar stringifies
    var = value.get("enabled_if_env")
    unknown = set(map(str, value.keys())) - _CONDITIONAL_ENV_KEYS
    if var is None or "else" not in value or unknown:
        raise ConsumerManifestError(
            f"env.values['{key}'] must be a scalar or a conditional "
            f"{{enabled_if_env: VAR, then?: X, else: Y}} form in {manifest_path}; "
            f"got {dict(value)!r}"
        )
    if not isinstance(var, str) or not _LITELLM_ENV_VAR_RE.match(var):
        raise ConsumerManifestError(
            f"env.values['{key}'].enabled_if_env must be an env var name "
            f"matching ^[A-Z][A-Z0-9_]*$ in {manifest_path}; got {var!r}"
        )
    then_value = value.get("then", "enabled")
    else_value = value["else"]
    present = bool((os.environ.get(var, "") or "").strip())
    resolved = then_value if present else else_value
    # YAML `null` means empty here too, as for a plain env.values scalar.
    return "" if resolved is None else resolved


def merge_env_block(
    env_block: Any,
    manifest_path: Path,
    env_state: tuple[dict[str, str], dict[str, str], dict[str, str]],
) -> None:
    """Merge one manifest's ``env:`` block into ``(overrides, origins, reasons)``:
    each ``env.file`` overlay first, then the ``env.values`` pins with their
    optional reasons. Relative paths resolve from the manifest's directory."""
    env_overrides, env_origins, env_reasons = env_state
    base_dir, origin = manifest_path.parent, str(manifest_path)
    if not isinstance(env_block, Mapping):
        raise ConsumerManifestError(f"env must be a mapping in {manifest_path}")
    _host_mapping(
        env_block, frozenset({"file", "values"}), label="env", origin=origin
    )
    for raw_file in _as_list(env_block.get("file")):
        env_path = _resolve_existing_file(base_dir, str(raw_file), label="env.file")
        for key, value in _read_env_overlay(env_path).items():
            _set_scalar(env_overrides, env_origins, key, value, str(env_path))
            env_reasons.pop(key, None)
    values = env_block.get("values") or {}
    if values:
        if not isinstance(values, Mapping):
            raise ConsumerManifestError(f"env.values must be a mapping in {manifest_path}")
        for key, value in values.items():
            value, reason = _env_pin(str(key), value, manifest_path)
            # A YAML `null` means "empty", not the string "None" —
            # matching the `profile_overrides` scalar branch and the
            # `brand` block, both of which already handle it.
            resolved = (
                "" if value is None
                else _resolve_env_value(str(key), value, manifest_path)
            )
            _set_scalar(
                env_overrides, env_origins, str(key), _env_text(resolved), origin
            )
            _set_env_reason(env_reasons, str(key), reason)
