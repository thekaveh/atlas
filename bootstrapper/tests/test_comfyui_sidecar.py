"""Tests for the sidecar YAML loader."""
from __future__ import annotations

from pathlib import Path

import pytest

from utils.comfyui_library import load_custom_models, ComfyUILibraryEntry


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "comfyui"
STUB_PATH = (
    Path(__file__).resolve().parent.parent.parent
    / "services" / "comfyui" / "custom-models.yaml"
)


def test_empty_models_list_returns_empty():
    """The shipped stub has `models: []` — must load without error."""
    entries = load_custom_models(str(STUB_PATH))
    assert entries == []


def test_valid_entry_parses():
    entries = load_custom_models(str(FIXTURE_DIR / "custom-models-valid.yaml"))
    assert len(entries) >= 1
    e = next(e for e in entries if e.name == "my-flux-lora-portrait")
    assert e.category == "lora"
    assert e.target_dir == "loras"
    assert e.source == "custom"
    assert "ComfyUI-GGUF" in e.requires_custom_node


def test_missing_file_returns_empty():
    entries = load_custom_models("/nonexistent/path.yaml")
    assert entries == []


def test_invalid_entries_skipped_with_warning(capsys):
    """File has 4 entries: 1 valid + 3 invalid (missing name, missing url,
    unknown category). Loader emits warnings, returns only the valid one.
    """
    entries = load_custom_models(str(FIXTURE_DIR / "custom-models-invalid.yaml"))
    captured = capsys.readouterr()
    assert len(entries) == 1
    assert entries[0].name == "valid-entry"
    assert "skipping" in captured.err.lower()


def test_unknown_category_skipped(tmp_path):
    """Category 'not-a-category' must skip with a warning."""
    raw = "models:\n  - name: x\n    category: not-a-category\n    url: https://e.com/x\n"
    tmp = tmp_path / "u.yaml"
    tmp.write_text(raw)
    entries = load_custom_models(str(tmp))
    assert entries == []


def test_diffusion_models_and_text_encoders_accepted(tmp_path):
    """The two modern ComfyUI categories (FLUX/DiT/Krea 2 era) must be
    valid — not silently skipped as 'unknown'. This is the regression guard
    for issue #348."""
    raw = (
        "models:\n"
        "  - name: my-flux-transformer\n"
        "    category: diffusion_models\n"
        "    url: https://huggingface.co/org/flux/resolve/main/transformer.safetensors\n"
        "    size_gb: 11.9\n"
        "  - name: my-t5-encoder\n"
        "    category: text_encoders\n"
        "    url: https://huggingface.co/org/t5/resolve/main/t5xxl.safetensors\n"
        "    size_gb: 9.8\n"
    )
    tmp = tmp_path / "modern.yaml"
    tmp.write_text(raw)
    entries = load_custom_models(str(tmp))
    assert len(entries) == 2
    cats = {e.category for e in entries}
    assert "diffusion_models" in cats
    assert "text_encoders" in cats
    # target_dir must resolve to the standard ComfyUI directory names
    dirs = {e.target_dir for e in entries}
    assert "diffusion_models" in dirs
    assert "text_encoders" in dirs


def test_custom_bundle_entry_parses_files(tmp_path):
    raw = (
        "models:\n"
        "  - name: my-krea-bundle\n"
        "    family: Krea 2\n"
        "    category: diffusion_models\n"
        "    precision: bf16\n"
        "    variant: mps-safe\n"
        "    host_constraints:\n"
        "      - mps\n"
        "    files:\n"
        "      - role: diffusion\n"
        "        category: diffusion_models\n"
        "        url: https://huggingface.co/org/krea/resolve/main/model.safetensors\n"
        "        filename: model.safetensors\n"
        "      - role: text_encoder\n"
        "        category: text_encoders\n"
        "        url: https://huggingface.co/org/krea/resolve/main/t5xxl.safetensors\n"
        "        filename: t5xxl.safetensors\n"
        "      - role: vae\n"
        "        category: vae\n"
        "        url: https://huggingface.co/org/krea/resolve/main/vae.safetensors\n"
        "        filename: vae.safetensors\n"
    )
    tmp = tmp_path / "bundle.yaml"
    tmp.write_text(raw)

    entries = load_custom_models(str(tmp))

    assert len(entries) == 1
    entry = entries[0]
    assert entry.name == "my-krea-bundle"
    assert entry.url.endswith("/model.safetensors")
    assert entry.precision == "bf16"
    assert entry.variant == "mps-safe"
    assert entry.host_constraints == ("mps",)
    assert [file.role for file in entry.files] == ["diffusion", "text_encoder", "vae"]
    assert [file.target_dir for file in entry.files] == [
        "diffusion_models",
        "text_encoders",
        "vae",
    ]


