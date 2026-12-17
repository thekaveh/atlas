"""Central feature flags — single source of truth for optional UI features.

Kept deliberately dependency-free so any layer (utils, ui, core) can import it
without risking an import cycle.
"""
from __future__ import annotations

import os

_FALSEY = {"", "0", "false", "no", "off"}


def _env_truthy(name: str) -> bool | None:
    """Tri-state read of an env var: ``None`` when unset/blank, else the parsed
    boolean (anything not in ``_FALSEY`` is truthy)."""
    raw = os.environ.get(name)
    if raw is None:
        return None
    v = raw.strip().lower()
    if v == "":
        return None
    return v not in _FALSEY


# --- Atlas startup artwork (opening splash + linear hero) --------------------
# ATLAS_SPLASH is a supported permanent setting. The compiled-in default is off,
# because the block-art was judged too coarse at real terminal sizes. Set
# ATLAS_SPLASH=1 (truthy enables, falsey disables) to turn on the TUI splash
# (``AtlasSplash``) and the linear / ``--no-tui`` hero (``BannerDisplay.show_hero``).
# When enabled, ``--no-splash`` / ``ATLAS_NO_SPLASH``, terminal width and a
# missing artwork file still suppress it.
_SPLASH_DEFAULT = False


def splash_enabled() -> bool:
    """Whether Atlas startup artwork (splash overlay + linear hero) is enabled
    at all. ``ATLAS_SPLASH`` overrides the compiled-in default when set."""
    override = _env_truthy("ATLAS_SPLASH")
    return _SPLASH_DEFAULT if override is None else override
