"""Backend plugin manifest (plugin.yml) validation — #402."""
import textwrap

import pytest

from plugin_manifest import (
    PluginManifest,
    PluginManifestError,
    load_manifest,
    prefixes_overlap,
    validate_env,
)

TABLEAU_YML = textwrap.dedent(
    """
    plugin_manifest_version: 1
    name: tableau
    route_prefix: /tableau
    health_path: /tableau/health
    docs_url: https://github.com/thekaveh/tableau
    auth: key-auth
    env:
      - name: TABLEAU_EXECUTION
        type: enum
        values: [fake, comfyui]
        default: comfyui
      - name: LITELLM_MASTER_KEY
        required: true
        secret: true
    """
)

# RAG-shaped fixture — the rag-showcase acceptance note asks for route/model
# visibility + health deps, not just env validation.
RAG_YML = textwrap.dedent(
    """
    plugin_manifest_version: 1
    name: rag
    route_prefix: /rag
    health_path: /rag/health
    docs_url: https://github.com/thekaveh/rag-showcase
    auth: inherit
    depends_on: [litellm, weaviate, lightrag, n8n]
    env:
      - name: RAG_ROLES_FILE
        required: true
      - name: RAG_MODELS_FILE
        required: true
      - name: RAG_FLAVORS_FILE
        required: true
      - name: LITELLM_MASTER_KEY
        secret: true
    """
)


def _write(tmp_path, body: str):
    pkg = tmp_path / "plug"
    pkg.mkdir()
    (pkg / "plugin.yml").write_text(body, encoding="utf-8")
    return pkg


def test_absent_manifest_returns_none(tmp_path):
    pkg = tmp_path / "plug"
    pkg.mkdir()
    assert load_manifest(pkg) is None


def test_tableau_manifest_parses(tmp_path):
    m = load_manifest(_write(tmp_path, TABLEAU_YML))
    assert isinstance(m, PluginManifest)
    assert m.name == "tableau"
    assert m.route_prefix == "/tableau"
    assert m.auth == "key-auth"
    assert m.prefix_head == "tableau"
    assert [e.name for e in m.env] == ["TABLEAU_EXECUTION", "LITELLM_MASTER_KEY"]


def test_timeout_fields_parse_with_explicit_values_and_omissions(tmp_path):
    body = textwrap.dedent(
        """
        plugin_manifest_version: 1
        name: timed
        route_prefix: /timed
        connect_timeout: 1
        read_timeout: 2147483646
        """
    )

    manifest = load_manifest(_write(tmp_path, body))

    assert manifest.connect_timeout == 1
    assert manifest.write_timeout is None
    assert manifest.read_timeout == 2147483646


@pytest.mark.parametrize("field", ["connect_timeout", "write_timeout", "read_timeout"])
@pytest.mark.parametrize(
    "value",
    ["0", "-1", "2147483647", "true", "1.0", "1.5", '"60000"', "null"],
)
def test_timeout_fields_reject_values_outside_kong_integer_contract(
    tmp_path, field, value
):
    body = (
        "plugin_manifest_version: 1\n"
        "name: timed\n"
        "route_prefix: /timed\n"
        f"{field}: {value}\n"
    )

    with pytest.raises(PluginManifestError):
        load_manifest(_write(tmp_path, body))


def test_rag_manifest_parses(tmp_path):
    m = load_manifest(_write(tmp_path, RAG_YML))
    assert m.name == "rag"
    assert m.depends_on == ["litellm", "weaviate", "lightrag", "n8n"]
    assert {e.name for e in m.env if e.required} == {
        "RAG_ROLES_FILE",
        "RAG_MODELS_FILE",
        "RAG_FLAVORS_FILE",
    }


def test_malformed_yaml_raises(tmp_path):
    with pytest.raises(PluginManifestError) as exc:
        load_manifest(_write(tmp_path, "name: [unclosed\n"))
    assert exc.value.plugin == "plug"


def test_non_utf8_manifest_is_a_plugin_scoped_error(tmp_path):
    plugin = _write(tmp_path, TABLEAU_YML)
    (plugin / "plugin.yml").write_bytes(b"\xff")

    with pytest.raises(PluginManifestError, match="could not parse YAML"):
        load_manifest(plugin)


