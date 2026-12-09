"""Contracts for the cloud-egress redaction prototype (#1214).

Everything runs offline: the proxy forwards to a mock upstream on loopback,
never to a cloud endpoint.
"""

from __future__ import annotations

import importlib.util
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import urllib.request

import pytest


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "examples/redaction-eval"
SEEDED = ("dana.kowalski@example.org", "(555) 014-2398", "sk-proj-Q9xT4mLw2ZbR7vKc8NpY3sHd")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SOURCE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def proxy_for(monkeypatch):
    monkeypatch.syspath_prepend(str(SOURCE))
    monkeypatch.delitem(sys.modules, "redact", raising=False)
    module = _load("redact_proxy")
    received: list[bytes] = []

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            received.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_args):
            return

    servers = [ThreadingHTTPServer(("127.0.0.1", 0), Upstream)]

    def start(mode):
        upstream = f"http://127.0.0.1:{servers[0].server_address[1]}"
        servers.append(module.make_server(upstream, mode))
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{servers[-1].server_address[1]}", received

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _post(url, body: bytes):
    request = urllib.request.Request(url + "/v1/chat/completions", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.status == 200


def _chat_body() -> bytes:
    content = "Mail " + SEEDED[0] + ", call " + SEEDED[1] + ", key " + SEEDED[2] + "."
    return json.dumps({"model": "cloud/x", "messages": [
        {"role": "user", "content": content},
        {"role": "user", "content": [{"type": "text", "text": content}]},
    ]}).encode()


def test_seeded_identifiers_never_reach_the_upstream(proxy_for):
    url, received = proxy_for("redact")
    _post(url, _chat_body())

    forwarded = received[0].decode()
    assert not [value for value in SEEDED if value in forwarded]
    assert forwarded.count("<EMAIL>") == 2 and forwarded.count("<API_KEY>") == 2


def test_passthrough_mode_forwards_bytes_unchanged(proxy_for):
    url, received = proxy_for("off")
    body = b'{"messages": [{"role":"user",  "content": "' + SEEDED[0].encode() + b'"}]}\n'
    _post(url, body)

    assert received == [body]


def test_logs_hold_counts_and_types_only(proxy_for, caplog):
    caplog.set_level(logging.INFO, logger="redact_proxy")
    url, _received = proxy_for("redact")
    _post(url, _chat_body())

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "API_KEY=2" in logged and "EMAIL=2" in logged and "PHONE=2" in logged
    assert not [value for value in SEEDED if value in logged]
    assert "->" not in logged and "{" not in logged  # no replacement map


def test_rules_measurement_reports_every_type_of_the_fixture(capsys):
    measure = _load("measure")
    assert measure.main(["--engine", "rules"]) == 0

    table = capsys.readouterr().out.splitlines()
    assert table[1].split() == ["type", "expected", "found", "false_positive", "miss"]
    assert sorted(line.split()[0] for line in table[2:]) == ["API_KEY", "EMAIL", "PERSON", "PHONE"]
