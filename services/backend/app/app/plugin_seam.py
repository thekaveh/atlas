"""Generic downstream extension seam (no RAG-specific logic).

A downstream consumer mounts one or more directories of plugin packages at
``$BACKEND_PLUGINS_DIR`` (default ``/app/plugins``; multiple roots are joined
with ``os.pathsep``). Each immediate
subdirectory that is an importable package exposing a module-level
``router`` (a FastAPI ``APIRouter``) is included into the app. A shared
``requirements.txt`` in the plugin root is installed first, and each plugin
package's own ``requirements.txt`` is installed before that package is
imported. The whole thing is a no-op when the directory is absent, so base
Atlas is unaffected.
"""
from __future__ import annotations

import importlib
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from fastapi import Depends

from backend_identity import require_backend_principal, require_plugin_gateway_key
from plugin_manifest import (
    PluginManifest,
    PluginManifestError,
    RESERVED_ROUTE_PREFIXES,
    load_manifest,
    prefixes_overlap,
    validate_env,
)

_log = logging.getLogger("uvicorn.error")

# Populated by load_plugins(); exposed to the app (GET /plugins) as the plugin
# inventory. Each entry is a JSON-safe dict with secrets already masked.
PLUGIN_INVENTORY: list[dict] = []

# pip runs at backend import time (load_plugins is called from main.py at
# startup), so a hung download (flaky index, slow mirror, network partition)
# would block the whole backend indefinitely with no request-level timeout to
# rescue it. Bound it. Override via env for slow networks.
_PIP_TIMEOUT_ENV = "BACKEND_PLUGINS_PIP_TIMEOUT_SECONDS"
_PIP_TIMEOUT_DEFAULT = 300


def _pip_install_timeout_from_env() -> int:
    """Return the plugin pip-install timeout in whole seconds.

    A non-numeric value (e.g. "300s") or a non-positive one logs a warning
    and falls back to 300 rather than failing backend import. A zero or
    negative timeout would make every requirements install time out at
    once and skip every plugin.
    """
    raw = os.getenv(_PIP_TIMEOUT_ENV, str(_PIP_TIMEOUT_DEFAULT))
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value > 0:
        return value
    _log.warning(
        "plugin seam: %s=%r is not a positive integer; using %d",
        _PIP_TIMEOUT_ENV,
        raw,
        _PIP_TIMEOUT_DEFAULT,
    )
    return _PIP_TIMEOUT_DEFAULT


_PIP_INSTALL_TIMEOUT = _pip_install_timeout_from_env()


# Writable install target for plugin requirements (#559). The image runs as
# `appuser` with root-owned system site-packages and no $HOME, so a plain
# `pip install` (and pip's automatic --user fallback) dies with EACCES and the
# seam skipped every plugin that declared a package the image doesn't
# preinstall. Installing with `pip --target` into this pre-created directory —
# inserted into sys.path BEFORE any plugin import — sidesteps all three
# footguns from the report: no writable site-packages needed, no $HOME/user-
# site involved, and no CPython cached-None path-importer trap (the directory
# exists before Python ever scans it; importlib.invalidate_caches() after each
# install is belt-and-braces).
_PLUGIN_SITE_ENV = "BACKEND_PLUGINS_SITE_DIR"
_PLUGIN_SITE_DEFAULT = "/tmp/atlas-plugins-site"
# Marks a directory this seam owns, so a custom BACKEND_PLUGINS_SITE_DIR is
# only emptied once the seam has created it (#1340).
_PLUGIN_SITE_MARKER = ".atlas-plugin-site"
_plugin_site_dir: Path | None = None


def _reset_plugin_site(site_dir: Path) -> None:
    """Empty the plugin site before this boot's installs.

    `pip install --target --upgrade` never removes an earlier version's
    `*.dist-info`, and the site survives a `docker restart`, so each pin
    change left stale metadata that `pip list` and `importlib.metadata`
    reported instead of the version actually imported (#1340). Every boot
    reinstalls the requirements anyway, so starting from an empty site costs
    nothing. Only the default site, or one carrying this seam's marker, is
    emptied: a mis-set BACKEND_PLUGINS_SITE_DIR is never wiped.
    """
    marker = site_dir / _PLUGIN_SITE_MARKER
    entries = [entry for entry in site_dir.iterdir() if entry.name != _PLUGIN_SITE_MARKER]
    owned = marker.exists() or (str(site_dir) == _PLUGIN_SITE_DEFAULT and not site_dir.is_symlink())
    if entries and not owned:
        _log.warning(
            "plugin seam: %s is not an Atlas plugin site (no %s); leaving its contents",
            site_dir,
            _PLUGIN_SITE_MARKER,
        )
        return
    for entry in entries:
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    marker.touch()