def test_wrong_version_raises(tmp_path):
    with pytest.raises(PluginManifestError) as exc:
        load_manifest(_write(tmp_path, "plugin_manifest_version: 2\nname: x\nroute_prefix: /x\n"))
    assert "plugin_manifest_version" in exc.value.message


def test_required_flag_loads_and_must_be_a_boolean(tmp_path):
    """#2290: `required` is an optional top-level boolean."""
    body = "plugin_manifest_version: 1\nname: demo-plugin\nroute_prefix: /demo\nrequired: true\n"
    assert load_manifest(_write(tmp_path, body)).required is True
    with pytest.raises(PluginManifestError):
        other = tmp_path / "other"
        other.mkdir()
        load_manifest(_write(other, body.replace("true", '"yes"')))


def test_unknown_field_raises(tmp_path):
    body = "plugin_manifest_version: 1\nname: x\nroute_prefix: /x\nbogus: 1\n"
    with pytest.raises(PluginManifestError):
        load_manifest(_write(tmp_path, body))


@pytest.mark.parametrize(
    "duplicate",
    (
        "auth: key-auth\nauth: open\n",
        "route_prefix: /first\nroute_prefix: /second\n",
        "env:\n  - name: TOKEN\n    required: true\n    required: false\n",
    ),
)
def test_duplicate_plugin_policy_fields_are_rejected(tmp_path, duplicate):
    body = "plugin_manifest_version: 1\nname: strict\n"
    if "route_prefix:" not in duplicate:
        body += "route_prefix: /strict\n"
    body += duplicate

    with pytest.raises(PluginManifestError, match="duplicate key"):
        load_manifest(_write(tmp_path, body))


def test_plugin_manifest_allows_explicit_yaml_merge_override(tmp_path):
    body = (
        "plugin_manifest_version: 1\nname: strict\nroute_prefix: /strict\n"
        "<<: &defaults {auth: inherit}\nauth: key-auth\n"
    )

    assert load_manifest(_write(tmp_path, body)).auth == "key-auth"


def test_plugin_manifest_allows_merge_sequence_with_explicit_override(tmp_path):
    body = (
        "plugin_manifest_version: 1\nname: strict\nroute_prefix: /strict\n"
        "<<: [{auth: inherit}, {docs_url: https://example.test/docs}]\n"
        "auth: key-auth\n"
    )

    manifest = load_manifest(_write(tmp_path, body))

    assert manifest.auth == "key-auth"
    assert manifest.docs_url == "https://example.test/docs"


def test_plugin_manifest_rejects_duplicate_inside_merge_sequence(tmp_path):
    body = (
        "plugin_manifest_version: 1\nname: strict\nroute_prefix: /strict\n"
        "<<: [{auth: inherit, auth: open}]\n"
    )

    with pytest.raises(PluginManifestError, match="duplicate key"):
        load_manifest(_write(tmp_path, body))


def test_bad_auth_enum_raises(tmp_path):
    body = "plugin_manifest_version: 1\nname: x\nroute_prefix: /x\nauth: superuser\n"
    with pytest.raises(PluginManifestError) as exc:
        load_manifest(_write(tmp_path, body))
    assert "auth" in exc.value.message


def test_route_prefix_requires_leading_slash(tmp_path):
    body = "plugin_manifest_version: 1\nname: x\nroute_prefix: tableau\n"
    with pytest.raises(PluginManifestError):
        load_manifest(_write(tmp_path, body))


# ── review B1/B2 regressions: bare '/' and validator drift are auth bypasses ──

def test_bare_root_prefix_rejected(tmp_path):
    """route_prefix: '/' would match the whole backend and neuter auth (B1)."""
    with pytest.raises(PluginManifestError):
        load_manifest(_write(tmp_path, "plugin_manifest_version: 1\nname: x\nroute_prefix: /\n"))


