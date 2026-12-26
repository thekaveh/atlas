"""Contracts for the RAG evidence reference consumer (#1205). Runs offline."""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import urllib.error
import urllib.request

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "examples/rag-evidence"
KEY = "lightrag-key-that-must-not-leak"


@pytest.fixture
def evidence(monkeypatch):
    spec = importlib.util.spec_from_file_location("rag_evidence_explain", SOURCE / "explain.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("LIGHTRAG_API_KEY", KEY)
    monkeypatch.delenv("LIGHTRAG_URL", raising=False)

    def no_network(*_args, **_kwargs):
        raise AssertionError("the test must not open a connection")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    return module


def _fixture(name):
    return json.loads((SOURCE / "fixtures" / name).read_text(encoding="utf-8"))


class _LightRag:
    """Answers from the recorded fixtures; reranking changes the order."""

    def __init__(self, reranks=True):
        self.reranks = reranks
        self.requests = []

    def __call__(self, path, body):
        self.requests.append((path, body))
        if path == "/query":
            return 200, {"response": "---Role--- You are a helpful assistant", "references": None}
        return 200, _fixture("query-data-reranked.json" if self.reranks and body["enable_rerank"] else "query-data.json")


def _run(evidence, capsys, args, call=None):
    call = call or _LightRag()
    code = evidence.main([*args, "--json"], call)
    return code, json.loads(capsys.readouterr().out), call


def test_citation_resolves_through_references_or_is_unavailable(evidence, capsys):
    code, record, call = _run(evidence, capsys, ["explain", "How long does the battery last?"])
    assert code == 0 and record["schema"] == "atlas.rag-evidence/1"
    assert [(c["rank"], c["chunk_id"], c["source"]) for c in record["chunks"]] == [
        (1, "chunk-a1", "notes/battery.md"), (2, "chunk-b1", "notes/warranty.md"),
        (3, "chunk-a2", "notes/battery.md"), (4, "chunk-c1", "unavailable"),
    ]
    assert call.requests == [("/query/data", {"query": "How long does the battery last?", "mode": "mix",
                                              "top_k": 10, "chunk_top_k": 5, "enable_rerank": False})]


def test_citation_with_a_dangling_reference_is_unavailable(evidence):
    payload = _fixture("query-data.json")
    payload["data"]["references"] = payload["data"]["references"][:1]
    sources = {c["chunk_id"]: c["source"] for c in evidence.normalize_chunks(payload)}
    assert sources["chunk-b1"] == "unavailable"  # never taken from the chunk's own file_path


def test_score_unavailable_is_never_a_number(evidence, capsys):
    for args in (["explain", "battery life"], ["compare", "battery life", "--b", "enable_rerank=on"]):
        _code, record, _call = _run(evidence, capsys, args)
        for chunk in record["chunks"]:
            assert chunk["score"] == chunk["score_origin"] == chunk["page"] == "unavailable"


def test_compare_records_both_settings_and_both_ranks(evidence, capsys):
    _code, record, call = _run(evidence, capsys, [
        "compare", "battery life", "--a", "enable_rerank=off", "--b", "enable_rerank=on", "--b", "top_k=20"])
    assert record["settings"]["a"] == {"mode": "mix", "top_k": 10, "chunk_top_k": 5, "enable_rerank": False}
    assert record["settings"]["b"] == {"mode": "mix", "top_k": 20, "chunk_top_k": 5, "enable_rerank": True}
    assert {body["query"] for _path, body in call.requests} == {"battery life"}
    assert [(c["chunk_id"], c["rank_a"], c["rank_b"], c["change"]) for c in record["chunks"]] == [
        ("chunk-a1", 1, 2, -1), ("chunk-b1", 2, 3, -1), ("chunk-a2", 3, 1, 2), ("chunk-c1", 4, None, None),
    ]
    assert "note" not in record


def test_compare_says_when_the_reranker_may_be_off(evidence, capsys):
    args = ["compare", "battery life", "--b", "enable_rerank=on"]
    assert evidence.main(args, _LightRag(reranks=False)) == 0
    out = capsys.readouterr().out
    assert "no reranker is active" in out and "(same)" in out


def test_payload_bound_holds_for_both_commands(evidence, capsys):
    for args in (["explain", "battery life"], ["compare", "battery life", "--b", "enable_rerank=on"]):
        _code, record, _call = _run(evidence, capsys, [*args, "--max-chunks", "2", "--max-chars", "12"])
        assert record["truncated"] is True
        assert len(record["chunks"]) == 2 and all(len(c["content"]) <= 12 for c in record["chunks"])
    _code, record, _call = _run(evidence, capsys, ["explain", "battery life"])
    assert record["truncated"] is False


def test_final_prompt_uses_the_prompt_only_route(evidence, capsys):
    _code, record, call = _run(evidence, capsys, ["explain", "battery life", "--final-prompt"])
    assert record["final_prompt"].startswith("---Role---")
    path, body = call.requests[-1]
    assert path == "/query" and body["only_need_prompt"] is True


@pytest.mark.parametrize("failure", ["http", "unreachable", "nothing"])
def test_no_key_leak_in_output_or_errors(evidence, capsys, monkeypatch, failure):
    sent = []

    def urlopen(request, timeout):
        sent.append(request)
        if failure == "http":
            raise urllib.error.HTTPError(request.full_url, 403, KEY, {}, io.BytesIO(KEY.encode()))
        if failure == "unreachable":
            raise urllib.error.URLError(KEY)
        return _Response({"status": "failure", "message": "No relevant context found", "data": {}})

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    code = evidence.main(["explain", "battery life", "--lightrag-url", "http://localhost:1"])
    captured = capsys.readouterr()
    assert code == 1 and captured.err.startswith("error: ")
    assert KEY not in captured.out + captured.err
    assert sent[0].get_header("X-api-key") == KEY and KEY not in sent[0].full_url


class _Response(io.BytesIO):
    status = 200

    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode())


def test_the_key_is_not_a_command_line_option(evidence, capsys):
    with pytest.raises(SystemExit):
        evidence.main(["explain", "battery life", "--api-key", "x"], _LightRag())
    with pytest.raises(SystemExit):
        evidence.main(["explain", "hi"], _LightRag())
    capsys.readouterr()
