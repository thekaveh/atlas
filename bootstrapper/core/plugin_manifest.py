"""Host-time backend plugin manifest (``plugin.yml``) support — #402.

The backend validates ``plugin.yml`` at container startup (Pydantic, in
``services/backend/app/app/plugin_manifest.py``). This module is the
bootstrapper-side counterpart used BEFORE containers start, for two jobs:

1. **Consumer doctor** — validate each declared plugin env against the resolved
   ``.env`` so a missing/typo'd required var surfaces as a startup diagnostic
   rather than a runtime 500.
2. **Kong route-level auth composition** — derive the ``(route_prefix, mode)``
   policy from plugins whose ``auth`` is not ``inherit``, so ``key-auth`` /
   ``open`` can be expressed per prefix without weakening unrelated backend
   routes.
3. **Kong service-level timeouts** — derive explicit upstream timeout fields
   for plugins that need limits above Kong's defaults.

Validation uses ``jsonschema`` (a bootstrapper dependency) against the canonical
``bootstrapper/schemas/plugin.schema.json`` — the same file that documents the
contract — so the host-time and container-time views cannot drift on shape.

The reserved-prefix set and secret-masking behavior mirror the backend module;
the schema file is the shared source of truth for the field grammar.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

if __package__ == "bootstrapper.core":
    from ..services.manifests import load_yaml_strict
else:
    from services.manifests import load_yaml_strict

PLUGIN_MANIFEST_FILENAME = "plugin.yml"
SECRET_MASK = "***"
KONG_TIMEOUT_FIELDS = ("connect_timeout", "write_timeout", "read_timeout")
# Route-level (not service-level) Kong fields a plugin may set (#1454).
KONG_ROUTE_FIELDS = ("request_buffering", "response_buffering")

# Built-in backend route prefixes a plugin must not shadow. Kept in sync with
# services/backend/app/app/plugin_manifest.py::RESERVED_ROUTE_PREFIXES and the
# schema's route_prefix description.
RESERVED_ROUTE_PREFIXES: frozenset[str] = frozenset(
    {
        "api",
        "comfyui",
        "documents",
        "docs",
        "health",
        "jobs",
        "lightrag",
        "media",
        "memory",
        "metrics",
        "openapi.json",
        "plugins",
        "ready",
        "redoc",
        "research",
        "storage",
        "workflows",
    }
)

_BOOL_TRUE = {"1", "true", "yes", "on"}
_BOOL_FALSE = {"0", "false", "no", "off"}

_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schemas" / "plugin.schema.json"
_validator_singleton: Draft202012Validator | None = None


def _get_validator() -> Draft202012Validator:
    global _validator_singleton
    if _validator_singleton is None:
        schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
        _validator_singleton = Draft202012Validator(schema)
    return _validator_singleton


class PluginManifestError(RuntimeError):
    """Raised when a present ``plugin.yml`` cannot be loaded or validated."""

    def __init__(self, plugin: str, message: str) -> None:
        self.plugin = plugin
        self.message = message
        super().__init__(f"{plugin}: {message}")


def prefixes_overlap(a: str, b: str) -> bool:
    """True when two route prefixes collide under Kong's raw-prefix matching.

    Kong matches a prefix route against any request path that *starts with* the
    route path (not segment-bounded), so ``/a`` intercepts ``/ab`` and ``/a/b``.
    Overlap = one is a raw string-prefix of the other. Kept identical to the
    backend's plugin_manifest.prefixes_overlap (#402 review M1)."""
    return a == b or a.startswith(b) or b.startswith(a)


@dataclass(frozen=True)
class PluginManifest:
    name: str
    route_prefix: str
    auth: str = "inherit"
    health_path: str | None = None
    docs_url: str | None = None
    connect_timeout: int | None = None
    write_timeout: int | None = None
    read_timeout: int | None = None
    request_buffering: bool | None = None
    response_buffering: bool | None = None
    env: tuple[dict, ...] = ()
    depends_on: tuple[str, ...] = ()
    required: bool = False
    source_dir: Path | None = None

    @property
    def prefix_head(self) -> str:
        return self.route_prefix.strip("/").split("/", 1)[0]


