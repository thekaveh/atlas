"""Direct tests of the helpers #2293 split out of load_consumer_config.

Key validation and the env pin merge are now testable without a full manifest.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from core.consumer_env import merge_env_block
from core.consumer_schema import ConsumerManifestError, validate_top_level_keys


def test_a_misspelled_top_level_key_is_rejected_with_the_allowed_list():
    with pytest.raises(ConsumerManifestError) as info:
        validate_top_level_keys({"name": "demo", "evn": {}}, "demo.yml")
    message = str(info.value)
    assert "['evn']" in message and "'env'" in message and "(demo.yml)" in message


def test_known_top_level_keys_pass():
    validate_top_level_keys({"name": "demo", "env": {}, "storage": {}}, "demo.yml")


def test_env_file_merges_before_env_values_and_a_pin_keeps_its_reason(tmp_path: Path):
    """env.file is read first; a key that env.values sets to another value is a
    conflict, not a silent override. A pin's reason is kept, trimmed."""
    (tmp_path / "overlay.env").write_text("SHARED=from-file\nFILE_ONLY=1\n", encoding="utf-8")
    manifest = tmp_path / "atlas.consumer.yml"
    overrides: dict[str, str] = {}
    origins: dict[str, str] = {}
    reasons: dict[str, str] = {}

    with pytest.raises(ConsumerManifestError, match="conflicting"):
        merge_env_block(
            {"file": "overlay.env", "values": {"SHARED": {"value": "from-values", "reason": "pinned"}}},
            manifest, (overrides, origins, reasons),
        )

    overrides, origins, reasons = {}, {}, {}
    merge_env_block(
        {"file": "overlay.env", "values": {"PINNED": {"value": True, "reason": "  needed by CI  "}}},
        manifest, (overrides, origins, reasons),
    )
    assert overrides == {"SHARED": "from-file", "FILE_ONLY": "1", "PINNED": "true"}
    assert origins["SHARED"] == str(tmp_path / "overlay.env") and origins["PINNED"] == str(manifest)
    assert reasons == {"PINNED": "needed by CI"}
