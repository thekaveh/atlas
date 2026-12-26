"""Stable consumer endpoint export contract (#345).

`./start.sh endpoints export` emits canonical, distinct container/host/Kong/
public endpoints + active SOURCE modes per consumer-relevant service, plus
per-consumer storage fields, with secret masking by default.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from core.config_parser import DEFAULT_BASE_PORT
from core.endpoints_contract import (
    build_export,
    render_env,
    render_json,
)
from start import _manifest_base_port_is_unallocated


def _base_env(base_port: int = 63000) -> dict[str, str]:
    """A resolved .env for the container source at a given BASE_PORT.

    Mirrors a real ``.env``: every consumer-relevant service's SOURCE knob is
    populated (they all carry a default in ``.env.example``), so the export sees
    active modes exactly as an operator would.
    """
    return {
        "KONG_HTTP_PORT": str(base_port),
        "BACKEND_SOURCE": "container",
        "BACKEND_PORT": str(base_port + 93),
        "LITELLM_SOURCE": "container",
        "LITELLM_BASE_URL": "http://litellm:4000",
        "LITELLM_PORT": str(base_port + 40),
        "COMFYUI_SOURCE": "container",
        "COMFYUI_ENDPOINT": "http://comfyui:18188",
        "COMFYUI_PORT": str(base_port + 54),
        "ASSET_WORKER_SOURCE": "container",
        "ASSET_WORKER_ENDPOINT": "http://asset-worker:8095",
        "ASSET_WORKER_PORT": str(base_port + 53),
        "LLM_PROVIDER_SOURCE": "ollama-container-cpu",
        "OLLAMA_ENDPOINT": "http://ollama:11434",
        "OLLAMA_PORT": str(base_port + 78),
        "MINIO_SOURCE": "container",
        "MINIO_ENDPOINT": "http://minio:9000",
        "MINIO_PUBLIC_ENDPOINT": f"http://localhost:{base_port + 20}",
        "MINIO_PORT": str(base_port + 20),
        "WEAVIATE_SOURCE": "container",
        "WEAVIATE_URL": "http://weaviate:8080",
        "WEAVIATE_PORT": str(base_port + 30),
        "NEO4J_GRAPH_DB_SOURCE": "container",
        "NEO4J_URI": "bolt://neo4j:7687",
        "REDIS_SOURCE": "container",
        "REDIS_URL": "redis://:${REDIS_PASSWORD}@redis:6379/0",
        "REDIS_PASSWORD": "s3cr3t-should-never-appear",
        "REDIS_PORT": str(base_port + 25),
        "SUPABASE_DB_SOURCE": "container",
        "SUPABASE_API_PORT": str(base_port + 17),
        "N8N_SOURCE": "container",
        "N8N_PORT": str(base_port + 75),
    }


def _as_dict(fields) -> dict[str, str]:
    return {f.name: f.value for f in fields}


# ── canonical, distinct endpoint kinds ──────────────────────────────

def test_distinct_container_host_kong_public_and_source_fields() -> None:
    d = _as_dict(build_export(_base_env()))
    assert d["ATLAS_KONG_GATEWAY"] == "http://localhost:63000"
    # MinIO: distinct internal vs public vs host vs kong
    assert d["ATLAS_MINIO_CONTAINER_ENDPOINT"] == "http://minio:9000"
    assert d["ATLAS_MINIO_PUBLIC_ENDPOINT"] == "http://localhost:63020"
    assert d["ATLAS_MINIO_HOST_ENDPOINT"] == "http://localhost:63020"
    assert d["ATLAS_MINIO_KONG_ENDPOINT"] == "http://s3.minio.localhost:63000"
    assert d["ATLAS_MINIO_SOURCE"] == "container"
    # distinct internal vs public (the #404 pitfall the export makes explicit)
    assert d["ATLAS_MINIO_CONTAINER_ENDPOINT"] != d["ATLAS_MINIO_PUBLIC_ENDPOINT"]
    # LiteLLM canonical base + host + kong
    assert d["ATLAS_LITELLM_CONTAINER_ENDPOINT"] == "http://litellm:4000"
    assert d["ATLAS_LITELLM_HOST_ENDPOINT"] == "http://localhost:63040"
    assert d["ATLAS_LITELLM_KONG_ENDPOINT"] == "http://litellm.localhost:63000"
    # backend has no canonical container var → host + kong only
    assert d["ATLAS_BACKEND_HOST_ENDPOINT"] == "http://localhost:63093"
    assert d["ATLAS_BACKEND_KONG_ENDPOINT"] == "http://api.localhost:63000"


# ── source flips (ComfyUI + MinIO) ──────────────────────────────────

def test_source_flip_reflected_in_export() -> None:
    env = _base_env()
    env["COMFYUI_SOURCE"] = "localhost"
    env["COMFYUI_ENDPOINT"] = "http://host.docker.internal:8188"
    d = _as_dict(build_export(env))
    assert d["ATLAS_COMFYUI_SOURCE"] == "localhost"
    assert d["ATLAS_COMFYUI_CONTAINER_ENDPOINT"] == "http://host.docker.internal:8188"


# ── #643: source-aware HOST_ENDPOINT for host-process sources ────────────────

def test_comfyui_host_endpoint_container_uses_published_port() -> None:
    """Container sources keep today's behavior: HOST_ENDPOINT renders from the
    compose published COMFYUI_PORT (no regression)."""
    for source in ("container", "container-cpu", "container-gpu"):
        env = _base_env()
        env["COMFYUI_SOURCE"] = source
        d = _as_dict(build_export(env))
        # _base_env sets COMFYUI_PORT = 63054
        assert d["ATLAS_COMFYUI_HOST_ENDPOINT"] == "http://localhost:63054", source


def test_comfyui_host_endpoint_managed_mps_uses_mps_localhost_port() -> None:
    """managed-localhost-mps runs a host process on COMFYUI_MPS_LOCALHOST_PORT
    (default 8188); the compose published COMFYUI_PORT is dead there. Regression
    for Symptom 1 (dead :BASE+54 exported)."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    # Non-default value: a reader that ignores the variable and falls back to
    # the 8188 default must fail.
    env["COMFYUI_MPS_LOCALHOST_PORT"] = "18188"
    d = _as_dict(build_export(env))
    assert d["ATLAS_COMFYUI_HOST_ENDPOINT"] == "http://localhost:18188"
    assert d["ATLAS_COMFYUI_HOST_ENDPOINT"] != f"http://localhost:{env['COMFYUI_PORT']}"


