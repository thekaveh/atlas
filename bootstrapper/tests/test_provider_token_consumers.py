"""Provider credentials reach only trusted server-side consumers."""

from __future__ import annotations

import json
import os
import re
import socketserver
import shutil
import stat
import subprocess
import sys
import threading
from string import Template
from pathlib import Path

import pytest
import yaml

from core.config_parser import ConfigParser
from services.service_config import ServiceConfig


ROOT = Path(__file__).resolve().parents[2]


def _yaml(relative: str) -> dict:
    return yaml.safe_load((ROOT / relative).read_text(encoding="utf-8"))


def _service_config(env_path: Path) -> ServiceConfig:
    parser = ConfigParser(str(ROOT))
    parser.env_file_path = env_path
    config = ServiceConfig(config_parser=parser)
    config.localhost_host = "localhost"
    return config


def test_server_consumers_receive_both_provider_tokens_but_lightrag_does_not():
    expected = {
        "DOCLING_API_TOKEN": "${DOCLING_API_TOKEN}",
        "PARAKEET_API_TOKEN": "${PARAKEET_API_TOKEN}",
    }
    for relative, services in (
        ("services/backend/compose.yml", ("backend",)),
        ("services/n8n/compose.yml", ("n8n", "n8n-worker")),
        ("services/jupyterhub/compose.yml", ("jupyterhub",)),
    ):
        compose = _yaml(relative)
        for service in services:
            environment = compose["services"][service]["environment"]
            for name, value in expected.items():
                assert environment[name] == value, f"{relative}:{service}:{name}"

    lightrag = _yaml("services/lightrag/compose.yml")["services"]["lightrag"]
    assert "DOCLING_API_TOKEN" not in lightrag["environment"]
    assert "PARAKEET_API_TOKEN" not in lightrag["environment"]


def test_manifests_declare_server_side_token_adaptation():
    for relative, service in (
        ("services/backend/service.yml", "backend"),
        ("services/n8n/service.yml", "n8n"),
        ("services/jupyterhub/service.yml", "jupyterhub"),
    ):
        manifest = _yaml(relative)
        adaptation = manifest["runtime_adaptive"][service]["environment_adaptation"]
        assert adaptation["DOCLING_API_TOKEN"] == "${DOCLING_API_TOKEN}"
        assert adaptation["PARAKEET_API_TOKEN"] == "${PARAKEET_API_TOKEN}"


@pytest.mark.parametrize(
    "source,expected",
    [
        ("parakeet-container-gpu", "parakeet-test-token"),
        ("parakeet-localhost", "parakeet-test-token"),
        ("speaches-container-cpu", "speaches-test-key"),
        ("speaches-container-gpu", "speaches-test-key"),
        ("whisper-cpp-localhost", "sk-unused"),
        ("disabled", ""),
    ],
)
def test_stt_consumer_key_is_source_aware(env_with_overrides, source, expected):
    config = _service_config(
        env_with_overrides(
            {
                "STT_PROVIDER_SOURCE": source,
                "PARAKEET_API_TOKEN": "parakeet-test-token",
                "SPEACHES_API_KEY": "speaches-test-key",
            }
        )
    )

    generated = config.generate_service_environment()

    assert generated["OPEN_WEB_UI_STT_API_KEY"] == expected
    assert generated["STT_INTERNAL_API_KEY"] == expected


@pytest.mark.parametrize(
    "source,expected",
    [
        ("speaches-container-cpu", "speaches-test-key"),
        ("speaches-container-gpu", "speaches-test-key"),
        ("chatterbox-container-gpu", "sk-unused"),
        ("disabled", ""),
    ],
)
def test_tts_consumer_key_is_source_aware(env_with_overrides, source, expected):
    """Speaches requires API_KEY since #1458, so TTS clients send it."""
    config = _service_config(
        env_with_overrides(
            {"TTS_PROVIDER_SOURCE": source, "SPEACHES_API_KEY": "speaches-test-key"}
        )
    )

    generated = config.generate_service_environment()

    assert generated["OPEN_WEB_UI_TTS_API_KEY"] == expected
    assert generated["TTS_INTERNAL_API_KEY"] == expected


def test_speaches_requires_its_key_and_every_client_sends_it(tmp_path):
    """Without API_KEY, Speaches serves model download and load to any web
    page (#1458). Its clients read the source-aware keys above."""
    speaches = yaml.safe_load((ROOT / "services/speaches/compose.yml").read_text())
    assert speaches["services"]["speaches"]["environment"]["API_KEY"] == "${SPEACHES_API_KEY}"
    webui = yaml.safe_load((ROOT / "services/open-webui/compose.yml").read_text())
    audio = webui["services"]["open-web-ui"]["environment"]
    assert audio["AUDIO_TTS_OPENAI_API_KEY"] == "${OPEN_WEB_UI_TTS_API_KEY:-}"
    assert audio["AUDIO_STT_OPENAI_API_KEY"] == "${OPEN_WEB_UI_STT_API_KEY:-}"
    adaptation = _yaml("services/hermes/service.yml")["runtime_adaptive"]["hermes-init"][
        "environment_adaptation"]
    assert adaptation["TTS_INTERNAL_API_KEY"] == "${TTS_INTERNAL_API_KEY}"

    from utils.key_generator import KeyGenerator
    (tmp_path / ".env").write_text("SPEACHES_API_KEY=\n")
    generator = KeyGenerator(str(tmp_path))
    assert generator.generate_and_update_speaches_api_key()
    key = generator.get_current_env_value("SPEACHES_API_KEY")
    assert len(key) >= 32
    assert generator.generate_and_update_speaches_api_key()
    assert generator.get_current_env_value("SPEACHES_API_KEY") == key


