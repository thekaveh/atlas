"""Host-side Ollama model provisioning for ``ollama-localhost`` (#757).

The host analog of the ``ollama-pull`` init container: same declared union
(OLLAMA_USER_MODELS ∪ OLLAMA_CUSTOM_MODELS — so ``model_sidecars.ollama``
provisions identically across sources), same ``POST /api/pull`` mechanism,
same non-fatal per-tag philosophy. All network is mocked — hermetic on CI.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "bootstrapper"))

import services.ollama_localhost as ol  # noqa: E402


# ── declared set + base url ──────────────────────────────────────────


def test_declared_models_union_order_dedup():
    env = {
        "OLLAMA_USER_MODELS": "qwen3.8:latest, nomic-embed-text",
        "OLLAMA_CUSTOM_MODELS": "ornith:35b,qwen3.8:latest, ,",
    }
    assert ol.declared_models(env) == [
        "qwen3.8:latest", "nomic-embed-text", "ornith:35b",
    ]
    assert ol.declared_models({}) == []


def test_host_base_url_default_and_override():
    assert ol.host_base_url({}) == "http://localhost:11434"
    assert ol.host_base_url({"OLLAMA_LOCALHOST_PORT": "21434"}) == "http://localhost:21434"
    # A malformed port must degrade to the default, never crash the launch
    # or the doctor with http.client.InvalidURL (hardening).
    assert ol.host_base_url({"OLLAMA_LOCALHOST_PORT": "abc"}) == "http://localhost:11434"


def test_list_host_tags_swallows_invalid_url(monkeypatch):
    import http.client

    def boom(*a, **k):
        raise http.client.InvalidURL("nonnumeric port")

    monkeypatch.setattr(ol.urllib.request, "urlopen", boom)
    assert ol.list_host_tags("http://localhost:abc") is None


# ── /api/tags listing ────────────────────────────────────────────────


class _FakeResponse:
    def __init__(self, payload: bytes):
        self._buf = io.BytesIO(payload)

    def read(self):
        return self._buf.read()

    def __iter__(self):
        return iter(self._buf.readlines())

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_list_host_tags_normalizes_and_handles_unreachable(monkeypatch):
    payload = json.dumps(
        {"models": [{"name": "ornith:35b"}, {"model": "nomic-embed-text"}]}
    ).encode()
    monkeypatch.setattr(
        ol.urllib.request, "urlopen", lambda *a, **k: _FakeResponse(payload)
    )
    tags = ol.list_host_tags("http://localhost:11434")
    assert tags == {"ornith:35b", "nomic-embed-text:latest"}  # bare → :latest

    def boom(*a, **k):
        raise ol.urllib.error.URLError("connection refused")

    monkeypatch.setattr(ol.urllib.request, "urlopen", boom)
    assert ol.list_host_tags("http://localhost:11434") is None


# ── pull streaming ───────────────────────────────────────────────────


def test_pull_one_streams_status_transitions_and_raises_on_error(monkeypatch):
    lines = b"\n".join(
        json.dumps(e).encode()
        for e in (
            {"status": "pulling manifest"},
            {"status": "downloading", "completed": 1},
            {"status": "downloading", "completed": 2},  # duplicate status: coalesced
            {"status": "success"},
        )
    )
    monkeypatch.setattr(
        ol.urllib.request, "urlopen", lambda *a, **k: _FakeResponse(lines)
    )
    logs: list[str] = []
    ol._pull_one("http://localhost:11434", "ornith:35b", log=logs.append)
    assert [l for l in logs if "downloading" in l] == ["  ornith:35b: downloading"]
    assert any("success" in l for l in logs)

    err = json.dumps({"error": "pull model manifest: file does not exist"}).encode()
    monkeypatch.setattr(
        ol.urllib.request, "urlopen", lambda *a, **k: _FakeResponse(err)
    )
    try:
        ol._pull_one("http://localhost:11434", "typo:1b", log=logs.append)
    except RuntimeError as exc:
        assert "does not exist" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("error event must raise")


# ── orchestration ────────────────────────────────────────────────────


def _env(**extra):
    env = {"OLLAMA_USER_MODELS": "present:1b", "OLLAMA_CUSTOM_MODELS": "missing:2b"}
    env.update(extra)
    return env


def test_pull_declared_skips_present_pulls_missing(monkeypatch):
    monkeypatch.setattr(ol, "list_host_tags", lambda base_url, **k: {"present:1b"})
    pulled: list[str] = []
    monkeypatch.setattr(
        ol, "_pull_one", lambda base_url, tag, *, log, **k: pulled.append(tag)
    )
    result = ol.pull_declared_models(_env())
    assert result.ok
    assert result.skipped == ["present:1b"]
    assert result.pulled == ["missing:2b"] and pulled == ["missing:2b"]


def test_pull_declared_isolates_per_tag_failures(monkeypatch):
    monkeypatch.setattr(ol, "list_host_tags", lambda base_url, **k: set())

    def flaky(base_url, tag, *, log, **k):
        if tag == "present:1b":
            raise RuntimeError("boom")

    monkeypatch.setattr(ol, "_pull_one", flaky)
    result = ol.pull_declared_models(_env())
    assert not result.ok
    assert result.failed and "present:1b: boom" in result.failed[0]
    assert result.pulled == ["missing:2b"]  # later tag unaffected


def test_pull_declared_unreachable_short_circuits(monkeypatch):
    monkeypatch.setattr(ol, "list_host_tags", lambda base_url, **k: None)
    result = ol.pull_declared_models(_env())
    assert not result.reachable and not result.ok
    assert not result.pulled and not result.skipped and not result.failed


def test_pull_declared_nothing_declared_is_noop(monkeypatch):
    def explode(*a, **k):  # pragma: no cover - must not be called
        raise AssertionError("no network on empty declaration")

    monkeypatch.setattr(ol, "list_host_tags", explode)
    result = ol.pull_declared_models({})
    assert result.ok and not result.pulled and not result.skipped


def test_bare_declared_tag_matches_latest_on_host(monkeypatch):
    monkeypatch.setattr(
        ol, "list_host_tags", lambda base_url, **k: {"nomic-embed-text:latest"}
    )
    monkeypatch.setattr(
        ol, "_pull_one",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should skip")),
    )
    result = ol.pull_declared_models(
        {"OLLAMA_USER_MODELS": "nomic-embed-text", "OLLAMA_CUSTOM_MODELS": ""}
    )
    assert result.skipped == ["nomic-embed-text"]


# ── finalize hook gating ─────────────────────────────────────────────


class _Banner:
    def __init__(self):
        self.messages: list[tuple[str, str]] = []

    def show_status_message(self, message, level="info", *a, **k):
        self.messages.append((level, message))


def _starter(env):
    import start

    s = start.AtlasStarter.__new__(start.AtlasStarter)
    s.config_parser = NS(parse_env_file=lambda: dict(env))
    s.banner = _Banner()
    return s


def test_finalize_noop_for_container_source_and_empty_declaration(monkeypatch):
    def explode(*a, **k):  # pragma: no cover
        raise AssertionError("must not pull")

    monkeypatch.setattr(ol, "pull_declared_models", explode)
    s = _starter({"LLM_PROVIDER_SOURCE": "ollama-container-cpu",
                  "OLLAMA_USER_MODELS": "x:1b"})
    s._finalize_ollama_localhost_models()
    assert s.banner.messages == []
    s = _starter({"LLM_PROVIDER_SOURCE": "ollama-localhost"})
    s._finalize_ollama_localhost_models()
    assert s.banner.messages == []


def test_finalize_pulls_and_reports(monkeypatch):
    monkeypatch.setattr(
        ol, "pull_declared_models",
        lambda env, log=None: ol.OllamaPullResult(pulled=["a:1b"], skipped=["b:2b"]),
    )
    s = _starter({"LLM_PROVIDER_SOURCE": "ollama-localhost",
                  "OLLAMA_USER_MODELS": "a:1b,b:2b"})
    s._finalize_ollama_localhost_models()
    assert any("declared model tag(s)" in m for _, m in s.banner.messages)
    assert not any(level == "warning" for level, _ in s.banner.messages)


def test_finalize_warns_on_unreachable_and_failures(monkeypatch):
    monkeypatch.setattr(
        ol, "pull_declared_models",
        lambda env, log=None: ol.OllamaPullResult(reachable=False),
    )
    s = _starter({"LLM_PROVIDER_SOURCE": "ollama-localhost",
                  "OLLAMA_USER_MODELS": "a:1b"})
    s._finalize_ollama_localhost_models()
    assert any("ollama serve" in m for level, m in s.banner.messages if level == "warning")

    monkeypatch.setattr(
        ol, "pull_declared_models",
        lambda env, log=None: ol.OllamaPullResult(failed=["a:1b: boom"]),
    )
    s = _starter({"LLM_PROVIDER_SOURCE": "ollama-localhost",
                  "OLLAMA_USER_MODELS": "a:1b"})
    s._finalize_ollama_localhost_models()
    warnings = [m for level, m in s.banner.messages if level == "warning"]
    assert any("boom" in m for m in warnings)
    assert any("stack starts anyway" in m for m in warnings)


def test_a_stalled_pull_fails_at_the_stall_bound_and_is_retried_once(monkeypatch):
    """The read timeout was 3600 s and a failed pull was final (#1361)."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    attempts: list[int] = []
    released = threading.Event()

    class Pull(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - http.server API
            # Read the request body: closing a socket with unread input makes
            # the kernel send RST, which reset the second (good) attempt.
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            attempts.append(1)
            if len(attempts) == 1:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"pulling manifest"}\n')
                self.wfile.flush()
                released.wait(20)  # silent past the stall bound
                return
            body = b'{"status":"pulling manifest"}\n{"status":"success"}\n'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Pull)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(ol, "_PULL_STALL_TIMEOUT", 2.0, raising=False)
    monkeypatch.setattr(ol, "list_host_tags", lambda base_url, **k: set())
    logs: list[str] = []
    try:
        result = ol.pull_declared_models(
            {"OLLAMA_USER_MODELS": "tiny:1b", "OLLAMA_LOCALHOST_PORT": str(server.server_port)},
            log=logs.append,
        )
    finally:
        released.set()
        server.shutdown()
        server.server_close()

    assert (result.pulled, result.failed, len(attempts)) == (["tiny:1b"], [], 2)
    assert any("retrying once" in line for line in logs)


