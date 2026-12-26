from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
import time
import uuid
import types
from unittest.mock import AsyncMock, Mock

import pytest


# A stored operation without submission facts (#2465) answers null for each.
_NO_RUN_FACTS = {"created_at": None, "trace_id": None, "seed": None, "steps": None}


def _valid_png_data_uri() -> str:
    """A decodable PNG: hosted inputs are raster-validated before upload."""
    import base64
    from io import BytesIO

    from PIL import Image

    out = BytesIO()
    Image.new("RGB", (1, 1)).save(out, format="PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


def _stub_required_env(monkeypatch):
    for var, default in (
        ("KONG_URL", "http://kong-api-gateway:8000"),
        ("SUPABASE_SERVICE_KEY", "dummy-key"),
        ("DATABASE_URL", "postgresql://x:x@localhost/x"),
    ):
        if not os.environ.get(var):
            monkeypatch.setenv(var, default)


def _fresh_main(monkeypatch, *, fal_source: str = "enabled", fal_api_key: str = "fal-key"):
    _stub_required_env(monkeypatch)
    monkeypatch.setenv("FAL_SOURCE", fal_source)
    monkeypatch.setenv("FAL_API_KEY", fal_api_key)
    monkeypatch.setenv("FAL_MODEL", "fal-ai/flux/dev")
    monkeypatch.setenv("FAL_TIMEOUT_SECONDS", "120")
    sys.modules.pop("main", None)
    return importlib.import_module("main")


def test_media_generate_submits_fal_image_operation_without_exposing_key(monkeypatch):
    main = _fresh_main(monkeypatch)
    calls = {}

    class FakeFalClient:
        def __init__(self, *args, **kwargs):
            calls["init"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def submit_media_operation(self, **kwargs):
            calls["submit"] = kwargs
            return {
                "operation_id": "fal-req-1",
                "status": "submitted",
                "provider": "fal",
                "model": "fal-ai/flux/dev",
                "modality": "image",
                "artifact_url": None,
                "artifacts": [],
                "cost_usd": None,
                "license": "fal/provider-terms",
                "provenance": {"provider_request_id": "fal-req-1"},
                "raw": {"request_id": "fal-req-1"},
            }

    monkeypatch.setattr(main, "FalClient", FakeFalClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "image",
            "provider": "fal",
            "model": "fal-ai/flux/dev",
            "input": {
                "prompt": "orbital blue glass library",
                "width": 768,
                "height": 512,
                "steps": 28,
                "cfg": 3.5,
                "seed": 42,
            },
        },
    )

    assert response.status_code == 202
    body = response.json()
    assert body["operation_id"] == "fal-req-1"
    assert body["status"] == "submitted"
    assert body["provider"] == "fal"
    assert body["model"] == "fal-ai/flux/dev"
    assert body["modality"] == "image"
    assert body["cost_usd"] is None
    assert body["license"] == "fal/provider-terms"
    assert body["operation_url"] == "/media/operations/fal-req-1"
    assert "fal-key" not in json.dumps(body)
    assert calls["init"] == {"api_key": "fal-key", "model": "fal-ai/flux/dev",
                             "start_timeout_seconds": None}
    assert calls["submit"]["modality"] == "image"
    assert calls["submit"]["input"]["prompt"] == "orbital blue glass library"


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("image_size", "square"),
        ("image_size", [512, 512]),
        ("seed", True),
        ("seed", 42.0),
        ("seed", "42"),
    ),
)
def test_media_generate_rejects_malformed_image_schema_before_side_effects(
    monkeypatch, field, value
):
    main = _fresh_main(monkeypatch)

    async def unexpected_store_check():
        raise AssertionError("validation must precede operation-store access")

    class UnexpectedFalClient:
        def __init__(self, *_args, **_kwargs):
            raise AssertionError("validation must precede provider initialization")

    monkeypatch.setattr(main, "_require_media_operation_store", unexpected_store_check)
    monkeypatch.setattr(main, "FalClient", UnexpectedFalClient)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "image",
            "provider": "fal",
            "input": {"prompt": "strict route validation", field: value},
        },
    )

    assert response.status_code == 400
    assert field in response.json()["detail"]


def test_media_operation_poll_normalizes_fal_result(monkeypatch):
    main = _fresh_main(monkeypatch)

    class FakeFalClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def submit_media_operation(self, **kwargs):
            return {
                "operation_id": "fal-req-2",
                "status": "submitted",
                "provider": "fal",
                "model": "fal-ai/flux/dev",
                "modality": "image",
                "artifact_url": None,
                "artifacts": [],
                "cost_usd": None,
                "license": "fal/provider-terms",
                "provenance": {"provider_request_id": "fal-req-2"},
                "raw": {"request_id": "fal-req-2"},
            }

        async def get_media_operation(self, *, operation_id, modality):
            assert operation_id == "fal-req-2"
            assert modality == "image"
            return {
                "operation_id": "fal-req-2",
                "status": "succeeded",
                "provider": "fal",
                "model": "fal-ai/flux/dev",
                "modality": "image",
                "artifact_url": "https://cdn.example/fal.png",
                "artifacts": [
                    {
                        "url": "https://cdn.example/fal.png",
                        "content_type": "image/png",
                    }
                ],
                "cost_usd": None,
                "license": "fal/provider-terms",
                "provenance": {"provider_request_id": "fal-req-2"},
                "raw": {"images": [{"url": "https://cdn.example/fal.png"}]},
            }

    monkeypatch.setattr(main, "FalClient", FakeFalClient, raising=False)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={
            "modality": "image",
            "provider": "fal",
            "input": {"prompt": "blue orbital refinery"},
        },
    )
    assert submitted.status_code == 202

    response = client.get("/media/operations/fal-req-2")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["artifact_url"] == "https://cdn.example/fal.png"
    assert body["artifacts"][0]["content_type"] == "image/png"
    assert body["cost_usd"] is None
    assert body["model"] == "fal-ai/flux/dev"
    assert body["license"] == "fal/provider-terms"
    assert "fal-key" not in json.dumps(body)


def test_media_generate_rejects_unsupported_modality_before_provider_call(monkeypatch):
    main = _fresh_main(monkeypatch)

    class ExplodingFalClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("unsupported modality must not initialize FalClient")

    monkeypatch.setattr(main, "FalClient", ExplodingFalClient, raising=False)

    from fastapi.testclient import TestClient

    # `video` remains unsupported (image + image_to_3d are the only routes).
    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "video",
            "provider": "fal",
            "input": {"prompt": "convert this image"},
        },
    )

    assert response.status_code == 400
    assert "Unsupported media route" in response.json()["detail"]


@pytest.mark.parametrize(
    "input_payload",
    ({}, {"prompt": ""}, {"prompt": "   "}, {"prompt": {}}, {"prompt": "x" * 4001}),
)
def test_media_generate_rejects_invalid_prompt_before_provider_call(
    monkeypatch, input_payload
):
    main = _fresh_main(monkeypatch)

    class ExplodingFalClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("invalid prompts must not initialize FalClient")

    monkeypatch.setattr(main, "FalClient", ExplodingFalClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={"modality": "image", "provider": "fal", "input": input_payload},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "Media image prompt must be a non-empty string of at most 4000 characters"
    )