def test_comfyui_host_endpoint_managed_mps_default_when_port_unset() -> None:
    """The MPS host port carries a fixed manifest default (8188); if the resolved
    .env omits it, the export falls back to that default rather than emitting
    nothing."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    env.pop("COMFYUI_MPS_LOCALHOST_PORT", None)
    d = _as_dict(build_export(env))
    assert d["ATLAS_COMFYUI_HOST_ENDPOINT"] == "http://localhost:8188"


def test_comfyui_host_endpoint_localhost_uses_localhost_port() -> None:
    """The localhost source serves on COMFYUI_LOCALHOST_PORT (default 8000)."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "localhost"
    env["COMFYUI_LOCALHOST_PORT"] = "18000"  # non-default, so the variable is read
    d = _as_dict(build_export(env))
    assert d["ATLAS_COMFYUI_HOST_ENDPOINT"] == "http://localhost:18000"


def test_ollama_host_endpoint_localhost_emitted() -> None:
    """Under ollama-localhost the host Ollama endpoint is knowable (default
    :11434) and must be emitted — Symptom 2 (field silently omitted because
    OLLAMA_PORT is unset under this source)."""
    env = _base_env()
    env["LLM_PROVIDER_SOURCE"] = "ollama-localhost"
    env["OLLAMA_LOCALHOST_PORT"] = "11435"  # non-default, so the variable is read
    d = _as_dict(build_export(env))
    assert d["ATLAS_OLLAMA_SOURCE"] == "ollama-localhost"
    assert d["ATLAS_OLLAMA_HOST_ENDPOINT"] == "http://localhost:11435"


def test_ollama_host_endpoint_localhost_default_when_port_unset() -> None:
    """OLLAMA_LOCALHOST_PORT carries a fixed default (11434); the export falls
    back to it when the resolved .env omits the var."""
    env = _base_env()
    env["LLM_PROVIDER_SOURCE"] = "ollama-localhost"
    env.pop("OLLAMA_LOCALHOST_PORT", None)
    env.pop("OLLAMA_PORT", None)
    d = _as_dict(build_export(env))
    assert d["ATLAS_OLLAMA_HOST_ENDPOINT"] == "http://localhost:11434"


def test_asset_worker_host_endpoint_exported_under_container_source() -> None:
    """ASSET_WORKER gained a ServiceEndpoints entry (#643): its HOST_ENDPOINT and
    in-network CONTAINER_ENDPOINT export under the container source instead of
    consumers hardcoding :BASE+53."""
    d = _as_dict(build_export(_base_env()))
    assert d["ATLAS_ASSET_WORKER_SOURCE"] == "container"
    assert d["ATLAS_ASSET_WORKER_HOST_ENDPOINT"] == "http://localhost:63053"
    assert d["ATLAS_ASSET_WORKER_CONTAINER_ENDPOINT"] == "http://asset-worker:8095"


def test_asset_worker_disabled_emits_only_source() -> None:
    """When disabled (its default), ASSET_WORKER advertises only its SOURCE."""
    env = _base_env()
    env["ASSET_WORKER_SOURCE"] = "disabled"
    env["ASSET_WORKER_ENDPOINT"] = ""
    d = _as_dict(build_export(env))
    assert d["ATLAS_ASSET_WORKER_SOURCE"] == "disabled"
    assert "ATLAS_ASSET_WORKER_HOST_ENDPOINT" not in d
    assert "ATLAS_ASSET_WORKER_CONTAINER_ENDPOINT" not in d


@pytest.mark.parametrize(
    ("source", "expected"),
    [("container", "http://asset-worker:8095"), ("disabled", None)],
)
def test_asset_worker_container_endpoint_comes_from_the_generator(source, expected) -> None:
    """`_base_env` injects ASSET_WORKER_ENDPOINT by hand, which hid a generator
    that never wrote it. Here the value comes from the bootstrapper itself."""
    from core.config_parser import ConfigParser
    from services.service_config import ServiceConfig

    sc = ServiceConfig(ConfigParser())
    assert sc.load_config()
    sc.service_sources = {"ASSET_WORKER_SOURCE": source}
    generated = sc._generate_other_services_config()

    env = _base_env()
    env["ASSET_WORKER_SOURCE"] = source
    env["ASSET_WORKER_ENDPOINT"] = generated["ASSET_WORKER_ENDPOINT"]
    d = _as_dict(build_export(env))
    assert d.get("ATLAS_ASSET_WORKER_CONTAINER_ENDPOINT") == expected


# ── disabled services ───────────────────────────────────────────────

def test_disabled_service_emits_only_source() -> None:
    env = _base_env()
    env["MINIO_SOURCE"] = "disabled"
    env["MINIO_ENDPOINT"] = ""
    env["MINIO_PUBLIC_ENDPOINT"] = ""
    d = _as_dict(build_export(env))
    assert d["ATLAS_MINIO_SOURCE"] == "disabled"
    assert "ATLAS_MINIO_CONTAINER_ENDPOINT" not in d
    assert "ATLAS_MINIO_PUBLIC_ENDPOINT" not in d
    assert "ATLAS_MINIO_HOST_ENDPOINT" not in d