def test_route_prefix_charset_rejected(tmp_path):
    """A prefix jsonschema would reject (space) must also be rejected here, else
    the container mounts a plugin the host-side auth derivation drops (B2)."""
    with pytest.raises(PluginManifestError):
        load_manifest(_write(tmp_path, 'plugin_manifest_version: 1\nname: x\nroute_prefix: "/a b"\n'))


def test_version_string_not_coerced(tmp_path):
    """Strict typing: plugin_manifest_version: "1" (string) must be rejected, not
    coerced — jsonschema rejects it too (B2 drift)."""
    with pytest.raises(PluginManifestError):
        load_manifest(_write(tmp_path, 'plugin_manifest_version: "1"\nname: x\nroute_prefix: /x\n'))


def test_bool_not_coerced(tmp_path):
    """Strict typing: required: "yes" (string) must be rejected, not coerced to
    True — jsonschema rejects it too (B2 drift)."""
    body = (
        "plugin_manifest_version: 1\nname: x\nroute_prefix: /x\n"
        'env:\n  - name: A\n    required: "yes"\n'
    )
    with pytest.raises(PluginManifestError):
        load_manifest(_write(tmp_path, body))


def test_prefixes_overlap_semantics():
    assert prefixes_overlap("/a", "/ab")          # raw-prefix containment
    assert prefixes_overlap("/heal", "/health")   # shorter shadows longer
    assert prefixes_overlap("/x", "/x")           # equal
    assert not prefixes_overlap("/tableau", "/rag")


def test_lightrag_and_framework_routes_are_reserved():
    from plugin_manifest import RESERVED_ROUTE_PREFIXES

    assert {"docs", "lightrag", "metrics", "openapi.json", "ready", "redoc"}.issubset(
        RESERVED_ROUTE_PREFIXES
    )


def test_env_summary_masks_secrets(tmp_path):
    m = load_manifest(_write(tmp_path, TABLEAU_YML))
    summary = m.env_summary({"TABLEAU_EXECUTION": "comfyui", "LITELLM_MASTER_KEY": "sk-super-secret"})
    by_name = {row["name"]: row for row in summary}
    assert by_name["TABLEAU_EXECUTION"]["value"] == "comfyui"
    assert by_name["LITELLM_MASTER_KEY"]["value"] == "***"
    # the raw secret must not appear anywhere in the summary
    assert "sk-super-secret" not in repr(summary)


def test_validate_env_flags_missing_required(tmp_path):
    m = load_manifest(_write(tmp_path, TABLEAU_YML))
    warnings = validate_env(m, {"TABLEAU_EXECUTION": "comfyui"})
    assert any("LITELLM_MASTER_KEY" in w and "required" in w for w in warnings)


def test_validate_env_flags_enum_mismatch(tmp_path):
    m = load_manifest(_write(tmp_path, TABLEAU_YML))
    warnings = validate_env(m, {"TABLEAU_EXECUTION": "banana", "LITELLM_MASTER_KEY": "k"})
    assert any("TABLEAU_EXECUTION" in w and "allowed values" in w for w in warnings)


def test_validate_env_never_echoes_secret_value(tmp_path):
    body = textwrap.dedent(
        """
        plugin_manifest_version: 1
        name: secretplug
        route_prefix: /secretplug
        env:
          - name: SECRET_INT
            type: int
            secret: true
        """
    )
    m = load_manifest(_write(tmp_path, body))
    warnings = validate_env(m, {"SECRET_INT": "not-a-number-leak"})
    assert warnings  # mismatch flagged
    assert "not-a-number-leak" not in " ".join(warnings)
    assert "***" in " ".join(warnings)


def test_dot_segments_never_reach_kong_from_the_backend_validator():
    """Same grammar as the host schema: Kong normalizes /x/../api to /api."""
    import json
    import re
    from pathlib import Path

    from plugin_manifest import _PATH_RE

    for prefix in ("/x/../api", "/y/..", "/./a", "/a/./b"):
        assert not _PATH_RE.fullmatch(prefix), prefix
    for prefix in ("/a", "/a.b/c..d", "/v1/x_y-z~"):
        assert _PATH_RE.fullmatch(prefix), prefix
    # The repo copy (absent in the backend image). parents[4] was services/,
    # so this check silently never ran.
    schema = next((parent / "bootstrapper/schemas/plugin.schema.json"
                   for parent in Path(__file__).resolve().parents
                   if (parent / "bootstrapper/schemas/plugin.schema.json").exists()), None)
    if schema is not None:
        properties = json.loads(schema.read_text())["properties"]
        pattern = properties["route_prefix"]["pattern"]
        assert pattern == f"^{_PATH_RE.pattern}$"
        assert properties["health_path"]["pattern"] == pattern  # same grammar for health_path
        assert re.compile(pattern).search("/x/../api") is None


