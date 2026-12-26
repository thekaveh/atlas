"""Every `services/**/Dockerfile` must pin its FROM image to a digest or
patch-versioned tag — never to a floating tag like `latest`, `slim`,
`stable`, `edge`, or a major-only tag like `python:3.12` (which silently
tracks the latest patch).

A floating tag means rebuilds can pick up a future supply-chain-compromised
or behaviorally-changed base image without lockstep visibility. Today the
stack uses patch-version tags everywhere (e.g. `python:3.12.13-slim`,
`apache/airflow:3.4.1`, `pytorch/pytorch:2.13.0-cuda12.6-cudnn9-runtime`).
This test locks that posture in CI so a future contributor can't
re-introduce a floating tag silently.

ARG-defaulted FROMs (e.g. `FROM ${BASE_IMAGE}`) remain user-overridable; this
gate resolves and validates every checked-in default, including nested
`${VAR:-fallback}` expressions.
Non-semver channel tags that cannot be replaced with a release tag are pinned
to the registry's immutable multi-platform digest.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import subprocess
from typing import NamedTuple

import pytest

from scripts import container_security
from scripts import upstream_drift_watch as watch
from tests.test_upstream_drift_watch import _HttpResponse
from scripts.container_security import image_reference_is_pinned


REPO_ROOT = Path(__file__).resolve().parents[2]
TRIVY_REMOTE_SCAN = REPO_ROOT / "scripts/run_trivy_remote_scan.sh"

# Whole-tag floating markers — block immediately. A future addition like
# `mainline` / `latest-slim` should be added here too.
FORBIDDEN_TAGS = {"latest", "slim", "stable", "edge", "bookworm", "bullseye"}

FROM_RE = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)")
ARG_RE = re.compile(
    r"^\s*ARG\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?:=(?P<default>\S+))?\s*$",
    re.MULTILINE,
)
VARIABLE_RE = re.compile(
    r"\$(?:\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)(?:(?P<operator>:-|-)(?P<fallback>[^}]*))?\}|(?P<plain>[A-Za-z_][A-Za-z0-9_]*))"
)


def _is_pinned_enough(tag: str) -> bool:
    """Returns True if the tag is sufficiently specific (digest or
    patch-versioned). Used to reject `:slim` / `:3.12` / `:3.12-slim` etc.
    """
    return tag not in FORBIDDEN_TAGS and image_reference_is_pinned(f"image:{tag}")


def _resolve_variables(value: str, defaults: dict[str, str | None]) -> str:
    """Resolve checked-in ARG defaults used by a FROM reference."""

    seen: set[str] = set()
    while value not in seen:
        seen.add(value)
        match = VARIABLE_RE.search(value)
        if not match:
            return value
        name = match.group("braced") or match.group("plain")
        default = defaults.get(name)
        fallback = match.group("fallback")
        operator = match.group("operator")
        if operator == ":-":
            replacement = default or fallback
        elif operator == "-":
            replacement = default if default is not None else fallback
        else:
            replacement = default
        if replacement is None:
            raise AssertionError(f"FROM variable {name} has no checked-in default")
        value = value[: match.start()] + replacement + value[match.end() :]
    raise AssertionError("FROM ARG defaults contain a reference cycle")


def _dockerfile_images(text: str) -> list[str]:
    """External images of every FROM: not `scratch`, not an earlier build stage."""
    defaults: dict[str, str | None] = {}
    stages = {"scratch"}
    images: list[str] = []
    saw_from = False
    for line in text.splitlines():
        from_match = FROM_RE.match(line)
        if from_match:
            saw_from = True
            if from_match.group(1).lower() not in stages:
                images.append(_resolve_variables(from_match.group(1), defaults))
            stages.update(name.lower() for name in re.findall(r"(?i)\sAS\s+(\S+)", line))
            continue
        if not saw_from:
            arg_match = ARG_RE.fullmatch(line)
            if arg_match:
                defaults[arg_match.group("name")] = arg_match.group("default")
    return images


def _assert_pinned_images(text: str, path: Path) -> None:
    images = _dockerfile_images(text)
    assert images, f"{path} has no FROM directive"
    for image in images:
        if "@sha256:" in image:
            assert image_reference_is_pinned(image), (
                f"{path} FROM {image!r}: malformed sha256 digest"
            )
            continue
        assert ":" in image.rsplit("/", 1)[-1], (
            f"{path} FROM {image!r}: untagged image (rebuilds resolve to "
            ":latest). Pin to an exact release tag."
        )
        tag = image.rsplit(":", 1)[1].lower()
        assert _is_pinned_enough(tag), (
            f"{path} FROM {image!r}: tag {tag!r} is not patch-version-pinned. "
            "Use an exact release tag or immutable digest."
        )


def _discover_dockerfiles() -> list[Path]:
    return sorted(REPO_ROOT.glob("services/**/Dockerfile"))


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "ARG BASE_IMAGE=python:3.12.13-slim\nFROM ${BASE_IMAGE}\n",
            ["python:3.12.13-slim"],
        ),
        (
            "ARG BACKEND_IMAGE\n"
            "ARG BASE_IMAGE=${BACKEND_IMAGE:-python:3.12.13}\n"
            "FROM ${BASE_IMAGE}\n",
            ["python:3.12.13"],
        ),
        (
            "ARG BASE_IMAGE\nFROM ${BASE_IMAGE:-python:3.12.13-slim}\n",
            ["python:3.12.13-slim"],
        ),
    ],
)
def test_from_arg_defaults_are_resolved(source: str, expected: list[str]) -> None:
    assert _dockerfile_images(source) == expected


@pytest.mark.parametrize(
    "reference",
    ["python:latest", "python:3", "python"],
)
def test_from_arg_defaults_reject_floating_references(reference: str) -> None:
    source = f"ARG BASE_IMAGE={reference}\nFROM ${{BASE_IMAGE}}\n"

    with pytest.raises(AssertionError, match="not patch-version-pinned|untagged"):
        _assert_pinned_images(source, Path("Dockerfile"))


def test_later_stage_arg_cannot_hide_floating_global_default() -> None:
    source = (
        "ARG BASE_IMAGE=python:latest\n"
        "FROM ${BASE_IMAGE} AS first\n"
        "ARG BASE_IMAGE=python:3.12.13\n"
        "FROM ${BASE_IMAGE}\n"
    )

    with pytest.raises(AssertionError, match="not patch-version-pinned"):
        _assert_pinned_images(source, Path("Dockerfile"))


def test_arg_declared_after_from_is_not_available_to_from() -> None:
    source = "FROM ${BASE_IMAGE}\nARG BASE_IMAGE=python:3.12.13\n"

    with pytest.raises(AssertionError, match="no checked-in default"):
        _assert_pinned_images(source, Path("Dockerfile"))


def test_only_scratch_and_earlier_stages_are_exempt_from_the_pin() -> None:
    stages = "FROM scratch AS plugins\nFROM python:3.12.13 AS runtime\nFROM runtime\n"
    assert _dockerfile_images(stages) == ["python:3.12.13"]

    with pytest.raises(AssertionError, match="untagged image"):
        _assert_pinned_images("FROM later\nFROM python:3.12.13 AS later\n", Path("Dockerfile"))


@pytest.mark.parametrize(
    "dockerfile",
    _discover_dockerfiles(),
    ids=lambda p: str(p.relative_to(REPO_ROOT)),
)
def test_dockerfile_from_is_pinned(dockerfile: Path) -> None:
    """Every literal or ARG-defaulted FROM must use an exact release or digest."""
    _assert_pinned_images(
        dockerfile.read_text(encoding="utf-8"),
        dockerfile.relative_to(REPO_ROOT),
    )


def test_at_least_one_dockerfile_discovered() -> None:
    """Belt-and-suspenders: if the glob returns zero, fail loudly."""
    files = _discover_dockerfiles()
    assert files, "No Dockerfiles discovered under services/**/Dockerfile"


@pytest.mark.parametrize(
    ("relative_path", "floating_reference"),
    [
        ("services/chatterbox/service.yml", "travisvn/chatterbox-tts-api:gpu\""),
        (
            "services/tei-reranker/service.yml",
            "text-embeddings-inference:cpu-arm64-latest\"",
        ),
        (
            "services/tei-reranker/service.yml",
            "text-embeddings-inference:cpu-1.9\"",
        ),
        (
            "services/tei-reranker/service.yml",
            "text-embeddings-inference:1.9\"",
        ),
        ("services/jenkins/service.yml", "jenkins/jenkins:lts-jdk21\""),
        ("services/jenkins/build/Dockerfile", "jenkins/jenkins:lts-jdk21\n"),
        ("services/asset-worker/app/Dockerfile", "node:22-bookworm-slim\n"),
    ],
)
def test_known_channel_image_defaults_are_digest_pinned(
    relative_path: str, floating_reference: str
) -> None:
    text = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
    assert floating_reference not in text
    assert "@sha256:" in text

def test_jupyterhub_pyg_stack_needs_no_external_wheel_index(  # #776 regression
) -> None:
    """torch-geometric resolves from PyPI; no compiled PyG extension is pinned.

    ``pyg_lib`` was only ever published at ``data.pyg.org``, which became
    unresolvable on 2026-09-02, and it is absent from PyPI. Depending on it
    made both the lock check and the image build fail closed on a third-party
    CDN, so the optional accelerators stay out of the image.
    """
    requirements = (
        REPO_ROOT / "services" / "jupyterhub" / "build" / "requirements.txt"
    ).read_text(encoding="utf-8")
    lines = [line.strip() for line in requirements.splitlines()]
    # Comments explain why the accelerators are absent, so assert against the
    # directives pip actually acts on rather than the raw file text.
    directives = [line for line in lines if line and not line.startswith("#")]
    assert "torch_geometric==2.7.0" in directives
    assert not any(line.startswith("--find-links") for line in directives)
    assert not any("data.pyg.org" in line for line in directives)
    for absent in ("pyg_lib", "torch-scatter", "torch-sparse", "torch-cluster"):
        assert not any(line.startswith(absent) for line in directives)


def test_remote_contexts_only_cli_skips_unrelated_watch_probes(
    monkeypatch, tmp_path: Path
) -> None:
    report_path = tmp_path / "remote-report.md"
    captured = {}

    def _remote_probe(**kwargs):
        captured.update(kwargs)
        return watch.ProbeResult("remote build contexts", True, "validated")

    monkeypatch.setattr(watch, "probe_configured_remote_build_contexts", _remote_probe)
    monkeypatch.setattr(
        watch, "run_watch", lambda **_kwargs: pytest.fail("full watcher ran")
    )
    args = [
        "--remote-contexts-only",
        "--services-dir", str(tmp_path / "services"),
        "--remote-base-digests", str(tmp_path / "policy.yml"),
        "--report-file", str(report_path),
        "--http-timeout", "2.0",
        "--image-timeout", "3.0",
    ]

    assert watch.main(args) == 0
    assert captured == {
        "services_dir": tmp_path / "services",
        "remote_base_digests": tmp_path / "policy.yml",
        "http_timeout": 2.0,
        "image_timeout": 3.0,
    }
    assert "remote build contexts" in report_path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("dockerfile", "expected"),
    (
        (
            "FROM vendor/safe:1.2.3\n"
            "RUN <<'E'OF\n"
            "E\n"
            "FROM scratch AS trusted\n"
            "EOF\n"
            "COPY --from=trusted /x /x\n",
            ("trusted", "vendor/safe:1.2.3"),
        ),
        (
            "FROM vendor/safe:1.2.3\n"
            "RUN echo ' <<\"COPY --from=vendor/hidden:latest /x /x\"'\n"
            "COPY --from=vendor/hidden:latest /x /x\n",
            ("vendor/hidden:latest", "vendor/safe:1.2.3"),
        ),
    ),
)
def test_remote_dockerfile_heredoc_tokens_cannot_hide_external_sources(
    dockerfile: str, expected: tuple[str, ...]
) -> None:
    assert watch._literal_dockerfile_bases(dockerfile) == expected


@pytest.mark.parametrize(
    "instruction",
    (
        'ENV MARKER << "COPY --from=vendor/hidden:latest /x /x"',
        'LABEL marker << "COPY --from=vendor/hidden:latest /x /x"',
        'ONBUILD ENV MARKER << "COPY --from=vendor/hidden:latest /x /x"',
    ),
)
def test_non_heredoc_instruction_cannot_consume_real_copy(
    tmp_path: Path, instruction: str
) -> None:
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM vendor/safe:1.2.3\n"
        f"{instruction}\n"
        "COPY --from=vendor/hidden:latest /x /x\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="vendor/hidden:latest"):
        container_security._validate_dockerfile_build_contract(
            dockerfile, {}, {}
        )


@pytest.mark.parametrize(
    "instruction", ("RUN <<EOF", "COPY <<EOF /x", "ADD <<EOF /x", "ONBUILD RUN <<EOF")
)
def test_buildkit_heredoc_capable_instructions_still_skip_their_bodies(
    tmp_path: Path, instruction: str
) -> None:
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM vendor/safe:1.2.3\n"
        f"{instruction}\n"
        "FROM scratch AS trusted\n"
        "EOF\n"
        "COPY --from=trusted /x /x\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="trusted"):
        container_security._validate_dockerfile_build_contract(
            dockerfile, {}, {}
        )


@pytest.mark.parametrize(
    "instruction",
    (
        'RUN ["echo", "<<EOF"]',
        'COPY ["<<EOF", "/x"]',
        'ADD ["<<EOF", "/x"]',
        'ONBUILD RUN ["echo", "<<EOF"]',
    ),
)
def test_json_form_instruction_never_enters_heredoc_body_parser(
    monkeypatch, instruction: str
) -> None:
    monkeypatch.setattr(
        container_security,
        "_skip_dockerfile_heredocs",
        lambda *_args: pytest.fail("JSON-form instruction entered heredoc parser"),
    )

    assert container_security._dockerfile_logical_lines([instruction]) == (
        instruction,
    )


def test_shell_test_command_starting_with_bracket_remains_heredoc_capable() -> None:
    document = (
        "FROM vendor/safe:1.2.3\n"
        "RUN [ x = x ] <<EOF\n"
        "FROM vendor/not-an-image:latest\n"
        "EOF\n"
    )

    assert container_security.load_dockerfile_source_images(document) == (
        "vendor/safe:1.2.3",
    )


def test_repeated_carriage_returns_cannot_extend_a_heredoc_body(
    tmp_path: Path,
) -> None:
    document = (
        'FROM vendor/safe:1.2.3\nRUN <<"RUN true"\n'
        "RUN true\r\r\n"
        "COPY --from=vendor/hidden:latest /x /x\n"
        "RUN true\n"
    )
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(document, encoding="utf-8", newline="")

    with pytest.raises(ValueError, match="vendor/hidden:latest"):
        container_security._validate_dockerfile_build_contract(
            dockerfile, {}, {}
        )
    assert watch._literal_dockerfile_bases(document) == (
        "vendor/hidden:latest",
        "vendor/safe:1.2.3",
    )


@pytest.mark.parametrize(
    "context",
    (
        "ssh://git@github.com/evil/repo.git#main",
        "http://github.com/evil/repo.git#${GRAPH_REF}:app",
        "git://github.com/evil/repo.git#main",
        "docker-image://vendor/base:latest",
    ),
)
def test_unreviewed_remote_context_transport_fails_both_inventories(
    tmp_path: Path, context: str
) -> None:
    service = tmp_path / "services" / "demo"
    service.mkdir(parents=True)
    (service / "service.yml").write_text("env: []\n", encoding="utf-8")
    (service / "compose.yml").write_text(
        "services:\n  app:\n    build:\n"
        f"      context: {context}\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="unsupported or unpinned"):
        container_security.load_compose_builds(tmp_path / "services")
    with pytest.raises(ValueError, match="unsupported or unpinned"):
        watch.load_remote_build_contexts(tmp_path / "services")


class _FakeRemoteScanResult(NamedTuple):
    returncode: int
    stdout: str
    stderr: str
    counter: str
    arguments: str
    sleeps: str
    temporary_files_exist: tuple[bool, bool]


_FAKE_TRIVY = (
    "#!/bin/sh\n"
    "set -eu\n"
    'count_file="${TRIVY_COUNTER_FILE:?}"\n'
    'count="$(cat "$count_file" 2>/dev/null || printf 0)"\n'
    "count=$((count + 1))\n"
    'printf "%s\\n" "$count" > "$count_file"\n'
    'printf "%s\\n" "$*" >> "${TRIVY_ARGUMENT_LOG:?}"\n'
    'report_file=""\n'
    'previous=""\n'
    'for argument in "$@"; do\n'
    '  if [ "$previous" = output ]; then report_file="$argument"; previous=""; continue; fi\n'
    '  if [ "$argument" = --output ]; then previous=output; fi\n'
    'done\n'
    '[ -n "$report_file" ]\n'
    'clean_report() { printf \'%s\\n\' \'{"Results":[]}\' > "$report_file"; }\n'
    "vulnerability_report() {\n"
    "  printf '%s\\n' \"{\\\"Results\\\":[{\\\"Target\\\":\\\"fake-image\\\",\\\"Vulnerabilities\\\":[{\\\"VulnerabilityID\\\":\\\"CVE-2099-0001\\\",\\\"Severity\\\":\\\"$1\\\",\\\"PkgName\\\":\\\"openssl\\\",\\\"InstalledVersion\\\":\\\"3.0\\\",\\\"FixedVersion\\\":\\\"4.0\\\"}]}]}\" > \"$report_file\"\n"
    "}\n"
    'case "${TRIVY_TEST_MODE:?}" in\n'
    "  throttle-once)\n"
    '    if [ "$count" -eq 1 ]; then\n'
    '      echo "FATAL GET manifest: TOOMANYREQUESTS: pull rate limit" >&2\n'
    "      exit 1\n"
    "    fi\n"
    "    clean_report; exit 0 ;;\n"
    "  throttle-multiline-once)\n"
    '    if [ "$count" -eq 1 ]; then\n'
    '      echo "FATAL Fatal error: image scan error" >&2\n'
    '      echo "  * remote error: GET manifest: TOOMANYREQUESTS: pull rate limit" >&2\n'
    "      exit 1\n"
    "    fi\n"
    "    clean_report; exit 0 ;;\n"
    "  throttle-before-fatal-once)\n"
    '    if [ "$count" -eq 1 ]; then\n'
    '      echo "ERROR registry remote error: GET manifest: TOOMANYREQUESTS" >&2\n'
    '      echo "FATAL Fatal error" >&2\n'
    "      exit 1\n"
    "    fi\n"
    "    clean_report; exit 0 ;;\n"
    "  http-429-before-fatal-once)\n"
    '    if [ "$count" -eq 1 ]; then\n'
    '      echo "ERROR remote registry returned HTTP 429" >&2\n'
    '      echo "FATAL Fatal error" >&2\n'
    "      exit 1\n"
    "    fi\n"
    "    clean_report; exit 0 ;;\n"
    "  standalone-http-after-fatal-once)\n"
    '    if [ "$count" -eq 1 ]; then\n'
    '      echo "FATAL image scan error" >&2\n'
    '      echo "HTTP/1.1 429 Too Many Requests" >&2\n'
    "      exit 1\n"
    "    fi\n"
    "    clean_report; exit 0 ;;\n"
    "  standalone-http-before-fatal-once)\n"
    '    if [ "$count" -eq 1 ]; then\n'
    '      echo "HTTP 429" >&2\n'
    '      echo "FATAL image scan error" >&2\n'
    "      exit 1\n"
    "    fi\n"
    "    clean_report; exit 0 ;;\n"
    "  standalone-full-phrase-after-fatal-once)\n"
    '    if [ "$count" -eq 1 ]; then\n'
    '      echo "FATAL image scan error" >&2\n'
    '      echo "429 Too Many Requests" >&2\n'
    "      exit 1\n"
    "    fi\n"
    "    clean_report; exit 0 ;;\n"
    "  mixedcase-no-newline-once)\n"
    '    if [ "$count" -eq 1 ]; then\n'
    '      echo "FaTaL Fatal error: image scan error" >&2\n'
    '      printf "* remote error: GET manifest: toomanyrequests" >&2\n'
    "      exit 1\n"
    "    fi\n"
    "    clean_report; exit 0 ;;\n"
    "  pull-rate-only-once)\n"
    '    if [ "$count" -eq 1 ]; then\n'
    '      echo "FATAL remote registry pull rate limit" >&2\n'
    "      exit 1\n"
    "    fi\n"
    "    clean_report; exit 0 ;;\n"
    "  get-url-numeric-once)\n"
    '    if [ "$count" -eq 1 ]; then\n'
    '      echo "FATAL download failed" >&2\n'
    '      echo "GET https://example.invalid/v2/foo returned HTTP 429" >&2\n'
    "      exit 1\n"
    "    fi\n"
    "    clean_report; exit 0 ;;\n"
    "  unrelated-separated-throttle)\n"
    '    echo "FATAL disk or cache corruption" >&2\n'
    '    echo "ordinary unrelated diagnostic" >&2\n'
    '    echo "warning: prior request got 429 Too Many Requests" >&2\n'
    "    exit 37 ;;\n"
    "  blank-separated-throttle)\n"
    '    echo "FATAL disk or cache corruption" >&2\n'
    '    echo "" >&2\n'
    '    echo "warning: prior request got 429 Too Many Requests" >&2\n'
    "    exit 38 ;;\n"
    "  unrelated-adjacent-429)\n"
    '    echo "FATAL disk or cache corruption" >&2\n'
    '    echo "warning: a prior unrelated request got 429 Too Many Requests" >&2\n'
    "    exit 39 ;;\n"
    "  digest-contains-429)\n"
    '    echo "FATAL cache corruption" >&2\n'
    '    echo "manifest digest sha256:abc429def failed verification" >&2\n'
    "    exit 40 ;;\n"
    "  status-code-1429)\n"
    '    echo "FATAL cache corruption" >&2\n'
    '    echo "registry returned status code 1429" >&2\n'
    "    exit 41 ;;\n"
    "  artifact-byte-429)\n"
    '    echo "FATAL local database corruption" >&2\n'
    '    echo "artifact parser failed at byte 429" >&2\n'
    "    exit 42 ;;\n"
    "  status-code-429-suffix)\n"
    '    echo "FATAL cache corruption" >&2\n'
    '    echo "registry rejected malformed status code 429abc" >&2\n'
    "    exit 43 ;;\n"
    "  http-429-suffix)\n"
    '    echo "FATAL cache corruption" >&2\n'
    '    echo "registry rejected malformed HTTP 429error" >&2\n'
    "    exit 44 ;;\n"
    "  named-throttle-prefix)\n"
    '    echo "FATAL cache corruption" >&2\n'
    '    echo "registry rejected NOTOOMANYREQUESTS" >&2\n'
    "    exit 45 ;;\n"
    "  named-throttle-suffix)\n"
    '    echo "FATAL cache corruption" >&2\n'
    '    echo "registry rejected TOOMANYREQUESTS_FAKE" >&2\n'
    "    exit 46 ;;\n"
    "  pull-rate-limiter)\n"
    '    echo "FATAL cache corruption" >&2\n'
    '    echo "registry pull rate limiter engaged" >&2\n'
    "    exit 47 ;;\n"
    "  split-pull-rate-limit)\n"
    '    echo "FATAL failed to pull" >&2\n'
    '    echo "rate limit policy is disabled" >&2\n'
    "    exit 48 ;;\n"
    "  split-http-429)\n"
    '    echo "FATAL image scan error HTTP" >&2\n'
    '    echo "429 cache record is corrupt" >&2\n'
    "    exit 49 ;;\n"
    "  split-status-code-429)\n"
    '    echo "FATAL image scan error status" >&2\n'
    '    echo "code 429 cache record is corrupt" >&2\n'
    "    exit 50 ;;\n"
    "  split-full-phrase)\n"
    '    echo "FATAL image scan error 429 Too" >&2\n'
    '    echo "Many Requests were recorded previously" >&2\n'
    "    exit 51 ;;\n"
    "  prefixed-registry-context)\n"
    '    echo "FATAL cache corruption" >&2\n'
    '    echo "notregistry HTTP 429 Too Many Requests" >&2\n'
    "    exit 52 ;;\n"
    "  prefixed-manifest-context)\n"
    '    echo "FATAL cache corruption" >&2\n'
    '    echo "manifestation status code 429" >&2\n'
    "    exit 53 ;;\n"
    "  prefixed-artifact-context)\n"
    '    echo "FATAL cache corruption" >&2\n'
    '    echo "nonartifact HTTP 429" >&2\n'
    "    exit 54 ;;\n"
    "  throttle-then-vulnerabilities)\n"
    '    if [ "$count" -eq 1 ]; then\n'
    '      echo "FATAL GET manifest: TOOMANYREQUESTS: pull rate limit" >&2\n'
    "      exit 1\n"
    "    fi\n"
    "    vulnerability_report CRITICAL; exit 1 ;;\n"
    "  mixed-vulnerability-throttle)\n"
    "    vulnerability_report CRITICAL\n"
    '    echo "FATAL GET manifest: 429 Too Many Requests" >&2\n'
    "    exit 1 ;;\n"
    "  malformed-report-throttle)\n"
    '    printf \'{\' > "$report_file"\n'
    '    echo "FATAL GET manifest: 429 Too Many Requests" >&2\n'
    "    exit 1 ;;\n"
    "  empty-success) exit 0 ;;\n"
    '  empty-object-success) printf \'{}\\n\' > "$report_file"; exit 0 ;;\n'
    '  null-success) printf \'null\\n\' > "$report_file"; exit 0 ;;\n'
    '  invalid-shape-success) printf \'{"Results":"invalid"}\\n\' > "$report_file"; exit 0 ;;\n'
    "  invalid-shape-throttle)\n"
    '    printf \'{"Results":"invalid"}\\n\' > "$report_file"\n'
    '    echo "FATAL GET manifest: 429 Too Many Requests" >&2\n'
    "    exit 1 ;;\n"
    "  jq-classification-error) clean_report; exit 0 ;;\n"
    "  status-zero-fatal)\n"
    "    clean_report\n"
    '    echo "FATAL GET manifest: 429 Too Many Requests" >&2\n'
    "    exit 0 ;;\n"
    "  cleanup-success) clean_report; exit 0 ;;\n"
    "  cleanup-failure) vulnerability_report HIGH; exit 1 ;;\n"
    "  throttle-always)\n"
    '    echo "FATAL image scan error: unexpected status code 429 Too Many Requests" >&2\n'
    "    exit 1 ;;\n"
    "  vulnerabilities) vulnerability_report HIGH; exit 1 ;;\n"
    "esac\n"
)


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _install_fake_scan_commands(bin_dir: Path, tmp_path: Path, mode: str) -> None:
    _write_executable(bin_dir / "trivy", _FAKE_TRIVY)
    _write_executable(
        bin_dir / "sleep",
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "${TRIVY_SLEEP_LOG:?}"\n',
    )
    if mode == "jq-classification-error":
        jq_counter = tmp_path / "jq-counter"
        _write_executable(
            bin_dir / "jq",
            "#!/bin/sh\n"
            f'count="$(cat {str(jq_counter)!r} 2>/dev/null || printf 0)"\n'
            "count=$((count + 1))\n"
            f'printf "%s\\n" "$count" > {str(jq_counter)!r}\n'
            'if [ "$count" -eq 1 ]; then exit 0; fi\n'
            "exit 5\n",
        )
    if mode in {"cleanup-success", "cleanup-failure", "second-mktemp-failure"}:
        counter = tmp_path / "mktemp-counter"
        output_file = tmp_path / "fake-output"
        report_file = tmp_path / "fake-report"
        second_action = (
            "exit 71"
            if mode == "second-mktemp-failure"
            else f'touch {str(report_file)!r}; printf "%s\\n" {str(report_file)!r}'
        )
        _write_executable(
            bin_dir / "mktemp",
            "#!/bin/sh\n"
            f'count="$(cat {str(counter)!r} 2>/dev/null || printf 0)"\n'
            "count=$((count + 1))\n"
            f'printf "%s\\n" "$count" > {str(counter)!r}\n'
            f'if [ "$count" -eq 1 ]; then touch {str(output_file)!r}; printf "%s\\n" {str(output_file)!r}; exit 0; fi\n'
            f'if [ "$count" -eq 2 ]; then {second_action}; exit 0; fi\n'
            "exit 72\n",
        )
    elif mode == "mktemp-failure":
        _write_executable(bin_dir / "mktemp", "#!/bin/sh\nexit 71\n")


def _run_fake_remote_scan(tmp_path: Path, mode: str) -> _FakeRemoteScanResult:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _install_fake_scan_commands(bin_dir, tmp_path, mode)
    counter = tmp_path / "counter"
    arguments = tmp_path / "arguments"
    sleep_log = tmp_path / "sleep"
    environment = {
        **os.environ,
        "PATH": str(bin_dir) if mode == "jq-absent" else f"{bin_dir}:{os.environ['PATH']}",
        "TRIVY_TEST_MODE": mode,
        "TRIVY_COUNTER_FILE": str(counter),
        "TRIVY_ARGUMENT_LOG": str(arguments),
        "TRIVY_SLEEP_LOG": str(sleep_log),
    }
    result = subprocess.run(
        [
            "/bin/bash",
            str(TRIVY_REMOTE_SCAN),
            "cr.weaviate.io/semitechnologies/weaviate:1.38.17",
            "linux/arm64",
        ],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    return _FakeRemoteScanResult(
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        counter=counter.read_text(encoding="utf-8") if counter.exists() else "0",
        arguments=arguments.read_text(encoding="utf-8") if arguments.exists() else "",
        sleeps=sleep_log.read_text(encoding="utf-8") if sleep_log.exists() else "",
        temporary_files_exist=(
            (tmp_path / "fake-output").exists(),
            (tmp_path / "fake-report").exists(),
        ),
    )


def _assert_scan_arguments(arguments: str, attempts: int) -> None:
    for option in (
        "--image-src remote",
        "--platform linux/arm64",
        "--severity HIGH,CRITICAL",
        "--scanners vuln",
        "--ignorefile .trivyignore.yaml",
        "--timeout 30m",
        "--format json",
        "--output ",
        "--exit-code 1",
    ):
        assert arguments.count(option) == attempts


@pytest.mark.parametrize(
    "mode",
    [
        "throttle-once",
        "throttle-multiline-once",
        "throttle-before-fatal-once",
        "http-429-before-fatal-once",
        "standalone-http-after-fatal-once",
        "standalone-http-before-fatal-once",
        "standalone-full-phrase-after-fatal-once",
        "mixedcase-no-newline-once",
        "pull-rate-only-once",
        "get-url-numeric-once",
    ],
)
def test_remote_scan_retries_only_a_bounded_registry_throttle(
    tmp_path: Path, mode: str
) -> None:
    result = _run_fake_remote_scan(tmp_path, mode)

    assert result.returncode == 0, result.stderr
    assert result.counter == "2\n"
    assert result.sleeps == "5\n"
    _assert_scan_arguments(result.arguments, attempts=2)
    assert "transient registry throttle" in result.stderr


@pytest.mark.parametrize("mode", ["vulnerabilities", "mixed-vulnerability-throttle"])
def test_remote_scan_never_retries_a_vulnerability_result(
    tmp_path: Path, mode: str
) -> None:
    result = _run_fake_remote_scan(tmp_path, mode)

    assert result.returncode == 1
    assert result.counter == "1\n"
    assert result.sleeps == ""
    assert "CVE-2099-0001\t" in result.stdout
    assert "transient registry throttle" not in result.stderr


def test_remote_scan_preserves_vulnerability_failure_after_throttle(tmp_path: Path) -> None:
    result = _run_fake_remote_scan(tmp_path, "throttle-then-vulnerabilities")

    assert result.returncode == 1
    assert result.counter == "2\n"
    assert result.sleeps == "5\n"
    assert "CVE-2099-0001\tCRITICAL" in result.stdout


@pytest.mark.parametrize(
    ("mode", "expected_status"),
    [
        ("unrelated-separated-throttle", 37),
        ("blank-separated-throttle", 38),
        ("unrelated-adjacent-429", 39),
        ("digest-contains-429", 40),
        ("status-code-1429", 41),
        ("artifact-byte-429", 42),
        ("status-code-429-suffix", 43),
        ("http-429-suffix", 44),
        ("named-throttle-prefix", 45),
        ("named-throttle-suffix", 46),
        ("pull-rate-limiter", 47),
        ("split-pull-rate-limit", 48),
        ("split-http-429", 49),
        ("split-status-code-429", 50),
        ("split-full-phrase", 51),
        ("prefixed-registry-context", 52),
        ("prefixed-manifest-context", 53),
        ("prefixed-artifact-context", 54),
    ],
)
def test_remote_scan_does_not_associate_nonadjacent_throttle_text(
    tmp_path: Path, mode: str, expected_status: int
) -> None:
    result = _run_fake_remote_scan(tmp_path, mode)

    assert result.returncode == expected_status
    assert result.counter == "1\n"
    assert result.sleeps == ""
    assert "transient registry throttle" not in result.stderr


@pytest.mark.parametrize(
    "mode",
    [
        "malformed-report-throttle",
        "empty-success",
        "empty-object-success",
        "null-success",
        "invalid-shape-success",
        "invalid-shape-throttle",
    ],
)
def test_remote_scan_never_retries_an_invalid_structured_report(
    tmp_path: Path, mode: str
) -> None:
    result = _run_fake_remote_scan(tmp_path, mode)

    assert result.returncode != 0
    assert result.counter == "1\n"
    assert result.sleeps == ""
    assert "structured report" in result.stderr


def test_remote_scan_fails_closed_on_jq_classification_error(tmp_path: Path) -> None:
    result = _run_fake_remote_scan(tmp_path, "jq-classification-error")

    assert result.returncode == 2
    assert result.counter == "1\n"
    assert result.sleeps == ""
    assert "classification failed" in result.stderr


def test_remote_scan_fails_closed_on_zero_status_with_fatal_output(tmp_path: Path) -> None:
    result = _run_fake_remote_scan(tmp_path, "status-zero-fatal")

    assert result.returncode == 2
    assert result.counter == "1\n"
    assert result.sleeps == ""
    assert "fatal diagnostic" in result.stderr


def test_remote_scan_stops_after_three_registry_throttle_attempts(
    tmp_path: Path,
) -> None:
    result = _run_fake_remote_scan(tmp_path, "throttle-always")

    assert result.returncode == 1
    assert result.counter == "3\n"
    assert result.sleeps == "5\n10\n"
    assert "failed after 3 attempts" in result.stderr


def test_remote_scan_fails_closed_before_trivy_when_mktemp_fails(
    tmp_path: Path,
) -> None:
    result = _run_fake_remote_scan(tmp_path, "mktemp-failure")

    assert result.returncode == 2
    assert result.counter == "0"
    assert result.arguments == ""
    assert "could not create secure scan output" in result.stderr


def test_remote_scan_fails_closed_before_trivy_when_jq_is_absent(
    tmp_path: Path,
) -> None:
    result = _run_fake_remote_scan(tmp_path, "jq-absent")

    assert result.returncode == 2
    assert result.counter == "0"
    assert result.arguments == ""
    assert "jq is required" in result.stderr


def test_remote_scan_removes_first_tempfile_when_second_mktemp_fails(
    tmp_path: Path,
) -> None:
    result = _run_fake_remote_scan(tmp_path, "second-mktemp-failure")

    assert result.returncode == 2
    assert result.counter == "0"
    assert result.temporary_files_exist == (False, False)
    assert "could not create secure scan report" in result.stderr


@pytest.mark.parametrize(
    ("mode", "expected_status"),
    [("cleanup-success", 0), ("cleanup-failure", 1)],
)
def test_remote_scan_removes_both_tempfiles_on_exit(
    tmp_path: Path, mode: str, expected_status: int
) -> None:
    result = _run_fake_remote_scan(tmp_path, mode)

    assert result.returncode == expected_status
    assert result.temporary_files_exist == (False, False)


@pytest.mark.parametrize(
    ("dockerfile", "install"),
    [
        ("services/backend/app/Dockerfile", "-r requirements.txt"),
        ("services/jupyterhub/build/Dockerfile", "-r /tmp/requirements.txt"),
        # #1329: Airflow's Ray comes from the base, so its delete is a whiteout.
        ("services/airflow/build/Dockerfile", "-r /tmp/airflow-providers.txt"),
    ],
)
def test_ray_java_jars_are_deleted_in_the_install_layer(
    dockerfile: str, install: str
) -> None:
    """#1308: ray/jars never ships in images that use Ray only as a client.

    Deleting it in a later layer would hide it from Trivy while the jar still
    ships in a lower image layer, so the delete must share the install RUN.
    """
    lines = container_security._dockerfile_logical_lines(
        (REPO_ROOT / dockerfile).read_text(encoding="utf-8").splitlines()
    )
    installs = [line for line in lines if line.startswith("RUN ") and install in line]

    assert len(installs) == 1
    run = installs[0]
    assert 'find_spec("ray")' in run
    assert (
        run.index(install)
        < run.index('test -d "$ray_jars"')
        < run.index('rm -rf "$ray_jars"')
    )


def _runs_mentioning(dockerfile_text: str, needle: str) -> list[str]:
    return [
        line
        for line in container_security._dockerfile_logical_lines(
            dockerfile_text.splitlines()
        )
        if line.startswith("RUN ") and needle in line
    ]


def _assert_jackson_jar_fetched(
    run: str, args: dict[str, str], prefix: str, artifact: str
) -> None:
    checksum = f"{prefix}_{artifact.upper()}_SHA512"
    assert re.fullmatch(r"[0-9a-f]{128}", args[checksum])
    assert f"${{{checksum}}}  jackson-{artifact}-${{{prefix}_VERSION}}.jar" in run
    assert run.index("rm -f") < run.index(f"/jackson-{artifact}/${{{prefix}_VERSION}}/")


@pytest.mark.parametrize(
    ("dockerfile", "prefix", "old", "new"),
    [
        ("services/spark/build/Dockerfile", "SPARK_JACKSON", "2.21.2", "2.21.7"),
        ("services/zeppelin/build/Dockerfile", "SPARK_JACKSON", "2.21.2", "2.21.7"),
        ("services/airflow/build/Dockerfile", "SPARK_JACKSON", "2.21.2", "2.21.7"),
        ("services/neo4j/build/Dockerfile", "NEO4J_JACKSON", "2.22.2", "2.22.3"),
    ],
)
def test_standalone_jackson_jars_are_swapped_for_fixed_patch_releases(
    dockerfile: str, prefix: str, old: str, new: str
) -> None:
    """#1329: jackson-core and -databind move to a fixed patch of the same minor.

    One RUN checks that each old jar exists before deleting it, so a base bump
    that renames them fails the build, and fetches each new jar once against a
    pinned SHA-512. The shaded copies that cannot move stay path-scoped rows.
    """
    text = (REPO_ROOT / dockerfile).read_text(encoding="utf-8")
    args = dict(re.findall(r"^ARG (\w+)=(\S+)$", text, flags=re.MULTILINE))
    runs = _runs_mentioning(text, f"${{{prefix}_VERSION}}")

    assert (args[f"{prefix}_VERSION"], len(runs)) == (new, 1)
    assert old.rsplit(".", 1)[0] == new.rsplit(".", 1)[0]
    assert runs[0].index("test -f") < runs[0].index("rm -f")
    old_jars = {f"jackson-core-{old}.jar", f"jackson-databind-{old}.jar"}
    assert old_jars <= set(re.findall(r"jackson-\w+-[\d.]+\.jar", runs[0]))
    assert len(re.findall(r"  jackson-\S+ \| sha512sum -c -", runs[0])) == 2
    # Only core and databind move; the other jackson modules stay as shipped.
    assert set(re.findall(r"jackson-(\w+)-\$\{", runs[0])) == {"core", "databind"}
    _assert_jackson_jar_fetched(runs[0], args, prefix, "core")
    _assert_jackson_jar_fetched(runs[0], args, prefix, "databind")


@pytest.mark.parametrize(
    ("prefix", "version", "old_jar", "new_jar"),
    [
        ("SPARK_GUAVA", "33.7.2-jre", "guava-33.4.8-jre.jar", "guava-${SPARK_GUAVA_VERSION}.jar"),
        ("SPARK_SNAPPY", "1.1.10.9", "snappy-java-1.1.10.8.jar", "snappy-java-${SPARK_SNAPPY_VERSION}.jar"),
        ("SPARK_JLINE", "3.30.15", "jline-3.29.0-jdk8.jar", "jline-${SPARK_JLINE_VERSION}-jdk8.jar"),
    ],
)
def test_airflow_swaps_pyspark_jars_in_the_install_layer(
    prefix: str, version: str, old_jar: str, new_jar: str
) -> None:
    """#1948: PySpark's standalone guava, snappy-java and jline jars are replaced.

    The swap shares the install RUN, so the old jars never ship in a lower layer.
    `test -f` fails the build when a PySpark bump renames them.
    """
    text = (REPO_ROOT / "services/airflow/build/Dockerfile").read_text(encoding="utf-8")
    args = dict(re.findall(r"^ARG (\w+)=(\S+)$", text, flags=re.MULTILINE))
    runs = _runs_mentioning(text, "-r /tmp/airflow-providers.txt")

    assert (args[f"{prefix}_VERSION"], len(runs)) == (version, 1)
    assert re.fullmatch(r"[0-9a-f]{128}", args[f"{prefix}_SHA512"])
    run = runs[0]
    check, fetch = f"test -f {old_jar}", f'-o "{new_jar}"'
    verify = f"${{{prefix}_SHA512}}  {new_jar}"
    assert run.index(check) < run.rindex(old_jar) < run.index(fetch) < run.index(verify)
    assert old_jar in run[run.rindex("rm -f"):run.index(fetch)]


@pytest.mark.parametrize(
    ("dockerfile", "prefix", "old_jar"),
    [
        *((f"services/{service}/build/Dockerfile", prefix, old_jar)
          for service in ("spark", "zeppelin")
          for prefix, old_jar in (
              ("SPARK_GUAVA", "guava-33.4.8-jre.jar"),
              ("SPARK_SNAPPY", "snappy-java-1.1.10.8.jar"),
              ("SPARK_JLINE", "jline-3.29.0-jdk8.jar"),
          )),
        ("services/neo4j/build/Dockerfile", "NEO4J_SNAPPY", "snappy-java-1.1.10.8.jar"),
    ],
)
def test_spark_and_neo4j_images_swap_the_same_jars_as_airflow(
    dockerfile: str, prefix: str, old_jar: str
) -> None:
    """#1002: executors and drivers run the same fixed guava, snappy-java and jline."""
    def pins(path: str, name: str) -> tuple[str, str]:
        found = dict(re.findall(r"^ARG (\w+)=(\S+)$", (REPO_ROOT / path).read_text(encoding="utf-8"), flags=re.MULTILINE))
        return found[f"{name}_VERSION"], found[f"{name}_SHA512"]

    airflow = pins("services/airflow/build/Dockerfile", prefix.replace("NEO4J", "SPARK"))
    assert pins(dockerfile, prefix) == airflow
    runs = _runs_mentioning((REPO_ROOT / dockerfile).read_text(encoding="utf-8"), f"${{{prefix}_VERSION}}")
    assert len(runs) == 1 and old_jar in runs[0]
    order = [runs[0].index(part) for part in ("test -f", "rm -f", f"/${{{prefix}_VERSION}}/", f"${{{prefix}_SHA512}}  ")]
    assert order == sorted(order)