def test_ollama_cloud_only_none_omits_endpoints_and_signals_source() -> None:
    """Cloud-only (LLM_PROVIDER_SOURCE=none): Ollama endpoints must NOT be
    advertised, but the SOURCE=none signal must be emitted (regression for the
    disabled-service leak — Ollama uses LLM_PROVIDER_SOURCE, not OLLAMA_SOURCE)."""
    env = _base_env()
    env["LLM_PROVIDER_SOURCE"] = "none"
    d = _as_dict(build_export(env))
    assert d["ATLAS_OLLAMA_SOURCE"] == "none"
    assert "ATLAS_OLLAMA_CONTAINER_ENDPOINT" not in d
    assert "ATLAS_OLLAMA_HOST_ENDPOINT" not in d
    assert "ATLAS_OLLAMA_KONG_ENDPOINT" not in d


def test_disabled_neo4j_omits_endpoints_and_signals_source() -> None:
    """Neo4j disabled (NEO4J_GRAPH_DB_SOURCE=disabled) must omit endpoints and
    still emit its SOURCE signal."""
    env = _base_env()
    env["NEO4J_GRAPH_DB_SOURCE"] = "disabled"
    d = _as_dict(build_export(env))
    assert d["ATLAS_NEO4J_SOURCE"] == "disabled"
    assert "ATLAS_NEO4J_CONTAINER_ENDPOINT" not in d
    assert "ATLAS_NEO4J_KONG_ENDPOINT" not in d


def test_disabled_supabase_api_and_studio_drop_only_their_endpoints() -> None:
    env = _base_env()  # PostgREST/Studio sources unset: their container default
    on = _as_dict(build_export(env))
    env.update(SUPABASE_API_SOURCE="disabled", SUPABASE_STUDIO_SOURCE="disabled")
    off = {k: v for k, v in _as_dict(build_export(env)).items() if k.startswith("ATLAS_SUPABASE_")}
    assert (on["ATLAS_SUPABASE_HOST_ENDPOINT"], on["ATLAS_SUPABASE_KONG_ENDPOINT"], off) == (
        "http://localhost:63017", "http://supabase-studio.localhost:63000",
        {"ATLAS_SUPABASE_SOURCE": "container"})


def test_every_service_emits_a_source_field() -> None:
    """Each consumer-relevant service advertises its active SOURCE mode so a
    consumer can distinguish active vs disabled services (AC #2)."""
    d = _as_dict(build_export(_base_env()))
    for svc in ("BACKEND", "LITELLM", "COMFYUI", "ASSET_WORKER", "OLLAMA", "MINIO",
                "WEAVIATE", "NEO4J", "N8N", "REDIS", "SUPABASE"):
        assert f"ATLAS_{svc}_SOURCE" in d, f"missing SOURCE for {svc}"


# ── BASE_PORT change ────────────────────────────────────────────────

def test_host_and_kong_urls_track_base_port() -> None:
    a = _as_dict(build_export(_base_env(63000)))
    b = _as_dict(build_export(_base_env(64000)))
    assert a["ATLAS_MINIO_HOST_ENDPOINT"] != b["ATLAS_MINIO_HOST_ENDPOINT"]
    assert b["ATLAS_MINIO_HOST_ENDPOINT"] == "http://localhost:64020"
    assert b["ATLAS_KONG_GATEWAY"] == "http://localhost:64000"
    assert b["ATLAS_BACKEND_KONG_ENDPOINT"] == "http://api.localhost:64000"


# ── multiple consumers (storage passthrough) ────────────────────────

def test_multiple_consumer_storage_fields_included() -> None:
    env = _base_env()
    env.update({
        "ATLAS_STORE_ALPHA_ART_BUCKET": "alpha-art",
        "ATLAS_STORE_ALPHA_ART_PUBLIC_ENDPOINT": "http://localhost:63020",
        "ATLAS_STORE_ALPHA_ART_ACCESS_KEY_VAR": "MINIO_ALPHA_ART_ACCESS_KEY",
        "ATLAS_STORE_BETA_DOCS_BUCKET": "beta-docs",
    })
    d = _as_dict(build_export(env))
    assert d["ATLAS_STORE_ALPHA_ART_BUCKET"] == "alpha-art"
    assert d["ATLAS_STORE_BETA_DOCS_BUCKET"] == "beta-docs"
    # credential reference (var name), not a resolved secret, by default
    assert d["ATLAS_STORE_ALPHA_ART_ACCESS_KEY_VAR"] == "MINIO_ALPHA_ART_ACCESS_KEY"


# ── secret masking ──────────────────────────────────────────────────

def test_secrets_are_references_by_default() -> None:
    fields = build_export(_base_env())
    d = _as_dict(fields)
    # Redis container endpoint is a reference, not a resolved URL with password
    assert d["ATLAS_REDIS_CONTAINER_ENDPOINT"] == "${REDIS_URL}"
    # the infra password must appear NOWHERE in the default output
    joined = render_env(fields) + render_json(fields)
    assert "s3cr3t-should-never-appear" not in joined
    assert "REDIS_PASSWORD" not in joined  # not exported at all


def test_with_secrets_resolves_only_consumer_scoped_credentials() -> None:
    env = _base_env()
    env.update({
        "ATLAS_STORE_ALPHA_ART_ACCESS_KEY_VAR": "MINIO_ALPHA_ART_ACCESS_KEY",
        "MINIO_ALPHA_ART_ACCESS_KEY": "scoped-consumer-key",
    })
    d = _as_dict(build_export(env, with_secrets=True))
    # consumer-scoped credential resolved to a value field
    assert d["ATLAS_STORE_ALPHA_ART_ACCESS_KEY"] == "scoped-consumer-key"
    # reference retained
    assert d["ATLAS_STORE_ALPHA_ART_ACCESS_KEY_VAR"] == "MINIO_ALPHA_ART_ACCESS_KEY"
    # infra secret (Redis) is STILL a reference even with --with-secrets
    assert d["ATLAS_REDIS_CONTAINER_ENDPOINT"] == "${REDIS_URL}"
    assert "s3cr3t-should-never-appear" not in render_env(build_export(env, with_secrets=True))


