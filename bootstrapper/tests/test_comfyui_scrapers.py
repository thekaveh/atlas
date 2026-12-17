"""Tests for HF + civitai scrapers in comfyui_library.

Uses fixture JSON committed at bootstrapper/tests/fixtures/comfyui/ so
tests are hermetic.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from utils.comfyui_library import (
    ComfyUILibraryEntry,
    _parse_hf_response,
    _parse_civitai_response,
    supports_source,
)


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "comfyui"


def _load(name: str) -> list[dict]:
    return json.loads((FIXTURE_DIR / name).read_text())


def test_parse_hf_text2image():
    raw = _load("hf_text2image_search.json")
    entries = _parse_hf_response(raw, category="checkpoint")
    assert len(entries) >= 5, "fixture should have at least 5 checkpoint entries"
    for e in entries:
        assert isinstance(e, ComfyUILibraryEntry)
        assert e.category == "checkpoint"
        assert e.source == "huggingface"
        assert e.url.startswith("https://huggingface.co/")
        assert e.url.endswith((".safetensors", ".ckpt", ".bin", ".gguf"))
        assert e.target_dir == "checkpoints"


def test_parse_hf_text2video():
    raw = _load("hf_text2video_search.json")
    entries = _parse_hf_response(raw, category="video_model")
    assert len(entries) >= 3
    for e in entries:
        assert e.category == "video_model"
        assert e.target_dir == "checkpoints"  # upstream convention


def test_parse_hf_text2speech():
    raw = _load("hf_text2speech_search.json")
    entries = _parse_hf_response(raw, category="voice_model")
    assert len(entries) == 3
    for e in entries:
        assert e.category == "voice_model"
        assert e.target_dir == "voice"


def test_parse_hf_text2mesh():
    raw = _load("hf_text2mesh_search.json")
    entries = _parse_hf_response(raw, category="mesh_model")
    for e in entries:
        assert e.category == "mesh_model"
    # All 3D models today require a custom node — at least one entry
    # surfaces the badge so the wizard renders it.
    assert any(e.requires_custom_node for e in entries), \
        "at least one mesh_model fixture should require a custom node"


def test_parse_civitai_lora():
    raw = _load("civitai_models.json")
    entries = _parse_civitai_response(raw, category="lora")
    assert len(entries) == 3
    for e in entries:
        assert e.category == "lora"
        assert e.source == "civitai"
        assert e.target_dir == "loras"


def test_parse_civitai_skips_malformed_supplied_sha256_with_warning(capsys):
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [{
                "files": [{
                    "primary": True,
                    "name": "model.safetensors",
                    "downloadUrl": "https://civitai.com/api/download/models/1",
                    "hashes": {"SHA256": "not-a-digest"},
                }]
            }],
        }]
    }
    assert _parse_civitai_response(raw, category="checkpoint") == []
    assert "malformed SHA256" in capsys.readouterr().err


def test_parse_civitai_keeps_valid_sibling_when_one_digest_is_malformed(capsys):
    valid_sha = "AB" * 32
    raw = {
        "items": [
            {
                "id": 1,
                "modelVersions": [{"files": [{
                    "primary": True,
                    "name": "bad.safetensors",
                    "downloadUrl": "https://civitai.com/api/download/models/1",
                    "hashes": {"SHA256": "not-a-digest"},
                }]}],
            },
            {
                "id": 2,
                "modelVersions": [{"files": [{
                    "primary": True,
                    "name": "good.safetensors",
                    "downloadUrl": "https://civitai.com/api/download/models/2",
                    "hashes": {"SHA256": valid_sha},
                }]}],
            },
        ]
    }
    entries = _parse_civitai_response(raw, category="lora")
    assert [entry.name for entry in entries] == ["civitai-2"]
    assert entries[0].sha256 == valid_sha.lower()
    assert "malformed SHA256" in capsys.readouterr().err


def test_parse_hf_skips_malformed_entry():
    """A fixture with a missing siblings array shouldn't crash; skips entry."""
    raw = [{"id": "broken/model", "downloads": 100}]  # no siblings array
    entries = _parse_hf_response(raw, category="checkpoint")
    assert entries == []