def test_backend_loader_accepts_the_buffering_flags_the_schema_declares(tmp_path):
    """The backend model forbids unknown keys, so a plugin.yml using a
    schema field it lacks would be skipped (#1454)."""
    manifest = load_manifest(_write(
        tmp_path,
        "plugin_manifest_version: 1\nname: stream\nroute_prefix: /stream\n"
        "request_buffering: false\nresponse_buffering: false\n",
    ))
    assert manifest.request_buffering is False and manifest.response_buffering is False


@pytest.mark.parametrize("field", ["request_buffering", "response_buffering"])
def test_null_buffering_flags_are_rejected_like_the_schema(tmp_path, field):
    """The schema rejects null, so the bootstrapper dropped the plugin from
    Kong policy while the backend mounted it (2026-10-08 run, cycle 6)."""
    with pytest.raises(PluginManifestError):
        load_manifest(_write(
            tmp_path, f"plugin_manifest_version: 1\nname: stream\nroute_prefix: /stream\n{field}: null\n"))


@pytest.mark.parametrize("case", [
    ('default: "SYNTHETIC_PLUGIN_SECRET_037\n', "ScannerError"),
    ('default: [SYNTHETIC_PLUGIN_SECRET_037\n    description: invalid\n', "ParserError"),
    ('default: SYNTHETIC_PLUGIN_SECRET_037\n    default: SYNTHETIC_PLUGIN_SECRET_037\n', "ConstructorError"),
])
def test_yaml_diagnostics_hide_secret_source_and_traceback(tmp_path, case):
    import traceback

    tail, error_type = case
    body = (
        "plugin_manifest_version: 1\nname: secretplug\nroute_prefix: /secretplug\n"
        "env:\n  - name: PLUGIN_SECRET\n    secret: true\n    " + tail
    )
    plugin = _write(tmp_path, body)
    with pytest.raises(PluginManifestError) as caught:
        load_manifest(plugin)
    error = caught.value
    assert error.plugin == "plug"
    assert "could not parse YAML" in error.message
    assert "SYNTHETIC_PLUGIN_SECRET_037" not in str(error)
    assert "SYNTHETIC_PLUGIN_SECRET_037" not in "".join(traceback.format_exception(error))
    assert error_type in error.message
    assert str(plugin / "plugin.yml") in error.message
    assert "line " in error.message and "column " in error.message


def test_valid_secret_default_stays_accepted_and_masked(tmp_path):
    manifest = load_manifest(_write(tmp_path, (
        "plugin_manifest_version: 1\nname: secretplug\nroute_prefix: /secretplug\n"
        "env:\n  - name: PLUGIN_SECRET\n    secret: true\n"
        '    default: "SYNTHETIC_PLUGIN_SECRET_037"\n'
    )))
    assert manifest.env[0].default == "SYNTHETIC_PLUGIN_SECRET_037"
    summary = manifest.env_summary({"PLUGIN_SECRET": "SYNTHETIC_PLUGIN_SECRET_037"})
    assert summary[0]["value"] == "***"
    assert "SYNTHETIC_PLUGIN_SECRET_037" not in repr(summary)


