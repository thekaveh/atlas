"""Remote-context base drift: only the reviewed platform manifests count (#2411).

Split from test_upstream_drift_watch.py so that file stays under the
600-logical-line module ceiling in test_maintenance_baseline.py.
"""

import json
import subprocess

import pytest

from scripts import upstream_drift_watch as watch


def test_probe_remote_build_contexts_reports_mutable_base_digest_drift(monkeypatch):
    context = watch.RemoteBuildContext(
        repository="example/project",
        ref="0123456789abcdef0123456789abcdef01234567",
        subdir="backend",
        dockerfile="Dockerfile",
    )
    monkeypatch.setattr(
        watch,
        "_load_remote_dockerfile",
        lambda *_a, **_k: "FROM python:3.12-slim\n",
    )
    monkeypatch.setattr(
        watch,
        "_resolve_image_digest",
        lambda *_a, **_k: ("sha256:" + "b" * 64, None),
    )
    platforms = {
        "python:3.12-slim@sha256:" + "a" * 64: _platform_digests("1", "2"),
        "python:3.12-slim": _platform_digests("1", "3"),
    }
    monkeypatch.setattr(
        watch,
        "_resolve_platform_digests",
        lambda reference, _timeout: (platforms[reference], None),
    )

    result = watch.probe_remote_build_contexts(
        (context,),
        expected_digests={"python:3.12-slim": "sha256:" + "a" * 64},
        http_timeout=2.0,
        image_timeout=3.0,
    )

    assert result.ok is False
    assert "python:3.12-slim digest drift" in result.detail
    assert "linux/arm64 sha256:222222222222 -> sha256:333333333333" in result.detail
    assert "linux/amd64" not in result.detail


def _platform_digests(amd64: str, arm64: str) -> dict[str, str]:
    return {
        "linux/amd64": "sha256:" + amd64 * 64,
        "linux/arm64": "sha256:" + arm64 * 64,
    }


def _python_context(monkeypatch) -> watch.RemoteBuildContext:
    monkeypatch.setattr(
        watch,
        "_load_remote_dockerfile",
        lambda *_a, **_k: "FROM python:3.12-slim\n",
    )
    return watch.RemoteBuildContext(
        repository="example/project",
        ref="0123456789abcdef0123456789abcdef01234567",
        subdir="backend",
        dockerfile="Dockerfile",
    )


def test_reviewed_platforms_match_the_container_scan_platforms():
    from scripts import container_security

    assert watch._REVIEWED_PLATFORMS == container_security._DEFAULT_SCAN_PLATFORMS


def test_probe_remote_build_contexts_skips_platform_lookup_when_index_matches(monkeypatch):
    context = _python_context(monkeypatch)
    reviewed = "sha256:" + "a" * 64
    monkeypatch.setattr(watch, "_resolve_image_digest", lambda *_a, **_k: (reviewed, None))

    def unexpected(*_args, **_kwargs):
        raise AssertionError("an unchanged index needs no platform lookup")

    monkeypatch.setattr(watch, "_resolve_platform_digests", unexpected)

    result = watch.probe_remote_build_contexts(
        (context,),
        expected_digests={"python:3.12-slim": reviewed},
        http_timeout=2.0,
        image_timeout=3.0,
    )

    assert result == watch.ProbeResult(
        "remote build contexts",
        True,
        "validated 1 pinned Dockerfile(s) and matched 1 reviewed base-image digest(s)",
    )


def test_probe_remote_build_contexts_carries_index_move_with_unchanged_platforms(monkeypatch):
    context = _python_context(monkeypatch)
    reviewed = "sha256:" + "a" * 64
    moved = "sha256:" + "b" * 64
    monkeypatch.setattr(watch, "_resolve_image_digest", lambda *_a, **_k: (moved, None))
    looked_up = []

    def platforms(reference, timeout):
        looked_up.append((reference, timeout))
        return _platform_digests("1", "2"), None

    monkeypatch.setattr(watch, "_resolve_platform_digests", platforms)

    result = watch.probe_remote_build_contexts(
        (context,),
        expected_digests={"python:3.12-slim": reviewed},
        http_timeout=2.0,
        image_timeout=3.0,
    )

    assert result.ok is True
    assert result.detail == (
        "validated 1 pinned Dockerfile(s) and matched 1 reviewed base-image digest(s); "
        "index moved with unchanged linux/amd64, linux/arm64 manifests: "
        f"python:3.12-slim index {moved}"
    )
    assert looked_up == [
        (f"python:3.12-slim@{reviewed}", 3.0),
        ("python:3.12-slim", 3.0),
    ]