@pytest.mark.parametrize("api_key", ["parakeet-test-token", "sk-unused"])
def test_hermes_template_renders_server_side_stt_key(api_key):
    template = ROOT / "services" / "hermes" / "init" / "templates" / "config.yaml.tmpl"
    environment = os.environ.copy()
    environment.update(
        {
            "HERMES_DEFAULT_MODEL": "test-model",
            "HERMES_CONTEXT_LENGTH": "65536",
            "HERMES_LITELLM_API_KEY": "scoped-test",
            "HERMES_LITELLM_API_KEY_YAML": json.dumps("scoped-test"),
            "TTS_INTERNAL_URL": "http://tts",
            "TTS_INTERNAL_MODEL": "tts-1-hd",
            "TTS_INTERNAL_VOICE": "alloy",
            "STT_INTERNAL_URL": "http://stt",
            "STT_INTERNAL_API_KEY": api_key,
            "STT_INTERNAL_API_KEY_YAML": json.dumps(api_key),
            "SEARXNG_INTERNAL_URL": "http://search",
            "LIGHTRAG_INTERNAL_URL": "http://lightrag",
            "LIGHTRAG_API_KEY": "lightrag-test",
            "LITELLM_MODELS_LIST": "[]",
        }
    )
    rendered = Template(template.read_text(encoding="utf-8")).substitute(environment)

    config = yaml.safe_load(rendered)
    # Hermes v2026.6.19 reads only the nested openai blocks; flat keys were
    # ignored and audio went to api.openai.com.
    assert config["stt"]["openai"] == {
        "base_url": "http://stt/v1", "api_key": api_key, "model": "whisper-1",
    }
    assert config["tts"]["openai"]["base_url"] == "http://tts/v1"
    assert "base_url" not in config["stt"] and "base_url" not in config["tts"]
    init = (ROOT / "services/hermes/init/scripts/init-hermes.sh").read_text(encoding="utf-8")
    assert 'STT_INTERNAL_API_KEY="${STT_INTERNAL_API_KEY:-not-required}"' in init
    compose = yaml.safe_load((ROOT / "services/hermes/compose.yml").read_text(encoding="utf-8"))
    assert compose["services"]["hermes"]["environment"]["VOICE_TOOLS_OPENAI_KEY"] == (
        "${TTS_INTERNAL_API_KEY:-not-required}"
    )
    # Hermes reads web.search_backend + the SEARXNG_URL env var (no `search:`),
    # has no config-declared HTTP tools, and indexes only <dir>/SKILL.md.
    assert config["web"] == {"search_backend": "searxng"} and "search" not in config
    assert "tools" not in config
    assert compose["services"]["hermes"]["environment"]["SEARXNG_URL"] == "${SEARXNG_INTERNAL_URL:-}"
    assert '"${SKILLS_DIR}/creative/atlas-comfyui-host/SKILL.md"' in init


def test_hermes_default_model_fallback_skips_non_chat_routes():
    # The name filter ('embed') let bge-m3 become Hermes's default model and
    # 500 every request; the fallback must drop LiteLLM non-chat modes too.
    import re
    import subprocess

    script = (ROOT / "services/hermes/init/scripts/init-hermes.sh").read_text(encoding="utf-8")
    assert 'litellm_get "/model/info"' in script  # the key goes on curl's stdin (--header @-)
    assert 'select((.model_info.mode // "chat") != "chat")' in script
    program = re.search(r"awk '(BEGIN \{ n = split\(ENVIRON\[\"NON_CHAT_IDS\"\].*?)'", script).group(1)
    kept = subprocess.run(
        ["awk", program], input="ollama/bge-m3\nollama/llama3.2:3b\n",
        env={**os.environ, "NON_CHAT_IDS": "ollama/bge-m3\nfal-image"},
        capture_output=True, text=True, check=True,
    ).stdout.split()
    assert kept == ["ollama/llama3.2:3b"]


@pytest.mark.parametrize(
    "published,expected",
    [
        (["ollama/qwen3x8:latest"], "ollama/qwen3x8:latest"),
        (["ollama/custom:latest", "ollama/qwen3.8:latest"], "ollama/qwen3.8:latest"),
        (["ollama/first:latest", "ollama/second:latest"], "ollama/first:latest"),
    ],
    ids=["regex-near-match", "exact-priority", "first-chat-fallback"],
)
def test_hermes_default_model_selects_a_published_id(published, expected):
    if not shutil.which("bash") or not shutil.which("jq"):
        pytest.skip("Hermes initializer selection requires bash and jq")
    script = (ROOT / "services/hermes/init/scripts/init-hermes.sh").read_text(encoding="utf-8")
    start = 'if [[ -z "${HERMES_DEFAULT_MODEL}" ]]; then'
    selection = start + script.split(start, 1)[1].split('export TTS_INTERNAL_URL=', 1)[0]
    # Execute the real selection block. Catalog metadata is all-chat; no HTTP
    # request, template write, model pull or mounted workspace is involved.
    harness = (
        'set -euo pipefail\n'
        'log() { :; }\n'
        'litellm_get() { test "$1" = /model/info; printf \'{"data":[]}\'; }\n'
        + selection + '\nprintf "%s" "$HERMES_DEFAULT_MODEL"\n'
    )
    result = subprocess.run(
        ["bash", "-c", harness],
        env={**os.environ, "HERMES_DEFAULT_MODEL": "", "available_ids": "\n".join(published)},
        capture_output=True, text=True, timeout=5, check=True,
    )

    assert result.stderr == ""
    assert result.stdout == expected