def _ensure_plugin_site() -> Path | None:
    """Create the writable plugin site dir and put it on sys.path (once).

    Returns the directory, or None when it cannot be created — in which case
    installs degrade to the historical un-targeted `pip install` (correct for
    images whose site-packages IS writable, e.g. root-run dev containers).
    """
    global _plugin_site_dir
    site_dir = Path(os.getenv(_PLUGIN_SITE_ENV, _PLUGIN_SITE_DEFAULT))
    try:
        site_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:  # degrade, never block startup
        _log.warning(
            "plugin seam: cannot create plugin site dir %s (%s); "
            "falling back to un-targeted pip install",
            site_dir,
            exc,
        )
        _plugin_site_dir = None
        return None
    try:
        _reset_plugin_site(site_dir)
    except OSError as exc:  # a stale entry left behind is the lesser harm
        _log.warning("plugin seam: could not empty plugin site %s (%s)", site_dir, exc)
    # Insert BEFORE any plugin import so the FileFinder for this path is
    # created against an existing directory (footgun #2: a sys.path entry
    # whose directory is missing at first import is permanently cached as
    # None for the life of the process).
    if str(site_dir) not in sys.path:
        sys.path.insert(0, str(site_dir))
    importlib.invalidate_caches()
    _plugin_site_dir = site_dir
    return site_dir


class RequiredPluginError(RuntimeError):
    """A plugin that declared `required: true` did not load (#2290)."""


class PluginRequirementsInstallError(RuntimeError):
    """Raised when pip cannot install a plugin requirements file."""

    def __init__(self, requirements_file: Path, error: subprocess.CalledProcessError) -> None:
        self.requirements_file = requirements_file
        self.returncode = error.returncode
        self.stdout = (error.stdout or "").strip()
        self.stderr = (error.stderr or "").strip()

        details = [
            f"plugin seam: failed to install {requirements_file} (exit {error.returncode})"
        ]
        if self.stderr:
            details.append(f"stderr: {self.stderr}")
        if self.stdout:
            details.append(f"stdout: {self.stdout}")
        super().__init__("; ".join(details))


# Where the with-plugins build stage puts the plugin root and its requirements.
_BAKED_PLUGINS_DIR = Path("/opt/atlas-plugins")


def _image_mode() -> bool:
    """Whether code and plugins come from the image, not from host binds (#1042)."""
    return os.getenv("BACKEND_CODE_MODE") == "image"


def _pip_install(reqs: Path) -> None:
    pip_cmd = [sys.executable, "-m", "pip", "install", "--no-cache-dir"]
    if _plugin_site_dir is not None:
        # #559: install into the pre-created writable site dir (already on
        # sys.path). --upgrade lets successive boots refresh packages that
        # are already present in the target without erroring.
        pip_cmd += ["--target", str(_plugin_site_dir), "--upgrade"]
    pip_cmd += ["-r", str(reqs)]
    try:
        subprocess.run(
            pip_cmd,
            check=True,
            capture_output=True,
            text=True,
            timeout=_PIP_INSTALL_TIMEOUT,
        )
    except subprocess.CalledProcessError as exc:
        raise PluginRequirementsInstallError(reqs, exc) from exc
    except subprocess.TimeoutExpired as exc:
        # 124 is the conventional timeout exit code (matches `timeout(1)`).
        # Surface it through the same error type the caller already handles
        # so a timed-out install degrades like a failed one (shared reqs
        # timeout → skip all plugins; per-plugin reqs timeout → skip plugin).
        raise PluginRequirementsInstallError(
            reqs,
            subprocess.CalledProcessError(
                returncode=124,
                cmd=exc.cmd,
                output=exc.stdout if isinstance(exc.stdout, str) else "",
                stderr=(exc.stderr if isinstance(exc.stderr, str) else "")
                + f"\nplugin seam: pip install timed out after {_PIP_INSTALL_TIMEOUT}s",
            ),
        ) from exc