def test_media_generate_requires_enabled_fal_source_and_key(monkeypatch):
    main = _fresh_main(monkeypatch, fal_source="disabled", fal_api_key="")

    from fastapi.testclient import TestClient

    disabled = TestClient(main.app).post(
        "/media/generate",
        json={"modality": "image", "provider": "fal", "input": {"prompt": "x"}},
    )
    assert disabled.status_code == 503
    assert "FAL_SOURCE=enabled" in disabled.json()["detail"]

    main = _fresh_main(monkeypatch, fal_source="enabled", fal_api_key="")
    missing_key = TestClient(main.app).post(
        "/media/generate",
        json={"modality": "image", "provider": "fal", "input": {"prompt": "x"}},
    )
    assert missing_key.status_code == 503
    assert "FAL_API_KEY" in missing_key.json()["detail"]


def test_fal_client_submits_and_polls_queue_operations(monkeypatch):
    captured = {}

    async def fake_submit(model, *, arguments):
        captured["submit"] = {"model": model, "arguments": arguments}
        return types.SimpleNamespace(request_id="fal-queue-1")

    async def fake_status(model, request_id):
        captured["status"] = {"model": model, "request_id": request_id}
        return types.SimpleNamespace(status="COMPLETED")

    async def fake_result(model, request_id):
        captured["result"] = {"model": model, "request_id": request_id}
        return {
            "images": [
                {
                    "url": "https://cdn.example/result.jpeg",
                    "content_type": "image/jpeg",
                }
            ]
        }

    monkeypatch.setitem(
        sys.modules,
        "fal_client",
        types.SimpleNamespace(
            submit=fake_submit,
            status=fake_status,
            result=fake_result,
        ),
    )

    from fal_media_client import FalClient
    import asyncio

    client = FalClient(api_key="fal-key", model="fal-ai/flux/dev")
    submitted = asyncio.run(
        client.submit_media_operation(
            modality="image",
            input={
                "prompt": "neon data center",
                "width": 1024,
                "height": 768,
                "steps": 28,
                "cfg": 3.5,
                "seed": 123,
            },
        )
    )
    polled = asyncio.run(client.get_media_operation(operation_id="fal-queue-1", modality="image"))

    assert submitted["operation_id"] == "fal-queue-1"
    assert submitted["status"] == "submitted"
    assert polled["status"] == "succeeded"
    assert polled["artifact_url"] == "https://cdn.example/result.jpeg"
    assert captured["submit"]["model"] == "fal-ai/flux/dev"
    assert captured["submit"]["arguments"]["prompt"] == "neon data center"
    assert captured["submit"]["arguments"]["image_size"] == {"width": 1024, "height": 768}
    assert captured["status"] == {"model": "fal-ai/flux/dev", "request_id": "fal-queue-1"}
    assert captured["result"] == {"model": "fal-ai/flux/dev", "request_id": "fal-queue-1"}


# --- image_to_3d route wiring (#340) ----------------------------------------


class _CapturingFalClient:
    """Shared fake that records submit/poll kwargs for image_to_3d route tests."""

    captured: dict = {}

    def __init__(self, *args, **kwargs):
        _CapturingFalClient.captured["init"] = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def submit_media_operation(self, **kwargs):
        _CapturingFalClient.captured["submit"] = kwargs
        return {
            "operation_id": "fal-3d-9",
            "status": "submitted",
            "provider": "fal",
            "model": kwargs.get("model", "fal-ai/trellis"),
            "modality": "image_to_3d",
            "artifact_url": None,
            "artifacts": [],
            "cost_usd": 0.05,
            "license": "MIT",
            "provenance": {"provider_request_id": "fal-3d-9", "modality": "image_to_3d"},
            "raw": {"request_id": "fal-3d-9"},
        }

    async def get_media_operation(self, *, operation_id, modality):
        assert modality == "image_to_3d"
        return {
            "operation_id": operation_id,
            "status": "succeeded",
            "provider": "fal",
            "model": "fal-ai/trellis",
            "modality": "image_to_3d",
            "artifact_url": "https://cdn.example/model.glb",
            "artifacts": [
                {
                    "url": "https://cdn.example/model.glb",
                    "content_type": "model/gltf-binary",
                    "role": "model_glb",
                    "source_key": "model_mesh",
                }
            ],
            "cost_usd": 0.05,
            "license": "MIT",
            "provenance": {"provider_request_id": operation_id, "modality": "image_to_3d"},
            "raw": {"model_mesh": {"url": "https://cdn.example/model.glb"}},
        }


def test_media_generate_image_to_3d_url_input_normalizes_model(monkeypatch):
    main = _fresh_main(monkeypatch)
    _CapturingFalClient.captured = {}
    monkeypatch.setattr(main, "FalClient", _CapturingFalClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "model": "trellis",  # alias must resolve to the canonical id
            "input": {"image": "https://cdn.example/sprite.png", "seed": 3},
        },
    )

    assert response.status_code == 202
    body = response.json()
    assert body["operation_id"] == "fal-3d-9"
    assert body["modality"] == "image_to_3d"
    assert body["license"] == "MIT"
    assert body["cost_usd"] == 0.05
    assert body["operation_url"] == "/media/operations/fal-3d-9"
    # Alias resolved to the canonical endpoint id before submit.
    assert _CapturingFalClient.captured["submit"]["model"] == "fal-ai/trellis"
    # URL input passes through untouched.
    assert (
        _CapturingFalClient.captured["submit"]["input"]["image"]
        == "https://cdn.example/sprite.png"
    )
    assert "fal-key" not in json.dumps(body)


def test_media_generate_image_to_3d_requires_image(monkeypatch):
    main = _fresh_main(monkeypatch)

    class ExplodingFalClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("missing image must not initialize FalClient")

    monkeypatch.setattr(main, "FalClient", ExplodingFalClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "input": {"prompt": "no image here"},
        },
    )

    assert response.status_code == 400
    assert "image" in response.json()["detail"]


def test_media_generate_image_to_3d_unknown_model_rejected(monkeypatch):
    main = _fresh_main(monkeypatch)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "model": "fal-ai/not-a-real-3d-model",
            "input": {"image": "https://cdn.example/x.png"},
        },
    )

    assert response.status_code == 400
    assert "Unknown image_to_3d model" in response.json()["detail"]


def test_media_generate_image_to_3d_unverified_model_rejected(monkeypatch):
    main = _fresh_main(monkeypatch)
    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "model": "pixal3d",
            "input": {"image": "https://cdn.example/sprite.png"},
        },
    )

    assert response.status_code == 400
    assert "not verified" in response.json()["detail"]


def test_media_generate_image_to_3d_hosts_datauri_for_tripo(monkeypatch):
    main = _fresh_main(monkeypatch)
    _CapturingFalClient.captured = {}
    monkeypatch.setattr(main, "FalClient", _CapturingFalClient, raising=False)
    # Avoid Pillow: treat the input as opaque so only the hosting path runs.
    import media_input

    monkeypatch.setattr(media_input, "has_transparency", lambda data: False)
    monkeypatch.setattr(
        main,
        "_media_input_uploader",
        lambda data, content_type, key: "https://storage.example/media-inputs/x.png",
    )

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "model": "tripo",  # needs a hosted URL — rejects data URIs
            "input": {"image": _valid_png_data_uri()},
        },
    )

    assert response.status_code == 202
    # The data URI was replaced with the hosted URL before submit.
    assert (
        _CapturingFalClient.captured["submit"]["input"]["image"]
        == "https://storage.example/media-inputs/x.png"
    )
    assert (
        _CapturingFalClient.captured["submit"]["model"]
        == "tripo3d/tripo/v2.5/image-to-3d"
    )