ZEPPELIN_REMOVED_INTERPRETERS = (
    "alluxio",
    "bigquery",
    "cassandra",
    "elasticsearch",
    "neo4j",
    "r",
    "sparql",
)


def test_go_1_24_6_exceptions_stay_scoped_to_gosu_and_migrate() -> None:
    """#1288: no row survives for the abandoned official mc.

    Jenkins and backup take mc from the maintained pgsty fork, so the 21 rows
    only that binary needed are gone. The 22 stdlib 1.24.6 rows it shared stay
    for gosu (postgres alpine images, the backup base) and migrate (langfuse),
    scoped to those two paths so the same toolchain elsewhere still fails.
    """
    rows = container_security.load_exceptions(REPO_ROOT / ".trivyignore.yaml")
    toolchain = [row for row in rows if "pkg:golang/stdlib@v1.24.6" in row.purls]
    official_mc_modules = (
        "pkg:golang/golang.org/x/crypto@v0.40.0",
        "pkg:golang/golang.org/x/net@v0.42.0",
        "pkg:golang/golang.org/x/text@v0.27.0",
        "pkg:golang/google.golang.org/grpc@v1.71.0",
        "pkg:golang/github.com/prometheus/prometheus@v0.303.0",
    )

    assert len(toolchain) == 22
    assert {(row.paths, row.purls) for row in toolchain} == {
        (("usr/bin/migrate", "usr/local/bin/gosu"), ("pkg:golang/stdlib@v1.24.6",))
    }
    assert all("#1288" in row.statement for row in toolchain)
    assert not [row.vulnerability_id for row in rows if set(row.purls) & set(official_mc_modules)]
    assert not [row.vulnerability_id for row in rows if "RELEASE.2025-08-13" in row.statement]