@pytest.mark.parametrize(
    ("reviewed_result", "live_result", "expected"),
    (
        (
            (None, "python:3.12-slim@sha256:x (exit 1): not found"),
            (None, "live index not read"),
            "reviewed index unreadable: python:3.12-slim@sha256:x (exit 1): not found",
        ),
        (
            ({"linux/amd64": "sha256:" + "1" * 64, "linux/arm64": "sha256:" + "2" * 64}, None),
            (None, "python:3.12-slim (index has no linux/arm64 manifest)"),
            "python:3.12-slim (index has no linux/arm64 manifest)",
        ),
        (
            ({"linux/amd64": "sha256:" + "1" * 64, "linux/arm64": "sha256:" + "2" * 64}, None),
            ({"linux/amd64": "sha256:" + "4" * 64, "linux/arm64": "sha256:" + "2" * 64}, None),
            "changed linux/amd64 sha256:111111111111 -> sha256:444444444444",
        ),
    ),
)
def test_probe_remote_build_contexts_fails_when_reviewed_platforms_cannot_be_matched(
    monkeypatch, reviewed_result, live_result, expected
):
    context = _python_context(monkeypatch)
    reviewed = "sha256:" + "a" * 64
    monkeypatch.setattr(
        watch, "_resolve_image_digest", lambda *_a, **_k: ("sha256:" + "b" * 64, None)
    )
    monkeypatch.setattr(
        watch,
        "_resolve_platform_digests",
        lambda reference, _timeout: reviewed_result if "@" in reference else live_result,
    )

    result = watch.probe_remote_build_contexts(
        (context,),
        expected_digests={"python:3.12-slim": reviewed},
        http_timeout=2.0,
        image_timeout=3.0,
    )

    assert result.ok is False
    assert result.detail.startswith("python:3.12-slim digest drift: ")
    assert expected in result.detail


def _raw_index(*entries: dict) -> str:
    return json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": list(entries),
        }
    )


def _index_entry(digest_char: str, architecture: str, **platform: str) -> dict:
    return {
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "digest": "sha256:" + digest_char * 64,
        "size": 1234,
        "platform": {"architecture": architecture, "os": "linux", **platform},
    }


def test_resolve_platform_digests_reads_reviewed_platforms_from_raw_index(monkeypatch):
    captured = {}
    attestation = {
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "digest": "sha256:" + "f" * 64,
        "platform": {"architecture": "unknown", "os": "unknown"},
    }
    stdout = _raw_index(
        _index_entry("1", "amd64"),
        _index_entry("2", "arm64", variant="v8"),
        _index_entry("3", "riscv64"),
        _index_entry("4", "arm", variant="v7"),
        _index_entry("5", "amd64", variant="v3"),
        attestation,
    )

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(watch.subprocess, "run", fake_run)

    assert watch._resolve_platform_digests("python:3.12-slim", 7.0) == (
        _platform_digests("1", "2"),
        None,
    )
    assert captured == {
        "command": [
            "docker", "buildx", "imagetools", "inspect", "--raw", "python:3.12-slim",
        ],
        "kwargs": {
            "timeout": 7.0,
            "check": False,
            "capture_output": True,
            "text": True,
        },
    }


@pytest.mark.parametrize(
    ("stdout", "failure"),
    (
        ("not json", "raw inspect output is not JSON"),
        (
            json.dumps({"schemaVersion": 2, "config": {}, "layers": []}),
            "not a multi-platform image index",
        ),
        (_raw_index(_index_entry("1", "amd64")), "index has no linux/arm64 manifest"),
        (
            _raw_index(
                _index_entry("1", "amd64"),
                _index_entry("6", "amd64"),
                _index_entry("2", "arm64"),
            ),
            "index lists linux/amd64 more than once",
        ),
        (
            _raw_index(
                {**_index_entry("1", "amd64"), "digest": "sha256:short"},
                _index_entry("2", "arm64"),
            ),
            "linux/amd64 entry has no sha256 digest",
        ),
    ),
)
def test_resolve_platform_digests_rejects_unusable_indexes(monkeypatch, stdout, failure):
    monkeypatch.setattr(
        watch.subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(command, 0, stdout, ""),
    )

    assert watch._resolve_platform_digests("node:20", 7.0) == (
        None,
        f"node:20 ({failure})",
    )


def test_resolve_platform_digests_reports_nonzero_and_timeout(monkeypatch):
    monkeypatch.setattr(
        watch.subprocess,
        "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(
            command, 17, "", "manifest unknown"
        ),
    )
    assert watch._resolve_platform_digests("node:20", 7.0) == (
        None,
        "node:20 (exit 17): manifest unknown",
    )

    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(["docker"], 7.0)

    monkeypatch.setattr(watch.subprocess, "run", timeout)
    assert watch._resolve_platform_digests("node:20", 7.0) == (
        None,
        "node:20 (timed out after 7.0s)",
    )
