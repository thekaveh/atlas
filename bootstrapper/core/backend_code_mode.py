"""BACKEND_CODE_MODE: run the Backend from a host code bind or from its image (#1042)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Mapping

IMAGE_OVERLAY = "services/backend/compose.image.yml"
_NOT_PLUGIN_CONTENT = {".git", "__pycache__"}


def _is_image_mode(env: Mapping[str, str]) -> bool:
    mode = (env.get("BACKEND_CODE_MODE") or "bind").strip().lower()
    if mode not in ("bind", "image"):
        raise ValueError(f"BACKEND_CODE_MODE must be bind or image, got {mode!r}")
    return mode == "image"


def _image_plugin_root(env: Mapping[str, str], root_dir: Path) -> Path | None:
    """The plugin root that image mode builds in, or None in bind mode."""
    if not _is_image_mode(env):
        return None
    roots = [part.strip() for part in (env.get("BACKEND_PLUGINS_DIR") or "").split(os.pathsep) if part.strip()]
    if len(roots) != 1:
        raise ValueError(
            f"BACKEND_CODE_MODE=image needs one plugin root in BACKEND_PLUGINS_DIR, got {len(roots)}"
        )
    plugin_root = root_dir / roots[0]
    if not plugin_root.is_dir():
        raise ValueError(f"BACKEND_CODE_MODE=image: plugin root {plugin_root} is not a directory")
    return plugin_root


def image_overlay_args(env: Mapping[str, str], root_dir: Path) -> list[str]:
    """Compose ``-f`` arguments of the image-mode overlay; empty in bind mode."""
    return ["-f", IMAGE_OVERLAY] if _image_plugin_root(env, root_dir) else []


def plugin_build_state(env: Mapping[str, str], root_dir: Path) -> dict[str, str]:
    """A digest of the plugin files that image mode builds in; empty in bind mode.

    Compose resolves only the path of the plugin root, so its render cannot show
    that a plugin changed.
    """
    plugin_root = _image_plugin_root(env, root_dir)
    if plugin_root is None:
        return {}
    digest = hashlib.sha256()
    for path in sorted(plugin_root.rglob("*")):
        relative = path.relative_to(plugin_root)
        if not path.is_file() or _NOT_PLUGIN_CONTENT & set(relative.parts):
            continue
        content = hashlib.sha256(path.read_bytes()).hexdigest()
        digest.update(f"{relative.as_posix()}\0{content}\n".encode())
    return {"plugins_sha256": digest.hexdigest()}