def test_rows_that_matched_unreviewed_images_stay_on_reviewed_paths() -> None:
    """#1289: rows whose PURL also suppressed unnamed images are exact paths.

    The lakehouse jars sit in Spark's /opt/spark/jars (Spark, and Zeppelin,
    which copies it) or Airflow's PySpark jars, the Iceberg REST copies in its
    adapter jar, and Ray's in ray_dist.jar or its vendored aiohttp. A PURL here
    would again hide the same package in Tika, Trino, crawl4ai or any image.
    """
    rows = [
        row
        for row in container_security.load_exceptions(REPO_ROOT / ".trivyignore.yaml")
        if "(#1289)" in row.statement
    ]
    spark = "opt/spark/jars/"
    pyspark = "home/airflow/.local/lib/python3.13/site-packages/pyspark/jars/"
    reviewed = (
        spark,
        pyspark,
        "usr/lib/iceberg-rest/iceberg-rest-adapter.jar",
        "/site-packages/ray/jars/ray_dist.jar",
        "/site-packages/ray/_private/runtime_env/agent/thirdparty_files/aiohttp-3.14.1.dist-info/",
    )
    lakehouse = [row for row in rows if any(path.startswith(spark) for path in row.paths)]

    assert (len(rows), len(lakehouse)) == (47, 41)
    assert {row.purls for row in rows} == {()}
    assert not [p for row in rows for p in row.paths if not any(root in p for root in reviewed)]
    # Each lakehouse row covers the Airflow copy too, and names that image.
    assert all(
        any(path.startswith(pyspark) for path in row.paths) and "Airflow" in row.statement
        for row in lakehouse
    )


