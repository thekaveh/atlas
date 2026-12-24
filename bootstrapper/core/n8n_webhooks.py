"""Post-seed checks of consumer n8n webhooks (#412, #2254).
AtlasStarter inherits these methods.
"""

from __future__ import annotations


def _n8n_disabled(env: "dict[str, str]") -> bool:
    """True only for an explicit ``N8N_SOURCE=disabled``. A missing value means
    the manifest default (container), as for ``MINIO_SOURCE`` in consumer storage."""
    return str(env.get("N8N_SOURCE") or "container").strip().lower() == "disabled"


def _n8n_seed_expected(consumer_config, env: "dict[str, str]") -> bool:
    """Whether the one-shot ``n8n-seed`` runs: workflows are declared and n8n is
    not disabled (the overlay is dropped then)."""
    return bool(consumer_config.n8n_workflows) and not _n8n_disabled(env)


def _n8n_probe_expected(consumer_config, env: "dict[str, str]") -> bool:
    """Whether the seed runs and a declared webhook has ``probe: true``."""
    return _n8n_seed_expected(consumer_config, env) and any(
        webhook.probe for wf in consumer_config.n8n_workflows for webhook in wf.webhooks
    )


class N8nWebhooksMixin:
    """Make consumer webhooks live after the seed, then check them."""

    def _reactivate_n8n_if_needed(self) -> bool:
        """Restart n8n when a consumer webhook needs it, then run the probes.
        The linear flow and the TUI both call this before they commit a start."""
        if not self._restart_n8n_for_webhooks():
            return False
        return self._probe_n8n_webhooks()

    def _probe_n8n_webhooks(self) -> bool:
        """Run ``n8n-seed --probe`` when a declared webhook has ``probe: true``.
        A route that another workflow has, or a wrong status, fails the start."""
        try:
            consumer = self.config_parser.load_consumer_config()
            if not _n8n_probe_expected(consumer, self.config_parser.parse_env_file()):
                return True
            self.banner.show_status_message("Probing consumer n8n webhook(s)...", "info")
            result = self.docker_manager.execute_compose_command(
                ["run", "--rm", "--no-deps", "n8n-seed", "--probe"]
            )
        except Exception as exc:  # noqa: BLE001 — launch must convert to a verdict
            self.banner.show_status_message(
                f"Could not run the n8n webhook probe: {exc}", "error"
            )
            return False
        if result != 0:
            self.banner.show_status_message(
                "n8n webhook probe failed; see the n8n-seed output above.", "error"
            )
            return False
        return True