def test_bare_hand_authored_credential_value_is_masked_by_default() -> None:
    """A mis-named operator var (Atlas never emits a bare ATLAS_STORE_*_SECRET_KEY
    — only the _VAR reference) must not leak its plaintext value in default
    output (Finding 2 hardening)."""
    env = _base_env()
    env["ATLAS_STORE_FOO_SECRET_KEY"] = "RAW-SECRET-should-never-appear"
    fields = build_export(env)
    joined = render_env(fields) + render_json(fields)
    assert "RAW-SECRET-should-never-appear" not in joined
    d = _as_dict(fields)
    assert d.get("ATLAS_STORE_FOO_SECRET_KEY") == ""  # masked to empty


def test_with_secrets_refuses_to_resolve_a_reference_to_an_infra_secret() -> None:
    """A hand-mangled _VAR pointing outside the consumer-scoped MINIO_* namespace
    (e.g. at REDIS_PASSWORD) must stay an unresolved reference even under
    --with-secrets (Finding 3 — enforced invariant, not trusted input)."""
    env = _base_env()
    env["ATLAS_STORE_EVIL_ACCESS_KEY_VAR"] = "REDIS_PASSWORD"
    fields = build_export(env, with_secrets=True)
    joined = render_env(fields) + render_json(fields)
    assert "s3cr3t-should-never-appear" not in joined
    d = _as_dict(fields)
    # the reference is kept verbatim; NO resolved ATLAS_STORE_EVIL_ACCESS_KEY
    assert d["ATLAS_STORE_EVIL_ACCESS_KEY_VAR"] == "REDIS_PASSWORD"
    assert "ATLAS_STORE_EVIL_ACCESS_KEY" not in d


def test_with_secrets_refuses_the_stacks_own_minio_service_credentials() -> None:
    """MINIO_BACKEND_SECRET_KEY matches the consumer-credential naming pattern
    but is an infra secret: it stays a reference."""
    env = _base_env()
    env["ATLAS_STORE_X_SECRET_KEY_VAR"] = "MINIO_BACKEND_SECRET_KEY"
    env["MINIO_BACKEND_SECRET_KEY"] = "infra-secret-should-never-appear"
    fields = build_export(env, with_secrets=True)
    assert "infra-secret-should-never-appear" not in render_env(fields) + render_json(fields)
    assert "ATLAS_STORE_X_SECRET_KEY" not in _as_dict(fields)


def _finalized_storage_fixture(tmp_path, monkeypatch, secret):
    from core.config_parser import ConfigParser
    from utils.atomic_write import render_env_assignment
    from utils.key_generator import KeyGenerator
    import start
    manifest = tmp_path / "atlas.consumer.yml"
    manifest.write_text("name: demo\nstorage:\n  buckets:\n    - {name: docs, bucket: demo-docs}\n")
    monkeypatch.setenv("ATLAS_CONSUMER_MANIFEST", str(manifest))
    env = dict(_base_env(), MINIO_DEMO_DOCS_ACCESS_KEY="syntheticaccess79", MINIO_DEMO_DOCS_SECRET_KEY=secret)
    path = tmp_path / ".env"
    path.write_text("".join(key + "=" + render_env_assignment(key, value) + "\n" for key, value in env.items()))
    parser = ConfigParser(str(tmp_path))
    parser.env_file_path = path
    starter = start.AtlasStarter.__new__(start.AtlasStarter)
    starter.root_dir, starter.config_parser = tmp_path, parser
    starter.key_generator = KeyGenerator(str(tmp_path))
    starter.key_generator.env_file_path = path
    starter.banner = SimpleNamespace(show_status_message=lambda *_: None)
    starter.docker_manager = SimpleNamespace(resolved_minio_environment=lambda: {})
    assert starter._finalize_consumer_storage()
    assert parser.parse_env_file()["MINIO_DEMO_DOCS_SECRET_KEY"] == secret
    return starter


@pytest.mark.parametrize("secret", ["SyntheticSecret79", " SyntheticSecret79", "SyntheticSecret79 ", " SyntheticSecret79 ", "\tSyntheticSecret79\t", " éSyntheticSecret79 ", "        "])
@pytest.mark.parametrize("case", [(output, bare) for output in ("env", "json") for bare in (False, True)])
def test_cli_storage_credentials_keep_exact_bytes(tmp_path, monkeypatch, secret, case):
    import json
    from click.testing import CliRunner
    from core.config_parser import ConfigParser
    from utils.atomic_write import set_env_assignment, render_env_assignment
    import start
    output_format, bare = case
    starter = _finalized_storage_fixture(tmp_path, monkeypatch, secret)
    path = starter.config_parser.env_file_path
    if bare:
        content = path.read_text().replace("ATLAS_STORE_DEMO_DOCS_SECRET_KEY_VAR=MINIO_DEMO_DOCS_SECRET_KEY\n", "")
        path.write_text(set_env_assignment(content, "ATLAS_STORE_DEMO_DOCS_SECRET_KEY", render_env_assignment("ATLAS_STORE_DEMO_DOCS_SECRET_KEY", secret)))
    monkeypatch.setattr(start, "AtlasStarter", lambda: starter)
    output = tmp_path / ("endpoints." + output_format)
    result = CliRunner().invoke(start.main, ["endpoints", "export", "--with-secrets", "--format", output_format, "--output", str(output)])
    assert result.exit_code == 0, result.output
    if output_format == "json":
        exported = json.loads(output.read_text())
    else:
        reader = ConfigParser(str(tmp_path))
        reader.env_file_path = output
        exported = reader.parse_env_file()
    assert exported["ATLAS_STORE_DEMO_DOCS_SECRET_KEY"] == secret
    assert output.stat().st_mode & 0o777 == 0o600
    assert secret not in result.output