def test_parse_hf_skips_entry_with_no_safetensors_or_compatible():
    """Models with only .ipynb / .txt files aren't useful — skip."""
    raw = [{
        "id": "fake/onlytext",
        "downloads": 1000,
        "siblings": [{"rfilename": "README.md"}, {"rfilename": "config.json"}],
    }]
    entries = _parse_hf_response(raw, category="checkpoint")
    assert entries == []


def test_parse_hf_unknown_category_raises():
    """Defense: parser must validate the category argument."""
    with pytest.raises(ValueError):
        _parse_hf_response([], category="not-a-category")


def test_parse_civitai_unknown_category_raises():
    with pytest.raises(ValueError):
        _parse_civitai_response({"items": []}, category="not-a-category")


# ─── Live-API request shape ───────────────────────────────────────────
# HF's /api/models endpoint returns lightweight model cards WITHOUT a
# ``siblings[]`` array unless the request asks for full metadata via
# ``full=true``. Without siblings, ``_pick_primary_file`` returns None
# for every entry and the entire HF tier of the catalog silently
# collapses to zero entries — which is exactly what was happening in
# production until the post-PR-#20 wizard screenshot exposed it.
# This test pins the request shape so the regression class can't recur.

def test_enrich_siblings_with_sizes_populates_size_via_per_repo_blobs(monkeypatch):
    """HF's list endpoint never returns sibling sizes (even with full=true).
    _enrich_siblings_with_sizes must fan out per-repo blobs=true fetches
    and copy real sizes into each item's siblings[] so _pick_primary_file
    can pick the largest file and _parse_hf_response can record size_gb."""
    from utils import comfyui_library

    items = [
        {"id": "fake/repoA",
         "siblings": [
             {"rfilename": "model.safetensors"},
             {"rfilename": "README.md"},
         ]},
        {"id": "fake/repoB",
         "siblings": [{"rfilename": "weights.bin"}]},
    ]
    per_repo = {
        "fake/repoA": [
            {"rfilename": "model.safetensors", "size": 5_368_709_120},  # 5 GB
            {"rfilename": "README.md", "size": 1024},
        ],
        "fake/repoB": [
            {"rfilename": "weights.bin", "size": 1_073_741_824},  # 1 GB
        ],
    }

    class _Resp:
        def __init__(self, j): self._j = j
        def raise_for_status(self): return None
        def json(self): return self._j

    def _fake_get(url, params=None, timeout=None):  # noqa: ARG001
        for repo_id, sibs in per_repo.items():
            if url.endswith(f"/api/models/{repo_id}"):
                return _Resp({"siblings": sibs})
        return _Resp([])

    monkeypatch.setattr(comfyui_library._requests, "get", _fake_get)
    comfyui_library._enrich_siblings_with_sizes(items)

    repoA = next(i for i in items if i["id"] == "fake/repoA")
    repoB = next(i for i in items if i["id"] == "fake/repoB")
    assert repoA["siblings"][0]["size"] == 5_368_709_120
    assert repoB["siblings"][0]["size"] == 1_073_741_824


def test_enrich_siblings_silent_on_per_repo_failure(monkeypatch):
    """One slow / 5xx repo must not block the catalog. The failing
    item's siblings keep their original sizeless shape; downstream
    _parse_hf_response records size_gb=0.0 for those entries."""
    from utils import comfyui_library
    import requests as _real_requests

    items = [
        {"id": "fake/ok",
         "siblings": [{"rfilename": "good.safetensors"}]},
        {"id": "fake/broken",
         "siblings": [{"rfilename": "x.safetensors"}]},
    ]

    class _Resp:
        def __init__(self, j, raise_exc=False):
            self._j, self._raise = j, raise_exc
        def raise_for_status(self):
            if self._raise:
                raise _real_requests.HTTPError("simulated 500")
        def json(self): return self._j

    def _fake_get(url, params=None, timeout=None):  # noqa: ARG001
        if url.endswith("/api/models/fake/ok"):
            return _Resp({"siblings": [{"rfilename": "good.safetensors", "size": 999}]})
        return _Resp({}, raise_exc=True)

    monkeypatch.setattr(comfyui_library._requests, "get", _fake_get)
    comfyui_library._enrich_siblings_with_sizes(items)

    ok = next(i for i in items if i["id"] == "fake/ok")
    broken = next(i for i in items if i["id"] == "fake/broken")
    assert ok["siblings"][0].get("size") == 999
    assert "size" not in broken["siblings"][0]