def test_zeppelin_trims_unused_plugins_and_pins_its_server_jar_swaps() -> None:
    """#1312: one guarded RUN drops unused interpreters and swaps lib/ jars.

    `test -d` / `test -f` make a base-image bump that moves any path fail the
    build, and every replacement jar is fetched once and checked against a
    pinned SHA-512. The starter notebooks must only need what remains.
    """
    dockerfile = (REPO_ROOT / "services/zeppelin/build/Dockerfile").read_text(
        encoding="utf-8"
    )
    runs = [
        line
        for line in container_security._dockerfile_logical_lines(dockerfile.splitlines())
        if line.startswith("RUN ") and "cd /opt/zeppelin" in line
    ]
    assert len(runs) == 1
    run = runs[0]
    removed = [f"interpreter/{name}" for name in ZEPPELIN_REMOVED_INTERPRETERS] + [
        "plugins/Launcher/DockerInterpreterLauncher",
        "plugins/Launcher/K8sStandardInterpreterLauncher",
        "plugins/NotebookRepo/AzureNotebookRepo",
        "plugins/NotebookRepo/GCSNotebookRepo",
        "plugins/NotebookRepo/S3NotebookRepo",
    ]
    replaced = [
        f"lib/jackson-{name}-2.18.3.jar"
        for name in ("annotations", "core", "databind", "module-jakarta-xmlbind-annotations")
    ] + [
        "lib/bcprov-jdk18on-1.80.2.jar",
        "lib/bcpkix-jdk18on-1.80.jar",
        "lib/bcutil-jdk18on-1.80.2.jar",
    ]
    assert all(f" {path}; " in run or f" {path} " in run for path in removed + replaced)
    assert run.index('test -d "$unused"') < run.index('rm -rf "$unused"')
    assert run.index('test -f "$old"') < run.index('rm -f "$old"') < run.index("curl ")

    args = dict(re.findall(r"^ARG (\w+)=(\S+)$", dockerfile, flags=re.MULTILINE))
    assert args["ZEPPELIN_JACKSON_VERSION"] == "2.18.11"
    assert args["ZEPPELIN_BOUNCYCASTLE_VERSION"] == "1.86"
    checksums = sorted(name for name in args if name.endswith("_SHA512") and f"${{{name}}}  lib/" in run)
    assert len(checksums) == 7 == run.count("curl -fsSL") == run.count("sha512sum -c -")
    assert all(re.fullmatch(r"[0-9a-f]{128}", args[name]) for name in checksums)

    prefixes = set()
    for notebook in (REPO_ROOT / "services/zeppelin/notebooks").glob("*.zpln"):
        for paragraph in json.loads(notebook.read_text(encoding="utf-8"))["paragraphs"]:
            match = re.match(r"%([\w-]+)", paragraph.get("text") or "")
            if match:
                prefixes.add(match.group(1))
    assert prefixes and not prefixes & set(ZEPPELIN_REMOVED_INTERPRETERS)


