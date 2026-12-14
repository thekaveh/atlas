"""Consumer-scoped LiteLLM keys (#682, stage 1).

Generates one scoped LiteLLM key per consumer into ``.env`` (blank-only) and
exports a reference to it. Provisioning the key in LiteLLM is stage 2 (#2321);
rotation is stage 3 (#2320).
"""

from __future__ import annotations

from utils.key_generator import _cli_safe_token_urlsafe


def _generate_key_value() -> str:
    """Consumer LiteLLM virtual key value: ``sk-atlas-`` + 32 URL-safe chars."""
    return f"sk-atlas-{_cli_safe_token_urlsafe(32)}"


class ConsumerLitellmKeysMixin:
    """Finalize manifest-declared consumer LiteLLM keys for ``AtlasStarter``."""

    def _finalize_consumer_litellm_keys(self) -> bool:
        """Write the generated consumer key values and their ``_VAR`` references.

        Idempotent: values are generated only when blank, and stale
        ``ATLAS_LITELLM_KEY_*`` references are cleared before the current set is
        re-emitted, so a removed consumer leaves no dangling reference.
        """
        from core.consumer_manifest import LITELLM_KEY_EXPORT_PREFIX

        try:
            config = self.config_parser.load_consumer_config()
        except Exception as exc:  # ConsumerManifestError etc. — surface + fail
            self.banner.show_status_message(
                f"Consumer LiteLLM key manifest error: {exc}", "error"
            )
            return False

        self._remove_env_keys_by_prefix(LITELLM_KEY_EXPORT_PREFIX)
        if not config.litellm_keys:
            return True

        tokens = [declared.key for declared in config.litellm_keys]
        self._generate_consumer_litellm_keys(tokens)
        self._merge_env_file_overrides({
            f"{LITELLM_KEY_EXPORT_PREFIX}{declared.key}_VAR": declared.env_var
            for declared in config.litellm_keys
        })
        self.banner.show_status_message(
            f"  • Provisioned {len(config.litellm_keys)} consumer LiteLLM key(s)",
            "info",
        )
        return True

    def _generate_consumer_litellm_keys(self, tokens) -> None:
        """Write ``LITELLM_<TOKEN>_API_KEY`` only where it is blank (#682).

        Stage 2 provisions this exact value in LiteLLM, so a re-run never
        mints a second key.
        """
        for token in tokens:
            env_var = f"LITELLM_{token}_API_KEY"
            if not self.key_generator.get_current_env_value(env_var):
                self.key_generator.update_env_key(env_var, _generate_key_value())
