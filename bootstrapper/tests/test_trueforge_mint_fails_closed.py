"""trueforge-init never hands TrueForge the LiteLLM master key (#2280).

A dedicated virtual key is the only credential init may store. Every refused,
late or unusable mint answer must stop init before the provider write. These
tests run the real script under the host's `node`, like the bounds tests.
"""

from __future__ import annotations

import time

import pytest

from tests.test_trueforge_init_bounds import (
    INIT_SCRIPT,
    NODE,
    _assert_active_credential,
    _RotationStack,
    _run_rotation,
)

pytestmark = pytest.mark.skipif(NODE is None, reason="node is required to exercise the init script")

EXISTING_KEY = "sk-legacy-do-not-print"


class _MintStack(_RotationStack):
    """Answers `/key/generate` with a fixed response and records provider writes."""

    def __init__(self, response, delay: float) -> None:
        self.mint_response, self.mint_delay, self.puts = response, delay, []
        super().__init__()

    def generate(self, body):
        time.sleep(self.mint_delay)
        return self.mint_response

    def put(self, body):
        self.puts.append(body["manifest"]["name"])
        return super().put(body)


@pytest.mark.parametrize("response,delay,reason", [
    ((503, {"error": "PRIVATE-RESPONSE-BODY"}), 0.0, "answered 503"),
    ((200, {"key": "sk-too-late-do-not-print"}), 1.5, "timed out"),
    ((200, {"key": ""}), 0.0, "returned no key"),
    ((200, {"token": "PRIVATE-RESPONSE-BODY"}), 0.0, "returned no key"),
    ((200, {"key": 17}), 0.0, "returned no key"),
    ((200, None), 0.0, "returned no key"),
    ((200, b"PRIVATE-RESPONSE-BODY"), 0.0, "invalid JSON response"),
], ids=["rejected", "timeout", "empty", "missing", "not-a-string", "null", "malformed"])
def test_a_failed_mint_stops_init_and_keeps_the_existing_provider_key(response, delay, reason):
    server = _MintStack(response, delay)
    try:
        # _run_rotation also asserts that no fixture credential is printed.
        result = _run_rotation(server, "500" if delay else "5000")
        output = result.stdout + result.stderr
        assert result.returncode != 0
        assert f"trueforge-init: FAILED at litellm key generate: {reason}\n" in result.stderr
        assert "PRIVATE-" not in output and "do-not-print" not in output
        assert server.puts == server.deleted == []
        _assert_active_credential(server, EXISTING_KEY)
    finally:
        server.close()


def test_the_master_key_only_authorizes_litellm_calls():
    """No code path may put the master key anywhere but the management header."""
    uses = [line.strip() for line in INIT_SCRIPT.read_text(encoding="utf-8").splitlines()
            if "LITELLM_MASTER_KEY" in line]
    assert uses == [
        'const LITELLM_MASTER_KEY = process.env.LITELLM_MASTER_KEY || "";',
        "Authorization: `Bearer ${LITELLM_MASTER_KEY}`,",
    ]