def test_hermes_tts_uses_the_engine_voice_open_webui_uses():
    # Speaches' Kokoro has no OpenAI "alloy" voice; hermes-init receives the
    # same per-engine model/voice the bootstrapper computes for Open WebUI.
    template = (ROOT / "services/hermes/init/templates/config.yaml.tmpl").read_text(encoding="utf-8")
    assert "model: ${TTS_INTERNAL_MODEL}" in template
    assert "voice: ${TTS_INTERNAL_VOICE}" in template
    compose = yaml.safe_load((ROOT / "services/hermes/compose.yml").read_text(encoding="utf-8"))
    env = compose["services"]["hermes-init"]["environment"]
    assert env["TTS_INTERNAL_VOICE"] == "${OPEN_WEB_UI_TTS_VOICE:-alloy}"
    assert env["TTS_INTERNAL_MODEL"] == "${OPEN_WEB_UI_TTS_MODEL:-tts-1-hd}"


# Records each LiteLLM request, serves the catalog and fails the named paths.
_FAKE_LITELLM_CURL = (
    "import json, os, sys\n"
    "args = sys.argv[1:]\n"
    "record = {'argv': args, 'stdin': sys.stdin.read(), 'raw_key': os.environ['LITELLM_MASTER_KEY']}\n"
    "if '--data-binary' in args:\n"
    "    with open(args[args.index('--data-binary') + 1][1:]) as source:\n"
    "        record['body'] = json.load(source)\n"
    "with open(os.environ['INIT_RECEIPT'], 'a') as output:\n"
    "    output.write(json.dumps(record) + '\\n')\n"
    "if 'body' in record:\n"
    "    path = args[-1].split(':4000', 1)[1]\n"
    "    sys.exit(22 if path in os.environ.get('FAKE_FAIL_PATHS', '').split(',') else 0)\n"
    "print(os.environ['INIT_CATALOG'])\n"
)


def _hermes_init_tools(tmp_path, serializer_status):
    tools = {name: shutil.which(name) for name in ("bash", "jq", "envsubst")}
    if not all(tools.values()):
        pytest.skip("Full Hermes init requires bash, jq and envsubst")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for name in ("bash", "envsubst"):
        (fake_bin / name).symlink_to(tools[name])
    programs = {
        "curl": _FAKE_LITELLM_CURL,
        "jq": (
            "import os, sys\n"
            f"if sys.argv[1:2] == ['-cn'] and {serializer_status}: sys.exit({serializer_status})\n"
            f"os.execv({tools['jq']!r}, [{tools['jq']!r}, *sys.argv[1:]])\n"
        ),
        "chown": (
            "import json, os, sys\n"
            "with open(os.environ['OWNERSHIP_RECEIPT'], 'w') as output:\n"
            "    json.dump(sys.argv[1:], output)\n"
        ),
    }
    for name, program in programs.items():
        executable = fake_bin / name
        executable.write_text(f"#!{sys.executable}\n" + program, encoding="utf-8")
        executable.chmod(0o755)
    return fake_bin


