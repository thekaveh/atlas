"""Automatic base-port selection for `auto` blocks and the wizard (#2211).
AtlasStarter inherits these methods.
"""

from __future__ import annotations

from typing import Dict, Optional
from core.config_parser import DEFAULT_BASE_PORT, DEFAULT_PROJECT_NAME


def _declared_sources(values: dict) -> dict:
    """The ``*_SOURCE`` entries of a consumer manifest's env, which the auto
    port probe must see before they reach .env (#1391)."""
    return {key: value for key, value in values.items() if key.endswith("_SOURCE") and value}


def _parsed_base_port(raw: str) -> Optional[int]:
    """BASE_PORT as start parses it (strip + int(), so `+64000` / `64_000`
    count); None for blank, `auto` or unparseable."""
    try:
        return int(raw.strip())
    except ValueError:
        return None


class AutoBasePortMixin:
    """Methods AtlasStarter inherits (#2211)."""

    def _resolve_auto_base_port_override(self, overrides: Dict[str, str], project_context=None) -> Dict[str, str]:
        """Resolve a manifest ``BASE_PORT: auto`` to a concrete, **durable** free
        block (returns a new dict; non-auto overrides are returned unchanged).

        Manifest ``auto`` means "give this consumer a stable free BASE_PORT
        block". It resolves to the first wholly-free ``BASE_PORT+0..N`` block —
        which skips the default 63000 AND any block whose ports are in use by
        another running stack, so several consumers started in turn each land on
        a **distinct** block. The resolved value is persisted to ``.env`` and
        **kept** on later starts (a previously-resolved non-default block is
        reused as-is, so a warm restart never moves and never mistakes its own
        running containers for another stack's). A cold start (regenerated
        ``.env`` → default) re-resolves, still skipping occupied blocks.

        Unlike the one-off ``--base-port auto`` CLI flag (which resolves fresh
        every time it is passed), the manifest form is committed and must be
        stable — that is the whole point of pinning identity in the manifest.
        """
        if str(overrides.get("BASE_PORT", "")).strip().lower() != "auto":
            return overrides
        self._durable_auto_manifest = True
        if (project_context or {}).get("explicit_base") is not None:
            return {**overrides, "BASE_PORT": str(project_context["explicit_base"])}
        current = (self.config_parser.parse_env_file().get("BASE_PORT", "") or "").strip()
        in_use = False
        try:
            current_int: Optional[int] = int(current)
        except ValueError:
            current_int = None
        if (
            current_int is not None
            and current_int != DEFAULT_BASE_PORT
            and self.port_manager.validate_base_port(current_int)
        ):
            # Durable keep — but only when the block is actually OURS to keep.
            # Several consumers resolving `auto` at different times (while the
            # others are down) can each persist the SAME "first free" block;
            # the first to start binds it and every later stack must re-resolve
            # or refuse to boot (#727 composed-run finding). Distinguish:
            #   block free                     → keep (durable, incl. cold)
            #   occupied + our containers up   → keep (warm restart)
            #   occupied + no containers of ours → FOREIGN stack: re-resolve
            in_use = self.port_manager.check_port_range_availability(
                current_int, _declared_sources(overrides)
            )
            if not in_use or self._can_keep_auto_block(overrides, project_context):
                resolved = current_int  # durable: keep this consumer's block
            else:
                self.banner.show_status_message(
                    f"BASE_PORT=auto: persisted block {current_int} is bound by "
                    f"another stack on this host — re-resolving to a free block "
                    f"(the prior block was not ours to keep).",
                    "warning",
                )
                resolved = self.port_manager.auto_base_port(source_overrides=_declared_sources(overrides))
                self.base_port_auto_chosen = resolved is not None
                if resolved is None:
                    self.banner.show_status_message(
                        "BASE_PORT=auto could not find a free port block; keeping "
                        f"{current_int} (expect bind conflicts).",
                        "warning",
                    )
                    resolved = current_int
        else:
            resolved = self.port_manager.auto_base_port(source_overrides=_declared_sources(overrides))
            self.base_port_auto_chosen = resolved is not None
            if resolved is None:
                self.banner.show_status_message(
                    "BASE_PORT=auto could not find a free port block; using the "
                    f"default {DEFAULT_BASE_PORT}. Set an explicit BASE_PORT.",
                    "warning",
                )
                resolved = DEFAULT_BASE_PORT
        project = self._auto_port_project(overrides, project_context)
        previous = (project_context or {}).get("previous_project")
        self._durable_auto_project = previous if resolved == current_int and in_use and previous else project
        merged = dict(overrides)
        merged["BASE_PORT"] = str(resolved)
        return merged

    def _auto_port_project(self, overrides, context=None) -> str:
        """Resolve identity without writing it or introducing a consumer pin."""
        from core.config_parser import normalize_project_name

        context = context or {}
        project = (context.get("requested_project") or overrides.get("PROJECT_NAME")
                   or context.get("overlay_project") or context.get("fallback_project")
                   or self.config_parser.parse_env_file().get("PROJECT_NAME")
                   or DEFAULT_PROJECT_NAME)
        return normalize_project_name(project)

    def resolve_wizard_base_port(self, sources, options) -> None:
        """Finalize only port intent; never replay consumer sources, keys or models."""
        intent = options.get("base_port_intent")
        if intent == "numeric":
            self.base_port_auto_chosen = False
        elif options.get("base_port_auto"):
            self.base_port_auto_chosen = True
        elif getattr(self, "_durable_auto_manifest", False):
            context = {"requested_project": options.get("project_name"),
                       "previous_project": getattr(self, "_durable_auto_project", None)}
            declared = {key.upper(): value for key, value in sources.items()}
            resolved = self._resolve_auto_base_port_override({**declared, "BASE_PORT": "auto"}, context)
            options["base_port"] = int(resolved["BASE_PORT"])

    def _setup_port_context(self, base_port, project_name) -> dict:
        """Capture the saved block's identity before replacement or overlays."""
        prior_env = self.config_parser.parse_env_file()
        if base_port is not None and not getattr(self, "_cli_base_port_auto", False):
            self.base_port_auto_chosen = False
        return {"requested_project": project_name,
                "previous_project": (prior_env.get("PROJECT_NAME") or "").strip().lower(),
                "explicit_base": base_port}

    def _rebase_backfilled_ports(self, groups):
        """Seed newly backfilled *_PORT keys on this stack's BASE_PORT block:
        .env.example carries the default 63000 layout, which a headless
        `env backfill` + compose/doctor/endpoints run would otherwise use."""
        # Decoded like every reader (quotes, `export`, last assignment wins).
        base_port = _parsed_base_port(self.config_parser.parse_env_file().get("BASE_PORT", "") or "")
        if base_port is None or not self.port_manager.validate_base_port(base_port):
            return groups
        assignments = self.port_manager.calculate_port_assignments(base_port)
        return [
            (section, [
                (context, key, str(assignments[key]) if key in assignments else value)
                for context, key, value in entries
            ])
            for section, entries in groups
        ]

    def _reresolve_auto_block(self, base_port: int) -> int:
        """An `auto` block was probed before the profile, the consumer
        manifest and the CLI flags had all written their *_SOURCE values. If a
        service they enable now finds its port taken, choose again with the
        sources in .env, before a running stack is stopped for a block this
        launch would then refuse (2026-10-08 run, cycle 75)."""
        if not self.base_port_auto_chosen:
            return base_port
        if not self.port_manager.check_port_range_availability(base_port):
            return base_port
        fresh = self.port_manager.auto_base_port()
        if fresh is None or fresh == base_port:
            return base_port
        self.banner.show_status_message(
            f"BASE_PORT=auto: block {base_port} has a port in use by a service "
            f"this launch enables; using {fresh} instead.",
            "warning",
        )
        return fresh
