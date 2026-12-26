"""Offline contracts for the LightRAG query-profile plugin example (#2311)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

import jsonschema
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "examples/lightrag-profile-plugin/rag_profiles"


def _profile(alias, consumer, **fields):
    return {"name": alias, "litellm_alias": alias, "consumer": consumer, **fields}


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("rag_profiles_example", PLUGIN / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    registry = {"version": 1, "profiles": [
        _profile("graph-wide", "showcase", mode="local", top_k=30, revision="abc"),
        _profile("graph-naive", "showcase", mode="naive", enable_rerank=False),
        _profile("foreign-alias", "other", mode="mix"),
    ]}
    path = tmp_path / "profiles.json"
    path.write_text(json.dumps(registry), encoding="utf-8")
    monkeypatch.setenv("LIGHTRAG_QUERY_PROFILES_FILE", str(path))
    monkeypatch.setenv("PROFILE_PLUGIN_CONSUMER", "showcase")
    module.sent = []

    async def fake_query(payload):
        module.sent.append(payload)
        return "graph answer"

    monkeypatch.setattr(module, "run_query", fake_query)
    return module


def _ask(module, model, content="What is RAG?", stream=False):
    history = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "reply"}]
    request = module.ChatRequest(model=model, stream=stream,
                                 messages=[*history, {"role": "user", "content": content}])
    return asyncio.run(module.completions(request))


def test_the_manifest_matches_the_schema_and_the_router(plugin):
    manifest = yaml.safe_load((PLUGIN / "plugin.yml").read_text(encoding="utf-8"))
    schema = json.loads((ROOT / "bootstrapper/schemas/plugin.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(manifest, schema)
    assert manifest["route_prefix"] == plugin.router.prefix
    assert [route.path for route in plugin.router.routes] == ["/chat/completions"]


def test_selection_changes_the_lightrag_request(plugin):
    reply = _ask(plugin, "graph-wide")
    _ask(plugin, "graph-naive")
    assert plugin.sent[0] == {"query": "What is RAG?", "mode": "local", "top_k": 30}
    assert plugin.sent[1] == {"query": "What is RAG?", "mode": "naive", "enable_rerank": False}
    assert reply["object"] == "chat.completion" and reply["model"] == "graph-wide"
    assert reply["choices"][0]["message"] == {"role": "assistant", "content": "graph answer"}


@pytest.mark.parametrize("alias", ["no-such-alias", "foreign-alias"])
def test_unknown_alias_returns_404(plugin, alias):
    response = _ask(plugin, alias)
    assert response.status_code == 404
    assert json.loads(response.body)["error"]["code"] == "model_not_found"
    assert plugin.sent == []


def test_unknown_alias_without_an_owner_or_registry_returns_404(plugin, monkeypatch):
    monkeypatch.delenv("PROFILE_PLUGIN_CONSUMER")
    assert _ask(plugin, "graph-wide").status_code == 404
    monkeypatch.setenv("PROFILE_PLUGIN_CONSUMER", "showcase")
    monkeypatch.delenv("LIGHTRAG_QUERY_PROFILES_FILE")
    assert _ask(plugin, "graph-wide").status_code == 404


def test_stream_ends_with_done(plugin):
    response = _ask(plugin, "graph-wide", stream=True)

    async def collect():
        return [part async for part in response.body_iterator]

    parts = asyncio.run(collect())
    assert parts[-1] == "data: [DONE]\n\n"
    chunks = [json.loads(part.removeprefix("data: ")) for part in parts[:-1]]
    assert chunks[0]["choices"][0]["delta"]["content"] == "graph answer"
    assert chunks[1]["choices"][0]["finish_reason"] == "stop"
    assert len({chunk["id"] for chunk in chunks}) == 1


def test_text_parts_are_read_and_an_empty_question_is_refused(plugin):
    _ask(plugin, "graph-wide", [{"type": "text", "text": "What is"}, {"type": "image_url", "image_url": {}},
                                {"type": "text", "text": "RAG?"}])
    assert plugin.sent[0]["query"] == "What is\nRAG?"
    assert _ask(plugin, "graph-wide", " ").status_code == 400
    assert len(plugin.sent) == 1


def test_an_upstream_failure_does_not_leak_its_text(plugin, monkeypatch, caplog):
    async def broken(_payload):
        raise RuntimeError("http://lightrag:9621 secret-key")

    monkeypatch.setattr(plugin, "run_query", broken)
    response = _ask(plugin, "graph-wide")
    assert response.status_code == 502
    assert "secret-key" not in response.body.decode() + caplog.text