def test_custom_bundle_file_url_must_be_http_or_https(tmp_path, capsys):
    raw = (
        "models:\n"
        "  - name: bad-bundle\n"
        "    category: diffusion_models\n"
        "    files:\n"
        "      - role: diffusion\n"
        "        category: diffusion_models\n"
        "        url: ftp://example.com/model.safetensors\n"
    )
    tmp = tmp_path / "bad_bundle.yaml"
    tmp.write_text(raw)

    entries = load_custom_models(str(tmp))

    assert entries == []
    captured = capsys.readouterr()
    assert "bad-bundle" in captured.err
    assert "non-http" in captured.err


def test_invalid_yaml_returns_empty(tmp_path):
    tmp = tmp_path / "bad.yaml"
    tmp.write_text("models: [unclosed")
    entries = load_custom_models(str(tmp))
    assert entries == []


def test_url_must_be_http_or_https(tmp_path, capsys):
    """A non-http URL is skipped with a warning."""
    raw = "models:\n  - name: ftp-entry\n    category: lora\n    url: ftp://e.com/x.safetensors\n"
    tmp = tmp_path / "ftp.yaml"
    tmp.write_text(raw)
    entries = load_custom_models(str(tmp))
    assert entries == []
    captured = capsys.readouterr()
    assert "ftp-entry" in captured.err


def test_non_dict_entry_skipped(tmp_path, capsys):
    """A model entry that's a bare string or null is skipped."""
    raw = "models:\n  - not-a-dict\n  - null\n"
    tmp = tmp_path / "non_dict.yaml"
    tmp.write_text(raw)
    entries = load_custom_models(str(tmp))
    assert entries == []
    captured = capsys.readouterr()
    assert "not a mapping" in captured.err.lower()


def test_entry_overrides_via_kwargs(tmp_path):
    """Optional fields propagate when present."""
    raw = (
        "models:\n"
        "  - name: x\n"
        "    family: TestFam\n"
        "    category: lora\n"
        "    url: https://e.com/x.safetensors\n"
        "    size_gb: 2.5\n"
        "    sha256: dededededededededededededededededededededededededededededededede\n"
        "    cpu_supported: false\n"
        "    requires_custom_node:\n"
        "      - SomeNode\n"
    )
    tmp = tmp_path / "f.yaml"
    tmp.write_text(raw)
    entries = load_custom_models(str(tmp))
    assert len(entries) == 1
    e = entries[0]
    assert e.family == "TestFam"
    assert e.size_gb == 2.5
    assert e.sha256 == "de" * 32
    assert e.cpu_supported is False
    assert e.requires_custom_node == ("SomeNode",)

def test_provisioning_required_defaults_true_and_rejects_nonboolean(tmp_path, capsys):
    valid = tmp_path / "valid.yaml"
    valid.write_text(
        "models:\n"
        "  - name: optional-model\n"
        "    category: checkpoint\n"
        "    url: https://example.test/model.bin\n"
        "    provisioning_required: false\n",
        encoding="utf-8",
    )
    assert load_custom_models(str(valid))[0].provisioning_required is False

    invalid = tmp_path / "invalid.yaml"
    invalid.write_text(
        "models:\n"
        "  - name: ambiguous-model\n"
        "    category: checkpoint\n"
        "    url: https://example.test/model.bin\n"
        "    provisioning_required: optional\n",
        encoding="utf-8",
    )
    assert load_custom_models(str(invalid)) == []
    assert "provisioning_required must be a boolean" in capsys.readouterr().err


def test_bundle_file_null_provisioning_required_is_rejected_but_omission_inherits(
    tmp_path, capsys
):
    base = (
        "models:\n"
        "  - name: bundle\n"
        "    category: checkpoint\n"
        "    files:\n"
        "      - role: weights\n"
        "        category: checkpoint\n"
        "        url: https://example.test/model.bin\n"
    )
    omitted = tmp_path / "omitted.yaml"
    omitted.write_text(base, encoding="utf-8")
    assert load_custom_models(str(omitted))[0].files[0].provisioning_required is None

    explicit_null = tmp_path / "null.yaml"
    explicit_null.write_text(base + "        provisioning_required: null\n", encoding="utf-8")
    assert load_custom_models(str(explicit_null)) == []
    assert "bundle file provisioning_required must be a boolean" in capsys.readouterr().err