def test_list_huggingface_models_requests_full_metadata(monkeypatch):
    """list_huggingface_models() must pass ``full=true`` on every HF
    LIST call. Per-repo size-enrichment calls hit different URLs
    (``/api/models/{id}``) and are checked separately."""
    from utils import comfyui_library

    captured: list[tuple[str, dict]] = []  # (url, params)

    class _FakeResp:
        def __init__(self) -> None:
            self._json: list = []

        def raise_for_status(self) -> None:
            return None

        def json(self) -> list:
            return self._json

    def _fake_get(url, params=None, timeout=None):  # noqa: ARG001
        captured.append((url, dict(params or {})))
        return _FakeResp()

    monkeypatch.setattr(comfyui_library._requests, "get", _fake_get)
    comfyui_library.list_huggingface_models()

    # The list endpoint is exactly ``_HF_API_BASE``; per-repo enrichment
    # calls hit ``_HF_API_BASE/{owner}/{repo}``. Only the list calls must
    # carry full=true.
    list_calls = [(u, p) for u, p in captured if u == comfyui_library._HF_API_BASE]
    assert list_calls, "list_huggingface_models made zero list-endpoint calls"
    for url, params in list_calls:
        full = params.get("full")
        assert full in (True, "true", "True"), (
            f"HF list request missing `full=true`: url={url!r} params={params!r}. "
            f"Without it the siblings[] array is empty and _pick_primary_file "
            f"drops every entry."
        )


@pytest.fixture
def size_metadata_http(monkeypatch):
    """Actual response decoding with synthetic list/detail transport replies."""
    import requests
    from utils import comfyui_library

    monkeypatch.setattr(comfyui_library, "_HF_FILTERS", {"checkpoint": [{}]})
    calls = []

    def configure(payload, extra_rows=()):
        items = [*extra_rows, {"id": "synthetic/bad", "siblings": [{"rfilename": "bad.safetensors"}]},
                 {"id": "synthetic/good", "siblings": [{"rfilename": "good.safetensors"}]}]

        def get(url, params=None, timeout=None):
            calls.append((url, params, timeout))
            replies = {
                comfyui_library._HF_API_BASE: items,
                comfyui_library._HF_API_BASE + "/synthetic/bad": payload,
                comfyui_library._HF_API_BASE + "/synthetic/good": {
                    "siblings": [{"rfilename": "good.safetensors", "size": 2 * 1024 ** 3}],
                },
                comfyui_library._CIVITAI_API_BASE: {"items": []},
            }
            assert url in replies, f"unexpected synthetic HTTP request: {url}"
            reply = requests.Response()
            reply.status_code = 200
            reply._content = json.dumps(replies[url]).encode()
            reply.headers["content-type"] = "application/json"
            return reply

        monkeypatch.setattr(comfyui_library._requests, "get", get)
        return comfyui_library, calls

    return configure


@pytest.mark.parametrize("payload", [
    None, [], True, 7, {"siblings": 7}, {"siblings": True},
    {}, {"siblings": None}, {"siblings": []},
    {"siblings": [None, {"rfilename": "bad.safetensors", "size": "unknown"}]},
])
def test_optional_size_metadata_keeps_healthy_and_curated_catalog(size_metadata_http, payload):
    library, calls = size_metadata_http(payload)
    curated = {entry.name for entry in library.list_curated()}
    entries = {entry.name: entry for entry in library.assemble_wizard_catalog()}
    assert curated <= set(entries)
    assert (entries["synthetic--bad"].size_gb, entries["synthetic--good"].size_gb) == (0.0, 2.0)
    assert any(params == {"blobs": "true"} and timeout == 15 for _, params, timeout in calls)


