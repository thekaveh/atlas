"""#2298: doctor reports on the attached host LLM server without exposing its key."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import socket
import threading

import pytest

from core.local_llm_attach_doctor import check
import start

KEY = "lm-studio-secret"
MODEL = "qwen3-8b"


class _Server(HTTPServer):
    status = 200
    body = json.dumps({"data": [{"id": MODEL}, {"id": "other"}]})
    seen: list[tuple[str, str, str | None]]


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_GET(self) -> None:
        self.server.seen.append((self.command, self.path, self.headers.get("Authorization")))
        self.send_response(self.server.status)
        self.end_headers()
        self.wfile.write(self.server.body.encode())

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[_Server]:
    instance = _Server(("127.0.0.1", 0), _Handler)
    instance.seen = []
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    yield instance
    instance.shutdown()
    instance.server_close()
    thread.join()


@pytest.fixture
def run(server: _Server) -> Callable[..., dict]:
    def _run(**overrides: str) -> dict:
        settings = {"SOURCE": "localhost", "LOCALHOST_PORT": str(server.server_port), "MODEL": MODEL,
                    "API_KEY": KEY, **overrides}
        result = check({f"LOCAL_LLM_ATTACH_{name}": value for name, value in settings.items()})
        assert set(result) == {"id", "status", "message", "details"}
        assert KEY not in json.dumps(result)
        return result

    return _run


def test_a_listed_model_passes_with_one_authenticated_read(run, server: _Server) -> None:
    assert run()["status"] == "pass"
    assert server.seen == [("GET", "/v1/models", f"Bearer {KEY}")]


def test_no_key_sends_no_authorization(run, server: _Server) -> None:
    assert run(API_KEY="")["status"] == "pass"
    assert server.seen == [("GET", "/v1/models", None)]


@pytest.mark.parametrize("model", ["missing-model", ""])
def test_an_unlisted_or_blank_model_warns_and_lists_the_ids(run, model: str) -> None:
    result = run(MODEL=model)
    assert result["status"] == "warn"
    assert result["details"]["served_models"] == [MODEL, "other"]


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_credential_names_the_key_setting(run, server: _Server, status: int) -> None:
    server.status = status
    result = run()
    assert result["status"] == "fail"
    assert "LOCAL_LLM_ATTACH_API_KEY" in result["message"]


def test_another_http_error_fails(run, server: _Server) -> None:
    server.status = 500
    assert run()["message"].endswith("answered HTTP 500.")


@pytest.mark.parametrize("body", ["<html>", "[]", '{"models": []}'])
def test_a_reply_that_is_not_a_model_list_fails(run, server: _Server, body: str) -> None:
    server.body = body
    result = run()
    assert (result["status"], "OpenAI model list" in result["message"]) == ("fail", True)


def test_a_stopped_server_fails_with_the_next_step(run) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed = str(probe.getsockname()[1])
    result = run(LOCALHOST_PORT=closed)
    assert result["status"] == "fail"
    assert "Start it." in result["message"] and "beyond loopback" in result["message"]


def test_a_disabled_source_is_skipped_without_a_request(run, server: _Server) -> None:
    assert run(SOURCE="disabled")["status"] == "skipped"
    assert server.seen == []


def test_doctor_runs_the_check() -> None:
    assert start._doctor_check_local_llm_attach in start.DOCTOR_CHECKS