@pytest.mark.parametrize("secret", [None, ""])
def test_empty_scoped_credential_keeps_reference_without_value(secret):
    env = {"ATLAS_STORE_DEMO_DOCS_SECRET_KEY_VAR": " MINIO_DEMO_DOCS_SECRET_KEY ",
           "ATLAS_STORE_DEMO_DOCS_BUCKET": " demo-docs "}
    if secret is not None:
        env["MINIO_DEMO_DOCS_SECRET_KEY"] = secret
    exported = _as_dict(build_export(env, with_secrets=True))
    assert exported["ATLAS_STORE_DEMO_DOCS_SECRET_KEY_VAR"] == "MINIO_DEMO_DOCS_SECRET_KEY"
    assert exported["ATLAS_STORE_DEMO_DOCS_BUCKET"] == "demo-docs"
    assert "ATLAS_STORE_DEMO_DOCS_SECRET_KEY" not in exported


# ── deterministic / byte-stable output ──────────────────────────────

def test_env_and_json_output_are_byte_stable() -> None:
    env = dict(_base_env(), ATLAS_STORE_ZED_BUCKET="z", ATLAS_STORE_ALPHA_BUCKET="a")
    reordered = dict(reversed(list(env.items())))
    assert render_env(build_export(env)) == render_env(build_export(reordered))
    assert render_json(build_export(env)) == render_json(build_export(reordered))


def test_render_env_and_json_shapes() -> None:
    import json

    fields = build_export(_base_env())
    env_text = render_env(fields)
    assert env_text.endswith("\n")
    assert "ATLAS_KONG_GATEWAY=http://localhost:63000\n" in env_text
    obj = json.loads(render_json(fields))
    assert obj["ATLAS_MINIO_PUBLIC_ENDPOINT"] == "http://localhost:63020"


# ── CLI behavior ────────────────────────────────────────────────────

def test_cli_export_env_to_stdout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from click.testing import CliRunner
    import start as start_module

    env_file = tmp_path / ".env"
    env_file.write_text(render_env([]), encoding="utf-8")  # placeholder
    lines = "".join(f"{k}={v}\n" for k, v in _base_env().items())
    env_file.write_text(lines, encoding="utf-8")
    monkeypatch.setenv("ATLAS_ENV_FILE", str(env_file))

    result = CliRunner().invoke(start_module.main, ["endpoints", "export", "--format", "env"])
    assert result.exit_code == 0, result.output
    assert "ATLAS_MINIO_PUBLIC_ENDPOINT=http://localhost:63020" in result.output
    assert "s3cr3t-should-never-appear" not in result.output


def test_cli_with_secrets_refuses_stdout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from click.testing import CliRunner
    import start as start_module

    env_file = tmp_path / ".env"
    env_file.write_text("KONG_HTTP_PORT=63000\n", encoding="utf-8")
    monkeypatch.setenv("ATLAS_ENV_FILE", str(env_file))

    result = CliRunner().invoke(start_module.main, ["endpoints", "export", "--with-secrets"])
    assert result.exit_code == 2
    assert "Refusing to write secrets to stdout" in result.output


def test_cli_export_json_to_output_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from click.testing import CliRunner
    import json
    import start as start_module

    env_file = tmp_path / ".env"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in _base_env().items()), encoding="utf-8")
    monkeypatch.setenv("ATLAS_ENV_FILE", str(env_file))
    out = tmp_path / "atlas-consumer.json"

    result = CliRunner().invoke(
        start_module.main,
        ["endpoints", "export", "--format", "json", "--output", str(out)],
    )
    assert result.exit_code == 0, result.output
    obj = json.loads(out.read_text(encoding="utf-8"))
    assert obj["ATLAS_LITELLM_CONTAINER_ENDPOINT"] == "http://litellm:4000"
    assert out.stat().st_mode & 0o777 == 0o600


def test_cli_export_relative_output_lands_in_the_invoking_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """reusing-atlas §6.5: `(cd infra && ./start.sh endpoints export
    --output ../atlas-consumer.env)` writes next to the parent app, whatever
    directory the wrapper runs the bootstrapper from."""
    from click.testing import CliRunner
    import start as start_module

    env_file = tmp_path / ".env"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in _base_env().items()), encoding="utf-8")
    monkeypatch.setenv("ATLAS_ENV_FILE", str(env_file))
    infra = tmp_path / "parent" / "infra"
    elsewhere = tmp_path / "bootstrapper-cwd"
    infra.mkdir(parents=True)
    elsewhere.mkdir()
    monkeypatch.setenv("ATLAS_INVOKER_CWD", str(infra))
    monkeypatch.chdir(elsewhere)

    result = CliRunner().invoke(
        start_module.main,
        ["endpoints", "export", "--output", "../atlas-consumer.env"],
    )
    assert result.exit_code == 0, result.output
    assert (tmp_path / "parent" / "atlas-consumer.env").is_file()
    assert not (tmp_path / "atlas-consumer.env").exists()


def test_cli_secret_export_replaces_existing_file_as_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from click.testing import CliRunner
    import start as start_module

    env_file = tmp_path / ".env"
    env_file.write_text(
        "".join(f"{key}={value}\n" for key, value in _base_env().items()),
        encoding="utf-8",
    )
    monkeypatch.setenv("ATLAS_ENV_FILE", str(env_file))
    out = tmp_path / "consumer.env"
    out.write_text("stale\n", encoding="utf-8")
    out.chmod(0o644)

    result = CliRunner().invoke(
        start_module.main,
        ["endpoints", "export", "--with-secrets", "--output", str(out)],
    )

    assert result.exit_code == 0, result.output
    assert out.stat().st_mode & 0o777 == 0o600
    assert "stale" not in out.read_text(encoding="utf-8")


