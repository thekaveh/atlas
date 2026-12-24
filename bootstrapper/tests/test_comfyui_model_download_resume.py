"""comfyui-init resumes interrupted downloads with the real GNU wget (#2274).

test_comfyui_model_downloader.py imitates wget with a fake. These tests run the
client the init image installs against a local server that cuts the transfer,
ignores Range, or meets a partial from another version of the model.
"""

from __future__ import annotations

from collections.abc import Iterator
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import signal
import subprocess
import threading
import time

import pytest

from tests.test_comfyui_model_downloader import (
    SCRIPT,
    _assert_no_transfer_debris,
    _assert_only_a_private_partial_remains,
    _row,
    _run_script,
    _setup,
)


MODEL_BODY = bytes(range(256)) * 800
HALF = len(MODEL_BODY) // 2


def _has_gnu_wget() -> bool:
    if shutil.which("wget") is None or shutil.which("timeout") is None:
        return False
    version = subprocess.run(["wget", "--version"], capture_output=True, text=True, check=False)
    return version.stdout.startswith("GNU Wget")


needs_gnu_wget = pytest.mark.skipif(not _has_gnu_wget(), reason="needs GNU wget and timeout")


class _ModelServer(ThreadingHTTPServer):
    """Serves MODEL_BODY and records each request's Range header."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _ModelHandler)
        self.ranges: list[str | None] = []
        self.honor_range = True
        self.stop_at: int | None = None  # drop the connection after this many bytes
        self.stall = False  # hold the connection open there instead
        self.release = threading.Event()


class _ModelHandler(BaseHTTPRequestHandler):
    server: _ModelServer

    def log_message(self, *_args: object) -> None:
        pass

    def do_GET(self) -> None:
        requested = self.headers.get("Range")
        self.server.ranges.append(requested)
        start = 0
        if requested and self.server.honor_range:
            start = int(requested.removeprefix("bytes=").split("-")[0])
        if start >= len(MODEL_BODY):
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{len(MODEL_BODY)}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(206 if start else 200)
        if start:
            end = len(MODEL_BODY) - 1
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(MODEL_BODY)}")
        self.send_header("Content-Length", str(len(MODEL_BODY) - start))
        self.end_headers()
        self.wfile.write(MODEL_BODY[start : self.server.stop_at])
        if self.server.stall:
            self.server.release.wait(timeout=20)


@pytest.fixture
def model_server() -> Iterator[_ModelServer]:
    server = _ModelServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.release.set()
    server.shutdown()
    server.server_close()


def _real_wget_setup(tmp_path: Path, server: _ModelServer) -> tuple[Path, dict[str, str]]:
    row = _row(
        url=f"http://127.0.0.1:{server.server_port}/model.bin",
        sha=hashlib.sha256(MODEL_BODY).hexdigest(),
        source="custom",
    )
    _, models, _, _, env = _setup(tmp_path, row)
    env["PATH"] = os.environ["PATH"]  # the real wget, not the fake one
    env["no_proxy"] = "127.0.0.1"
    env["COMFYUI_DOWNLOAD_RETRIES"] = "1"
    env["COMFYUI_DOWNLOAD_CONNECT_TIMEOUT_SECONDS"] = "15"
    env["COMFYUI_DOWNLOAD_TOTAL_TIMEOUT_SECONDS"] = "15"
    return models, env


@needs_gnu_wget
@pytest.mark.parametrize("honor_range", [True, False], ids=["range", "range-ignored"])
def test_gnu_wget_finishes_a_download_the_server_cut_off(
    tmp_path: Path, model_server: _ModelServer, honor_range: bool
) -> None:
    models, env = _real_wget_setup(tmp_path, model_server)
    model_server.honor_range = honor_range
    model_server.stop_at = HALF
    assert _run_script(env).returncode != 0
    _assert_only_a_private_partial_remains(models, MODEL_BODY[:HALF])

    model_server.stop_at = None
    second = _run_script(env)
    assert second.returncode == 0, second.stdout + second.stderr
    assert model_server.ranges == [None, f"bytes={HALF}-"]
    assert (models / "checkpoints/model.bin").read_bytes() == MODEL_BODY
    _assert_no_transfer_debris(models)


@needs_gnu_wget
def test_gnu_wget_resumes_after_a_sigterm(tmp_path: Path, model_server: _ModelServer) -> None:
    models, env = _real_wget_setup(tmp_path, model_server)
    model_server.stop_at = HALF
    model_server.stall = True
    partial = models / "checkpoints/model.bin.part"
    first = subprocess.Popen(
        ["sh", str(SCRIPT)], env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if partial.exists() and partial.stat().st_size == HALF:
            break
        time.sleep(0.02)
    first.send_signal(signal.SIGTERM)
    first.communicate(timeout=10)
    _assert_only_a_private_partial_remains(models, MODEL_BODY[:HALF])

    model_server.stop_at = None
    model_server.stall = False
    assert _run_script(env).returncode == 0
    assert model_server.ranges == [None, f"bytes={HALF}-"]
    assert (models / "checkpoints/model.bin").read_bytes() == MODEL_BODY


@needs_gnu_wget
@pytest.mark.parametrize(
    "stale",
    [b"v1" * (HALF // 2), b"v1" * (len(MODEL_BODY) // 2), b"v1" * len(MODEL_BODY)],
    ids=["other-version-half", "corrupt-full-size", "other-version-larger"],
)
def test_gnu_wget_never_publishes_another_versions_partial(
    tmp_path: Path, model_server: _ModelServer, stale: bytes
) -> None:
    models, env = _real_wget_setup(tmp_path, model_server)
    target = models / "checkpoints/model.bin"
    target.parent.mkdir(parents=True)
    Path(f"{target}.part").write_bytes(stale)

    first = _run_script(env)
    assert first.returncode != 0
    assert "checksum mismatch" in first.stdout
    assert not target.exists()
    _assert_no_transfer_debris(models)

    assert _run_script(env).returncode == 0
    assert model_server.ranges == [f"bytes={len(stale)}-", None]
    assert target.read_bytes() == MODEL_BODY


@needs_gnu_wget
def test_gnu_wget_publishes_a_partial_that_was_already_complete(
    tmp_path: Path, model_server: _ModelServer
) -> None:
    """A stop between the last byte and the publish must not cost a download."""
    models, env = _real_wget_setup(tmp_path, model_server)
    target = models / "checkpoints/model.bin"
    target.parent.mkdir(parents=True)
    Path(f"{target}.part").write_bytes(MODEL_BODY)

    assert _run_script(env).returncode == 0
    assert target.read_bytes() == MODEL_BODY
    assert target.stat().st_mode & 0o777 == 0o644
    _assert_no_transfer_debris(models)