def _run_hermes_init_fixture(tmp_path, overrides, serializer_status=0):
    fake_bin = _hermes_init_tools(tmp_path, serializer_status)
    data = tmp_path / "data"
    (data / "memories").mkdir(parents=True)
    (data / "memories" / "MEMORY.md").write_text("owned memory\n", encoding="utf-8")
    (data / "config.yaml").write_text("previous config\n", encoding="utf-8")
    source = (ROOT / "services/hermes/init/scripts/init-hermes.sh").read_text(encoding="utf-8")
    template_dir = ROOT / "services/hermes/init/templates"
    assert source.count("DATA_DIR=/opt/data") == source.count("TEMPLATE_DIR=/templates") == 1
    source = source.replace("DATA_DIR=/opt/data", f'DATA_DIR="{data}"')
    source = source.replace("TEMPLATE_DIR=/templates", f'TEMPLATE_DIR="{template_dir}"')
    script = tmp_path / "init-hermes.sh"
    script.write_text(source, encoding="utf-8")
    env = {
        "PATH": f"{fake_bin}:{os.defpath}",
        "HERMES_DEFAULT_MODEL": "ollama/qwen3.8:latest",
        "LITELLM_MASTER_KEY": "synthetic-master-key",
        "HERMES_LITELLM_API_KEY": "synthetic-scoped-key",
        "STT_INTERNAL_URL": "http://synthetic-stt",
        "STT_INTERNAL_API_KEY": "synthetic-stt-key",
        "TTS_INTERNAL_URL": "http://synthetic-tts",
        "SEARXNG_INTERNAL_URL": "http://synthetic-search",
        "INIT_RECEIPT": str(tmp_path / "requests.jsonl"),
        "OWNERSHIP_RECEIPT": str(tmp_path / "ownership.json"),
        "INIT_CATALOG": json.dumps({"data": [{"id": name} for name in (
            "ollama/qwen3.8:latest", "qwen3.8:latest", "hermes-agent",
            "openrouter/openai/gpt-5", "gpt-5",
        )]}),
    }
    env.update({key: value for key, value in overrides.items() if value is not None})
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
    result = subprocess.run(
        ["/bin/sh", "-c", 'umask 027\nexec /bin/sh "$1"', "hermes-fixture", str(script)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15,
    )
    receipt = tmp_path / "requests.jsonl"
    requests = [json.loads(line) for line in receipt.read_text().splitlines()] if receipt.exists() else []
    return result, data, requests


# Hermes strips `ollama/` before it calls LiteLLM, so the key needs the bare name too (#2190).
_FULL_SCOPE = ["gpt-5", "ollama/qwen3.8:latest", "openrouter/openai/gpt-5", "qwen3.8:latest"]


def _litellm_path(record):
    return record["argv"][-1].split(":4000", 1)[1]


@pytest.mark.parametrize("field", ["HERMES_LITELLM_API_KEY", "STT_INTERNAL_API_KEY"])
@pytest.mark.parametrize("value", [
    "synthetic-key", "true", "12345678901234567890", "synthetic #suffix",
    "synthetic: suffix", 'synthetic"quote', r"synthetic\backslash",
    "synthetic$HOME", "synthetic'quote", "synthetic-雪",
])
def test_hermes_full_init_preserves_literal_yaml_credentials(tmp_path, field, value):
    result, data, requests = _run_hermes_init_fixture(tmp_path, {field: value})
    assert result.returncode == 0, result.stderr
    config = yaml.safe_load((data / "config.yaml").read_text(encoding="utf-8"))
    expected_scoped = value if field == "HERMES_LITELLM_API_KEY" else "synthetic-scoped-key"
    expected_stt = value if field == "STT_INTERNAL_API_KEY" else "synthetic-stt-key"
    assert config["model"]["api_key"] == expected_scoped
    assert config["stt"]["openai"]["api_key"] == expected_stt
    assert all(isinstance(key, str) for key in (config["model"]["api_key"], config["stt"]["openai"]["api_key"]))
    assert requests[0] == {
        "argv": ["-fsS", "--max-time", "15", "--header", "@-", "http://litellm:4000/v1/models"],
        "stdin": "Authorization: Bearer synthetic-master-key\n", "raw_key": "synthetic-master-key",
    }
    assert [_litellm_path(r) for r in requests] == ["/v1/models", "/key/update"]
    assert requests[1]["stdin"] == "Authorization: Bearer synthetic-master-key\n"
    assert requests[1]["body"] == {"key": expected_scoped, "models": _FULL_SCOPE}
    assert value not in result.stdout.replace(str(tmp_path), "<fixture>") + result.stderr


@pytest.mark.parametrize("stt_key", [None, ""])
def test_hermes_full_init_keeps_blank_stt_key_default(tmp_path, stt_key):
    result, data, _requests = _run_hermes_init_fixture(tmp_path, {"STT_INTERNAL_API_KEY": stt_key})
    assert result.returncode == 0, result.stderr
    config = yaml.safe_load((data / "config.yaml").read_text(encoding="utf-8"))
    assert config["stt"]["openai"]["api_key"] == "not-required"
    assert config["model"]["api_key"] == "synthetic-scoped-key"


@pytest.mark.parametrize("field", ["LITELLM_MASTER_KEY", "HERMES_LITELLM_API_KEY"])
def test_hermes_full_init_refuses_to_start_without_both_keys(tmp_path, field):
    result, data, requests = _run_hermes_init_fixture(tmp_path, {field: ""})
    assert result.returncode == 1
    assert "HERMES_LITELLM_API_KEY or LITELLM_MASTER_KEY is empty" in result.stdout
    assert requests == []
    assert (data / "config.yaml").read_text() == "previous config\n"


def _assert_hermes_init_artifacts(tmp_path, data):
    assert (data / "memories" / "MEMORY.md").read_text() == "owned memory\n"
    assert stat.S_IMODE((data / "config.yaml").stat().st_mode) == 0o640
    assert not (data / "config.yaml.tmp").exists()
    assert json.loads((tmp_path / "ownership.json").read_text()) == ["-R", "10000:10000", str(data)]


def test_hermes_full_init_preserves_models_blocks_output_and_ownership(tmp_path):
    result, data, requests = _run_hermes_init_fixture(tmp_path, {
        "HERMES_DEFAULT_MODEL": "", "STT_INTERNAL_URL": "", "TTS_INTERNAL_URL": "",
        "SEARXNG_INTERNAL_URL": "", "STT_INTERNAL_API_KEY": "true",
    })
    assert result.returncode == 0, result.stderr
    config = yaml.safe_load((data / "config.yaml").read_text(encoding="utf-8"))
    assert config["model"]["default"] == "ollama/qwen3.8:latest"
    assert config["providers"]["litellm"]["models"] == ["ollama/qwen3.8:latest", "openrouter/openai/gpt-5", "gpt-5"]
    assert not {"tts", "stt", "web"}.intersection(config)
    _assert_hermes_init_artifacts(tmp_path, data)
    assert result.stdout.endswith("[hermes-init] done\n") and result.stderr == ""
    assert [_litellm_path(r) for r in requests] == ["/v1/models", "/key/update"]
    assert requests[1]["body"] == {"key": "synthetic-scoped-key", "models": _FULL_SCOPE}


def test_hermes_full_init_serializer_failure_preserves_published_config(tmp_path):
    result, data, requests = _run_hermes_init_fixture(tmp_path, {}, serializer_status=43)
    assert result.returncode == 43
    assert (data / "config.yaml").read_text() == "previous config\n"
    assert not (data / "config.yaml.tmp").exists()
    assert (data / "memories" / "MEMORY.md").read_text() == "owned memory\n"
    assert not (tmp_path / "ownership.json").exists()
    assert "wrote " not in result.stdout and not result.stdout.endswith("[hermes-init] done\n")
    assert len(requests) == 1


def test_hermes_full_init_generates_the_scoped_key_when_the_update_is_refused(tmp_path):
    result, _data, requests = _run_hermes_init_fixture(tmp_path, {"FAKE_FAIL_PATHS": "/key/update"})
    assert result.returncode == 0, result.stderr
    assert [_litellm_path(r) for r in requests] == ["/v1/models", "/key/update", "/key/delete", "/key/generate"]
    assert requests[2]["body"] == {"key_aliases": ["atlas-hermes"]}
    assert requests[3]["body"] == {"key": "synthetic-scoped-key", "key_alias": "atlas-hermes",
                                   "models": _FULL_SCOPE}


def test_hermes_key_covers_both_names_of_the_default_without_a_catalog(tmp_path):
    result, _data, requests = _run_hermes_init_fixture(tmp_path, {"INIT_CATALOG": ""})
    assert result.returncode == 0, result.stderr
    assert requests[1]["body"]["models"] == ["ollama/qwen3.8:latest", "qwen3.8:latest"]


def test_hermes_full_init_stops_rather_than_falling_back_to_the_master_key(tmp_path):
    result, data, requests = _run_hermes_init_fixture(
        tmp_path, {"FAKE_FAIL_PATHS": "/key/update,/key/generate"})
    assert result.returncode == 1
    assert "could not register" in result.stdout
    assert (data / "config.yaml").read_text() == "previous config\n"
    assert [_litellm_path(r) for r in requests] == ["/v1/models", "/key/update", "/key/delete", "/key/generate"]
    assert "synthetic-master-key" not in json.dumps([r.get("body") for r in requests])


class _HermesAuthorizationRecorder(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        headers = []
        for _ in range(64):
            line = self.rfile.readline(8193)
            if not line or line in (b"\r\n", b"\n"):
                break
            if line.lower().startswith(b"authorization:"):
                value = line.rstrip(b"\r\n").split(b":", 1)[1]
                headers.append(value[1:] if value.startswith(b" ") else value)
        self.server.observed.append(headers)
        status = self.server.status if headers == [self.server.expected] else 401
        body = b'{"data":[]}'
        self.wfile.write(
            f"HTTP/1.1 {status} Owned\r\nContent-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n".encode() + body
        )


@pytest.fixture
def hermes_owned_http():
    server = socketserver.TCPServer(("127.0.0.1", 0), _HermesAuthorizationRecorder)
    server.observed = []
    server.status = 200
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()
        assert not thread.is_alive()
        assert server.socket.fileno() == -1


def _hermes_http_program(route, endpoint):
    if route == "init":
        source = (ROOT / "services/hermes/init/scripts/init-hermes.sh").read_text()
        function = re.search(r"^litellm_get\(\) \{\n.*?^\}", source, re.M | re.S).group()
        return ["/bin/bash", "-c", (
            'set -euo pipefail\nlitellm_url="$LITELLM_BASE_URL"\n'
            + function + '\nlitellm_get "/v1/models"\n'
        )]
    health = _yaml("services/hermes/compose.yml")["services"]["hermes"]["healthcheck"]["test"]
    assert health[0] == "CMD-SHELL" and health[1].count("http://127.0.0.1:8642") == 1
    return ["/bin/sh", "-c", health[1].replace("$$", "$").replace("http://127.0.0.1:8642", endpoint)]


def _run_hermes_http(tmp_path, server, route, value):
    curl = shutil.which("curl")
    if not curl:
        pytest.skip("Hermes HTTP wire controls require native curl")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    receipt = tmp_path / "curl-argv.json"
    wrapper = fake_bin / "curl"
    wrapper.write_text(
        f"#!{sys.executable}\nimport json, os, sys\n"
        "with open(os.environ['CURL_ARGV_RECEIPT'], 'w') as output:\n"
        "    json.dump(sys.argv[1:], output)\n"
        f"os.execv({curl!r}, [{curl!r}, *sys.argv[1:]])\n"
    )
    wrapper.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    endpoint = f"http://127.0.0.1:{server.server_address[1]}"
    server.expected = b"Bearer " + value.encode()
    env = {
        "PATH": f"{fake_bin}:{os.defpath}", "HOME": str(home), "CURL_HOME": str(home),
        "NO_PROXY": "*", "no_proxy": "*", "LITELLM_MASTER_KEY": value,
        "API_SERVER_KEY": value, "LITELLM_BASE_URL": endpoint,
        "CURL_ARGV_RECEIPT": str(receipt),
    }
    result = subprocess.run(
        _hermes_http_program(route, endpoint), cwd=tmp_path, env=env,
        capture_output=True, timeout=5,
    )
    argv = json.loads(receipt.read_text())
    assert argv[-1] == endpoint + "/v1/models"
    assert not any(value and value in argument for argument in argv)
    return result


@pytest.mark.parametrize("route", ["init", "healthcheck"])
@pytest.mark.parametrize("value", [
    "synthetic-ordinary-key", "synthetic#hash-key", "synthetic$dollar-key",
    "synthetic space key", "synthetic'quote-key", 'synthetic"quote-key',
    r"synthetic\backslash-key", r"synthetic\\backslash-key", r"synthetic\tliteral-key",
    " leading-key", "trailing-key ", "",
])
def test_hermes_actual_curl_preserves_authorization(tmp_path, hermes_owned_http, route, value):
    from utils.atomic_write import decode_env_assignment, render_env_assignment

    key = "LITELLM_MASTER_KEY" if route == "init" else "HERMES_API_KEY"
    assert decode_env_assignment(key + "=" + render_env_assignment(key, value), origin="owned-private.env") == (key, value)
    result = _run_hermes_http(tmp_path, hermes_owned_http, route, value)
    assert hermes_owned_http.observed == [[b"Bearer " + value.encode()]]
    assert result.returncode == 0, result.stderr
    assert result.stderr == b""
    assert result.stdout == (b'{"data":[]}' if route == "init" else b"")


@pytest.mark.parametrize("route", ["init", "healthcheck"])
@pytest.mark.parametrize("status", [401, 503])
def test_hermes_actual_curl_preserves_http_failure(tmp_path, hermes_owned_http, route, status):
    hermes_owned_http.status = status
    result = _run_hermes_http(tmp_path, hermes_owned_http, route, 'synthetic-failure-key')
    assert hermes_owned_http.observed == [[hermes_owned_http.expected]]
    assert result.returncode == 22
    assert str(status).encode() in result.stderr
    assert result.stdout == b""


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("provider,key_var", [
    ("OPENAI", "OPENAI_API_KEY"), ("ANTHROPIC", "ANTHROPIC_API_KEY"), ("OPENROUTER", "OPENROUTER_API_KEY"),
])
def test_cloud_keys_reach_hermes_and_graph_builder_only_when_enabled(
    env_with_overrides, provider, key_var, enabled
):
    """Disabling a provider used to remove only its LiteLLM routes (#1886)."""
    config = _service_config(env_with_overrides({
        f"CLOUD_{provider}_SOURCE": "enabled" if enabled else "disabled",
        key_var: "sk-test-provider-key",
    }))

    generated = config.generate_service_environment()

    expected = "sk-test-provider-key" if enabled else ""
    assert generated[f"HERMES_{key_var}"] == expected
    if key_var == "OPENAI_API_KEY":
        assert generated["LLM_GRAPH_BUILDER_OPENAI_API_KEY"] == expected


def test_hermes_and_graph_builder_read_only_the_gated_cloud_keys():
    hermes = yaml.safe_load((ROOT / "services/hermes/compose.yml").read_text())
    hermes_env = hermes["services"]["hermes"]["environment"]
    for key_var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY"):
        assert hermes_env[key_var] == f"${{HERMES_{key_var}:-}}"
    builder = yaml.safe_load((ROOT / "services/llm-graph-builder/compose.yml").read_text())
    builder_env = next(iter(builder["services"].values()))["environment"]
    assert builder_env["OPENAI_API_KEY"] == "${LLM_GRAPH_BUILDER_OPENAI_API_KEY:-}"


# ── #1885: Weaviate holds an embedding-only LiteLLM key, not the master key ──

_WEAVIATE_INIT = ROOT / "services/weaviate/init/scripts/init-weaviate.sh"
# A fake busybox nc: record argv and the request it receives on stdin, then
# answer with the status line named by $FAKE_NC_STATUS (one per call).
_FAKE_NC = r"""#!/bin/sh
# Answer as soon as the request is complete, before stdin closes: the init
# script keeps stdin open until it sees the status line, as LiteLLM needs.
n=$(cat "$NC_DIR/count" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$NC_DIR/count"
printf '%s\n' "$*" > "$NC_DIR/argv-$n"
req="$NC_DIR/request-$n"; : > "$req"; cr=$(printf '\r'); len=0
while IFS= read -r line; do
  printf '%s\n' "$line" >> "$req"
  case "$line" in Content-Length:*) len=$(printf '%s' "${line#Content-Length: }" | tr -d '\r') ;; esac
  [ "$line" = "$cr" ] && break
done
[ "$len" -gt 0 ] && head -c "$len" >> "$req"
status=$(echo "$FAKE_NC_STATUS" | cut -d, -f"$n")
printf 'HTTP/1.1 %s\r\n\r\n{}' "$status"
cat > /dev/null
"""


def _run_weaviate_init(tmp_path: Path, statuses: str, **env: str) -> subprocess.CompletedProcess[str]:
    bin_dir, shared = tmp_path / "bin", tmp_path / "shared"
    bin_dir.mkdir()
    shared.mkdir()
    fake = bin_dir / "nc"
    fake.write_text(_FAKE_NC, encoding="utf-8")
    fake.chmod(0o755)
    script = (tmp_path / "init.sh")
    script.write_text(_WEAVIATE_INIT.read_text(encoding="utf-8").replace("/shared/", f"{shared}/"),
                      encoding="utf-8")
    run_env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "NC_DIR": str(tmp_path),
               "FAKE_NC_STATUS": statuses, "LITELLM_MASTER_KEY": "sk-master-1885",
               "WEAVIATE_LITELLM_API_KEY": "sk-atlas-weaviate-1885", **env}
    return subprocess.run(["/bin/sh", str(script)], env=run_env, text=True,
                          capture_output=True, check=False)


def test_weaviate_gets_the_scoped_key_and_init_gets_what_it_needs_to_register_it():
    compose = _yaml("services/weaviate/compose.yml")["services"]
    assert compose["weaviate"]["environment"]["OPENAI_APIKEY"] == "${WEAVIATE_LITELLM_API_KEY:-}"
    init_env = compose["weaviate-init"]["environment"]
    assert init_env["WEAVIATE_LITELLM_API_KEY"] == "${WEAVIATE_LITELLM_API_KEY}"
    assert init_env["LITELLM_MASTER_KEY"] == "${LITELLM_MASTER_KEY}"
    assert "LITELLM_MASTER_KEY" not in json.dumps(compose["weaviate"]["environment"])


def _request(tmp_path: Path, n: int) -> tuple[str, dict]:
    head, body = (tmp_path / f"request-{n}").read_bytes().decode().split("\r\n\r\n", 1)
    return head, json.loads(body)


def test_weaviate_init_refreshes_its_embedding_only_key_without_secrets_in_argv(tmp_path):
    result = _run_weaviate_init(tmp_path, "200 OK")
    head, body = _request(tmp_path, 1)

    assert result.returncode == 0, result.stderr
    assert head.startswith("POST /key/update HTTP/1.0")
    assert "Authorization: Bearer sk-master-1885" in head
    assert body == {"key": "sk-atlas-weaviate-1885", "models": ["atlas-embeddings"]}
    assert (tmp_path / "argv-1").read_text().split() == ["-w", "30", "litellm", "4000"]
    assert not (tmp_path / "request-2").exists()


def test_weaviate_init_replaces_a_missing_or_rotated_key_and_stops_on_failure(tmp_path):
    for name in ("new", "fail", "missing"):
        (tmp_path / name).mkdir()

    created = _run_weaviate_init(tmp_path / "new", "404 Not Found,200 OK,200 OK")
    assert created.returncode == 0, created.stderr
    assert [_request(tmp_path / "new", n)[0].split()[1] for n in (1, 2, 3)] == [
        "/key/update", "/key/delete", "/key/generate"]
    assert _request(tmp_path / "new", 2)[1] == {"key_aliases": ["atlas-weaviate"]}
    assert _request(tmp_path / "new", 3)[1] == {
        "key": "sk-atlas-weaviate-1885", "key_alias": "atlas-weaviate",
        "models": ["atlas-embeddings"]}

    failed = _run_weaviate_init(tmp_path / "fail", "500 Error,500 Error,500 Error")
    assert (failed.returncode, "could not register" in failed.stderr) == (1, True)
    missing = _run_weaviate_init(tmp_path / "missing", "200 OK", WEAVIATE_LITELLM_API_KEY="")
    assert missing.returncode == 1


def test_weaviate_litellm_key_is_generated_once_with_the_sk_prefix(tmp_path):
    from utils.key_generator import KeyGenerator
    (tmp_path / ".env").write_text("WEAVIATE_LITELLM_API_KEY=\n")
    generator = KeyGenerator(str(tmp_path))
    assert generator.generate_and_update_weaviate_litellm_api_key()
    key = generator.get_current_env_value("WEAVIATE_LITELLM_API_KEY")
    assert key.startswith("sk-atlas-weaviate-") and len(key) > 40
    assert generator.generate_and_update_weaviate_litellm_api_key()
    assert generator.get_current_env_value("WEAVIATE_LITELLM_API_KEY") == key


# ── #1377: Hermes holds a scoped LiteLLM key, not the master key ──

def test_hermes_agent_container_gets_the_scoped_key_and_only_init_keeps_the_master_key():
    compose = _yaml("services/hermes/compose.yml")["services"]
    agent_env = compose["hermes"]["environment"]
    assert agent_env["HERMES_LITELLM_API_KEY"] == "${HERMES_LITELLM_API_KEY:-}"
    assert "LITELLM_MASTER_KEY" not in agent_env
    init_env = compose["hermes-init"]["environment"]
    assert init_env["LITELLM_MASTER_KEY"] == "${LITELLM_MASTER_KEY}"
    assert init_env["HERMES_LITELLM_API_KEY"] == "${HERMES_LITELLM_API_KEY:-}"


def test_hermes_config_template_names_only_the_scoped_key():
    template = (ROOT / "services/hermes/init/templates/config.yaml.tmpl").read_text(encoding="utf-8")
    assert "LITELLM_MASTER_KEY" not in template
    assert "api_key: ${HERMES_LITELLM_API_KEY_YAML}" in template
    assert "key_env: HERMES_LITELLM_API_KEY" in template


def test_hermes_manifest_adapts_the_scoped_key_not_the_master_key():
    adaptation = _yaml("services/hermes/service.yml")["runtime_adaptive"]["hermes"]["environment_adaptation"]
    assert adaptation == {"HERMES_LITELLM_API_KEY": "${HERMES_LITELLM_API_KEY}"}


def test_hermes_litellm_key_is_generated_once_with_the_sk_prefix(tmp_path):
    from utils.key_generator import KeyGenerator
    (tmp_path / ".env").write_text("HERMES_LITELLM_API_KEY=\n")
    generator = KeyGenerator(str(tmp_path))
    assert generator.generate_missing_keys()["HERMES_LITELLM_API_KEY"]
    key = generator.get_current_env_value("HERMES_LITELLM_API_KEY")
    assert key.startswith("sk-atlas-hermes-") and len(key) > 40
    assert generator.generate_missing_keys()["HERMES_LITELLM_API_KEY"]
    assert generator.get_current_env_value("HERMES_LITELLM_API_KEY") == key


# ── #1377: OpenClaw holds a scoped LiteLLM key, not the master key ──

_OPENCLAW_MASTER, _OPENCLAW_SCOPED = "sk-synthetic-master-key", "sk-atlas-openclaw-synthetic"


def _openclaw_volume(tmp_path):
    volume = tmp_path / "openclaw"
    volume.mkdir(exist_ok=True)
    return volume


def _run_openclaw_register(tmp_path, **overrides):
    """Run register-litellm-key.sh with a fake curl and a temporary config volume."""
    jq = shutil.which("jq")
    if not jq:
        pytest.skip("OpenClaw key registration requires jq")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    curl = fake_bin / "curl"
    curl.write_text(f"#!{sys.executable}\n" + _FAKE_LITELLM_CURL, encoding="utf-8")
    curl.chmod(0o755)
    (fake_bin / "jq").unlink(missing_ok=True)
    (fake_bin / "jq").symlink_to(jq)
    receipt = tmp_path / "requests.jsonl"
    receipt.unlink(missing_ok=True)
    result = subprocess.run(
        ["/bin/sh", str(ROOT / "services/openclaw/init/scripts/register-litellm-key.sh")],
        env={
            "PATH": f"{fake_bin}:{os.defpath}", "INIT_RECEIPT": str(receipt),
            "LITELLM_BASE_URL": "http://litellm:4000", "LITELLM_MASTER_KEY": _OPENCLAW_MASTER,
            "OPENCLAW_LITELLM_API_KEY": _OPENCLAW_SCOPED,
            "OPENCLAW_CONFIG_DIR": str(_openclaw_volume(tmp_path)),
            "INIT_CATALOG": json.dumps({"data": [{"id": "ollama/b"}, {"id": "gpt-5"}, {"id": "ollama/b"}]}),
            **overrides,
        },
        cwd=tmp_path, capture_output=True, text=True, timeout=15,
    )
    assert _OPENCLAW_MASTER not in result.stdout + result.stderr
    assert _OPENCLAW_SCOPED not in result.stdout + result.stderr
    requests = [json.loads(line) for line in receipt.read_text().splitlines()] if receipt.exists() else []
    return result, requests


def test_openclaw_gateway_gets_the_scoped_key_and_only_init_keeps_the_master_key():
    compose = _yaml("services/openclaw/compose.yml")["services"]
    gateway_env = compose["openclaw-gateway"]["environment"]
    assert gateway_env["LITELLM_API_KEY"] == "${OPENCLAW_LITELLM_API_KEY:-}"
    assert "LITELLM_MASTER_KEY" not in json.dumps(gateway_env)
    init = compose["openclaw-init"]
    assert init["environment"] == {
        "LITELLM_BASE_URL": "http://litellm:4000", "LITELLM_MASTER_KEY": "${LITELLM_MASTER_KEY}",
        "OPENCLAW_LITELLM_API_KEY": "${OPENCLAW_LITELLM_API_KEY:-}",
    }
    assert init["depends_on"] == {"litellm": {"condition": "service_healthy"}}
    assert "./init/scripts:/scripts:ro" in init["volumes"]


def test_openclaw_register_refreshes_the_key_without_secrets_in_argv(tmp_path):
    result, requests = _run_openclaw_register(tmp_path)
    assert result.returncode == 0, result.stderr
    assert [_litellm_path(r) for r in requests] == ["/v1/models", "/key/update"]
    assert requests[1]["body"] == {"key": _OPENCLAW_SCOPED, "models": ["gpt-5", "ollama/b"]}
    assert {r["stdin"] for r in requests} == {f"Authorization: Bearer {_OPENCLAW_MASTER}\n"}
    argv = json.dumps([r["argv"] for r in requests])
    assert _OPENCLAW_MASTER not in argv and _OPENCLAW_SCOPED not in argv


def test_openclaw_register_creates_the_key_when_the_update_is_refused(tmp_path):
    result, requests = _run_openclaw_register(tmp_path, FAKE_FAIL_PATHS="/key/update,/key/delete")
    assert result.returncode == 0, result.stderr
    assert [_litellm_path(r) for r in requests] == ["/v1/models", "/key/update", "/key/delete", "/key/generate"]
    assert requests[2]["body"] == {"key_aliases": ["atlas-openclaw"]}
    assert requests[3]["body"] == {"key": _OPENCLAW_SCOPED, "key_alias": "atlas-openclaw",
                                   "models": ["gpt-5", "ollama/b"]}


@pytest.mark.parametrize("overrides,paths,message", [
    ({"FAKE_FAIL_PATHS": "/key/update,/key/generate"},
     ["/v1/models", "/key/update", "/key/delete", "/key/generate"], "could not register"),
    ({"INIT_CATALOG": '{"data": []}'}, ["/v1/models"], "refusing an unscoped key"),
    ({"INIT_CATALOG": "not json"}, ["/v1/models"], ""),
    ({"LITELLM_MASTER_KEY": ""}, [], "LITELLM_MASTER_KEY is empty"),
    ({"OPENCLAW_LITELLM_API_KEY": ""}, [], "OPENCLAW_LITELLM_API_KEY is empty"),
], ids=["refused", "no-models", "bad-catalog", "no-master-key", "no-scoped-key"])
def test_openclaw_register_stops_rather_than_falling_back(tmp_path, overrides, paths, message):
    config = _openclaw_volume(tmp_path) / "openclaw.json"
    config.write_text(json.dumps({"apiKey": _OPENCLAW_MASTER}), encoding="utf-8")
    result, requests = _run_openclaw_register(tmp_path, **overrides)
    assert result.returncode != 0
    assert [_litellm_path(r) for r in requests] == paths
    assert message in result.stdout + result.stderr
    assert json.loads(config.read_text()) == {"apiKey": _OPENCLAW_MASTER}


def test_openclaw_register_takes_the_master_key_out_of_an_existing_config(tmp_path):
    """README §7 told operators to save $LITELLM_API_KEY, then the master key."""
    volume = _openclaw_volume(tmp_path)
    provider = {"baseUrl": "http://litellm:4000/v1", "apiKey": _OPENCLAW_MASTER}
    (volume / "openclaw.json").write_text(json.dumps({"models": {"providers": {"openai": provider}}, "n": 1}))
    store = volume / "agents" / "main" / "openclaw-agent.sqlite"
    store.parent.mkdir(parents=True)
    store.write_bytes(b"SQLite format 3\0" + _OPENCLAW_MASTER.encode() + b"\0")
    (volume / "workspace").mkdir()
    (volume / "workspace" / "notes.txt").write_text(_OPENCLAW_MASTER)
    result, _requests = _run_openclaw_register(tmp_path)
    assert result.returncode == 0, result.stderr
    provider["apiKey"] = _OPENCLAW_SCOPED
    assert json.loads((volume / "openclaw.json").read_text()) == {"models": {"providers": {"openai": provider}}, "n": 1}
    # OpenClaw's own credential store is named, never edited; the workspace is not searched.
    warnings = [line for line in result.stdout.splitlines() if "WARNING" in line]
    assert len(warnings) == 1 and str(store) in warnings[0]
    assert _OPENCLAW_MASTER.encode() in store.read_bytes()


def test_openclaw_register_leaves_a_json5_or_clean_config_untouched(tmp_path):
    config = _openclaw_volume(tmp_path) / "openclaw.json"
    for text, warned in ((f'{{ // note\n "apiKey": "{_OPENCLAW_MASTER}",\n}}\n', True), ('{"a":1}', False)):
        config.write_text(text, encoding="utf-8")
        result, _requests = _run_openclaw_register(tmp_path)
        assert (result.returncode, str(config) in result.stdout) == (0, warned)
        assert config.read_text(encoding="utf-8") == text


def test_openclaw_litellm_key_is_generated_once_with_the_sk_prefix(tmp_path):
    from utils.key_generator import KeyGenerator
    # An .env from before the upgrade has no such line at all.
    (tmp_path / ".env").write_text("LITELLM_MASTER_KEY=sk-kept\n")
    generator = KeyGenerator(str(tmp_path))
    assert generator.generate_missing_keys()["OPENCLAW_LITELLM_API_KEY"]
    key = generator.get_current_env_value("OPENCLAW_LITELLM_API_KEY")
    assert key.startswith("sk-atlas-openclaw-") and len(key) > 40
    assert generator.generate_missing_keys()["OPENCLAW_LITELLM_API_KEY"]
    assert generator.get_current_env_value("OPENCLAW_LITELLM_API_KEY") == key
    assert generator.get_current_env_value("LITELLM_MASTER_KEY") == "sk-kept"