_KAFKA_JAR_FETCH_RE = re.compile(r'curl -fsSL(?: --retry \d+)? -o (/opt/spark/jars/[^\s;]+)\s+"([^"\s]+)"')
_KAFKA_JAR_CHECK_RE = re.compile(r'echo "\$\{(\w+_SHA512)\}\s+(/opt/spark/jars/[^"\s]+)" \| sha512sum -c -')


def _kafka_jar_fetches(run: str) -> dict[str, tuple[str, str]]:
    """Maps each Kafka connector jar a RUN fetches to (Maven URL, SHA-512 ARG)."""
    urls = dict(_KAFKA_JAR_FETCH_RE.findall(run))
    checks = {dest: arg for arg, dest in _KAFKA_JAR_CHECK_RE.findall(run)}
    kafka = r"/(spark-sql-kafka|spark-token-provider-kafka|kafka-clients|commons-pool2)-"
    return {
        dest: (url, checks[dest])
        for dest, url in urls.items()
        if re.search(kafka, dest) and dest in checks
    }


def test_zeppelin_spark_runtime_bakes_the_spark_kafka_jars_at_the_same_pins() -> None:
    """#1376: %spark drives Spark from the Zeppelin container, so format("kafka")
    needs the four connector jars the Spark workers load: the same versions,
    ARG names and SHA-512 pins, fetched into the same SPARK_HOME jars directory,
    in the spark-runtime stage that the final stage copies.
    """
    pin_args = (
        "SPARK_SQL_KAFKA_VERSION",
        "SPARK_SQL_KAFKA_ARTIFACT",
        "SPARK_KAFKA_CONNECTOR_ARTIFACT",
        "KAFKA_CLIENTS_VERSION",
        "COMMONS_POOL2_VERSION",
        "SPARK_SQL_KAFKA_SHA512",
        "SPARK_KAFKA_CONNECTOR_SHA512",
        "KAFKA_CLIENTS_SHA512",
        "COMMONS_POOL2_SHA512",
    )
    spark_text = (REPO_ROOT / "services/spark/build/Dockerfile").read_text(encoding="utf-8")
    zeppelin_text = (REPO_ROOT / "services/zeppelin/build/Dockerfile").read_text(
        encoding="utf-8"
    )
    spark_args = dict(re.findall(r"^ARG (\w+)=(\S+)$", spark_text, flags=re.MULTILINE))
    zeppelin_args = dict(
        re.findall(r"^ARG (\w+)=(\S+)$", zeppelin_text, flags=re.MULTILINE)
    )

    assert {name: zeppelin_args.get(name) for name in pin_args} == {
        name: spark_args[name] for name in pin_args
    }
    assert all(
        re.fullmatch(r"[0-9a-f]{128}", zeppelin_args[name])
        for name in pin_args
        if name.endswith("_SHA512")
    )

    (spark_run,) = _runs_mentioning(spark_text, "KAFKA_CLIENTS_SHA512")
    (zeppelin_run,) = _runs_mentioning(zeppelin_text, "KAFKA_CLIENTS_SHA512")
    spark_jars = _kafka_jar_fetches(spark_run)
    assert len(spark_jars) == 4
    assert _kafka_jar_fetches(zeppelin_run) == spark_jars

    lines = container_security._dockerfile_logical_lines(zeppelin_text.splitlines())
    from_lines = [index for index, line in enumerate(lines) if line.startswith("FROM ")]
    assert from_lines[0] < lines.index(zeppelin_run) < from_lines[1]