@pytest.mark.parametrize("row", [None, "invalid list entry"])
def test_optional_sizes_do_not_break_list_parser_skip_contract(size_metadata_http, row):
    library, _ = size_metadata_http({"siblings": []}, extra_rows=[row])
    entries = {entry.name: entry for entry in library.assemble_wizard_catalog()}
    assert (entries["synthetic--bad"].size_gb, entries["synthetic--good"].size_gb) == (0.0, 2.0)


def _offered_picker_values(options):
    """Include both flat choices and selectable leaves of family groups."""
    values = {option.value for option in options}
    for option in options:
        values.update(option.sizes or ())
    return values


def test_optional_size_failure_keeps_real_picker_choices_and_saved_selection(
    size_metadata_http, monkeypatch, tmp_path,
):
    from wizard import comfyui_steps

    library, _ = size_metadata_http([])
    curated = {
        entry.name for entry in library.list_curated()
        if supports_source(entry, "container-cpu")
    }
    monkeypatch.setattr(comfyui_steps, "_detect_gpu_memory_gb", lambda: None)
    monkeypatch.setattr(comfyui_steps, "_remembered_selected", lambda *_args, **_kwargs: [])
    step = comfyui_steps.build_comfyui_steps({
        "COMFYUI_SOURCE": "container-cpu", "COMFYUI_USER_MODELS": "synthetic--bad,saved-missing",
    }, volume_root=tmp_path)[0]
    options = step.options_provider({})
    offered = _offered_picker_values(options)
    assert curated | {"synthetic--bad", "synthetic--good", "saved-missing"} <= offered
    assert step.default_values == ["saved-missing", "synthetic--bad"]
    bad = next(option for option in options if option.value == "synthetic--bad")
    assert "0.00GB" in bad.badges


# Shaped like the live https://huggingface.co/api/models?pipeline_tag=text-to-image
# &library=diffusers&full=true response on 2026-11-09, which listed six GGUF
# repos among its top 30 (#1902).
_HF_GGUF_AND_DIFFUSERS = [
    {"id": "unsloth/Qwen-Image-2.1-GGUF", "downloads": 51000,
     "tags": ["gguf", "quantized", "text-to-image"],
     "siblings": [{"rfilename": "qwen-image-2.1-F16.gguf", "size": 40_900_000_000},
                  {"rfilename": "qwen-image-2.1-Q4_K_M.gguf", "size": 13_100_000_000}]},
    {"id": "DogukanUrker/Qwen-Image-2.1-Turbo-GGUF", "downloads": 900,
     "tags": ["text-to-image"],
     "siblings": [{"rfilename": "qwen-image-2.1-turbo-F16.gguf", "size": 40_900_000_000}]},
    {"id": "stabilityai/stable-diffusion-xl-base-1.0", "downloads": 2_000_000,
     "tags": ["diffusers", "text-to-image"],
     "siblings": [{"rfilename": "sd_xl_base_1.0.safetensors", "size": 6_900_000_000}]},
]


@pytest.mark.parametrize("category", ["checkpoint", "video_model"])
def test_parse_hf_places_gguf_diffusion_models_where_comfyui_gguf_loads_them(category):
    """#1902: a GGUF primary file goes to diffusion_models with ComfyUI-GGUF,
    even when the repo lacks the gguf tag; a safetensors checkpoint keeps the
    category's directory."""
    entries = {e.name: e for e in _parse_hf_response(_HF_GGUF_AND_DIFFUSERS, category=category)}

    assert [(e.target_dir, "ComfyUI-GGUF" in e.requires_custom_node) for e in (
        entries["unsloth--Qwen-Image-2.1-GGUF"],
        entries["DogukanUrker--Qwen-Image-2.1-Turbo-GGUF"],
        entries["stabilityai--stable-diffusion-xl-base-1.0"],
    )] == [("diffusion_models", True), ("diffusion_models", True), ("checkpoints", False)]


def test_parse_hf_gguf_outside_diffusion_categories_keeps_its_directory():
    """#1902: only image and video model categories reroute GGUF files."""
    entries = _parse_hf_response(_HF_GGUF_AND_DIFFUSERS[:1], category="lora")

    assert entries[0].target_dir == "loras"