def _format_jsonschema_error(error) -> str:
    path = ".".join(str(p) for p in error.absolute_path) or "(root)"
    if error.validator == "required" and isinstance(error.instance, dict):
        # Property names come from the schema, never from manifest values.
        missing = [name for name in error.validator_value if name not in error.instance]
        return f"{path}: missing required properties {missing}"
    if error.validator == "additionalProperties" and isinstance(error.instance, dict):
        # A mis-indented value can parse as a key, so name the keys the
        # schema allows rather than echo the unexpected ones.
        allowed = list(error.schema.get("properties", {}))
        return f"{path}: unexpected properties; allowed properties are {allowed}"
    return f"{path}: schema {error.validator} constraint {error.validator_value!r} not satisfied"


def _format_parse_error(exc: Exception, manifest_path: Path) -> str:
    location = str(manifest_path)
    if isinstance(exc, yaml.MarkedYAMLError) and exc.problem_mark is not None:
        location += f", line {exc.problem_mark.line + 1}, column {exc.problem_mark.column + 1}"
    kind = type(exc).__name__
    if isinstance(exc, yaml.constructor.ConstructorError):
        kind += ", invalid structure or duplicate key"
    return f"could not parse YAML ({kind} at {location})"


def _strict_timeout_type_errors(raw: dict) -> list[str]:
    """Fields JSON Schema calls integral numbers must still be Python ints."""
    return [
        field_name
        for field_name in KONG_TIMEOUT_FIELDS
        if field_name in raw and type(raw[field_name]) is not int
    ]


