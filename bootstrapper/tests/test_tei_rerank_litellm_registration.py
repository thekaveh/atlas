"""Tests for tei_rerank_model_entry() — the litellm-init /v1/rerank registration (#516)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
import requests

from tests.shared_helpers import load_litellm_init_module


REPO_ROOT = Path(__file__).resolve().parents[2]
LIVE_ENDPOINT = os.environ.get("ATLAS_LITELLM_LIVE_ENDPOINT", "").rstrip("/")
LIVE_API_KEY = os.environ.get("ATLAS_LITELLM_LIVE_API_KEY", "")


def _clear(monkeypatch):
    for var in ("TEI_RERANKER_SOURCE", "TEI_RERANKER_ENDPOINT", "TEI_RERANKER_MODEL_ID"):
        monkeypatch.delenv(var, raising=False)


def test_returns_none_when_disabled(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("TEI_RERANKER_SOURCE", "disabled")
    monkeypatch.setenv("TEI_RERANKER_ENDPOINT", "http://tei-reranker:80")
    monkeypatch.setenv("TEI_RERANKER_MODEL_ID", "mixedbread-ai/mxbai-rerank-base-v1")
    mod = load_litellm_init_module()
    assert mod.tei_rerank_model_entry() is None


def test_returns_none_when_endpoint_blank(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("TEI_RERANKER_SOURCE", "container-cpu")
    monkeypatch.setenv("TEI_RERANKER_ENDPOINT", "")
    monkeypatch.setenv("TEI_RERANKER_MODEL_ID", "mixedbread-ai/mxbai-rerank-base-v1")
    mod = load_litellm_init_module()
    assert mod.tei_rerank_model_entry() is None


def test_returns_none_when_model_blank(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("TEI_RERANKER_SOURCE", "container-cpu")
    monkeypatch.setenv("TEI_RERANKER_ENDPOINT", "http://tei-reranker:80")
    monkeypatch.setenv("TEI_RERANKER_MODEL_ID", "")
    mod = load_litellm_init_module()
    assert mod.tei_rerank_model_entry() is None


def test_returns_entry_with_huggingface_prefix(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("TEI_RERANKER_SOURCE", "container-cpu")
    monkeypatch.setenv("TEI_RERANKER_ENDPOINT", "http://tei-reranker:80")
    monkeypatch.setenv("TEI_RERANKER_MODEL_ID", "mixedbread-ai/mxbai-rerank-base-v1")
    mod = load_litellm_init_module()
    entry = mod.tei_rerank_model_entry()
    assert entry is not None
    assert entry["model_name"] == "tei-rerank"
    # CRITICAL: huggingface/ prefix (speaks TEI's {query, texts}); NOT
    # infinity/jina/cohere (which send {query, documents} and break TEI).
    assert entry["litellm_params"]["model"] == "huggingface/mixedbread-ai/mxbai-rerank-base-v1"
    assert not entry["litellm_params"]["model"].startswith(("infinity/", "jina/", "cohere/"))
    assert entry["litellm_params"]["api_base"] == "http://tei-reranker:80"
    # rerank is not an OpenAI modality → no api_key (TEI is unauthenticated).
    assert "api_key" not in entry["litellm_params"]
    assert entry["model_info"]["mode"] == "rerank"


def test_localhost_endpoint_trailing_slash_trimmed(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("TEI_RERANKER_SOURCE", "localhost")
    monkeypatch.setenv("TEI_RERANKER_ENDPOINT", "http://host.docker.internal:63049/")
    monkeypatch.setenv("TEI_RERANKER_MODEL_ID", "mixedbread-ai/mxbai-rerank-base-v1")
    mod = load_litellm_init_module()
    entry = mod.tei_rerank_model_entry()
    assert entry["litellm_params"]["api_base"] == "http://host.docker.internal:63049"


def test_render_config_appends_tei_rerank_entry(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("TEI_RERANKER_SOURCE", "container-cpu")
    monkeypatch.setenv("TEI_RERANKER_ENDPOINT", "http://tei-reranker:80")
    monkeypatch.setenv("TEI_RERANKER_MODEL_ID", "mixedbread-ai/mxbai-rerank-base-v1")
    # Keep the other stitched providers out.
    for v in ("HERMES_SOURCE", "LIGHTRAG_SOURCE", "VLLM_METAL_SOURCE", "FAL_SOURCE"):
        monkeypatch.setenv(v, "disabled")
    monkeypatch.setenv("ATLAS_CATALOG_DIR", str(REPO_ROOT / "bootstrapper" / "utils"))
    mod = load_litellm_init_module()
    config = mod.render_config([])
    rows = {r.get("model_name"): r for r in config["model_list"]}
    assert "tei-rerank" in rows
    assert rows["tei-rerank"]["model_info"]["mode"] == "rerank"


# ─── Optional live check (opt-in, #2264) ─────────────────────────────


@pytest.mark.live
@pytest.mark.skipif(
    not (LIVE_ENDPOINT and LIVE_API_KEY),
    reason="set ATLAS_LITELLM_LIVE_ENDPOINT and ATLAS_LITELLM_LIVE_API_KEY to rerank through a running LiteLLM",
)
def test_live_tei_rerank_through_litellm():
    """LiteLLM turns {query, documents} into TEI's {query, texts} and maps the reply back."""
    response = requests.post(
        f"{LIVE_ENDPOINT}/v1/rerank",
        headers={"Authorization": f"Bearer {LIVE_API_KEY}"},
        json={
            "model": "tei-rerank",
            "query": "What is graph-augmented retrieval?",
            "documents": [
                "LightRAG combines a knowledge graph with dense vector retrieval.",
                "The mitochondria is the powerhouse of the cell.",
                "Reranking reorders retrieved passages by query relevance.",
            ],
        },
        timeout=60,
    )
    assert response.status_code == 200, response.text[:500]
    results = response.json()["results"]
    assert isinstance(results, list) and len(results) == 3
    assert all(type(r["index"]) is int and type(r["relevance_score"]) is float for r in results), results
    scores = [r["relevance_score"] for r in results]
    assert scores == sorted(scores, reverse=True)
    # The off-topic biology sentence ranks last.
    assert results[-1]["index"] == 1