# ── #612: surface the managed-localhost-mps output dir ──────────────────────
def test_comfyui_output_dir_emitted_for_managed_localhost_mps() -> None:
    """Under the managed-MPS source, the host output dir is a known filesystem
    path consumers read images from — surface it (don't make them hardcode it).
    The tilde default is expanded at export time (#644): consumers read the
    artifact programmatically, so a literal `~` would be treated as a
    directory name, and the emitted path must equal the directory the managed
    process actually writes to (the manager expanduser()s the same value)."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    d = _as_dict(build_export(env))
    expected = f"{Path('~/.atlas/comfyui-mps').expanduser()}/ComfyUI/output"
    assert d["ATLAS_COMFYUI_OUTPUT_DIR"] == expected
    assert "~" not in d["ATLAS_COMFYUI_OUTPUT_DIR"]
    assert d["ATLAS_COMFYUI_OUTPUT_DIR"].startswith("/")


def test_comfyui_output_dir_expands_explicit_tilde_override() -> None:
    """#644: an explicitly-set COMFYUI_MPS_STATE_DIR containing `~` expands too."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    env["COMFYUI_MPS_STATE_DIR"] = "~/custom/atlas-mps"
    d = _as_dict(build_export(env))
    expected = f"{Path('~/custom/atlas-mps').expanduser()}/ComfyUI/output"
    assert d["ATLAS_COMFYUI_OUTPUT_DIR"] == expected
    assert "~" not in d["ATLAS_COMFYUI_OUTPUT_DIR"]


def test_comfyui_output_dir_respects_state_dir_override() -> None:
    """An absolute COMFYUI_MPS_STATE_DIR passes through unchanged."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    env["COMFYUI_MPS_STATE_DIR"] = "/opt/atlas/comfyui-mps"
    d = _as_dict(build_export(env))
    assert d["ATLAS_COMFYUI_OUTPUT_DIR"] == "/opt/atlas/comfyui-mps/ComfyUI/output"


def test_comfyui_output_dir_absent_for_container_and_localhost_sources() -> None:
    """Container outputs land in a Docker volume; localhost output dir is the
    user's unknown ComfyUI install — neither is a known host path to surface."""
    for source in ("container", "container-cpu", "localhost", "disabled"):
        env = _base_env()
        env["COMFYUI_SOURCE"] = source
        d = _as_dict(build_export(env))
        assert "ATLAS_COMFYUI_OUTPUT_DIR" not in d, (
            f"output dir should not be surfaced for COMFYUI_SOURCE={source}"
        )


# ── #758: ComfyUI input dir + Blender MCP host endpoint ─────────────────────
def test_comfyui_input_dir_emitted_for_managed_localhost_mps() -> None:
    """#758: the img2img/img2mesh staging path consumers write INTO. Same
    managed-MPS-only scoping and #644 tilde expansion as the output dir."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    d = _as_dict(build_export(env))
    expected = f"{Path('~/.atlas/comfyui-mps').expanduser()}/ComfyUI/input"
    assert d["ATLAS_COMFYUI_INPUT_DIR"] == expected
    assert "~" not in d["ATLAS_COMFYUI_INPUT_DIR"]
    # Input and output dirs always travel together under managed MPS.
    assert d["ATLAS_COMFYUI_OUTPUT_DIR"].endswith("/ComfyUI/output")


def test_comfyui_input_dir_respects_state_dir_override() -> None:
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    env["COMFYUI_MPS_STATE_DIR"] = "/opt/atlas/comfyui-mps"
    d = _as_dict(build_export(env))
    assert d["ATLAS_COMFYUI_INPUT_DIR"] == "/opt/atlas/comfyui-mps/ComfyUI/input"


def test_comfyui_input_dir_absent_for_container_and_localhost_sources() -> None:
    """Under container sources `input` is a Docker named volume (comfyui-input),
    not a host-writable path; a localhost install's layout is unknown."""
    for source in ("container", "container-cpu", "localhost", "disabled"):
        env = _base_env()
        env["COMFYUI_SOURCE"] = source
        d = _as_dict(build_export(env))
        assert "ATLAS_COMFYUI_INPUT_DIR" not in d, (
            f"input dir should not be surfaced for COMFYUI_SOURCE={source}"
        )


@pytest.mark.parametrize("source", ["localhost", "managed-localhost", "managed-localhost-official"])
def test_blender_mcp_host_endpoint_emitted_with_tcp_scheme(source) -> None:
    """#758: the Blender add-on serves a RAW TCP socket — the exported field
    must carry tcp:// (matching the manifest's BLENDER_MCP_ENDPOINT hint), not
    a misleading http:// no HTTP client could use."""
    env = dict(_base_env(), BLENDER_MCP_SOURCE=source)
    d = _as_dict(build_export(env))
    assert d["ATLAS_BLENDER_MCP_HOST_ENDPOINT"] == "tcp://localhost:9876"

    d = _as_dict(build_export(dict(env, BLENDER_MCP_LOCALHOST_PORT="7777")))
    assert d["ATLAS_BLENDER_MCP_HOST_ENDPOINT"] == "tcp://localhost:7777"


def test_blender_mcp_host_endpoint_absent_when_disabled() -> None:
    for source in ("", "disabled"):
        env = _base_env()
        if source:
            env["BLENDER_MCP_SOURCE"] = source
        d = _as_dict(build_export(env))
        assert "ATLAS_BLENDER_MCP_HOST_ENDPOINT" not in d


# ── #646 AC#2: no unexpanded ${…} interpolation in non-secret values ────────
_MPS_ENDPOINT = "http://host.docker.internal:${COMFYUI_MPS_LOCALHOST_PORT:-8188}"