def load_plugin_manifest(plugin_dir: Path) -> PluginManifest | None:
    """Load & validate ``<plugin_dir>/plugin.yml`` against the canonical schema.

    Returns ``None`` when absent (manifest-less). Raises
    :class:`PluginManifestError` when present but malformed.
    """
    manifest_path = plugin_dir / PLUGIN_MANIFEST_FILENAME
    if not manifest_path.is_file():
        return None
    hint = plugin_dir.name
    try:
        raw = load_yaml_strict(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise PluginManifestError(hint, _format_parse_error(exc, manifest_path)) from None
    if not isinstance(raw, dict):
        raise PluginManifestError(hint, "manifest must be a mapping at the top level")
    wrong_timeout_types = _strict_timeout_type_errors(raw)
    if wrong_timeout_types:
        details = "; ".join(
            f"{field_name}: must be a strict integer"
            for field_name in wrong_timeout_types
        )
        raise PluginManifestError(hint, f"schema violation(s): {details}")
    errors = sorted(_get_validator().iter_errors(raw), key=lambda e: list(e.absolute_path))
    if errors:
        # jsonschema reports one `required` error per missing name; say it once.
        details = "; ".join(dict.fromkeys(_format_jsonschema_error(e) for e in errors))
        raise PluginManifestError(hint, f"schema violation(s): {details}")
    _reject_trailing_newlines(raw, hint)
    return PluginManifest(
        name=raw["name"],
        route_prefix=raw["route_prefix"],
        auth=raw.get("auth", "inherit"),
        health_path=raw.get("health_path"),
        docs_url=raw.get("docs_url"),
        connect_timeout=raw.get("connect_timeout"),
        write_timeout=raw.get("write_timeout"),
        read_timeout=raw.get("read_timeout"),
        request_buffering=raw.get("request_buffering"),
        response_buffering=raw.get("response_buffering"),
        env=tuple(raw.get("env", ())),
        depends_on=tuple(raw.get("depends_on", ())),
        required=raw.get("required", False),
        source_dir=plugin_dir,
    )


@dataclass
class DiscoveryResult:
    manifests: list[PluginManifest] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # plugin-scoped error strings


def discover_plugin_manifests(plugin_dirs: list[Path]) -> DiscoveryResult:
    """Load every plugin.yml under the given roots, rejecting conflicts.

    A malformed manifest, a duplicate name, an overlapping prefix, or a reserved
    prefix becomes an error string (the offending plugin is excluded); clear
    manifests are returned in discovery order. Directories without a plugin.yml
    are silently ignored (manifest-less plugins are not this module's concern).
    """
    result = DiscoveryResult()
    seen_names: dict[str, str] = {}
    seen_prefixes: dict[str, str] = {}
    for plugins_dir in plugin_dirs:
        if not plugins_dir.is_dir():
            continue
        for entry in sorted(plugins_dir.iterdir()):
            if not (entry.is_dir() and (entry / "__init__.py").is_file()):
                continue
            try:
                manifest = load_plugin_manifest(entry)
            except PluginManifestError as exc:
                result.errors.append(f"invalid plugin.yml for {exc.plugin!r}: {exc.message}")
                continue
            if manifest is None:
                continue
            conflict = _conflict(manifest, seen_names, seen_prefixes)
            if conflict is not None:
                result.errors.append(conflict)
                continue
            result.manifests.append(manifest)
    return result


def _reject_trailing_newlines(raw: dict, hint) -> None:
    """jsonschema matches patterns with re.search, where `$` also matches
    before a final newline, so "/demo\n" passed here while the backend's
    fullmatch rejected it: doctor said valid, Kong got an open route that
    never matches, and the backend skipped the plugin."""
    for field_name in ("name", "route_prefix", "health_path"):
        value = raw.get(field_name)
        if isinstance(value, str) and "\n" in value:
            raise PluginManifestError(hint, f"schema violation(s): {field_name}: must not contain a newline")


def _conflict(
    manifest: PluginManifest,
    seen_names: dict[str, str],
    seen_prefixes: dict[str, str],
) -> str | None:
    prefix = manifest.route_prefix
    for reserved in RESERVED_ROUTE_PREFIXES:
        if prefixes_overlap(prefix, f"/{reserved}"):
            return f"plugin {manifest.name!r}: route_prefix {prefix!r} shadows built-in backend route /{reserved}"
    if manifest.name in seen_names:
        return f"plugin {manifest.name!r}: duplicate plugin name"
    for other_prefix, other_name in seen_prefixes.items():
        if prefixes_overlap(prefix, other_prefix):
            return (
                f"plugin {manifest.name!r}: route_prefix {prefix!r} overlaps prefix "
                f"{other_prefix!r} claimed by {other_name!r}"
            )
    seen_names[manifest.name] = manifest.name
    seen_prefixes[prefix] = manifest.name
    return None


def derive_route_auth(manifests: list[PluginManifest]) -> list[tuple[str, str]]:
    """Per-prefix Kong auth overrides — (route_prefix, mode) for non-inherit auth.

    ``inherit`` plugins contribute nothing (they follow the backend default).
    Order follows discovery so the emitted route order is deterministic.
    """
    return [(m.route_prefix, m.auth) for m in manifests if m.auth in ("open", "key-auth")]


def derive_route_timeouts(
    manifests: list[PluginManifest],
) -> list[tuple[str, str, dict[str, int]]]:
    """Per-plugin Kong policies for manifests that declare any: service
    timeouts plus route buffering flags (#1454), each plugin on its own Kong
    service.

    Values have already passed the canonical JSON Schema. Omitted fields stay
    omitted so Kong retains its own per-field defaults.
    """
    policies: list[tuple[str, str, dict[str, int]]] = []
    for manifest in manifests:
        timeouts = {
            field_name: value
            for field_name in KONG_TIMEOUT_FIELDS + KONG_ROUTE_FIELDS
            if (value := getattr(manifest, field_name)) is not None
        }
        if timeouts:
            policies.append((manifest.name, manifest.route_prefix, timeouts))
    return policies


_REQ_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_REQ_OP = r"(?:===|==|!=|<=|>=|~=|<|>)"
_REQ_NAMED = re.compile(
    rf"^{_REQ_NAME}\s*(?:\[[^\]]*\])?\s*"
    rf"(?:{_REQ_OP}\s*[^\s,;]+(?:\s*,\s*{_REQ_OP}\s*[^\s,;]+)*)?\s*(?:;.*)?$"
)
_REQ_AT_URL = re.compile(rf"^{_REQ_NAME}\s*(?:\[[^\]]*\])?\s*@\s*\S+(?:\s*;.*)?$")
_REQ_PATH_PREFIXES = ("git+", "http://", "https://", "./", "../", "/")


def _logical_requirement_lines(text: str) -> list[tuple[int, str]]:
    """(first line number, text) per requirement: backslash lines joined, inline comments removed."""
    rows: list[tuple[int, str]] = []
    pending, first = "", 0
    for number, raw in enumerate(text.splitlines(), 1):
        first = first if pending else number
        line = pending + raw
        pending = line[:-1] + " " if line.endswith("\\") else ""
        if pending:
            continue
        line = re.sub(r"(^|\s)#.*$", "", line).strip()
        if line:
            rows.append((first, line))
    if pending.strip():
        rows.append((first, pending.strip()))
    return rows


def _requirement_line_valid(line: str) -> bool:
    return (
        line.startswith("-")
        or line.startswith(_REQ_PATH_PREFIXES)
        or bool(_REQ_NAMED.match(line))
        or bool(_REQ_AT_URL.match(line))
    )


def check_requirements_file(path: Path) -> tuple[int, list[str]]:
    """Count the valid lines of a plugin requirements.txt and name each invalid one (#2257)."""
    rows = _logical_requirement_lines(path.read_text(encoding="utf-8"))
    problems = [
        f"{path}:{number}: not a valid requirement line"
        for number, line in rows
        if not _requirement_line_valid(line)
    ]
    return len(rows) - len(problems), problems


def backend_compose_env_names(compose_path: Path | None = None) -> frozenset[str]:
    """Names the backend service's compose `environment:` block sets (#2329).

    Only the names are read. The values can be interpolations, and the doctor
    never echoes them. A missing or unreadable file yields an empty set.
    """
    if compose_path is None:
        compose_path = Path(__file__).resolve().parents[2] / "services" / "backend" / "compose.yml"
    try:
        doc = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return frozenset()
    service = ((doc or {}).get("services") or {}).get("backend") or {}
    env = service.get("environment")
    if isinstance(env, dict):
        return frozenset(str(key) for key in env)
    if isinstance(env, list):
        return frozenset(str(item).split("=", 1)[0] for item in env)
    return frozenset()


def validate_plugin_env(
    manifest: PluginManifest,
    env: dict[str, str],
    *,
    provided_by_compose: frozenset[str] = frozenset(),
) -> list[str]:
    """Warnings for the manifest's declared env contract (never returns secrets).

    A name in `provided_by_compose` is set by the backend container at runtime,
    so a missing `.env` line is not a warning (#2329).
    """
    warnings: list[str] = []
    for spec in manifest.env:
        name = spec.get("name")
        if not name:
            continue
        raw = env.get(name)
        present = raw is not None and raw != ""
        if not present and name in provided_by_compose:
            continue
        secret = bool(spec.get("secret", False))
        if not present:
            if spec.get("required", False):
                warnings.append(f"plugin {manifest.name!r}: required env {name} is not set")
            continue
        mismatch = _type_mismatch(spec, raw)
        if mismatch:
            shown = SECRET_MASK if secret else repr(raw)
            warnings.append(f"plugin {manifest.name!r}: env {name}={shown} {mismatch}")
    return warnings


def _type_mismatch(spec: dict, value: str) -> str | None:
    kind = spec.get("type", "string")
    if kind == "int":
        try:
            int(value)
        except ValueError:
            return "is not a valid int"
    elif kind == "bool":
        if value.strip().lower() not in (_BOOL_TRUE | _BOOL_FALSE):
            return "is not a valid bool"
    elif kind == "enum":
        values = spec.get("values") or []
        if values and value not in values:
            return f"is not one of the allowed values [{', '.join(values)}]"
    return None
