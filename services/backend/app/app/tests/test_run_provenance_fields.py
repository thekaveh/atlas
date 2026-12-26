"""Provenance fields of ingestion and media records (#2465)."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

from opentelemetry import trace
import pytest

from media_operation_store import _KEY_PREFIX
from rag_ingestion import service as ingestion_service
from rag_ingestion.clients import Deps
from rag_ingestion.models import IngestionRecord, RagIngestionRecordResponse
from tests.test_media_gateway import (
    _FakeComfyUIMediaClient,
    _fresh_main_comfyui,
    _reset_comfyui_fake,
)
from tests.test_media_operation_store import _op, run_store  # noqa: F401 - fixture
from tests.test_rag_ingestion import (
    FakeEmbedder,
    FakeLightrag,
    FakeWeaviate,
    _corpus,
    _profiles_file,
    _run,
    _service,
)

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
SECRET = "zebra-lantern-quartz"


@pytest.fixture
def active_trace():
    context = trace.SpanContext(
        int(TRACE_ID, 16), 0xB7AD6B7169203331, is_remote=False,
        trace_flags=trace.TraceFlags(1),
    )
    with trace.use_span(trace.NonRecordingSpan(context)):
        yield


class _NamedEmbedder(FakeEmbedder):
    model = "ollama/nomic-embed-text"


def _ingest(tmp_path: Path, monkeypatch, files: dict[str, str]):
    _corpus(tmp_path, monkeypatch, files)
    deps = Deps(embedder=_NamedEmbedder(), weaviate=FakeWeaviate(),
                lightrag=FakeLightrag(), poll_interval=0.01)
    return _run(_service(tmp_path, deps, _profiles_file(tmp_path)))[2]


def test_finished_ingestion_names_model_trace_and_every_file(tmp_path, monkeypatch, active_trace):
    texts = {"a.txt": f"first {SECRET}", "b.txt": "second document"}
    final = _ingest(tmp_path, monkeypatch, texts)

    body = RagIngestionRecordResponse(**final.to_dict())
    assert body.status == "completed"
    assert body.trace_id == TRACE_ID
    assert body.embedding_model == "ollama/nomic-embed-text"
    assert {Path(f["name"]).name: f["sha256"] for f in body.files} == {
        name: hashlib.sha256(text.encode()).hexdigest() for name, text in texts.items()
    }
    assert body.files_truncated is False
    assert SECRET not in json.dumps(final.to_dict())


def test_long_file_list_is_cut_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(ingestion_service, "MAX_RECORDED_FILES", 2)
    final = _ingest(tmp_path, monkeypatch, {f"{n}.txt": f"text {n}" for n in range(3)})
    assert len(final.files) == 2
    assert final.files_truncated is True
    assert final.counts["files_discovered"] == 3
    assert final.trace_id is None  # nothing is traced here


def test_ingestion_record_from_an_older_release_has_null_fields():
    old = IngestionRecord(id="i", consumer="c", profile="p", revision="r", idempotency_key="k").to_dict()
    names = ("trace_id", "embedding_model", "files", "files_truncated")
    for name in names:
        del old[name]
    body = RagIngestionRecordResponse(**IngestionRecord.from_dict(old).to_dict())
    assert [getattr(body, name) for name in names] == [None] * 4


def test_empty_file_list_survives_redis_lua():
    record = IngestionRecord(id="i", consumer="c", profile="p", revision="r", idempotency_key="k")
    assert IngestionRecord.from_dict({**record.to_dict(), "files": {}}).files == []


# Above 2**53: a number this large would not survive the Redis Lua scripts.
SEED = 18_014_398_509_481_985


def test_finished_comfyui_operation_has_run_facts_and_served_hash(monkeypatch):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)
    monkeypatch.setattr(main, "current_trace_id", lambda: TRACE_ID)
    monkeypatch.setattr(_FakeComfyUIMediaClient, "submit_payload", {
        "operation_id": "op-run", "status": "queued", "provider": "comfyui", "model": "m",
        "modality": "image", "cost_usd": 0.0, "provenance": {"cost_basis": "local_zero"},
        "parameters": {"prompt": SECRET, "steps": 8, "seed": SEED},
    })
    image = b"\x89PNG served bytes"

    class _Files:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_image_data(self, *_args):
            return image

    monkeypatch.setattr(main, "ComfyUIClient", _Files)
    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post("/media/generate", json={
        "modality": "image", "provider": "comfyui", "model": "m", "input": {"prompt": SECRET},
    })
    assert submitted.status_code == 202, submitted.text
    stored = asyncio.run(main.MEDIA_OPERATION_STORE.get("op-run"))
    assert SECRET not in json.dumps(stored)

    polled = client.get("/media/operations/op-run").json()
    # Not served yet, so not hashed.
    assert (polled["status"], polled["artifacts"][0].get("sha256")) == ("succeeded", None)
    assert client.get(polled["artifact_url"]).content == image

    body = client.get("/media/operations/op-run").json()
    assert body["artifacts"][0]["sha256"] == hashlib.sha256(image).hexdigest()
    assert (body["trace_id"], body["seed"], body["steps"]) == (TRACE_ID, SEED, 8)
    assert body["created_at"].startswith("20")
    assert not [text for text in ("atlas_run", SECRET) if text in json.dumps(body)]


def test_a_failed_hash_write_still_serves_the_file(monkeypatch):
    import uuid

    from tests.test_media_gateway import _artifact_app, _artifact_user_headers

    owner = str(uuid.uuid4())
    client, _fetched = _artifact_app(monkeypatch, owner)
    import main

    async def broken(*_args):
        raise ConnectionError("redis is away")

    monkeypatch.setattr(main.MEDIA_OPERATION_STORE, "record_artifact_sha256", broken)
    response = client.get("/media/operations/op-1/artifacts/0", headers=_artifact_user_headers(owner))
    assert (response.status_code, response.content) == (200, b"\x89PNG")


def test_media_operation_from_an_older_release_has_null_fields(monkeypatch):
    main = _fresh_main_comfyui(monkeypatch)
    body = main._media_response({"operation_id": "old", "status": "succeeded"})
    assert (body.created_at, body.trace_id, body.seed, body.steps) == (None,) * 4


def test_artifact_hash_is_set_once_and_changes_nothing_else(run_store):  # noqa: F811
    async def scenario(store, oid):
        operation = _op(oid, "succeeded", budget_tracked=False, atlas_run={"seed": str(SEED)})
        operation["last_payload"]["artifacts"] = [{"filename": "a.png", "tags": []}, {"filename": "b.png"}]
        await store.create(operation)
        assert await store.record_artifact_sha256(oid, (1, "b.png"), "first") is True
        assert await store.record_artifact_sha256(oid, (1, "b.png"), "second") is False
        assert await store.record_artifact_sha256(oid, (0, "b.png"), "wrong file") is False
        assert await store.record_artifact_sha256(oid, (7, "a.png"), "no artifact") is False
        assert await store.record_artifact_sha256("absent", (0, "a.png"), "x") is False
        payload = (await store.get(oid))["last_payload"]
        assert payload["artifacts"] == [
            {"filename": "a.png", "tags": []}, {"filename": "b.png", "sha256": "first"},
        ]
        assert payload["provenance"]["atlas_run"]["seed"] == str(SEED)
        if hasattr(store, "_redis"):
            assert await store._redis.ttl(_KEY_PREFIX + oid) > 0  # still expires

    run_store(scenario)
