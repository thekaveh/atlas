"""A redacting pass-through proxy for an OpenAI-style chat API (#1214).

    python examples/redaction-eval/redact_proxy.py --upstream http://127.0.0.1:4000 --port 8899

Evaluation only: it redacts ``messages[].content`` (strings and text parts) of
JSON request bodies with redact.py, then forwards the request to the upstream.
``--mode off`` forwards every body byte for byte. It logs counts and entity
types only, never content and never a replacement map. Point it at a mock or
local endpoint; it is not wired into Atlas.
"""
from __future__ import annotations

import argparse
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import sys
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import redact  # noqa: E402

LOG = logging.getLogger("redact_proxy")
_FORWARDED = ("Content-Type", "Authorization", "Accept")


def _redact_content(content, counts: Counter):
    if isinstance(content, str):
        text, found = redact.redact(content)
        counts.update(found)
        return text
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                part["text"] = _redact_content(part["text"], counts)
    return content


def redact_body(body: bytes, mode: str) -> tuple[bytes, Counter]:
    """The body to forward and the redaction counts; untouched when off or not JSON."""
    counts: Counter = Counter()
    if mode == "off":
        return body, counts
    try:
        document = json.loads(body)
    except ValueError:
        return body, counts
    messages = document.get("messages") if isinstance(document, dict) else None
    if not isinstance(messages, list):
        return body, counts
    for message in messages:
        if isinstance(message, dict) and "content" in message:
            message["content"] = _redact_content(message["content"], counts)
    return json.dumps(document).encode(), counts


def make_handler(upstream: str, mode: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server naming
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            forwarded, counts = redact_body(body, mode)
            LOG.info("redacted %s", ",".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none")
            headers = {k: self.headers[k] for k in _FORWARDED if self.headers.get(k)}
            request = urllib.request.Request(upstream.rstrip("/") + self.path, forwarded, headers)
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    status, reply = response.status, response.read()
            except urllib.error.HTTPError as error:
                status, reply = error.code, error.read()
            self.send_response(status)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *_args) -> None:  # request lines stay out of the log
            return

    return Handler


def make_server(upstream: str, mode: str, port: int = 0) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(upstream, mode))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--upstream", required=True)
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--mode", choices=("redact", "off"), default="redact")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(name)s %(message)s")
    make_server(args.upstream, args.mode, args.port).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
