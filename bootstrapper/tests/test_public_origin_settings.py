"""#1371: MLflow, Label Studio, Langfuse and n8n accept a tunnel or LAN hostname.

Each app gets its own optional public-URL setting. Unset, the rendered values keep
only the local names; test_fragment_equivalence.py proves they are unchanged.
"""

import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
PUBLIC = {
    "MLFLOW_EXTRA_ALLOWED_HOSTS": "mlflow.example.com",
    "MLFLOW_EXTRA_CORS_ORIGINS": "https://mlflow.example.com",
    "LABEL_STUDIO_PUBLIC_URL": "https://label.example.com",
    "LANGFUSE_PUBLIC_URL": "https://langfuse.example.com",
    "N8N_PUBLIC_URL": "https://n8n.example.com",
}

pytestmark = [
    pytest.mark.usefixtures("throwaway_admin_secrets"),
    pytest.mark.skipif(shutil.which("docker") is None, reason="docker not available"),
]


def _environments(overrides: dict[str, str]) -> dict[str, dict[str, str]]:
    """Each service's rendered environment, with the public settings overridden."""
    result = subprocess.run(
        ["docker", "compose", "-f", "docker-compose.yml", "--env-file", ".env.example",
         "--profile", "*", "config"],
        cwd=REPO,
        env={**os.environ, **dict.fromkeys(PUBLIC, ""), **overrides},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    services = yaml.safe_load(result.stdout)["services"]
    return {name: service.get("environment") or {} for name, service in services.items()}


@pytest.fixture
def public(throwaway_admin_secrets: None) -> dict[str, dict[str, str]]:
    return _environments(PUBLIC)


def test_mlflow_adds_the_public_host_and_origin(public: dict[str, dict[str, str]]) -> None:
    hosts = public["mlflow"]["MLFLOW_SERVER_ALLOWED_HOSTS"].split(",")
    origins = public["mlflow"]["MLFLOW_SERVER_CORS_ALLOWED_ORIGINS"].split(",")

    assert hosts[-1] == "mlflow.example.com" and "mlflow.localhost" in hosts
    assert origins[-1] == "https://mlflow.example.com"
    assert any(origin.startswith("http://mlflow.localhost:") for origin in origins)


def test_label_studio_trusts_the_alias_and_the_public_url(
    public: dict[str, dict[str, str]],
) -> None:
    environment = public["label-studio"]
    alias, public_origin = environment["CSRF_TRUSTED_ORIGINS"].split(",")

    assert environment["LABEL_STUDIO_HOST"] == "https://label.example.com"
    assert alias.startswith("http://label-studio.localhost:")
    assert public_origin == "https://label.example.com"


def test_langfuse_and_n8n_use_the_public_url(public: dict[str, dict[str, str]]) -> None:
    assert public["langfuse-web"]["NEXTAUTH_URL"] == "https://langfuse.example.com"
    for service in ("n8n", "n8n-worker"):
        assert public[service]["N8N_EDITOR_BASE_URL"] == "https://n8n.example.com"
        assert public[service]["WEBHOOK_URL"] == "https://n8n.example.com/"


def test_unset_public_settings_keep_only_the_local_names() -> None:
    rendered = _environments({})

    values = [
        rendered["mlflow"]["MLFLOW_SERVER_ALLOWED_HOSTS"],
        rendered["mlflow"]["MLFLOW_SERVER_CORS_ALLOWED_ORIGINS"],
        rendered["label-studio"]["LABEL_STUDIO_HOST"],
        rendered["label-studio"]["CSRF_TRUSTED_ORIGINS"],
        rendered["langfuse-web"]["NEXTAUTH_URL"],
        rendered["n8n"]["N8N_EDITOR_BASE_URL"],
        rendered["n8n-worker"]["WEBHOOK_URL"],
    ]
    for value in values:
        assert ".localhost" in value
        assert "example.com" not in value
        assert not value.endswith(",") and ",," not in value