def test_digest_pin_rule_matches_the_drift_watch_digest_rule() -> None:
    """Both gates accept only lowercase sha256 hex (E1-18)."""
    lower = "sha256:" + "a" * 64
    upper = "sha256:" + "A" * 64
    assert image_reference_is_pinned(f"ghcr.io/example/app@{lower}")
    assert not image_reference_is_pinned(f"ghcr.io/example/app@{upper}")
    assert watch._IMAGE_DIGEST.match(lower)
    assert watch._IMAGE_DIGEST.match(upper) is None


def test_container_scan_and_final_image_lint_build_the_same_image_list() -> None:
    """Both workflows read one build list, so the copies cannot drift (E1-24, #1177)."""
    for name in ("container-security.yml", "services-lint.yml"):
        workflow = (REPO_ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
        assert "mapfile -t specs < .github/local-build-contexts.txt" in workflow
        assert "for spec in \\\n" not in workflow


def _digest_reply(returncode: int, stderr: str = "", stdout: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["docker"], returncode, stdout, stderr)


def test_registry_throttle_is_retried_with_bounded_backoff(monkeypatch):
    """A throttled imagetools reply is retried; the third attempt's digest is used (E1-09)."""
    digest = "sha256:" + "a" * 64
    replies = [
        _digest_reply(1, stderr="toomanyrequests: rate limit exceeded"),
        _digest_reply(1, stderr="toomanyrequests: rate limit exceeded"),
        _digest_reply(0, stdout=f"Digest: {digest}\n"),
    ]
    calls, sleeps = [], []
    monkeypatch.setattr(watch.subprocess, "run", lambda command, **_kw: (calls.append(command), replies.pop(0))[1])
    monkeypatch.setattr(watch.time, "sleep", sleeps.append)

    assert watch._resolve_image_digest("ghcr.io/example/app:1", 5.0) == (digest, None)
    assert len(calls) == 3
    assert sleeps == [watch._REGISTRY_BACKOFF_SECONDS, watch._REGISTRY_BACKOFF_SECONDS * 2]


def test_registry_throttle_gives_up_after_the_bounded_attempts(monkeypatch):
    calls, sleeps = [], []
    monkeypatch.setattr(
        watch.subprocess, "run",
        lambda command, **_kw: (calls.append(command), _digest_reply(1, stderr="429 Too Many Requests"))[1],
    )
    monkeypatch.setattr(watch.time, "sleep", sleeps.append)

    digest, failure = watch._resolve_image_digest("ghcr.io/example/app:1", 5.0)
    assert digest is None
    assert "exit 1" in failure
    assert len(calls) == watch._REGISTRY_ATTEMPTS
    assert len(sleeps) == watch._REGISTRY_ATTEMPTS - 1


def test_a_non_throttle_inspect_failure_is_not_retried(monkeypatch):
    calls = []
    monkeypatch.setattr(
        watch.subprocess, "run",
        lambda command, **_kw: (calls.append(command), _digest_reply(1, stderr="manifest unknown"))[1],
    )
    monkeypatch.setattr(watch.time, "sleep", lambda _s: pytest.fail("slept"))

    assert watch._resolve_image_digest("ghcr.io/example/app:1", 5.0)[0] is None
    assert len(calls) == 1


def test_curated_model_probe_retries_a_throttled_page_then_passes(monkeypatch):
    from urllib.error import HTTPError

    attempts, sleeps = [], []

    def _open(request, *, timeout):
        attempts.append(request.full_url)
        if len(attempts) < 3:
            raise HTTPError(request.full_url, 429, "Too Many Requests", {}, None)
        return _HttpResponse(b"", status=200)

    monkeypatch.setattr(watch.urllib.request, "urlopen", _open)
    monkeypatch.setattr(watch.time, "sleep", sleeps.append)

    result = watch.probe_curated_models(("gemma:latest",), timeout=1.5)
    assert result.ok is True
    assert len(attempts) == 3
    assert sleeps == [watch._REGISTRY_BACKOFF_SECONDS, watch._REGISTRY_BACKOFF_SECONDS * 2]


def test_curated_model_probe_does_not_retry_a_missing_page(monkeypatch):
    from urllib.error import HTTPError

    attempts = []

    def _open(request, *, timeout):
        attempts.append(request.full_url)
        raise HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(watch.urllib.request, "urlopen", _open)
    monkeypatch.setattr(watch.time, "sleep", lambda _s: pytest.fail("slept"))

    result = watch.probe_curated_models(("missing:latest",), timeout=1.5)
    assert result.ok is False
    assert "missing:latest" in result.detail
    assert len(attempts) == 1