def test_media_generate_image_to_3d_storage_failure_returns_503(monkeypatch):
    main = _fresh_main(monkeypatch)
    monkeypatch.setattr(main, "FalClient", _CapturingFalClient, raising=False)
    import media_input

    monkeypatch.setattr(media_input, "has_transparency", lambda data: False)

    def boom(data, content_type, key):
        raise RuntimeError("storage down")

    monkeypatch.setattr(main, "_media_input_uploader", boom)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "model": "tripo",
            "input": {"image": _valid_png_data_uri()},
        },
    )

    assert response.status_code == 503


def test_media_generate_image_to_3d_missing_key_does_not_host(monkeypatch):
    # FAL enabled but no key: the request must 503 before any storage write.
    main = _fresh_main(monkeypatch, fal_source="enabled", fal_api_key="")
    monkeypatch.setattr(
        main,
        "_media_input_uploader",
        lambda *a, **k: pytest.fail("must not host input when the API key is missing"),
    )
    import media_input

    monkeypatch.setattr(
        media_input,
        "has_transparency",
        lambda data: pytest.fail("must not inspect input when the API key is missing"),
    )

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "model": "tripo",
            "input": {"image": "data:image/png;base64,aGVsbG8="},
        },
    )

    assert response.status_code == 503
    assert "FAL_API_KEY" in response.json()["detail"]


def test_media_operation_poll_returns_normalized_glb(monkeypatch):
    main = _fresh_main(monkeypatch)
    _CapturingFalClient.captured = {}
    monkeypatch.setattr(main, "FalClient", _CapturingFalClient, raising=False)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "input": {"image": "https://cdn.example/sprite.png"},
        },
    )
    assert submitted.status_code == 202

    polled = client.get("/media/operations/fal-3d-9")
    assert polled.status_code == 200
    body = polled.json()
    assert body["status"] == "succeeded"
    assert body["artifact_url"] == "https://cdn.example/model.glb"
    assert body["artifacts"][0]["role"] == "model_glb"
    assert body["license"] == "MIT"


def _provider_still_running(monkeypatch, main):
    """At the deadline the poll asks the provider first; these timeout tests
    model a job that is still running there."""
    async def _running(*, provider, operation_id, modality, model):
        return {"operation_id": operation_id, "provider": provider,
                "modality": modality, "model": model, "status": "running"}

    monkeypatch.setattr(main, "_poll_media_provider", _running)


def test_poll_after_deadline_keeps_a_result_the_provider_already_has(monkeypatch):
    """A job that finished before the deadline but was first polled after it
    used to be overwritten with `timeout`: artifact lost, billed spend released."""
    main = _fresh_main(monkeypatch)
    _CapturingFalClient.captured = {}
    monkeypatch.setattr(main, "FalClient", _CapturingFalClient, raising=False)
    cancels = []

    async def _record_cancel(**kwargs):
        cancels.append(kwargs)
        return True

    monkeypatch.setattr(main, "_cancel_media_provider", _record_cancel)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "input": {"image": "https://cdn.example/sprite.png"},
        },
    )
    assert submitted.status_code == 202
    operation = asyncio.run(main.MEDIA_OPERATION_STORE.get("fal-3d-9"))
    monkeypatch.setattr(
        main.time,
        "time",
        lambda: operation["created_at_epoch"] + operation["timeout_seconds"] + 1,
    )

    polled = client.get("/media/operations/fal-3d-9")
    assert polled.status_code == 200
    assert polled.json()["status"] == "succeeded"
    assert cancels == []


def test_media_operation_times_out(monkeypatch):
    main = _fresh_main(monkeypatch)
    _provider_still_running(monkeypatch, main)
    _CapturingFalClient.captured = {}
    monkeypatch.setattr(main, "FalClient", _CapturingFalClient, raising=False)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "input": {"image": "https://cdn.example/sprite.png"},
        },
    )
    assert submitted.status_code == 202

    # Advance the wall clock beyond the operation's timeout budget.
    operation = asyncio.run(main.MEDIA_OPERATION_STORE.get("fal-3d-9"))
    monkeypatch.setattr(
        main.time,
        "time",
        lambda: operation["created_at_epoch"] + operation["timeout_seconds"] + 1,
    )

    polled = client.get("/media/operations/fal-3d-9")
    assert polled.status_code == 200
    assert polled.json()["status"] == "timeout"


def test_media_operation_timeout_cancels_provider_job(monkeypatch):
    """#676 AC#1/#2: a poll that transitions an op to `timeout` best-effort
    cancels the underlying provider job exactly once (a re-poll of the now
    terminal op does not cancel again)."""
    main = _fresh_main(monkeypatch)
    _provider_still_running(monkeypatch, main)
    _CapturingFalClient.captured = {}
    monkeypatch.setattr(main, "FalClient", _CapturingFalClient, raising=False)

    cancel_calls = []

    async def _record_cancel(*, provider, operation_id, modality, model):
        cancel_calls.append(
            {"provider": provider, "operation_id": operation_id,
             "modality": modality, "model": model}
        )
        return True

    monkeypatch.setattr(main, "_cancel_media_provider", _record_cancel)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "input": {"image": "https://cdn.example/sprite.png"},
        },
    )
    assert submitted.status_code == 202

    operation = asyncio.run(main.MEDIA_OPERATION_STORE.get("fal-3d-9"))
    monkeypatch.setattr(
        main.time, "time",
        lambda: operation["created_at_epoch"] + operation["timeout_seconds"] + 1,
    )

    polled = client.get("/media/operations/fal-3d-9")
    assert polled.status_code == 200
    assert polled.json()["status"] == "timeout"

    assert len(cancel_calls) == 1
    call = cancel_calls[0]
    assert call["provider"] == "fal"
    assert call["operation_id"] == "fal-3d-9"
    assert call["modality"] == "image_to_3d"

    # A re-poll of the now-terminal op must NOT cancel the provider again.
    again = client.get("/media/operations/fal-3d-9")
    assert again.json()["status"] == "timeout"
    assert len(cancel_calls) == 1


def test_media_operation_timeout_survives_provider_cancel_failure(monkeypatch):
    """#676 AC#1: a failing provider cancel is swallowed — the op still returns
    the timeout outcome (best-effort, never raised)."""
    main = _fresh_main(monkeypatch)
    _provider_still_running(monkeypatch, main)
    _CapturingFalClient.captured = {}
    monkeypatch.setattr(main, "FalClient", _CapturingFalClient, raising=False)

    async def _boom(**_kwargs):
        raise RuntimeError("provider unreachable")

    monkeypatch.setattr(main, "_cancel_media_provider", _boom)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={
            "modality": "image_to_3d",
            "provider": "fal",
            "input": {"image": "https://cdn.example/sprite.png"},
        },
    )
    assert submitted.status_code == 202

    operation = asyncio.run(main.MEDIA_OPERATION_STORE.get("fal-3d-9"))
    monkeypatch.setattr(
        main.time, "time",
        lambda: operation["created_at_epoch"] + operation["timeout_seconds"] + 1,
    )

    polled = client.get("/media/operations/fal-3d-9")
    assert polled.status_code == 200
    assert polled.json()["status"] == "timeout"