def test_rows_the_downloader_would_refuse_are_skipped_alone(tmp_path, capsys):
    """One bad sidecar row failed the TSV write (aborting the start) or made
    comfyui-init refuse the whole plan, so ComfyUI never started. Upper-case
    SHA-256 (as Civitai shows it) is accepted, lower-cased."""
    sha = "AB" * 32
    sidecar = tmp_path / "custom-models.yaml"
    sidecar.write_text(
        "models:\n"
        f"  - {{name: good, category: lora, url: 'https://h/a/good.safetensors', sha256: '{sha}'}}\n"
        "  - {name: author/my-lora, category: lora, url: 'https://h/a/x.safetensors'}\n"
        "  - {name: no-path, category: lora, url: 'https://h'}\n"
        "  - {name: bad-sha, category: lora, url: 'https://h/a/y.safetensors', sha256: 'abc'}\n",
        encoding="utf-8",
    )
    entries = load_custom_models(str(sidecar))
    assert [e.name for e in entries] == ["good"]
    assert entries[0].sha256 == sha.lower()
    assert capsys.readouterr().err.count("construction failed") == 3


@pytest.mark.parametrize("length,loads", [(255, True), (256, False)])
def test_sidecar_filename_length_limit_is_255(tmp_path, capsys, length, loads):
    """The downloader caps a filename at 255 characters; 255 is legal."""
    fname = "a" * (length - len(".safetensors")) + ".safetensors"
    sidecar = tmp_path / "custom-models.yaml"
    sidecar.write_text(
        "models:\n"
        f"  - {{name: m, category: lora, url: 'https://h/a/x.safetensors', filename: '{fname}'}}\n",
        encoding="utf-8",
    )
    assert bool(load_custom_models(str(sidecar))) is loads
    assert ("filename is longer than 255 characters" in capsys.readouterr().err) is not loads


def test_two_models_never_share_a_download_path(tmp_path, capsys):
    """Diffusers repos all ship diffusion_pytorch_model.safetensors: two
    scraped or fallback ControlNets landed on one path and the plan writer
    aborted ./start.sh; a clashing custom entry did the same."""
    from utils.comfyui_library import _parse_hf_response, list_fallback
    from utils.comfyui_resolver import _derive_filename, active_comfyui_models

    item = lambda repo: {"id": repo, "siblings": [{"rfilename": "diffusion_pytorch_model.safetensors"}]}  # noqa: E731
    scraped = _parse_hf_response([item("a/canny"), item("b/depth")], category="controlnet")
    assert len({_derive_filename(e) for e in scraped}) == 2
    fallback = {e.name: e for e in list_fallback()}
    pair = [fallback["controlnet-canny-sdxl-1.0"], fallback["control_v11p_sd15_openpose"]]
    assert _derive_filename(pair[0]) != _derive_filename(pair[1])

    sidecar = tmp_path / "custom-models.yaml"
    sidecar.write_text(
        "models:\n"
        "  - {name: canny-custom, category: controlnet, url: 'https://h/a/diffusion_pytorch_model.safetensors'}\n"
        "  - {name: depth-custom, category: controlnet, url: 'https://h/b/diffusion_pytorch_model.safetensors'}\n",
        encoding="utf-8",
    )
    active = active_comfyui_models({"COMFYUI_USER_MODELS": ""}, catalog=[], sidecar_path=str(sidecar))
    assert [e.name for e in active] == ["canny-custom"]
    assert "depth-custom" in capsys.readouterr().err


def test_pulled_badge_and_clash_skip_follow_the_download_identity(tmp_path, capsys):
    """A repo-prefixed HF entry was badged [pulled] by the old generic file on
    disk (then re-downloaded); a sidecar duplicate differing only in size was
    kept and aborted the plan write."""
    from utils.comfyui_library import _parse_hf_response, list_curated
    from utils.comfyui_resolver import active_comfyui_models
    from wizard.comfyui_steps import _entry_is_pulled

    entry = _parse_hf_response(
        [{"id": "a/canny", "siblings": [{"rfilename": "diffusion_pytorch_model.safetensors"}]}], category="controlnet",
    )[0]
    assert not _entry_is_pulled(entry, {"diffusion_pytorch_model.safetensors"})
    assert _entry_is_pulled(entry, {entry.filename})

    curated = list_curated()[0]
    sidecar = tmp_path / "custom-models.yaml"
    sidecar.write_text(
        "models:\n"
        f"  - {{name: dup-of-curated, category: {curated.category}, url: '{curated.url}'"
        + (f", sha256: '{curated.sha256}'" if curated.sha256 else "")
        + (f", filename: '{curated.filename}'" if curated.filename else "") + "}\n",
        encoding="utf-8",
    )
    active = active_comfyui_models({"COMFYUI_USER_MODELS": curated.name}, catalog=[curated], sidecar_path=str(sidecar))
    names = [e.name for e in active]
    if curated.size_gb:  # the sidecar row omits size: a plan-writer conflict
        assert names == [curated.name]
        assert "dup-of-curated" in capsys.readouterr().err