def test_list_host_tags_treats_a_foreign_json_shape_as_unreachable(monkeypatch):
    """Another service on the port answered `[]`: AttributeError aborted the
    launch and rolled back the managed hosts it had started (cycle 39)."""
    assert ol._tag_names({"models": None}) == set() and ol._tag_names({"models": []}) == set()
    for body in ([], "ok", {}, {"status": "ok"}, {"models": {"a": 1}}):
        payload = json.dumps(body).encode()
        monkeypatch.setattr(ol.urllib.request, "urlopen", lambda *a, _p=payload, **k: _FakeResponse(_p))
        result = ol.list_host_tags("http://localhost:11434")
        assert result is None, (body, result)


@pytest.mark.parametrize("body,complete", [
    (b"", False),
    (b'{"status":"pulling manifest"}\n', False),
    (b'{"status":"pulling manifest"}\n{"status":', False),
    (b'{"status":"pulling manifest"}\n{"status":"success"', False),
    (b'{"status":"success"}\n', True),
])
def test_host_pull_requires_a_completion_event(monkeypatch, body, complete):
    attempts = []

    def respond(request, **_kwargs):
        attempts.append(json.loads(request.data)["model"])
        return _FakeResponse(body)

    monkeypatch.setattr(ol, "list_host_tags", lambda *_args: set())
    monkeypatch.setattr(ol.urllib.request, "urlopen", respond)
    logs = []
    result = ol.pull_declared_models({"OLLAMA_USER_MODELS": "fixture:1b"}, log=logs.append)

    assert result.ok is complete
    assert result.pulled == (["fixture:1b"] if complete else [])
    assert len(result.failed) == (0 if complete else 1)
    assert attempts == ["fixture:1b"] * (1 if complete else 2)
    assert any("✓ fixture:1b pulled" in line for line in logs) is complete