# ── #518: POST /media/operations/{id}/cancel ────────────────────────────────
def _seed_inflight_operation(main, operation_id="fal-req-cxl", budget_tracked=True):
    asyncio.run(main.MEDIA_OPERATION_STORE.create({
        "operation_id": operation_id,
        "provider": "fal",
        "modality": "image",
        "model": "fal-ai/flux/dev",
        "created_at_epoch": __import__("time").time(),
        "timeout_seconds": 120,
        "last_payload": {
            "operation_id": operation_id,
            "status": "in_progress",
            "provider": "fal",
            "model": "fal-ai/flux/dev",
            "modality": "image",
            "artifact_url": None,
            "artifacts": [],
            "cost_usd": None,
            "license": "fal/provider-terms",
            "provenance": {"provider_request_id": operation_id},
            "raw": {},
        },
        "consumer": "default",
        "project": None,
        "budget_tracked": budget_tracked,
        "reconciled": False,
    }))
    return operation_id


class _ReconcileSpy:
    def __init__(self):
        self.calls = []

    async def reconcile(self, **kwargs):
        self.calls.append(kwargs)
        from types import SimpleNamespace

        return SimpleNamespace(status="released", final_cost_usd=None)


class _CancelFalClient:
    """FalClient stub whose provider cancel outcome is configurable."""

    result = True
    poll_status = "cancelled"
    constructions = 0

    def __init__(self, *args, **kwargs):
        type(self).constructions += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def cancel_media_operation(self, **kwargs):
        if isinstance(type(self).result, Exception):
            raise type(self).result
        return type(self).result

    async def get_media_operation(self, *, operation_id, modality):
        return {
            "operation_id": operation_id,
            "status": type(self).poll_status,
            "provider": "fal",
            "model": "fal-ai/flux/dev",
            "modality": modality,
            "artifact_url": None,
            "artifacts": [],
            "cost_usd": None,
            "license": "fal/provider-terms",
            "provenance": {"provider_request_id": operation_id},
            "raw": {},
        }


def test_media_cancel_unknown_operation_returns_404(monkeypatch):
    main = _fresh_main(monkeypatch)
    from fastapi.testclient import TestClient

    response = TestClient(main.app).post("/media/operations/nope/cancel")
    assert response.status_code == 404


@pytest.mark.parametrize(
    "case",
    [
        ("service", "worker", {"owner_scope": "service"}, True),
        ("n8n", "workflow", {"owner_scope": "service"}, True),
        ("open-webui", "chat", {"owner_scope": "service"}, True),
        ("user", "owner", {"owner_scope": "user:owner"}, True),
        ("notebook", "owner", {"owner_scope": "user:owner"}, True),
        ("user", "peer", {"owner_scope": "user:owner"}, False),
        ("service", "owner", {"owner_scope": "user:owner"}, False),
        ("user", "owner", {"owner_scope": "service"}, False),
        ("service", "worker", {}, False),
        ("service", "worker", {"owner_scope": None}, False),
        ("user", "owner", {}, False),
        ("user", "owner", {"owner_scope": None}, False),
        ("service", "auth-disabled", {}, True),
        ("service", "auth-disabled", {"owner_scope": None}, True),
        ("user", "auth-disabled", {}, True),
        ("user", "auth-disabled", {"owner_scope": None}, True),
        ("service", "auth-disabled", {"owner_scope": ""}, False),
        ("service", "auth-disabled", {"owner_scope": "user:owner"}, False),
    ],
)
def test_media_read_and_cancel_preserve_owner_scope_decisions(
    monkeypatch, case
):
    kind, subject, owner_fields, accepted = case
    from backend_identity import BackendPrincipal
    from fastapi.testclient import TestClient
    from media_operation_store import InMemoryMediaOperationStore

    main = _fresh_main(monkeypatch)
    op_id = _seed_inflight_operation(main, budget_tracked=False)
    operation = asyncio.run(main.MEDIA_OPERATION_STORE.get(op_id))
    operation.update(owner_fields)
    operation["last_payload"]["status"] = "succeeded"
    operation["reconciled"] = True
    monkeypatch.setattr(main, "MEDIA_OPERATION_STORE", InMemoryMediaOperationStore())
    principal = BackendPrincipal(kind=kind, subject=subject)
    # Scope policy is isolated here; real signed user tokens are covered in
    # test_backend_identity, including the route's authentication dependency.
    monkeypatch.setitem(
        main.app.dependency_overrides, main.require_backend_principal,
        lambda: principal,
    )
    constructor = Mock(side_effect=AssertionError("unexpected provider construction"))
    poll = AsyncMock(side_effect=AssertionError("unexpected provider poll"))
    cancel = AsyncMock(side_effect=AssertionError("unexpected provider cancellation"))
    monkeypatch.setattr(main, "FalClient", constructor)
    monkeypatch.setattr(main, "ComfyUIMediaClient", constructor)
    monkeypatch.setattr(main, "_poll_media_operation_or_raise", poll)
    monkeypatch.setattr(main, "_cancel_media_provider", cancel)
    client = TestClient(main.app)
    path = f"/media/operations/{op_id}"
    missing_read = client.get(path)
    missing_cancel = client.post(f"{path}/cancel")
    assert missing_read.status_code == missing_cancel.status_code == 404
    assert missing_read.json() == missing_cancel.json() == {
        "detail": f"Media operation {op_id} not found"
    }

    asyncio.run(main.MEDIA_OPERATION_STORE.create(operation))
    read = client.get(path)
    cancelled = client.post(f"{path}/cancel")
    if accepted:
        assert read.status_code == 200
        assert read.json() == {
            **operation["last_payload"], "operation_url": path,
            **_NO_RUN_FACTS,
        }
        assert cancelled.status_code == 409
        assert cancelled.json() == {
            "detail": f"Media operation {op_id} is already terminal (succeeded)"
        }
    else:
        assert read.status_code == cancelled.status_code == 404
        assert read.json() == cancelled.json() == missing_read.json()
    constructor.assert_not_called()
    poll.assert_not_called()
    cancel.assert_not_called()


def test_media_cancel_delegates_once_to_shared_owned_loader(monkeypatch):
    from backend_identity import BackendPrincipal
    from fastapi.testclient import TestClient

    main = _fresh_main(monkeypatch)
    op_id = _seed_inflight_operation(main, budget_tracked=False)
    operation = asyncio.run(main.MEDIA_OPERATION_STORE.get(op_id))
    payload = dict(operation["last_payload"], status="succeeded")
    asyncio.run(main.MEDIA_OPERATION_STORE.transition_payload(op_id, payload))
    principal = BackendPrincipal(kind="service", subject="auth-disabled")
    monkeypatch.setitem(
        main.app.dependency_overrides, main.require_backend_principal,
        lambda: principal,
    )
    lookup = AsyncMock(wraps=main.MEDIA_OPERATION_STORE.get)
    owned_loader = AsyncMock(wraps=main._owned_media_operation)
    constructor = Mock(side_effect=AssertionError("unexpected provider construction"))
    poll = AsyncMock(side_effect=AssertionError("unexpected provider poll"))
    cancel = AsyncMock(side_effect=AssertionError("unexpected provider cancellation"))
    monkeypatch.setattr(main.MEDIA_OPERATION_STORE, "get", lookup)
    monkeypatch.setattr(main, "_owned_media_operation", owned_loader)
    monkeypatch.setattr(main, "FalClient", constructor)
    monkeypatch.setattr(main, "ComfyUIMediaClient", constructor)
    monkeypatch.setattr(main, "_poll_media_operation_or_raise", poll)
    monkeypatch.setattr(main, "_cancel_media_provider", cancel)

    response = TestClient(main.app).post(f"/media/operations/{op_id}/cancel")

    assert response.status_code == 409
    assert response.json() == {
        "detail": f"Media operation {op_id} is already terminal (succeeded)"
    }
    owned_loader.assert_awaited_once_with(op_id, principal)
    lookup.assert_awaited_once_with(op_id)
    constructor.assert_not_called()
    poll.assert_not_called()
    cancel.assert_not_called()