def _install_requirements(directory: Path, installed: set[Path] | None = None) -> None:
    reqs = directory / "requirements.txt"
    if not reqs.is_file():
        return
    if _image_mode():
        _log.info("plugin seam: %s requirements are part of the image; skipping install", directory.name)
        return
    resolved = reqs.resolve()
    if installed is not None:
        if resolved in installed:
            return
    _log.info("plugin seam: installing %s", reqs)
    _pip_install(reqs)
    # Newly-installed packages must be visible to the imports that follow —
    # refresh importlib's finder caches (#559 footgun #2).
    importlib.invalidate_caches()
    if installed is not None:
        installed.add(resolved)


def _plugin_roots() -> list[Path]:
    if _image_mode():
        return [_BAKED_PLUGINS_DIR]
    raw = os.getenv("BACKEND_PLUGINS_DIR", "/app/plugins")
    return [Path(part) for part in raw.split(os.pathsep) if part.strip()]


def _inventory_entry(
    name: str,
    status: str,
    *,
    manifest: PluginManifest | None = None,
    error: str | None = None,
) -> dict:
    """Build a JSON-safe inventory row (secrets already masked)."""
    entry: dict = {
        "name": name,
        "status": status,  # loaded | skipped | error
        "manifest": manifest is not None,
        "route_prefix": manifest.route_prefix if manifest else None,
        "health_path": manifest.health_path if manifest else None,
        "docs_url": manifest.docs_url if manifest else None,
        "auth": manifest.auth if manifest else None,
        "timeouts": manifest.timeout_summary() if manifest else {},
        "kong_route": manifest.kong_route_summary() if manifest else {},
        "depends_on": list(manifest.depends_on) if manifest else [],
        "required": getattr(manifest, "required", False),
        "env": manifest.env_summary(dict(os.environ)) if manifest else [],
    }
    if error is not None:
        entry["error"] = error
    return entry


def _register_manifest(
    manifest: PluginManifest,
    seen_names: dict[str, str],
    seen_prefixes: dict[str, str],
) -> str | None:
    """Reject duplicate names / overlapping / reserved prefixes BEFORE mounting.

    Overlap is raw-prefix containment (Kong-accurate), not just first-segment
    equality, so ``/a`` vs ``/ab`` and ``/heal`` vs the built-in ``/health`` are
    both caught (#402 review M1). Returns a human-readable conflict reason, or
    None when the manifest is clear to load. Populates the seen-maps on success.
    """
    prefix = manifest.route_prefix
    for reserved in RESERVED_ROUTE_PREFIXES:
        if prefixes_overlap(prefix, f"/{reserved}"):
            return f"route_prefix {prefix!r} shadows built-in backend route /{reserved}"
    if manifest.name in seen_names:
        return f"duplicate plugin name {manifest.name!r} (already provided by {seen_names[manifest.name]!r})"
    for other_prefix, other_name in seen_prefixes.items():
        if prefixes_overlap(prefix, other_prefix):
            return f"route_prefix {prefix!r} overlaps prefix {other_prefix!r} claimed by {other_name!r}"
    seen_names[manifest.name] = manifest.name
    seen_prefixes[prefix] = manifest.name
    return None


_NO_MANIFEST = " (no plugin.yml)"


def _claim_manifestless_paths(router, seen_prefixes: dict[str, str], name: str) -> None:
    """Record a mounted manifest-less plugin's paths, so a later manifest
    cannot declare a prefix over them (2026-10-08 run, cycle 52)."""
    for route in getattr(router, "routes", []):
        seen_prefixes.setdefault(_literal_prefix(str(getattr(route, "path", ""))), name + _NO_MANIFEST)


def _literal_prefix(path: str) -> str:
    """The part of a route path before its first parameter: `/up/{name}`
    matches /up/open, which a raw-string compare of the whole path missed
    (2026-10-08 run, cycle 70)."""
    return path.split("{", 1)[0]


def _declared_prefix_conflict(path: str, seen_prefixes: dict[str, str]) -> str | None:
    """A declared prefix that a manifest-less path would sit under. Its auth
    and streaming policy would then apply to another plugin's route: an
    `open` streaming prefix let an unauthenticated caller push an unbounded
    body into an `inherit` route (2026-10-08 run, cycle 52)."""
    return next((
        f"manifest-less router path {path!r} overlaps prefix {prefix!r} claimed by {owner!r}"
        for prefix, owner in seen_prefixes.items()
        if not owner.endswith(_NO_MANIFEST) and prefixes_overlap(_literal_prefix(path), prefix)
    ), None)