def test_host_incomplete_pull_retries_to_success(monkeypatch):
    bodies = iter([b'{"status":"pulling manifest"}\n', b'{"status":"success"}\n'])
    attempts = []

    def respond(request, **_kwargs):
        attempts.append(json.loads(request.data)["model"])
        return _FakeResponse(next(bodies))

    monkeypatch.setattr(ol, "list_host_tags", lambda *_args: set())
    monkeypatch.setattr(ol.urllib.request, "urlopen", respond)
    result = ol.pull_declared_models({"OLLAMA_USER_MODELS": "fixture:1b"})

    assert result.ok and result.pulled == ["fixture:1b"]
    assert attempts == ["fixture:1b", "fixture:1b"]


def test_host_incomplete_pull_keeps_later_models_independent(monkeypatch):
    attempts = []

    def respond(request, **_kwargs):
        tag = json.loads(request.data)["model"]
        attempts.append(tag)
        return _FakeResponse(b"" if tag == "missing:1b" else b'{"status":"success"}\n')

    monkeypatch.setattr(ol, "list_host_tags", lambda *_args: set())
    monkeypatch.setattr(ol.urllib.request, "urlopen", respond)
    result = ol.pull_declared_models({"OLLAMA_USER_MODELS": "missing:1b,good:2b"})

    assert not result.ok and len(result.failed) == 1
    assert result.failed[0].startswith("missing:1b:")
    assert result.pulled == ["good:2b"]
    assert attempts == ["missing:1b", "missing:1b", "good:2b"]
