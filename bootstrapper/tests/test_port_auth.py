"""Every published port has a recorded authentication boundary (#2286)."""

from __future__ import annotations

from pathlib import Path
import re

import pytest
import yaml

from core.bind_exposure import port_auth_label
from start import AtlasStarter

REPO = Path(__file__).resolve().parents[2]
PORT_AUTH = yaml.safe_load(
    (REPO / "bootstrapper/services/port_auth.yml").read_text(encoding="utf-8")
)
# The administrative prefix, and the nested ingress prefix of #1035.
_PUBLISHED = re.compile(r"\$\{HOST_BIND_IP[^}]*\}\}?\$\{([A-Z0-9_]+)")


def _published_port_variables() -> set[str]:
    return {
        name
        for fragment in (REPO / "services").glob("*/compose.yml")
        for name in _PUBLISHED.findall(fragment.read_text(encoding="utf-8"))
    }


def test_every_published_port_has_one_entry():
    published = _published_port_variables()
    assert {"KONG_HTTP_PORT", "OPEN_WEB_UI_PORT", "TRUEFORGE_PORT"} <= published
    missing, stale = published - PORT_AUTH.keys(), PORT_AUTH.keys() - published
    assert not missing, f"add these ports to bootstrapper/services/port_auth.yml: {sorted(missing)}"
    assert not stale, f"no fragment publishes these ports: {sorted(stale)}"


def test_entries_use_the_four_values_only():
    for name, entry in PORT_AUTH.items():
        assert entry.keys() <= {"auth", "note"}, name
        assert entry["auth"] in {"login", "api-key", "none", "unknown"}, name


def test_a_port_without_an_entry_is_unknown_and_not_safe():
    assert port_auth_label("TRUEFORGE_PORT") == "none"
    assert port_auth_label("NOT_A_PORT") == "unknown"


@pytest.mark.parametrize(
    ("sources", "service", "label"),
    [
        ({"TRUEFORGE_SOURCE": "container"}, "TrueForge", "none"),
        ({"GRAFANA_SOURCE": "container"}, "Grafana", "login"),
        # Atlas publishes no port for these two, so there is nothing to classify.
        ({"TRUEFORGE_SOURCE": "disabled"}, "TrueForge", "-"),
        ({"COMFYUI_SOURCE": "localhost"}, "ComfyUI", "-"),
    ],
)
def test_the_summary_shows_the_boundary_of_a_published_port(monkeypatch, sources, service, label):
    starter = AtlasStarter()
    env = {"TRUEFORGE_PORT": "63079", "GRAFANA_PORT": "63081", "COMFYUI_PORT": "63050"}
    monkeypatch.setattr(starter.config_parser, "parse_env_file", lambda *_a, **_k: {**env, **sources})
    monkeypatch.setattr(starter.config_parser, "parse_service_sources", lambda *_a, **_k: dict(sources))
    table = starter.build_pre_launch_summary_table().renderables[0]
    assert table.columns[6].header == "AUTH"
    cells = [list(column.cells) for column in table.columns]
    assert cells[6][cells[1].index(service)].plain == label