def test_media_cancel_requests_provider_cancellation_without_releasing_budget(monkeypatch):
    main = _fresh_main(monkeypatch)
    op_id = _seed_inflight_operation(main)
    spy = _ReconcileSpy()
    monkeypatch.setattr(main, "MEDIA_BUDGET_ENGINE", spy, raising=False)
    _CancelFalClient.result = True
    monkeypatch.setattr(main, "FalClient", _CancelFalClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(f"/media/operations/{op_id}/cancel")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "cancellation_requested"
    assert body["provenance"]["provider_cancellation_requested"] is True
    assert spy.calls == []
    persisted = asyncio.run(main.MEDIA_OPERATION_STORE.get(op_id))
    assert persisted["reconciled"] is False


def test_media_cancel_retries_cas_after_concurrent_nonterminal_poll(monkeypatch):
    main = _fresh_main(monkeypatch)
    op_id = _seed_inflight_operation(main)
    base_store = main.MEDIA_OPERATION_STORE

    class RacingStore:
        def __init__(self):
            self.expected_statuses = []
            self.raced = False

        async def get(self, operation_id):
            return await base_store.get(operation_id)

        async def transition_payload(
            self, operation_id, payload, *, expected_status=None
        ):
            self.expected_statuses.append(expected_status)
            if not self.raced:
                self.raced = True
                current = await base_store.get(operation_id)
                polled = dict(current["last_payload"])
                polled["status"] = "queued"
                await base_store.transition_payload(operation_id, polled)
            return await base_store.transition_payload(
                operation_id, payload, expected_status=expected_status
            )

    racing_store = RacingStore()
    monkeypatch.setattr(main, "MEDIA_OPERATION_STORE", racing_store)
    _CancelFalClient.result = True
    _CancelFalClient.constructions = 0
    monkeypatch.setattr(main, "FalClient", _CancelFalClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(f"/media/operations/{op_id}/cancel")

    assert response.status_code == 200
    assert response.json() == {
        "operation_id": op_id,
        "status": "cancellation_requested",
        "provider": "fal",
        "model": "fal-ai/flux/dev",
        "modality": "image",
        "operation_url": f"/media/operations/{op_id}",
        "artifact_url": None,
        "artifacts": [],
        "cost_usd": None,
        "license": "fal/provider-terms",
        "provenance": {
            "provider_request_id": op_id,
            "provider_cancellation_requested": True,
        },
        "raw": {},
        **_NO_RUN_FACTS,
    }
    assert racing_store.expected_statuses[:2] == ["in_progress", "queued"]
    assert _CancelFalClient.constructions == 1


def test_media_cancel_is_idempotent_409_when_already_terminal(monkeypatch):
    main = _fresh_main(monkeypatch)
    op_id = _seed_inflight_operation(main)
    spy = _ReconcileSpy()
    monkeypatch.setattr(main, "MEDIA_BUDGET_ENGINE", spy, raising=False)
    _CancelFalClient.result = True
    _CancelFalClient.constructions = 0
    cancel = AsyncMock(wraps=main._cancel_media_provider)
    monkeypatch.setattr(main, "_cancel_media_provider", cancel)
    monkeypatch.setattr(main, "FalClient", _CancelFalClient, raising=False)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    assert client.post(f"/media/operations/{op_id}/cancel").status_code == 200
    second = client.post(f"/media/operations/{op_id}/cancel")
    assert second.status_code == 409
    assert second.json() == {
        "detail": f"Media operation {op_id} cancellation is already requested"
    }
    assert _CancelFalClient.constructions == 1
    cancel.assert_awaited_once()
    assert spy.calls == []


def test_media_poll_after_cancel_confirms_terminal_and_releases_budget(monkeypatch):
    main = _fresh_main(monkeypatch)
    op_id = _seed_inflight_operation(main)
    spy = _ReconcileSpy()
    monkeypatch.setattr(main, "MEDIA_BUDGET_ENGINE", spy, raising=False)
    _CancelFalClient.result = True
    _CancelFalClient.poll_status = "cancelled"
    _CancelFalClient.constructions = 0
    monkeypatch.setattr(main, "FalClient", _CancelFalClient, raising=False)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    assert client.post(f"/media/operations/{op_id}/cancel").status_code == 200
    poll = client.get(f"/media/operations/{op_id}")
    assert poll.status_code == 200
    assert poll.json()["status"] == "cancelled"
    assert len(spy.calls) == 1
    assert spy.calls[0]["status"] == "cancelled"


def test_media_poll_after_cancel_preserves_request_until_provider_is_terminal(
    monkeypatch,
):
    main = _fresh_main(monkeypatch)
    op_id = _seed_inflight_operation(main)
    spy = _ReconcileSpy()
    monkeypatch.setattr(main, "MEDIA_BUDGET_ENGINE", spy, raising=False)
    _CancelFalClient.result = True
    _CancelFalClient.poll_status = "running"
    monkeypatch.setattr(main, "FalClient", _CancelFalClient, raising=False)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    assert client.post(f"/media/operations/{op_id}/cancel").status_code == 200
    poll = client.get(f"/media/operations/{op_id}")

    assert poll.status_code == 200
    assert poll.json()["status"] == "cancellation_requested"
    assert poll.json()["provenance"]["provider_cancellation_requested"] is True
    assert spy.calls == []


def test_media_cancel_failure_retains_nonterminal_state_and_budget(monkeypatch):
    main = _fresh_main(monkeypatch)
    op_id = _seed_inflight_operation(main)
    spy = _ReconcileSpy()
    monkeypatch.setattr(main, "MEDIA_BUDGET_ENGINE", spy, raising=False)
    _CancelFalClient.result = RuntimeError("fal queue unreachable")
    monkeypatch.setattr(main, "FalClient", _CancelFalClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(f"/media/operations/{op_id}/cancel")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "cancellation_requested"
    assert body["provenance"]["provider_cancellation_requested"] is False
    assert spy.calls == []


def test_media_cancel_while_fal_disabled_retains_state_and_budget(monkeypatch):
    main = _fresh_main(monkeypatch, fal_source="disabled", fal_api_key="")
    op_id = _seed_inflight_operation(main)
    spy = _ReconcileSpy()
    monkeypatch.setattr(main, "MEDIA_BUDGET_ENGINE", spy, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(f"/media/operations/{op_id}/cancel")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "cancellation_requested"
    assert body["provenance"]["provider_cancellation_requested"] is False
    assert spy.calls == []


# ── #519: provider=comfyui route parity (submit/poll/cancel/img2img) ───────
def _fresh_main_comfyui(monkeypatch, *, comfyui_enabled: bool = True):
    """Same stubbing as _fresh_main, plus the source-aware ComfyUI gate
    (COMFYUI_SOURCE must be a non-disabled source, mirroring FAL_SOURCE)."""
    main = _fresh_main(monkeypatch)
    monkeypatch.setenv("COMFYUI_SOURCE", "container-cpu" if comfyui_enabled else "disabled")
    return main


class _FakeComfyUIMediaClient:
    """ComfyUIMediaClient stub capturing submit/poll/cancel calls.

    Constructed as ``ComfyUIMediaClient(model=...)`` (no api_key — local).
    """

    submit_kwargs = None
    poll_kwargs = None
    cancel_kwargs = None
    submit_payload = None
    poll_payload = None
    cancel_result = True
    cancel_calls = 0

    def __init__(self, *args, **kwargs):
        self.model = kwargs.get("model")

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def submit_media_operation(self, **kwargs):
        type(self).submit_kwargs = kwargs
        return type(self).submit_payload or {
            "operation_id": "comfyui-prompt-1",
            "status": "queued",
            "provider": "comfyui",
            "model": kwargs.get("model", "krea2-turbo-bf16"),
            "modality": kwargs.get("modality", "image"),
            "artifact_url": None,
            "artifacts": [],
            "cost_usd": 0.0,
            "license": "local/self-hosted",
            "provenance": {
                "provider_request_id": "comfyui-prompt-1",
                "modality": "image",
                "cost_basis": "local_zero",
            },
            "raw": {"prompt_id": "comfyui-prompt-1"},
        }

    async def get_media_operation(self, **kwargs):
        type(self).poll_kwargs = kwargs
        return type(self).poll_payload or {
            "operation_id": kwargs["operation_id"],
            "status": "succeeded",
            "provider": "comfyui",
            "model": "krea2-turbo-bf16",
            "modality": "image",
            "artifact_url": f"/media/operations/{kwargs['operation_id']}/artifacts/0",
            "artifacts": [
                {
                    "url": f"/media/operations/{kwargs['operation_id']}/artifacts/0",
                    "role": "image",
                    "content_type": "image/png",
                    "filename": "out.png",
                    "subfolder": "",
                    "folder_type": "output",
                }
            ],
            "cost_usd": 0.0,
            "license": "local/self-hosted",
            "provenance": {"provider_request_id": kwargs["operation_id"], "cost_basis": "local_zero"},
            "raw": {"history": {}},
        }

    async def cancel_media_operation(self, **kwargs):
        type(self).cancel_calls += 1
        type(self).cancel_kwargs = kwargs
        result = type(self).cancel_result
        if isinstance(result, Exception):
            raise result
        return result


def _reset_comfyui_fake():
    # Class-level capture must reset between tests.
    for attr in ("submit_kwargs", "poll_kwargs", "cancel_kwargs"):
        setattr(_FakeComfyUIMediaClient, attr, None)
    _FakeComfyUIMediaClient.submit_payload = None
    _FakeComfyUIMediaClient.poll_payload = None
    _FakeComfyUIMediaClient.cancel_result = True
    _FakeComfyUIMediaClient.cancel_calls = 0


def test_comfyui_submit_returns_202_with_local_zero_cost_envelope(monkeypatch):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "image",
            "provider": "comfyui",
            "model": "krea2-turbo-bf16",
            "input": {"prompt": "blue glass observatory", "width": 1024, "height": 1024},
        },
    )
    assert response.status_code == 202
    body = response.json()
    assert body["operation_id"] == "comfyui-prompt-1"
    assert body["status"] == "queued"
    assert body["provider"] == "comfyui"
    assert body["model"] == "krea2-turbo-bf16"
    assert body["cost_usd"] == 0.0  # local generation is free, recorded
    assert body["license"] == "local/self-hosted"
    assert body["provenance"]["cost_basis"] == "local_zero"
    assert body["operation_url"] == "/media/operations/comfyui-prompt-1"
    # The client was constructed with the model only (no provider key).
    assert _FakeComfyUIMediaClient.submit_kwargs["modality"] == "image"
    assert _FakeComfyUIMediaClient.submit_kwargs["model"] == "krea2-turbo-bf16"
    assert _FakeComfyUIMediaClient.submit_kwargs["input_payload"]["prompt"] == "blue glass observatory"


def test_comfyui_submit_503_when_comfyui_not_enabled(monkeypatch):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch, comfyui_enabled=False)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={"modality": "image", "provider": "comfyui", "model": "x", "input": {"prompt": "p"}},
    )
    assert response.status_code == 503
    assert "COMFYUI_SOURCE" in response.json()["detail"]


