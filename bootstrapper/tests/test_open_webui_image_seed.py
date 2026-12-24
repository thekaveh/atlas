"""open-webui-init seeds the ComfyUI image settings once, and only its own (#1372)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tests.test_open_webui_registration_failures import _load_script

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / "services/open-webui/extras/workflows/default-text-to-image.json"
CONFIG = {
    "enabled": True,
    "engine": "comfyui",
    "prompt_generation": False,
    "openai": {"OPENAI_API_KEY": "kept"},
    "automatic1111": {"AUTOMATIC1111_BASE_URL": "http://kept"},
    "gemini": {"GEMINI_API_KEY": "kept"},
    "comfyui": {
        "COMFYUI_BASE_URL": "http://comfyui:18188",
        "COMFYUI_API_KEY": "",
        "COMFYUI_WORKFLOW": "stock",
        "COMFYUI_WORKFLOW_NODES": [],
    },
}


class FakeApi:
    """Answers the four images endpoints and records every write."""

    def __init__(self, engine="comfyui", nodes=(), model=""):
        self.config = copy.deepcopy(CONFIG)
        self.config["engine"] = engine
        self.config["comfyui"]["COMFYUI_WORKFLOW_NODES"] = list(nodes)
        self.image = {"MODEL": model, "IMAGE_SIZE": "512x512", "IMAGE_STEPS": 50}
        self.requests = []

    def _reply(self, body):
        class Reply:
            status_code = 200

            def raise_for_status(self):
                return None

            def json(self):
                return copy.deepcopy(body)

        return Reply()

    def get(self, url, **_kwargs):
        self.requests.append(url)
        return self._reply(self.image if url.endswith("/image/config") else self.config)

    def post(self, url, json, **_kwargs):
        self.requests.append(url)
        if url.endswith("/image/config/update"):
            self.image = json
        else:
            self.config = json
        return self._reply(json)


@pytest.fixture
def run(monkeypatch):
    def _run(api, enabled="true"):
        monkeypatch.setenv("OPEN_WEB_UI_ENABLE_IMAGE_GENERATION", enabled)
        monkeypatch.setenv("IMAGE_WORKFLOW_FILE", str(WORKFLOW))
        module = _load_script(monkeypatch, "configure-image-generation.py")
        monkeypatch.setattr(module.requests, "get", api.get)
        monkeypatch.setattr(module.requests, "post", api.post)
        monkeypatch.setattr(module, "fetch_admin_row", lambda _dsn: ("admin-id",))
        module.main()
        return module

    return _run


def test_empty_node_map_gets_the_shipped_workflow(run):
    api = FakeApi()
    module = run(api)
    comfyui = api.config["comfyui"]
    assert comfyui["COMFYUI_WORKFLOW"] == WORKFLOW.read_text()
    assert comfyui["COMFYUI_WORKFLOW_NODES"] == module.NODES
    assert api.image == {"MODEL": module.MODEL, "IMAGE_SIZE": "512x512", "IMAGE_STEPS": 50}
    expected = copy.deepcopy(CONFIG)
    expected["comfyui"] = comfyui
    assert api.config == expected


def test_every_mapped_input_exists_in_the_shipped_workflow(run):
    module = run(FakeApi())
    workflow = json.loads(WORKFLOW.read_text())
    mapped = [(node_id, node["key"]) for node in module.NODES for node_id in node["node_ids"]]
    assert [pair for pair in mapped if pair[1] not in workflow[pair[0]]["inputs"]] == []
    assert workflow["4"]["inputs"]["ckpt_name"] == module.MODEL


@pytest.mark.parametrize(
    "saved",
    [{"nodes": [{"type": "prompt", "node_ids": ["1"]}]}, {"engine": "openai", "model": "gpt-image-1"}],
    ids=["saved node map", "another engine"],
)
def test_saved_admin_settings_are_never_written(run, saved):
    api = FakeApi(**saved)
    before = copy.deepcopy((api.config, api.image))
    run(api)
    assert (api.config, api.image) == before
    assert not [url for url in api.requests if url.endswith("/update")]


def test_a_saved_model_is_kept(run):
    api = FakeApi(model="my-model.safetensors")
    run(api)
    assert api.image["MODEL"] == "my-model.safetensors"
    assert api.config["comfyui"]["COMFYUI_WORKFLOW_NODES"]


def test_disabled_toggle_makes_no_call(run):
    api = FakeApi()
    run(api, enabled="false")
    assert api.requests == []


def test_a_failed_call_stops_init_with_a_reason(run, capsys):
    api = FakeApi()
    api.image = {}
    with pytest.raises(SystemExit) as stopped:
        run(api)
    assert stopped.value.code == 1
    assert "Image setup failed: KeyError" in capsys.readouterr().out