def test_container_endpoint_interpolation_is_resolved_to_set_port() -> None:
    """A compose-interpolation `.env` value is fully resolved in the artifact."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    env["COMFYUI_ENDPOINT"] = _MPS_ENDPOINT
    env["COMFYUI_MPS_LOCALHOST_PORT"] = "8199"

    d = _as_dict(build_export(env))
    assert d["ATLAS_COMFYUI_CONTAINER_ENDPOINT"] == "http://host.docker.internal:8199"
    assert "${" not in d["ATLAS_COMFYUI_CONTAINER_ENDPOINT"]


def test_container_endpoint_interpolation_falls_back_to_default_when_unset() -> None:
    """An unset variable resolves to the `:-` default, not a `${…}` literal."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    env["COMFYUI_ENDPOINT"] = _MPS_ENDPOINT
    env.pop("COMFYUI_MPS_LOCALHOST_PORT", None)

    d = _as_dict(build_export(env))
    assert d["ATLAS_COMFYUI_CONTAINER_ENDPOINT"] == "http://host.docker.internal:8188"


def test_no_unexpanded_interpolation_in_non_secret_exported_values() -> None:
    """AC#2: no non-secret exported value carries a `${…}` literal (env or json).
    Secret references (secret=True) stay `${VAR}` by design, and the underlying
    secret never leaks into the rendered artifact."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    env["COMFYUI_ENDPOINT"] = _MPS_ENDPOINT

    fields = build_export(env)
    for field in fields:
        if not field.secret:
            assert "${" not in field.value, (
                f"{field.name} carries an unexpanded interpolation: {field.value}"
            )

    # The infra secret reference is intentionally preserved (not expanded), and
    # its password sentinel never appears in either rendered format.
    d = _as_dict(fields)
    assert d["ATLAS_REDIS_CONTAINER_ENDPOINT"] == "${REDIS_URL}"
    assert "s3cr3t-should-never-appear" not in render_env(fields)
    assert "s3cr3t-should-never-appear" not in render_json(fields)


def test_managed_mps_container_endpoint_expands_interpolation_token():
    """#725/#646: a ${VAR:-default} token in a non-secret container endpoint is
    fully resolved at export time, so a consumer reading it raw never gets a
    literal ${...}."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    env["COMFYUI_ENDPOINT"] = "http://host.docker.internal:${COMFYUI_MPS_LOCALHOST_PORT:-8188}"

    env["COMFYUI_MPS_LOCALHOST_PORT"] = "9999"  # explicit port resolves
    d = _as_dict(build_export(env, with_secrets=False))
    assert d["ATLAS_COMFYUI_CONTAINER_ENDPOINT"] == "http://host.docker.internal:9999"
    assert "${" not in d["ATLAS_COMFYUI_CONTAINER_ENDPOINT"]

    del env["COMFYUI_MPS_LOCALHOST_PORT"]  # unset -> :- default
    d = _as_dict(build_export(env, with_secrets=False))
    assert d["ATLAS_COMFYUI_CONTAINER_ENDPOINT"] == "http://host.docker.internal:8188"


def test_no_interpolation_token_survives_in_nonsecret_export_fields():
    """#725: no `${` leaks into any non-secret exported field (managed-mps env);
    secret fields stay as ${VAR} references and never leak the resolved secret."""
    env = _base_env()
    env["COMFYUI_SOURCE"] = "managed-localhost-mps"
    env["COMFYUI_ENDPOINT"] = "http://host.docker.internal:${COMFYUI_MPS_LOCALHOST_PORT:-8188}"
    fields = build_export(env, with_secrets=False)

    for f in fields:
        if not f.secret:
            assert "${" not in f.value, f"{f.name} leaked an interpolation token: {f.value!r}"
    # the redis password must never appear anywhere in the export
    assert all("s3cr3t-should-never-appear" not in f.value for f in fields)


def _consumer_config(base_port_override: str | None):
    """A stand-in consumer config carrying only the BASE_PORT override."""
    overrides = {} if base_port_override is None else {"BASE_PORT": base_port_override}
    return SimpleNamespace(env_overrides=overrides)


@pytest.mark.parametrize(
    ("override", "env_base_port", "unallocated"),
    (
        # `auto` resolves at bring-up and is then persisted, so a .env still at
        # the default means no block has been assigned to this consumer yet.
        ("auto", str(DEFAULT_BASE_PORT), True),
        ("auto", None, True),
        ("auto", "auto", True),
        # A persisted non-default block is this stack's allocation.
        ("auto", "20000", False),
        # A pinned manifest port is knowable before bring-up.
        ("20000", str(DEFAULT_BASE_PORT), False),
        # No manifest opinion at all: nothing to resolve.
        (None, str(DEFAULT_BASE_PORT), False),
    ),
)
def test_manifest_auto_base_port_is_unallocated_until_bring_up(
    override: str | None, env_base_port: str | None, unallocated: bool
) -> None:
    """Exporting before allocation would describe the default block, not this stack.

    On a shared host that block plausibly belongs to a different Atlas project,
    so the export would answer from someone else's stack rather than refuse —
    which is why this is detected rather than documented.
    """
    env = {} if env_base_port is None else {"BASE_PORT": env_base_port}
    assert (
        _manifest_base_port_is_unallocated(_consumer_config(override), env)
        is unallocated
    )