def _numeric_metadata_sidecar(tmp_path, change):
    import yaml

    field, value, bundle = change
    candidate = {
        "name": "candidate", "category": "lora",
        "url": "https://example.test/candidate.safetensors",
    }
    if bundle:
        candidate["files"] = [{
            "role": "weights", "category": "lora",
            "url": candidate.pop("url"), field: value,
        }]
    else:
        candidate[field] = value
    healthy = {
        "name": "healthy", "category": "lora",
        "url": "https://example.test/healthy.safetensors",
    }
    path = tmp_path / "numeric-models.yaml"
    path.write_text(yaml.safe_dump({"models": [candidate, healthy]}), encoding="utf-8")
    return path


def _publish_numeric_metadata(tmp_path, monkeypatch, sidecar):
    import yaml
    from utils import comfyui_library
    from utils.comfyui_manifest_generator import ComfyUIManifestGenerator

    monkeypatch.setattr(comfyui_library, "assemble_wizard_catalog", lambda: [])
    output = tmp_path / "manifest"
    env = {"COMFYUI_SOURCE": "container", "COMFYUI_CUSTOM_MODELS_FILE": str(sidecar)}
    assert ComfyUIManifestGenerator(env).write(output) is True
    assert (output / "active-models.tsv").stat().st_mode & 0o777 == 0o644
    path = output / "selected-models.yaml"
    assert path.stat().st_mode & 0o777 == 0o644
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("change", [
    (field, value, False)
    for field in ("size_gb", "min_vram_gb", "min_ram_gb")
    for value in (float("nan"), float("inf"), float("-inf"))
] + [("size_gb", value, True) for value in (float("nan"), float("inf"), float("-inf"))])
def test_nonfinite_numeric_metadata_skips_only_invalid_custom_entry(
    tmp_path, monkeypatch, capsys, change
):
    import json

    sidecar = _numeric_metadata_sidecar(tmp_path, change)
    entries = load_custom_models(str(sidecar))
    assert [entry.name for entry in entries] == ["healthy"]
    assert "must be finite" in capsys.readouterr().err
    manifest = _publish_numeric_metadata(tmp_path, monkeypatch, sidecar)
    assert [row["name"] for row in manifest["models"]] == ["healthy"]
    assert json.loads(json.dumps(manifest, allow_nan=False)) == manifest


@pytest.mark.parametrize("change", [
    ("size_gb", 0.0, False), ("size_gb", 1.25, False),
    ("size_gb", "2.5", False), ("size_gb", -1.5, False),
    ("size_gb", True, False), ("min_vram_gb", None, False),
    ("min_vram_gb", 0.0, False), ("min_vram_gb", "8", False),
    ("min_vram_gb", -2, False), ("min_vram_gb", False, False),
    ("min_ram_gb", None, False), ("min_ram_gb", 16.0, False),
    ("min_ram_gb", -3, False), ("min_ram_gb", True, False),
    ("size_gb", None, True), ("size_gb", "2.5", True),
    ("size_gb", -1.5, True), ("size_gb", False, True),
])
def test_existing_finite_null_and_coercible_metadata_is_preserved(
    tmp_path, monkeypatch, change
):
    sidecar = _numeric_metadata_sidecar(tmp_path, change)
    manifest = _publish_numeric_metadata(tmp_path, monkeypatch, sidecar)
    assert [row["name"] for row in manifest["models"]] == ["candidate", "healthy"]
    row = manifest["models"][0]
    field, value, _bundle = change
    output_key = {"size_gb": "file_size_gb", "min_vram_gb": "min_vram_gb",
                  "min_ram_gb": "min_ram_gb"}[field]
    expected = 0.0 if field == "size_gb" and value is None else value
    assert row[output_key] == (None if expected is None else float(expected))


# --- #2230: the latent upscaler category ----------------------------------------


def test_latent_upscaler_row_resolves_to_latent_upscale_models(tmp_path):
    sidecar = tmp_path / "custom-models.yaml"
    sidecar.write_text(
        "models:\n"
        "  - name: steppe-latent-upscaler\n"
        "    category: latent_upscaler\n"
        "    url: https://huggingface.co/MyOrg/steppe/resolve/main/latent.safetensors\n"
        "    size_gb: 0.1\n"
        f"    sha256: {'a' * 64}\n",
        encoding="utf-8",
    )
    entries = load_custom_models(str(sidecar))
    entry = next(e for e in entries if e.name == "steppe-latent-upscaler")
    assert entry.category == "latent_upscaler"
    assert entry.target_dir == "latent_upscale_models"


def test_a_near_miss_target_dir_is_still_refused():
    from utils.comfyui_library import _checked_target_dir

    assert _checked_target_dir("latent_upscale_models", "row") == "latent_upscale_models"
    with pytest.raises(ValueError, match="not a known ComfyUI model folder"):
        _checked_target_dir("latent_upscale_model", "row")