def test_comfyui_submit_503_when_source_disabled_despite_enabled_flag(monkeypatch):
    """The gate is source-aware: COMFYUI_SOURCE=disabled → 503 even though
    compose's COMFYUI_ENABLED stays true (the static flag alone is not trusted)."""
    _reset_comfyui_fake()
    main = _fresh_main(monkeypatch)
    monkeypatch.setenv("COMFYUI_ENABLED", "true")  # compose hardcodes this
    monkeypatch.setenv("COMFYUI_SOURCE", "disabled")
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={"modality": "image", "provider": "comfyui", "model": "x", "input": {"prompt": "p"}},
    )
    assert response.status_code == 503


def test_comfyui_submit_400_without_model(monkeypatch):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={"modality": "image", "provider": "comfyui", "input": {"prompt": "p"}},
    )
    assert response.status_code == 400
    assert "model" in response.json()["detail"].lower()


def test_comfyui_poll_normalizes_succeeded_with_proxy_artifact(monkeypatch):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={"modality": "image", "provider": "comfyui", "model": "krea2-turbo-bf16", "input": {"prompt": "p"}},
    )
    assert submitted.status_code == 202
    op_id = submitted.json()["operation_id"]

    polled = client.get(f"/media/operations/{op_id}")
    assert polled.status_code == 200
    body = polled.json()
    assert body["status"] == "succeeded"
    assert body["artifact_url"] == f"/media/operations/{op_id}/artifacts/0"
    assert body["artifacts"][0]["filename"] == "out.png"
    assert body["cost_usd"] == 0.0
    assert _FakeComfyUIMediaClient.poll_kwargs["operation_id"] == op_id


def test_comfyui_cancel_marks_terminal_and_propagates(monkeypatch):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={"modality": "image", "provider": "comfyui", "model": "krea2-turbo-bf16", "input": {"prompt": "p"}},
    )
    op_id = submitted.json()["operation_id"]

    response = client.post(f"/media/operations/{op_id}/cancel")
    assert response.status_code == 200
    body = response.json()
    # Cancel is nonterminal (cancellation_requested) and retains the spend
    # reservation until a later poll confirms terminal — the merged gateway's
    # hardening semantics (#518/#519): provider cancel was still delivered.
    assert body["status"] == "cancellation_requested"
    assert body["provenance"]["provider_cancellation_requested"] is True
    assert _FakeComfyUIMediaClient.cancel_kwargs["operation_id"] == op_id