def _unguarded_route_error(router, manifest: PluginManifest | None) -> str | None:
    """Only APIRoute / APIWebSocketRoute receive the include_router auth
    dependency; a Starlette Route or WebSocketRoute (router.add_route,
    add_websocket_route) was served with no auth under inherit and key-auth
    (2026-10-08 run, cycle 70)."""
    from fastapi.routing import APIRoute, APIWebSocketRoute  # noqa: PLC0415

    if manifest is not None and manifest.auth == "open":
        return None
    raw = [str(getattr(route, "path", "")) for route in getattr(router, "routes", [])
           if not isinstance(route, (APIRoute, APIWebSocketRoute))]
    if not raw:
        return None
    return f"router routes {', '.join(sorted(raw))} are not FastAPI routes, so plugin auth cannot apply to them"


def _router_path_error(router, manifest: PluginManifest | None, seen_prefixes: dict[str, str]) -> str | None:
    """Reject routes that escape a manifest, shadow built-ins, or sit under
    another plugin's declared prefix."""
    unguarded = _unguarded_route_error(router, manifest)
    if unguarded is not None:
        return unguarded
    paths = [str(getattr(route, "path", "")) for route in getattr(router, "routes", [])]
    if manifest is not None:
        prefix = manifest.route_prefix.rstrip("/")
        escaped = [path for path in paths if path != prefix and not path.startswith(f"{prefix}/")]
        if escaped:
            return (
                f"router paths escape declared route_prefix {manifest.route_prefix!r}: "
                f"{', '.join(sorted(escaped))}"
            )
        return None

    for path in paths:
        if path in {"", "/"}:
            return "manifest-less router cannot shadow the built-in root route"
        head = path.strip("/").split("/", 1)[0]
        if "{" in head:
            # Plugins mount before the built-ins, so "/{slug}" would answer
            # /health, /ready, /plugins, ... in registration order.
            return f"manifest-less router path {path!r} has a path parameter in its first segment"
        if head in RESERVED_ROUTE_PREFIXES:
            return f"manifest-less router path {path!r} shadows built-in prefix {head!r}"
        conflict = _declared_prefix_conflict(path, seen_prefixes)
        if conflict is not None:
            return conflict
    return None


#: Inventory error for a package that imports but exposes no ``router``.
_NO_ROUTER = "package exposes no module-level router"


def _load_plugins_from_dir(
    app,
    plugins_dir: Path,
    installed_requirements: set[Path],
    seen_names: dict[str, str],
    seen_prefixes: dict[str, str],
) -> None:
    if not plugins_dir.is_dir():
        return
    try:
        _install_requirements(plugins_dir, installed_requirements)
    except PluginRequirementsInstallError:
        _log.exception("plugin seam: shared plugin requirements failed for %s; skipping root", plugins_dir)
        _record_required_plugins_of_skipped_root(plugins_dir)
        return
    if str(plugins_dir) not in sys.path:
        sys.path.insert(0, str(plugins_dir))
    for entry in sorted(plugins_dir.iterdir()):
        if not (entry.is_dir() and (entry / "__init__.py").is_file()):
            continue

        # Load & validate the optional manifest BEFORE installing requirements
        # or importing, so a malformed manifest fails fast without executing any
        # plugin code (import side effects, pip). A present-but-malformed
        # manifest skips THIS plugin only — it does not degrade to manifest-less
        # loading, and other plugins stay healthy.
        try:
            manifest = load_manifest(entry)
        except PluginManifestError as exc:
            _log.error("%s; skipping plugin", exc)
            PLUGIN_INVENTORY.append(_inventory_entry(entry.name, "error", error=exc.message))
            continue

        if manifest is not None:
            conflict = _register_manifest(manifest, seen_names, seen_prefixes)
            if conflict is not None:
                _log.error("plugin seam: %s; skipping plugin %r", conflict, entry.name)
                PLUGIN_INVENTORY.append(
                    _inventory_entry(manifest.name, "skipped", manifest=manifest, error=conflict)
                )
                continue
            for warning in validate_env(manifest, dict(os.environ)):
                _log.warning("plugin seam: %s", warning)

        try:
            _install_requirements(entry, installed_requirements)
        except PluginRequirementsInstallError:
            _log.exception("plugin seam: requirements failed for plugin %r; skipping plugin", entry.name)
            name = manifest.name if manifest else entry.name
            PLUGIN_INVENTORY.append(
                _inventory_entry(name, "error", manifest=manifest, error="requirements install failed")
            )
            continue
        loaded = sys.modules.get(entry.name)
        loaded_file = getattr(loaded, "__file__", None) if loaded else None
        if loaded is not None and (
            loaded_file is None
            or not Path(loaded_file).resolve().is_relative_to(entry.resolve())
        ):
            # A bare-name import would return the cached backend module (or a
            # same-named plugin from another root) and report it "loaded".
            collision = f"module name {entry.name!r} is already loaded from another location"
            _log.error("plugin seam: %s; skipping plugin %r", collision, entry.name)
            name = manifest.name if manifest else entry.name
            PLUGIN_INVENTORY.append(
                _inventory_entry(name, "skipped", manifest=manifest, error=collision)
            )
            continue
        try:
            module = importlib.import_module(entry.name)
            router = getattr(module, "router", None)
            name = manifest.name if manifest else entry.name
            # Nothing mounted is not "loaded": GET /plugins and the streaming
            # prefixes both trust that status.
            path_error = _NO_ROUTER if router is None else _router_path_error(router, manifest, seen_prefixes)
            if path_error is not None:
                log = _log.warning if router is None else _log.error
                log("plugin seam: %s; skipping plugin %r", path_error, entry.name)
                PLUGIN_INVENTORY.append(_inventory_entry(name, "skipped", manifest=manifest, error=path_error))
                continue
            auth_mode = manifest.auth if manifest is not None else "inherit"
            dependencies = []
            if auth_mode == "inherit":
                dependencies = [Depends(require_backend_principal)]
            elif auth_mode == "key-auth":
                dependencies = [Depends(require_plugin_gateway_key)]
            app.include_router(router, dependencies=dependencies)
            if manifest is None:
                _claim_manifestless_paths(router, seen_prefixes, entry.name)
            _log.info("plugin seam: loaded plugin %r", entry.name)
            PLUGIN_INVENTORY.append(_inventory_entry(name, "loaded", manifest=manifest))
        except Exception:  # one bad plugin must not crash the backend
            _log.exception("plugin seam: failed to load plugin %r", entry.name)
            name = manifest.name if manifest else entry.name
            PLUGIN_INVENTORY.append(
                _inventory_entry(name, "error", manifest=manifest, error="import failed")
            )