@pytest.mark.parametrize("default_yaml", [
    "[SYNTHETIC_PLUGIN_SECRET_037]",
    "{value: SYNTHETIC_PLUGIN_SECRET_037}",
])
def test_schema_diagnostic_traceback_hides_secret_default(tmp_path, default_yaml):
    import traceback

    body = (
        "plugin_manifest_version: 1\nname: secretplug\nroute_prefix: /secretplug\n"
        "env:\n  - name: PLUGIN_SECRET\n    secret: true\n"
        f"    default: {default_yaml}\n"
    )
    with pytest.raises(PluginManifestError) as caught:
        load_manifest(_write(tmp_path, body))
    assert "env.0.default" in caught.value.message
    assert "Input should be a valid string" in caught.value.message
    assert "SYNTHETIC_PLUGIN_SECRET_037" not in str(caught.value)
    assert "SYNTHETIC_PLUGIN_SECRET_037" not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("surface", ["inventory", "logs"])
def test_malformed_secret_default_is_not_in_plugin_diagnostics(tmp_path, monkeypatch, caplog, surface):
    import asyncio
    import logging
    import sys
    from tests.test_plugin_seam import _plugin_pkg
    import json
    from starlette.testclient import TestClient
    from tests.test_fal_media_provider import _fresh_main

    plugins = tmp_path / "plugins"
    plugins.mkdir()
    _plugin_pkg(plugins, "isolation_good_plugin", "/good/ping",
                "plugin_manifest_version: 1\nname: good\nroute_prefix: /good\n")
    broken = _plugin_pkg(plugins, "isolation_broken_plugin", "/broken", (
        "plugin_manifest_version: 1\nname: broken\nroute_prefix: /broken\n"
        "env:\n  - name: PLUGIN_SECRET\n    secret: true\n"
        '    default: "SYNTHETIC_PLUGIN_SECRET_037\n'
    ))
    (broken / "__init__.py").write_text("raise AssertionError('malformed plugin imported')\n")
    monkeypatch.setenv("BACKEND_PLUGINS_DIR", str(plugins))
    monkeypatch.setenv("BACKEND_PLUGINS_SITE_DIR", str(tmp_path / "site"))
    monkeypatch.setenv("BACKEND_IDENTITY_AUTH", "disabled")
    monkeypatch.setenv("BACKEND_STATE_STORE_MODE", "memory")
    monkeypatch.setenv("MEDIA_BUDGET_STORE", "memory")
    monkeypatch.setenv("ATLAS_OTEL_ENABLED", "false")
    caplog.set_level(logging.ERROR, logger="uvicorn.error")
    main = _fresh_main(monkeypatch, fal_source="disabled")
    client = TestClient(main.app, raise_server_exceptions=False)
    try:
        response = client.get("/plugins")
        assert response.status_code == 200
        inventory = response.json()["plugins"]
        assert [(row["name"], row["status"]) for row in inventory] == [
            ("isolation_broken_plugin", "error"), ("good", "loaded")
        ]
        assert client.get("/good/ping").json() == {"ok": True}
        assert "isolation_broken_plugin" not in sys.modules
        shown = json.dumps(inventory) if surface == "inventory" else caplog.text
        assert "could not parse YAML" in shown
        assert "SYNTHETIC_PLUGIN_SECRET_037" not in shown
    finally:
        client.close()
        asyncio.run(main.n8n_client.aclose())
        sys.modules.pop("isolation_good_plugin", None)


@pytest.mark.parametrize("raw", ["0", "-5", "300s"])
def test_invalid_plugin_pip_timeout_warns_and_uses_default(monkeypatch, caplog, raw):
    import logging

    from plugin_seam import _pip_install_timeout_from_env

    monkeypatch.setenv("BACKEND_PLUGINS_PIP_TIMEOUT_SECONDS", raw)
    caplog.set_level(logging.WARNING, logger="uvicorn.error")
    assert _pip_install_timeout_from_env() == 300
    assert "BACKEND_PLUGINS_PIP_TIMEOUT_SECONDS" in caplog.text
    assert repr(raw) in caplog.text


def test_positive_plugin_pip_timeout_is_used(monkeypatch, caplog):
    from plugin_seam import _pip_install_timeout_from_env

    monkeypatch.setenv("BACKEND_PLUGINS_PIP_TIMEOUT_SECONDS", "45")
    assert _pip_install_timeout_from_env() == 45
    assert "BACKEND_PLUGINS_PIP_TIMEOUT_SECONDS" not in caplog.text