@pytest.mark.parametrize(
    "first_result", [False, RuntimeError("ambiguous cancellation response")]
)
def test_comfyui_cancel_redelivers_after_ambiguous_first_attempt(
    monkeypatch, first_result
):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(
        main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False
    )

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={
            "modality": "image",
            "provider": "comfyui",
            "model": "krea2-turbo-bf16",
            "input": {"prompt": "p"},
        },
    )
    op_id = submitted.json()["operation_id"]
    _FakeComfyUIMediaClient.cancel_result = first_result

    first = client.post(f"/media/operations/{op_id}/cancel")
    assert first.status_code == 200
    assert first.json()["provenance"]["provider_cancellation_requested"] is False

    _FakeComfyUIMediaClient.cancel_result = True
    retried = client.post(f"/media/operations/{op_id}/cancel")
    assert retried.status_code == 200
    expected = first.json()
    assert expected["status"] == "cancellation_requested"
    expected["provenance"]["provider_cancellation_requested"] = True
    assert retried.json() == expected
    assert _FakeComfyUIMediaClient.cancel_calls == 2


def test_comfyui_confirmed_cancel_repeat_returns_current_operation(monkeypatch):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(
        main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False
    )

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={
            "modality": "image",
            "provider": "comfyui",
            "model": "krea2-turbo-bf16",
            "input": {"prompt": "p"},
        },
    )
    op_id = submitted.json()["operation_id"]

    first = client.post(f"/media/operations/{op_id}/cancel")
    assert first.status_code == 200
    expected = first.json()
    expected["provenance"]["provider_observation"] = "cancellation confirmed"
    operation = asyncio.run(main.MEDIA_OPERATION_STORE.get(op_id))
    enriched = dict(operation["last_payload"])
    enriched["provenance"] = {**enriched["provenance"], **expected["provenance"]}
    asyncio.run(main.MEDIA_OPERATION_STORE.transition_payload(
        op_id, enriched, expected_status="cancellation_requested"
    ))
    repeated = client.post(f"/media/operations/{op_id}/cancel")

    assert repeated.status_code == 200
    assert expected["status"] == "cancellation_requested"
    assert expected["provenance"]["provider_cancellation_requested"] is True
    assert repeated.json() == expected
    assert _FakeComfyUIMediaClient.cancel_calls == 1


def test_concurrent_comfyui_cancel_retries_remain_nonterminal(monkeypatch):
    import httpx

    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(
        main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False
    )

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={
            "modality": "image",
            "provider": "comfyui",
            "model": "krea2-turbo-bf16",
            "input": {"prompt": "p"},
        },
    )
    op_id = submitted.json()["operation_id"]
    _FakeComfyUIMediaClient.cancel_result = False
    assert client.post(f"/media/operations/{op_id}/cancel").status_code == 200

    async def retry_twice():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as async_client:
            return await asyncio.gather(
                async_client.post(f"/media/operations/{op_id}/cancel"),
                async_client.post(f"/media/operations/{op_id}/cancel"),
            )

    responses = asyncio.run(retry_twice())
    assert [response.status_code for response in responses] == [200, 200]
    persisted = asyncio.run(main.MEDIA_OPERATION_STORE.get(op_id))
    assert persisted["last_payload"]["status"] == "cancellation_requested"
    assert persisted["last_payload"]["provenance"][
        "provider_cancellation_requested"
    ] is False


def test_concurrent_comfyui_cancel_confirmation_is_monotonic(monkeypatch):
    import httpx

    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(
        main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False
    )

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={
            "modality": "image",
            "provider": "comfyui",
            "model": "krea2-turbo-bf16",
            "input": {"prompt": "p"},
        },
    )
    op_id = submitted.json()["operation_id"]
    _FakeComfyUIMediaClient.cancel_result = False
    assert client.post(f"/media/operations/{op_id}/cancel").status_code == 200

    class MixedResultClient(_FakeComfyUIMediaClient):
        calls = 0

        async def cancel_media_operation(self, **kwargs):
            type(self).calls += 1
            if type(self).calls == 1:
                await asyncio.sleep(0.05)
                return False
            return True

    monkeypatch.setattr(main, "ComfyUIMediaClient", MixedResultClient)

    async def retry_twice():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as async_client:
            return await asyncio.gather(
                async_client.post(f"/media/operations/{op_id}/cancel"),
                async_client.post(f"/media/operations/{op_id}/cancel"),
            )

    responses = asyncio.run(retry_twice())
    assert [response.status_code for response in responses] == [200, 200]
    persisted = asyncio.run(main.MEDIA_OPERATION_STORE.get(op_id))
    assert persisted["last_payload"]["provenance"][
        "provider_cancellation_requested"
    ] is True


def test_stale_comfyui_poll_preserves_confirmed_cancellation(monkeypatch):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient)
    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post("/media/generate", json={
        "provider": "comfyui", "modality": "image", "model": "krea2-turbo-bf16",
        "input": {"prompt": "p"},
    })
    assert submitted.status_code == 202
    op_id = submitted.json()["operation_id"]
    _FakeComfyUIMediaClient.cancel_result = False
    assert client.post(f"/media/operations/{op_id}/cancel").status_code == 200
    started, release = asyncio.Event(), asyncio.Event()

    class DelayedPollClient(_FakeComfyUIMediaClient):
        async def get_media_operation(self, **kwargs):
            started.set()
            await release.wait()
            return {**await super().get_media_operation(**kwargs), "status": "running"}

    monkeypatch.setattr(main, "ComfyUIMediaClient", DelayedPollClient)
    DelayedPollClient.cancel_result = True

    async def scenario():
        principal = main.BackendPrincipal(kind="service", subject="auth-disabled")
        polling = asyncio.create_task(main.get_media_operation(op_id, principal))
        await asyncio.wait_for(started.wait(), timeout=1)
        confirmed = await main.cancel_media_operation(op_id, principal)
        assert confirmed.provenance["provider_cancellation_requested"] is True
        calls = DelayedPollClient.cancel_calls
        release.set()
        polled = await polling
        assert polled.status == "cancellation_requested"
        assert polled.provenance["provider_cancellation_requested"] is True
        repeated = await main.cancel_media_operation(op_id, principal)
        assert repeated.provenance["provider_cancellation_requested"] is True
        assert DelayedPollClient.cancel_calls == calls

    asyncio.run(scenario())


def test_comfyui_cancel_on_terminal_returns_409(monkeypatch):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)

    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={"modality": "image", "provider": "comfyui", "model": "krea2-turbo-bf16", "input": {"prompt": "p"}},
    )
    op_id = submitted.json()["operation_id"]
    # Poll once to settle it as succeeded (terminal), then cancel must 409.
    client.get(f"/media/operations/{op_id}")
    response = client.post(f"/media/operations/{op_id}/cancel")
    assert response.status_code == 409
    assert response.json() == {
        "detail": f"Media operation {op_id} is already terminal (succeeded)"
    }


def test_comfyui_img2img_forwards_init_image_and_strength(monkeypatch):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={
            "modality": "image",
            "provider": "comfyui",
            "model": "sdxl_base.safetensors",
            "input": {
                "prompt": "remix",
                "image_url": "https://x/init.png",
                "strength": 0.5,
            },
        },
    )
    assert response.status_code == 202
    # img2img contract (#453 parity): init image + strength reach the client
    # under the same accepted keys.
    forwarded = _FakeComfyUIMediaClient.submit_kwargs["input_payload"]
    assert forwarded["image_url"] == "https://x/init.png"
    assert forwarded["strength"] == 0.5


def test_comfyui_with_image_to_3d_modality_returns_400(monkeypatch):
    """ComfyUI provider is image-only; image_to_3d stays on fal."""
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={"modality": "image_to_3d", "provider": "comfyui", "model": "x", "input": {"image": "i"}},
    )
    assert response.status_code == 400