def _record_required_plugins_of_skipped_root(plugins_dir: Path) -> None:
    """A root skipped for its shared requirements still reports its required plugins."""
    for entry in sorted(plugins_dir.iterdir()):
        if not (entry.is_dir() and (entry / "__init__.py").is_file()):
            continue
        try:
            child = load_manifest(entry)
        except PluginManifestError:
            continue
        if child is not None and child.required:
            PLUGIN_INVENTORY.append(
                _inventory_entry(child.name, "error", manifest=child, error="shared requirements failed")
            )


def load_plugins(app) -> list[dict]:
    """Discover, validate, and mount plugins; return the plugin inventory.

    The returned list (also available as module-level ``PLUGIN_INVENTORY``) is
    JSON-safe with secret env values masked, suitable for the ``GET /plugins``
    endpoint and generated docs.
    """
    PLUGIN_INVENTORY.clear()
    # #559: prepare the writable install target and put it on sys.path BEFORE
    # any requirements install or plugin import.
    _ensure_plugin_site()
    installed_requirements: set[Path] = set()
    seen_names: dict[str, str] = {}
    seen_prefixes: dict[str, str] = {}
    for plugins_dir in _plugin_roots():
        _load_plugins_from_dir(app, plugins_dir, installed_requirements, seen_names, seen_prefixes)
    missing = [e["name"] for e in PLUGIN_INVENTORY if e.get("required") and e["status"] != "loaded"]
    if missing:
        raise RequiredPluginError("required plugin(s) not loaded: " + ", ".join(sorted(missing)))
    return list(PLUGIN_INVENTORY)


def streaming_auth_modes(inventory: list[dict]) -> dict[str, str]:
    """Auth mode (inherit | key-auth | open) of each streaming prefix, so the
    request-limit middleware can authenticate before the body is read."""
    return {entry["route_prefix"]: entry.get("auth") or "inherit"
            for entry in inventory if entry["route_prefix"] in streaming_prefixes([entry])}


def streaming_prefixes(inventory: list[dict]) -> list[str]:
    """Route prefixes of loaded plugins that declared
    ``kong_route.request_buffering: false``; the request-limit middleware
    streams them instead of applying the 16 MiB default envelope."""
    return [
        entry["route_prefix"] for entry in inventory
        if entry.get("status") == "loaded"
        and (entry.get("kong_route") or {}).get("request_buffering") is False
    ]
