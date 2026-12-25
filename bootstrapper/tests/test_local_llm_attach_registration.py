"""#1211: litellm-init registers the user's own OpenAI-compatible host server."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.config_parser import ConfigParser
from services.service_config import ServiceConfig
from tests.shared_helpers import load_litellm_init_module

ROOT = Path(__file__).resolve().parents[2]
ENDPOINT = "http://host.docker.internal:1234"
MODEL = "qwen/qwen3-8b"


@pytest.fixture
def attach(monkeypatch: pytest.MonkeyPatch):
    """Build the entry for one environment, on top of a working attach."""

    def entry(**overrides: str):
        settings = {"SOURCE": "localhost", "ENDPOINT": ENDPOINT, "MODEL": MODEL, "API_KEY": ""}
        for name, value in {**settings, **overrides}.items():
            monkeypatch.setenv(f"LOCAL_LLM_ATTACH_{name}", value)
        return load_litellm_init_module().local_llm_attach_model_entry()

    return entry


@pytest.mark.parametrize(
    "overrides",
    [{"SOURCE": "disabled"}, {"SOURCE": " DISABLED "}, {"ENDPOINT": ""}, {"MODEL": " "}],
    ids=["disabled", "disabled-padded", "no-endpoint", "no-model"],
)
def test_nothing_is_registered_without_a_source_endpoint_and_model(attach, overrides) -> None:
    assert attach(**overrides) is None


def test_the_alias_is_the_servers_own_model_id(attach) -> None:
    entry = attach()

    assert entry["model_name"] == MODEL
    assert entry["litellm_params"] == {
        "model": f"openai/{MODEL}",
        "api_base": f"{ENDPOINT}/v1",
        "api_key": "sk-noauth",
    }
    assert entry["model_info"]["mode"] == "chat"


def test_a_key_is_referenced_and_never_written(attach) -> None:
    entry = attach(API_KEY="lm-studio-secret")

    assert entry["litellm_params"]["api_key"] == "os.environ/LOCAL_LLM_ATTACH_API_KEY"
    assert "lm-studio-secret" not in repr(entry)


def test_render_config_appends_the_entry(attach, monkeypatch: pytest.MonkeyPatch) -> None:
    attach()
    monkeypatch.setenv("HERMES_SOURCE", "disabled")
    monkeypatch.setenv("LIGHTRAG_SOURCE", "disabled")
    monkeypatch.setenv("ATLAS_CATALOG_DIR", str(ROOT / "bootstrapper/utils"))

    config = load_litellm_init_module().render_config([])
    assert MODEL in [row.get("model_name") for row in config["model_list"]]


@pytest.mark.parametrize(
    ("source", "port", "endpoint"),
    [
        ("localhost", "8080", "http://host.docker.internal:8080"),
        ("localhost", "", ENDPOINT),
        ("disabled", "8080", ""),
    ],
)
def test_the_endpoint_is_always_on_the_docker_host(
    tmp_path: Path, source: str, port: str, endpoint: str
) -> None:
    parser = ConfigParser(str(ROOT))
    parser.env_file_path = tmp_path / ".env"
    parser.env_file_path.write_text(f"LOCAL_LLM_ATTACH_LOCALHOST_PORT={port}\n", encoding="utf-8")
    config = ServiceConfig(parser)
    config.service_sources = {"LOCAL_LLM_ATTACH_SOURCE": source}
    config.localhost_host = "host.docker.internal"

    assert config._generate_local_llm_attach_config() == {
        "LOCAL_LLM_ATTACH_ENDPOINT": endpoint,
        "LOCAL_LLM_ATTACH_SCALE": "0",
    }