def test_unknown_media_provider_returns_400(monkeypatch):
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)

    from fastapi.testclient import TestClient

    response = TestClient(main.app).post(
        "/media/generate",
        json={"modality": "image", "provider": "acme", "model": "x", "input": {"prompt": "p"}},
    )
    assert response.status_code == 400
    assert "provider" in response.json()["detail"].lower()


# --- owner-checked ComfyUI artifact route (#1379) ----------------------------

_ARTIFACT_JWT_SECRET = "atlas-test-supabase-jwt-secret-32-bytes"


def _artifact_user_headers(subject: str) -> dict[str, str]:
    import jwt

    token = jwt.encode(
        {"sub": subject, "role": "authenticated", "aud": "authenticated",
         "exp": int(time.time()) + 60},
        _ARTIFACT_JWT_SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _artifact_app(monkeypatch, owner: str, *, provider: str = "comfyui"):
    """A required-auth app holding one succeeded operation owned by ``owner``,
    with a ComfyUI client that records which file it was asked for."""
    import asyncio

    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setenv("BACKEND_IDENTITY_AUTH", "required")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", _ARTIFACT_JWT_SECRET)
    fetched: list[tuple[str, str, str]] = []

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_image_data(self, filename, subfolder, folder_type):
            fetched.append((filename, subfolder, folder_type))
            return b"\x89PNG"

    monkeypatch.setattr(main, "ComfyUIClient", _Client)
    artifacts = [{"url": "/media/operations/op-1/artifacts/0", "filename": "out.png",
                  "subfolder": "sub", "folder_type": "output"}]
    asyncio.run(main.MEDIA_OPERATION_STORE.create({
        "operation_id": "op-1", "provider": provider, "modality": "image",
        "model": "m", "created_at_epoch": time.time(), "timeout_seconds": 60,
        "owner_scope": f"user:{owner}", "budget_tracked": False, "reconciled": True,
        "last_payload": {"operation_id": "op-1", "status": "succeeded", "artifacts": artifacts},
    }))
    from fastapi.testclient import TestClient

    return TestClient(main.app), fetched


def test_operation_owner_fetches_its_comfyui_artifact(monkeypatch):
    owner = str(uuid.uuid4())
    client, fetched = _artifact_app(monkeypatch, owner)

    response = client.get("/media/operations/op-1/artifacts/0", headers=_artifact_user_headers(owner))

    assert response.status_code == 200
    assert response.content == b"\x89PNG"
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert fetched == [("out.png", "sub", "output")]


def test_unknown_artifact_type_is_served_as_an_attachment(monkeypatch):
    # HTML/SVG rendered inline would run script, so an unknown type downloads.
    import asyncio

    owner = str(uuid.uuid4())
    client, fetched = _artifact_app(monkeypatch, owner)
    import main

    artifacts = [{"filename": "page.html", "subfolder": "", "folder_type": "output"}]
    asyncio.run(main.MEDIA_OPERATION_STORE.create({
        "operation_id": "op-html", "provider": "comfyui", "modality": "image", "model": "m",
        "created_at_epoch": time.time(), "timeout_seconds": 60,
        "owner_scope": f"user:{owner}", "budget_tracked": False, "reconciled": True,
        "last_payload": {"operation_id": "op-html", "status": "succeeded", "artifacts": artifacts},
    }))

    response = client.get("/media/operations/op-html/artifacts/0", headers=_artifact_user_headers(owner))

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"].startswith("attachment")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert fetched == [("page.html", "", "output")]


def test_another_user_cannot_fetch_the_artifact(monkeypatch):
    client, fetched = _artifact_app(monkeypatch, str(uuid.uuid4()))

    response = client.get(
        "/media/operations/op-1/artifacts/0", headers=_artifact_user_headers(str(uuid.uuid4()))
    )

    assert response.status_code == 404
    assert fetched == []


def test_artifact_index_out_of_range_or_request_override_is_refused(monkeypatch):
    owner = str(uuid.uuid4())
    client, fetched = _artifact_app(monkeypatch, owner)
    headers = _artifact_user_headers(owner)

    assert client.get("/media/operations/op-1/artifacts/1", headers=headers).status_code == 404
    assert client.get("/media/operations/op-1/artifacts/-1", headers=headers).status_code == 404
    overridden = client.get(
        "/media/operations/op-1/artifacts/0",
        params={"filename": "other.png", "subfolder": "../x", "folder_type": "input"},
        headers=headers,
    )
    assert overridden.status_code == 200
    assert fetched == [("out.png", "sub", "output")]


def test_artifact_route_serves_only_comfyui_operations(monkeypatch):
    owner = str(uuid.uuid4())
    client, fetched = _artifact_app(monkeypatch, owner, provider="fal")

    response = client.get("/media/operations/op-1/artifacts/0", headers=_artifact_user_headers(owner))

    assert response.status_code == 404
    assert fetched == []


def test_artifact_route_matches_poll_ownership_for_service_and_anonymous_callers(monkeypatch):
    client, fetched = _artifact_app(monkeypatch, str(uuid.uuid4()))
    monkeypatch.setenv("BACKEND_INTERNAL_API_TOKEN", "internal-secret")

    service = client.get(
        "/media/operations/op-1/artifacts/0", headers={"Authorization": "Bearer internal-secret"}
    )
    anonymous = client.get("/media/operations/op-1/artifacts/0")

    assert service.status_code == 404  # a user's operation is not the service scope
    assert anonymous.status_code == 401
    assert fetched == []


def test_malformed_stored_artifact_is_not_found_not_a_server_error(monkeypatch):
    import asyncio

    owner = str(uuid.uuid4())
    client, fetched = _artifact_app(monkeypatch, owner)
    import main

    for op_id, artifacts in (("op-bad", ["not-a-dict"]), ("op-empty", [{"filename": ""}])):
        asyncio.run(main.MEDIA_OPERATION_STORE.create({
            "operation_id": op_id, "provider": "comfyui", "modality": "image", "model": "m",
            "created_at_epoch": time.time(), "timeout_seconds": 60,
            "owner_scope": f"user:{owner}", "budget_tracked": False, "reconciled": True,
            "last_payload": {"operation_id": op_id, "status": "succeeded", "artifacts": artifacts},
        }))
        response = client.get(f"/media/operations/{op_id}/artifacts/0", headers=_artifact_user_headers(owner))
        assert response.status_code == 404
    assert fetched == []


def test_poll_then_follow_artifact_url_serves_the_file(monkeypatch):
    """End to end on the gateway: the artifact_url a poll returns is fetchable
    by the same caller."""
    _reset_comfyui_fake()
    main = _fresh_main_comfyui(monkeypatch)
    monkeypatch.setattr(main, "ComfyUIMediaClient", _FakeComfyUIMediaClient, raising=False)

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_image_data(self, filename, subfolder, folder_type):
            return f"{filename}|{subfolder}|{folder_type}".encode()

    monkeypatch.setattr(main, "ComfyUIClient", _Client)
    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    submitted = client.post(
        "/media/generate",
        json={"modality": "image", "provider": "comfyui", "model": "krea2-turbo-bf16", "input": {"prompt": "p"}},
    )
    polled = client.get(f"/media/operations/{submitted.json()['operation_id']}").json()

    followed = client.get(polled["artifact_url"])

    assert followed.status_code == 200
    assert followed.content == b"out.png||output"

