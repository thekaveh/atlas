"""Consumer-scoped LiteLLM keys (#682, stage 1).

Declaration, generation, finalize, and export. The tests live here rather than
in test_consumer_manifest.py and test_endpoints_export.py, which sit at the
600-logical-line ceiling of the maintenance baseline (see #2336).
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from core.consumer_litellm_keys import ConsumerLitellmKeysMixin
from core.consumer_manifest import ConsumerManifestError, load_consumer_config
from core.endpoints_contract import build_export
from start import _doctor_check_endpoints
from utils.key_generator import KeyGenerator


def _write_root(root: Path) -> None:
    (root / ".env.example").write_text("PROJECT_NAME=atlas\n", encoding="utf-8")


def _write_manifest(root: Path, name: str, body: str) -> Path:
    import textwrap

    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    manifest = d / "atlas.consumer.yml"
    manifest.write_text(f"name: {name}\n" + textwrap.dedent(body), encoding="utf-8")
    return manifest


class _Starter(ConsumerLitellmKeysMixin):
    """Minimal stand-in for AtlasStarter: the methods finalize calls."""

    def __init__(self, config, keygen: KeyGenerator) -> None:
        self.config_parser = SimpleNamespace(load_consumer_config=lambda: config)
        self.key_generator = keygen
        self.banner = SimpleNamespace(show_status_message=lambda *a, **k: None)
        self.removed: list[str] = []

    def _remove_env_keys_by_prefix(self, prefix: str) -> None:
        self.removed.append(prefix)

    def _merge_env_file_overrides(self, overrides: dict[str, str]) -> None:
        for name, value in overrides.items():
            self.key_generator.update_env_key(name, value)


def _env_pairs(env_file: Path) -> dict[str, str]:
    return dict(
        line.partition("=")[::2] for line in env_file.read_text(encoding="utf-8").splitlines()
    )


def test_finalize_writes_generated_value_and_reference(tmp_path: Path) -> None:
    _write_root(tmp_path)
    manifest = _write_manifest(tmp_path, "rag-showcase", "litellm_key:\n  models: [qwen3-chat]\n")
    config = load_consumer_config(tmp_path, explicit_paths=[str(manifest)])
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    starter = _Starter(config, KeyGenerator(root_dir=str(tmp_path)))

    assert starter._finalize_consumer_litellm_keys() is True
    assert starter.removed == ["ATLAS_LITELLM_KEY_"]
    written = _env_pairs(env_file)
    assert written["ATLAS_LITELLM_KEY_RAG_SHOWCASE_VAR"] == "LITELLM_RAG_SHOWCASE_API_KEY"
    assert written["LITELLM_RAG_SHOWCASE_API_KEY"].startswith("sk-atlas-")


def test_second_finalize_run_keeps_the_existing_key_value(tmp_path: Path) -> None:
    _write_root(tmp_path)
    manifest = _write_manifest(tmp_path, "rag-showcase", "litellm_key: {}\n")
    config = load_consumer_config(tmp_path, explicit_paths=[str(manifest)])
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    starter = _Starter(config, KeyGenerator(root_dir=str(tmp_path)))

    assert starter._finalize_consumer_litellm_keys() is True
    first = _env_pairs(env_file)["LITELLM_RAG_SHOWCASE_API_KEY"]
    assert starter._finalize_consumer_litellm_keys() is True
    assert _env_pairs(env_file)["LITELLM_RAG_SHOWCASE_API_KEY"] == first


def test_generation_never_overwrites_a_filled_value(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("LITELLM_RAG_SHOWCASE_API_KEY=sk-kept\n", encoding="utf-8")
    keygen = KeyGenerator(root_dir=str(tmp_path))
    _Starter(None, keygen)._generate_consumer_litellm_keys(["RAG_SHOWCASE"])
    assert keygen.get_current_env_value("LITELLM_RAG_SHOWCASE_API_KEY") == "sk-kept"


def _load(tmp_path: Path, body: str, name: str = "rag-showcase") -> object:
    _write_root(tmp_path)
    manifest = _write_manifest(tmp_path, name, body)
    return load_consumer_config(tmp_path, explicit_paths=[str(manifest)])


def test_declared_key_names_env_var_and_models(tmp_path: Path) -> None:
    config = _load(tmp_path, "litellm_key:\n  models: [qwen3-chat, qwen3-chat]\n")
    assert len(config.litellm_keys) == 1
    key = config.litellm_keys[0]
    assert key.consumer == "rag-showcase"
    assert key.key == "RAG_SHOWCASE"
    assert key.env_var == "LITELLM_RAG_SHOWCASE_API_KEY"
    assert key.models == ("qwen3-chat",)


def test_empty_block_means_all_models(tmp_path: Path) -> None:
    assert _load(tmp_path, "litellm_key: {}\n").litellm_keys[0].models == ()


def test_absent_block_declares_no_keys(tmp_path: Path) -> None:
    assert _load(tmp_path, "").litellm_keys == ()


def test_unknown_field_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConsumerManifestError):
        _load(tmp_path, "litellm_key:\n  scope: all\n")


def test_two_consumers_on_one_id_are_rejected(tmp_path: Path) -> None:
    _write_root(tmp_path)
    a = _write_manifest(tmp_path, "rag-showcase", "litellm_key: {}\n")
    b = _write_manifest(tmp_path, "rag_showcase", "litellm_key: {}\n")
    with pytest.raises(ConsumerManifestError, match="more than one consumer"):
        load_consumer_config(tmp_path, explicit_paths=[str(a), str(b)])


_EXPORT_ENV = {
    "ATLAS_LITELLM_KEY_RAG_SHOWCASE_VAR": "LITELLM_RAG_SHOWCASE_API_KEY",
    "LITELLM_RAG_SHOWCASE_API_KEY": "sk-atlas-secret-value",
}


def _export(env: dict, *, with_secrets: bool) -> dict:
    return {f.name: f.value for f in build_export(env, with_secrets=with_secrets)}


def test_default_export_carries_reference_not_value() -> None:
    out = _export(_EXPORT_ENV, with_secrets=False)
    assert out["ATLAS_LITELLM_KEY_RAG_SHOWCASE_VAR"] == "LITELLM_RAG_SHOWCASE_API_KEY"
    assert "ATLAS_LITELLM_KEY_RAG_SHOWCASE" not in out
    assert not any(v.startswith("sk-atlas-") for v in out.values())


def test_with_secrets_export_adds_value_under_base_name() -> None:
    out = _export(_EXPORT_ENV, with_secrets=True)
    assert out["ATLAS_LITELLM_KEY_RAG_SHOWCASE"] == "sk-atlas-secret-value"


def test_reference_outside_litellm_namespace_is_not_exported() -> None:
    env = {
        "ATLAS_LITELLM_KEY_RAG_SHOWCASE_VAR": "OPENAI_API_KEY",
        "OPENAI_API_KEY": "sk-other",
    }
    out = _export(env, with_secrets=True)
    assert not any(k.startswith("ATLAS_LITELLM_KEY_") for k in out)
    assert "sk-other" not in out.values()


def test_doctor_endpoints_check_never_shows_a_key_value() -> None:
    from types import SimpleNamespace

    env = {"LITELLM_BASE_URL": "http://litellm:4000", **_EXPORT_ENV}
    starter = SimpleNamespace(config_parser=SimpleNamespace(parse_env_file=lambda: env))
    assert "sk-atlas-secret-value" not in str(_doctor_check_endpoints(starter))
