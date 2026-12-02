"""Port configuration for the launch: conflict checks, the deferred stop and the
port-block move rules (#2208, #2211). AtlasStarter inherits these methods.
"""

from __future__ import annotations

from typing import Optional
from core.config_parser import DEFAULT_BASE_PORT


def _ascii_int(raw: str):
    """ASCII digits as an int, else None (`"²".isdigit()` is true)."""
    raw = (raw or "").strip()
    return int(raw) if raw.isascii() and raw.isdigit() else None


class PortConfigurationMixin:
    """Methods AtlasStarter inherits (#2211)."""

    def handle_port_configuration(self, base_port: Optional[int], *, stop_now: bool = True) -> bool:
        """Handle port configuration and updates.

        ``stop_now=False`` is the launch's configure-ports stage (#2208). A running
        stack that must move is then stopped later, by
        ``stop_previous_instance_for_ports``, after every validating stage and the
        summary confirm. Ports are still written now, because later stages read them.
        """
        # No --base-port flag: preserve the BASE_PORT already configured in
        # .env (e.g. from an earlier --base-port 64000 run) instead of
        # silently rewriting every *_PORT back to the default layout. This
        # mirrors the TUI path's fallback in ui/textual/integration.py.
        if base_port is None:
            current = (self.config_parser.parse_env_file()
                       .get('BASE_PORT', '') or '').strip()
            if current.lower() == "auto":
                # Defensive: a manifest BASE_PORT=auto is normally resolved to a
                # concrete value by _resolve_auto_base_port_override during the
                # env-overlay merge; if it ever reaches here unresolved, pick a
                # free block rather than int()-failing to the default 63000.
                base_port = self.port_manager.auto_base_port() or DEFAULT_BASE_PORT
            else:
                try:
                    base_port = int(current)
                except ValueError:
                    base_port = DEFAULT_BASE_PORT

        base_port = self._reresolve_auto_block(base_port)

        # Validate base port
        if not self.port_manager.validate_base_port(base_port):
            offsets = self.port_manager.port_offsets()
            max_offset = max(offsets.values()) if offsets else 0
            self.banner.show_status_message(
                f"Invalid base port: {base_port}. Must be between 1024 and "
                f"{65535 - max_offset}",
                "error"
            )
            return False
            
        # Check for port conflicts
        conflicts = self.port_manager.get_port_conflicts(base_port)
        if conflicts or self._port_block_moves(base_port):
            # Our own containers hold the ports, or the block moves: a moved
            # block re-publishes every container, and a targeted warm start
            # would leave a now-disabled service running on its old ports.
            stop_completed = False
            if self.docker_manager.are_project_containers_running():
                # Decide before anything is stopped: a conflicting port held by
                # a process or container that is not this project's would
                # survive the stop, so the start would abort with the stack
                # already down (2026-11-28 incident).
                held = self._ports_held_outside_project(conflicts)
                if held:
                    self.banner.show_status_message("Port conflicts detected:", "warning")
                    for port_var, port in conflicts.items():
                        if port in held:
                            self.banner.show_status_message(
                                f"  • {port_var}: Port {port} is {held[port]}", "warning"
                            )
                    self.banner.show_status_message(
                        "  Nothing was stopped. Stop the process holding these ports, "
                        "or choose another base port with --base-port.",
                        "warning",
                    )
                    return False

                if not stop_now:
                    # The stop waits for every validating stage and the summary
                    # confirm (#2208). The ports are written now, as the rest of
                    # the configuration reads them.
                    self._deferred_port_stop = base_port
                    return self.port_manager.update_env_ports(base_port)

                if not self._stop_running_stack():
                    return False
                stop_completed = True

                # Re-check ports after cleanup, waiting for Docker to
                # release the ports it just unpublished (#1438).
                conflicts = self.port_manager.conflicts_after_release(base_port)

            elif conflicts and getattr(self, "project_stopped_this_run", False):
                # A cold start stopped the stack before this check; wait for
                # Docker to release its ports as the warm path does.
                conflicts = self.port_manager.conflicts_after_release(base_port)

            # If conflicts remain, show the original error
            if conflicts:
                self._report_port_conflicts(conflicts, stop_completed)
                return False

        # Update ports in .env file
        if not self.port_manager.update_env_ports(base_port):
            return False

        return True

    def stop_previous_instance_for_ports(self) -> bool:
        """Run the stop that configure-ports deferred (#2208).

        The launch runs this stage after every validating stage and, in the
        linear flow, after the summary confirm. A launch that deferred no stop
        returns True without touching Docker.
        """
        base_port = self._deferred_port_stop
        if base_port is None:
            return True
        self._deferred_port_stop = None
        if not self._stop_running_stack():
            return False
        conflicts = self.port_manager.conflicts_after_release(base_port)
        if conflicts:
            self._report_port_conflicts(conflicts, stop_completed=True)
            return False
        return True

    def _report_port_conflicts(self, conflicts: dict, stop_completed: bool) -> None:
        """Explain the ports still in conflict and suggest a free base port."""
        self.banner.show_status_message("Port conflicts detected:", "warning")
        if stop_completed:
            self.banner.show_status_message(
                "  (the previous instance was stopped above and stays down)",
                "warning",
            )
        for port_var, port in conflicts.items():
            self.banner.show_status_message(
                f"  • {port_var}: Port {port} is already in use", "warning"
            )

        # Suggest alternative base port
        suggested_port = self.port_manager.suggest_available_base_port()
        if suggested_port:
            self.banner.show_status_message(
                f"Suggested available base port: {suggested_port}",
                "info"
            )

    def _ports_held_outside_project(self, conflicts: dict) -> dict[int, str]:
        """{port: reason} for each conflicting port that a stop of this project
        would not free (see DockerManager.unattributed_port_holders)."""
        if not conflicts:
            return {}
        return self.docker_manager.unattributed_port_holders(conflicts.values())

    def _port_block_moves(self, base_port: int) -> bool:
        """Whether `.env`'s ports differ from ``base_port``'s block: a
        --base-port change, or a hand-edited BASE_PORT whose *_PORT values
        still name the old block the running containers publish."""
        env = self.config_parser.parse_env_file()
        current = (env.get('BASE_PORT', '') or '').strip()
        # ASCII only: "²".isdigit() is true but int("²") raises, which
        # crashed the start where handle_port_configuration falls back.
        if _ascii_int(current) not in (None, base_port):
            return True
        target = self.port_manager.calculate_port_assignments(base_port)
        # A *_PORT pinned in .env.user / a consumer manifest is merged into
        # .env on every start and reset by update_env_ports; it is not a
        # move, and counting it tore the stack down on every warm start.
        pinned = set(getattr(self, "_env_user_keys", None) or ())
        return any(
            _ascii_int(str(env.get(var, ''))) not in (None, port)
            for var, port in target.items() if var not in pinned
        )

    def _stop_running_stack(self) -> bool:
        """Stop this project's containers; False when the stop failed."""
        self.banner.show_status_message(
            "Previous instance detected — stopping existing containers...",
            "info"
        )
        stop_result = self.docker_manager.stop_services(
            remove_volumes=False, remove_orphans=True
        )
        if stop_result != 0:
            self.banner.show_status_message("Failed to stop previous instance", "error")
            return False

        self.banner.show_status_message("Previous instance stopped successfully", "success")
        self.stopped_previous_instance = True
        return True