@pytest.mark.parametrize(
    ("args", "exit_code"),
    ((["endpoints", "export"], 3), (["endpoints", "export", "--allow-unresolved"], 0)),
)
def test_endpoints_export_refuses_unallocated_auto_base_port_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], exit_code: int,
) -> None:
    """The refusal is opt-out, so the ambiguity is chosen rather than stumbled into.

    Drives the real command: a manifest `BASE_PORT: auto` with a .env still at
    DEFAULT_BASE_PORT must exit 3 and print no endpoints, and
    `--allow-unresolved` must export anyway.
    """
    from click.testing import CliRunner
    import start as start_module
    from core.config_parser import ConfigParser

    env_file = tmp_path / ".env"
    env = {**_base_env(), "BASE_PORT": str(DEFAULT_BASE_PORT)}
    env_file.write_text("".join(f"{k}={v}\n" for k, v in env.items()), encoding="utf-8")
    monkeypatch.setenv("ATLAS_ENV_FILE", str(env_file))
    monkeypatch.setattr(
        ConfigParser, "load_consumer_config", lambda self: _consumer_config("auto")
    )

    result = CliRunner().invoke(start_module.main, args)

    assert result.exit_code == exit_code, result.output
    if exit_code == 3:
        assert "--allow-unresolved" in result.output
        assert "ATLAS_KONG_GATEWAY" not in result.output
    else:
        assert "ATLAS_KONG_GATEWAY=http://localhost:63000" in result.output



def _private_endpoint_export_inputs(monkeypatch):
    import start

    marker = "SYNTHETIC_ENDPOINT_EXPORT_VALUE_040"
    env = {"ATLAS_STORE_DEMO_DOCS_SECRET_KEY": marker, "LITELLM_BASE_URL": "http://litellm.invalid/v1"}
    parser = SimpleNamespace(parse_env_file=lambda: env, load_consumer_config=lambda: SimpleNamespace())
    monkeypatch.setattr(start, "AtlasStarter", lambda: SimpleNamespace(config_parser=parser))
    return start, marker


@pytest.mark.parametrize("case", [
    (fmt, existing, relative) for fmt in ("env", "json")
    for existing in (False, True) for relative in (False, True)
])
def test_secret_export_replaces_leaf_symlink_without_touching_target(tmp_path, monkeypatch, case):
    from click.testing import CliRunner

    start, marker = _private_endpoint_export_inputs(monkeypatch)
    output_format, existing, relative = case
    directory = tmp_path / "output"
    directory.mkdir()
    target = tmp_path / "other-file"
    if existing:
        target.write_text("ORIGINAL PRIVATE FIXTURE\n")
        target.chmod(0o644)
    destination = directory / "consumer-export"
    destination.symlink_to(target)
    monkeypatch.setenv("ATLAS_INVOKER_CWD", str(directory))
    requested = destination.name if relative else str(destination)
    result = CliRunner().invoke(start.main, ["endpoints", "export", "--with-secrets", "--format", output_format, "--output", requested])
    assert result.exit_code == 0, result.output
    assert marker not in result.output
    assert not destination.is_symlink()
    assert destination.stat().st_mode & 0o777 == 0o600
    assert marker in destination.read_text()
    assert f"to {destination}" in result.output
    _assert_export_target_unchanged(target, existing)


def _assert_export_target_unchanged(target, existing):
    if existing:
        assert target.read_text() == "ORIGINAL PRIVATE FIXTURE\n"
        assert target.stat().st_mode & 0o777 == 0o644
    else:
        assert not target.exists()


@pytest.mark.parametrize("case", [(fmt, form) for fmt in ("env", "json") for form in ("absolute", "relative", "tilde")])
def test_export_preserves_linked_parent_and_invoker_tilde_paths(tmp_path, monkeypatch, case):
    from click.testing import CliRunner

    start, marker = _private_endpoint_export_inputs(monkeypatch)
    output_format, form = case
    real = tmp_path / "real-directory"
    real.mkdir()
    parent = tmp_path / "linked-directory"
    parent.symlink_to(real, target_is_directory=True)
    destination = parent / "consumer-export"
    destination.write_text("stale\n")
    destination.chmod(0o644)
    monkeypatch.setenv("ATLAS_INVOKER_CWD", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    requested = {"absolute": str(destination), "relative": "linked-directory/consumer-export", "tilde": "~/linked-directory/consumer-export"}[form]
    result = CliRunner().invoke(start.main, ["endpoints", "export", "--with-secrets", "--format", output_format, "--output", requested])
    assert result.exit_code == 0, result.output
    assert marker not in result.output
    assert parent.is_symlink()
    assert marker in (real / "consumer-export").read_text()
    assert destination.stat().st_mode & 0o777 == 0o600
    assert f"to {real / 'consumer-export'}" in result.output


def test_export_directory_destination_stays_intact_and_cleans_temporary(tmp_path, monkeypatch):
    from click.testing import CliRunner

    start, marker = _private_endpoint_export_inputs(monkeypatch)
    destination = tmp_path / "output-directory"
    destination.mkdir()
    sentinel = destination / "keep"
    sentinel.write_text("unchanged\n")
    result = CliRunner().invoke(start.main, ["endpoints", "export", "--with-secrets", "--output", str(destination)])
    assert result.exit_code == 1
    assert "could not write" in result.output
    assert marker not in result.output
    assert list(destination.iterdir()) == [sentinel]
    assert sentinel.read_text() == "unchanged\n"
    assert not list(tmp_path.glob(".*.tmp"))


@pytest.mark.parametrize("symlink", [False, True])
def test_failed_export_replace_preserves_output_target_and_cleans_temporary(tmp_path, monkeypatch, symlink):
    from click.testing import CliRunner
    from utils import atomic_write

    start, marker = _private_endpoint_export_inputs(monkeypatch)
    destination = tmp_path / "consumer-export"
    target = tmp_path / "target"
    if symlink:
        target.write_text("unchanged\n")
        destination.symlink_to(target)
    else:
        destination.write_text("unchanged\n")
    def fail_replace(*args):
        raise OSError("synthetic replace failure")
    monkeypatch.setattr(atomic_write.os, "replace", fail_replace)
    result = CliRunner().invoke(start.main, ["endpoints", "export", "--with-secrets", "--output", str(destination)])
    assert result.exit_code == 1
    assert "synthetic replace failure" in result.output
    assert marker not in result.output
    assert destination.is_symlink() == symlink
    assert destination.read_text() == "unchanged\n"
    assert not list(tmp_path.glob(".*.tmp"))
