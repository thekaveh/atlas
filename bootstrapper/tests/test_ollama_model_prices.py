"""A consumer prices an Ollama model it adds, and LiteLLM's config carries it (#2437).

Each test follows the real path: manifest, ``.env`` on disk, then litellm-init's
renderer. ``OLLAMA_CUSTOM_MODELS`` must stay a plain name list for its readers.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.consumer_manifest import ConsumerManifestError, load_consumer_config
from tests.test_consumer_doctor import _start_with_manifest
from tests.test_litellm_init_render import _load_init_module

COST_FIELDS = {"input_cost_per_token", "output_cost_per_token"}
QWEN_PRICE = {"input_cost_per_token": 1e-07, "output_cost_per_token": 4e-07}
EMBED_PRICE = {"input_cost_per_token": 2e-08, "output_cost_per_token": 0.0}
PRICED = """name: emporion
model_sidecars:
  ollama:
    - name: qwen3.8:latest
      input_cost_per_token: 1e-7
      output_cost_per_token: 0.0000004
    - llama3.2:latest
    - name: nomic-embed-text
      input_cost_per_token: 2.0e-8
      output_cost_per_token: 0
"""


@pytest.fixture(autouse=True)
def _restore_environ():
    """``_load_init_module`` writes ``os.environ`` directly."""
    saved = os.environ.copy()
    yield
    os.environ.clear()
    os.environ.update(saved)


def _load(root: Path, *bodies: str):
    paths = []
    for index, body in enumerate(bodies):
        path = root / f"consumer-{index}.yml"
        path.write_text(body, encoding="utf-8")
        paths.append(str(path))
    return load_consumer_config(root, explicit_paths=paths)


def _entry(fields: str) -> str:
    return f"name: demo\nmodel_sidecars:\n  ollama:\n    - {{{fields}}}\n"


def _rendered(env: dict) -> dict[str, dict]:
    """model_name -> model_info, as litellm-init renders it from ``env``."""
    mod = _load_init_module({"LLM_PROVIDER_SOURCE": "ollama-container-cpu",
                             "OLLAMA_USER_MODELS": "",
                             "OLLAMA_CUSTOM_MODELS": env.get("OLLAMA_CUSTOM_MODELS", ""),
                             "OLLAMA_CUSTOM_MODEL_PRICES": env.get("OLLAMA_CUSTOM_MODEL_PRICES")})
    return {row["model_name"]: row["model_info"] for row in mod.render_model_list(mod.fetch_active_models())}


def _costs(info: dict) -> dict:
    return {key: value for key, value in info.items() if key in COST_FIELDS}


def test_a_declared_price_reaches_both_aliases_through_env(tmp_path, monkeypatch):
    starter = _start_with_manifest(tmp_path, monkeypatch, PRICED)
    starter._apply_env_user_overlay()
    env = starter.config_parser.parse_env_file()

    rows = _rendered(env)

    assert {name: _costs(info) for name, info in rows.items()} == {
        "ollama/qwen3.8:latest": QWEN_PRICE, "qwen3.8:latest": QWEN_PRICE,
        "ollama/nomic-embed-text": EMBED_PRICE, "nomic-embed-text": EMBED_PRICE,
        "ollama/llama3.2:latest": {}, "llama3.2:latest": {},
    }


def test_the_name_list_stays_plain_for_its_other_readers(tmp_path):
    from services.ollama_localhost import declared_models

    env = _load(tmp_path, PRICED).env_overrides

    assert env["OLLAMA_CUSTOM_MODELS"] == "qwen3.8:latest,llama3.2:latest,nomic-embed-text"
    assert declared_models(env) == ["qwen3.8:latest", "llama3.2:latest", "nomic-embed-text"]


def test_a_name_only_entry_renders_as_before(tmp_path):
    text = _load(tmp_path, "name: demo\nmodel_sidecars:\n  ollama: [llama3.2:latest]\n").env_overrides
    mapping = _load(tmp_path, _entry("name: 'llama3.2:latest'")).env_overrides

    assert text == mapping == {
        "OLLAMA_CUSTOM_MODELS": "llama3.2:latest", "ATLAS_DERIVED_KEYS": "OLLAMA_CUSTOM_MODELS",
    }
    # A blank price key (what .env holds) and a missing one render the same rows.
    assert _rendered(text) == _rendered({**text, "OLLAMA_CUSTOM_MODEL_PRICES": ""})
    assert _costs(_rendered(text)["llama3.2:latest"]) == {}


@pytest.mark.parametrize("value", ["-1", "-1e-7", ".nan", ".inf", "true", "free", "", "[1]",
                                   pytest.param("1" + "0" * 400, id="too-large")])
def test_a_bad_price_names_the_model_the_field_and_the_manifest(tmp_path, value):
    with pytest.raises(ConsumerManifestError) as error:
        _load(tmp_path, _entry(f"name: 'm:1', input_cost_per_token: 0, output_cost_per_token: {value}"))

    message = str(error.value)
    assert all(part in message for part in ("'m:1'", "output_cost_per_token", "consumer-0.yml"))


@pytest.mark.parametrize("fields, expected", [
    ("name: m, input_cost_per_token: 1.0e-7", "needs output_cost_per_token too"),
    ("name: m, output_cost_per_token: 1.0e-7", "needs input_cost_per_token too"),
    ("name: m, input_cost: 1", "unknown field"),
    ("input_cost_per_token: 0, output_cost_per_token: 0", "needs a name"),
    ("name: 'a,b'", "one model"),
])
def test_an_incomplete_entry_is_refused(tmp_path, fields, expected):
    with pytest.raises(ConsumerManifestError, match=expected):
        _load(tmp_path, _entry(fields))


@pytest.mark.parametrize("other", ["qwen3.8", "qwen3.8:latest"])
def test_two_consumers_cannot_price_one_model_differently(tmp_path, other):
    """Ollama reads ``qwen3.8`` as ``qwen3.8:latest``, so both name one model."""
    second = _entry(f"name: '{other}', input_cost_per_token: 9, output_cost_per_token: 9")

    with pytest.raises(ConsumerManifestError) as error:
        _load(tmp_path, PRICED, second)

    message = str(error.value)
    assert all(part in message for part in (f"'{other}'", "consumer-0.yml", "consumer-1.yml"))


def test_consumers_share_an_equal_price_or_one_that_only_one_declares(tmp_path):
    names_only = "name: other\nmodel_sidecars:\n  ollama: [qwen3.8:latest]\n"
    env = _load(tmp_path, names_only, PRICED, PRICED.replace("emporion", "third")).env_overrides

    assert json.loads(env["OLLAMA_CUSTOM_MODEL_PRICES"])["qwen3.8:latest"] == QWEN_PRICE


def test_a_price_covers_the_tagless_spelling(tmp_path):
    """Host auto-import can register ``:latest`` beside a declared bare name."""
    env = _load(tmp_path, _entry("name: phi9, input_cost_per_token: 1, output_cost_per_token: 2")).env_overrides
    rows = _rendered({**env, "OLLAMA_CUSTOM_MODELS": "phi9,phi9:latest,phi9:mini"})

    assert rows["phi9"]["output_cost_per_token"] == rows["phi9:latest"]["output_cost_per_token"] == 2
    assert _costs(rows["phi9:mini"]) == {}


@pytest.mark.parametrize("raw", ["{", "[]", '{"m:1": 3}', '{"m:1": {"input_cost_per_token": 1}}',
                                 '{"m:1": {"input_cost_per_token": NaN, "output_cost_per_token": 1}}'])
def test_a_bad_hand_edited_value_costs_the_price_not_the_model(capsys, raw):
    good = {"ok:1": {"input_cost_per_token": 1, "output_cost_per_token": 1}}
    if raw.endswith("}"):
        raw = json.dumps({**json.loads(raw), **good})
    rows = _rendered({"OLLAMA_CUSTOM_MODELS": "m:1,ok:1", "OLLAMA_CUSTOM_MODEL_PRICES": raw})

    assert _costs(rows["m:1"]) == {}
    assert bool(_costs(rows["ok:1"])) == ("ok:1" in raw)
    assert "OLLAMA_CUSTOM_MODEL_PRICES" in capsys.readouterr().out


def test_removing_the_price_clears_it_and_keeps_the_model(tmp_path, monkeypatch):
    starter = _start_with_manifest(tmp_path, monkeypatch, PRICED)
    starter._apply_env_user_overlay()
    (tmp_path / "atlas.consumer.yml").write_text(
        "name: emporion\nmodel_sidecars:\n  ollama: [qwen3.8:latest]\n", encoding="utf-8")
    starter._apply_env_user_overlay()

    env = starter.config_parser.parse_env_file()
    assert (env["OLLAMA_CUSTOM_MODELS"], env["OLLAMA_CUSTOM_MODEL_PRICES"]) == ("qwen3.8:latest", "")


def test_every_derived_key_is_known_to_preflight_origins_and_the_support_bundle():
    import start
    from core import support_bundle
    from core.consumer_manifest import DERIVED_ENV_KEYS, DERIVED_KEYS_MARKER

    keys = set(DERIVED_ENV_KEYS)
    assert keys == start._PREFLIGHT_DERIVED_KEYS - {DERIVED_KEYS_MARKER}
    assert keys == {key for key, _field in start._DERIVED_KEY_FIELDS}
    assert keys <= set(support_bundle._MANIFEST_FIELDS)


def test_the_price_origin_is_the_manifest_that_sets_it(tmp_path):
    import start

    config = _load(tmp_path, PRICED, "name: other\nmodel_sidecars:\n  ollama: [phi9]\n")

    origins = start._derived_env_origins(config)
    assert origins["OLLAMA_CUSTOM_MODEL_PRICES"].endswith("consumer-0.yml")
    assert origins["OLLAMA_CUSTOM_MODELS"].endswith("consumer-1.yml")
