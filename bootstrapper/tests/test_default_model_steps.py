"""Tests for build_default_model_steps (B3) — the final wizard steps that
choose default chat/embedding/vision models and custom embedding dimensions.

All tests use plain dicts for selections/env_vars — no Textual app needed.
The steps' options_provider callables are invoked directly.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest


# ── helpers ──────────────────────────────────────────────────────────────────

def _default_env() -> dict:
    """Env that mimics a fresh stack with Ollama container-cpu enabled."""
    return {
        "LLM_PROVIDER_SOURCE": "ollama-container-cpu",
        "OLLAMA_USER_MODELS": "qwen3.8:latest,nomic-embed-text",
        "LITELLM_EMBEDDING_MODEL": "ollama/nomic-embed-text",
        # Cloud disabled
        "CLOUD_OPENAI_SOURCE": "disabled",
        "OPENAI_API_KEY": "",
        "CLOUD_ANTHROPIC_SOURCE": "disabled",
        "ANTHROPIC_API_KEY": "",
        "CLOUD_OPENROUTER_SOURCE": "disabled",
        "OPENROUTER_API_KEY": "",
    }


def _ollama_selections(models: str = "qwen3.8:latest,nomic-embed-text") -> dict:
    """Simulate wizard selections with Ollama active."""
    return {
        "LLM Engine  ·  source": "ollama-container-cpu",
        "Ollama  ·  models": models,
    }


# ── test 1: build_default_model_steps returns four steps with correct titles ─

def test_returns_four_steps_with_explicit_embedding_dimension_input():
    from wizard.llm_steps import (
        build_default_model_steps,
        LLM_DEFAULT_CONTENT_TITLE,
        LLM_DEFAULT_EMBED_DIM_TITLE,
        LLM_DEFAULT_EMBED_TITLE,
        LLM_DEFAULT_VISION_TITLE,
    )
    steps = build_default_model_steps(_default_env())
    assert len(steps) == 4, f"Expected 4 steps, got {len(steps)}"
    titles = [s.title for s in steps]
    assert LLM_DEFAULT_CONTENT_TITLE in titles
    assert LLM_DEFAULT_EMBED_TITLE in titles
    assert LLM_DEFAULT_EMBED_DIM_TITLE in titles
    assert LLM_DEFAULT_VISION_TITLE in titles
    dimension = next(s for s in steps if s.title == LLM_DEFAULT_EMBED_DIM_TITLE)
    assert dimension.kind == "text"
    assert all(s.kind == "options" for s in steps if s is not dimension)


def test_custom_embedding_dimension_is_visible_and_fresh_default_is_not_inherited():
    from wizard.llm_steps import (
        LLM_DEFAULT_EMBED_DIM_TITLE,
        LLM_DEFAULT_EMBED_TITLE,
        build_default_model_steps,
    )

    env = _default_env()
    env["LANGMEM_EMBEDDING_DIM"] = "768"  # generic manifest default
    dimension = next(
        step for step in build_default_model_steps(env)
        if step.title == LLM_DEFAULT_EMBED_DIM_TITLE
    )
    selections = {
        **_ollama_selections("custom-embed-1024"),
        LLM_DEFAULT_EMBED_TITLE: "ollama/custom-embed-1024",
    }

    assert not dimension.skip_if_prev(selections)
    assert dimension.default_value == ""


def test_curated_embedding_dimension_is_derived_and_input_step_is_skipped():
    from wizard.llm_steps import (
        LLM_DEFAULT_EMBED_DIM_TITLE,
        LLM_DEFAULT_EMBED_TITLE,
        build_default_model_steps,
    )

    dimension = next(
        step for step in build_default_model_steps(_default_env())
        if step.title == LLM_DEFAULT_EMBED_DIM_TITLE
    )
    assert dimension.skip_if_prev(
        {LLM_DEFAULT_EMBED_TITLE: "ollama/nomic-embed-text"}
    )


def test_existing_custom_embedding_dimension_is_prefilled_for_same_model():
    from wizard.llm_steps import (
        LLM_DEFAULT_EMBED_DIM_TITLE,
        LLM_DEFAULT_EMBED_TITLE,
        build_default_model_steps,
    )

    env = _default_env()
    env["LITELLM_EMBEDDING_MODEL"] = "custom/acme-embedder"
    env["LANGMEM_EMBEDDING_DIM"] = "2048"
    dimension = next(
        step for step in build_default_model_steps(env)
        if step.title == LLM_DEFAULT_EMBED_DIM_TITLE
    )

    same = {LLM_DEFAULT_EMBED_TITLE: "custom/acme-embedder"}
    assert dimension.default_value_provider(same) == "2048"
    assert not dimension.skip_if_prev(same)


def test_embedding_picker_defaults_to_effective_langmem_override():
    from wizard.llm_steps import LLM_DEFAULT_EMBED_TITLE, build_default_model_steps

    env = _default_env()
    env["LITELLM_EMBEDDING_MODEL"] = "custom/global-default"
    env["LANGMEM_EMBEDDING_MODEL"] = "custom/memory-override"

    embed = next(
        step for step in build_default_model_steps(env)
        if step.title == LLM_DEFAULT_EMBED_TITLE
    )
    assert embed.default_value == "custom/memory-override"


def test_saved_effective_embedding_missing_from_current_options_remains_visible():
    from wizard.llm_steps import LLM_DEFAULT_EMBED_TITLE, build_default_model_steps

    env = _default_env()
    env["LANGMEM_EMBEDDING_MODEL"] = "custom/memory-override"
    embed = next(
        step for step in build_default_model_steps(env)
        if step.title == LLM_DEFAULT_EMBED_TITLE
    )
    selections = _ollama_selections("qwen3-embedding:0.6b")
    options = embed.options_provider(selections)
    saved = next(
        option for option in options
        if option.value == "custom/memory-override"
    )

    assert "saved" in saved.badges
    assert "not in current model selections" in saved.hint
    assert not embed.skip_if_prev(selections)


def test_different_custom_model_does_not_inherit_saved_custom_dimension():
    from wizard.llm_steps import (
        LLM_DEFAULT_EMBED_DIM_TITLE,
        LLM_DEFAULT_EMBED_TITLE,
        build_default_model_steps,
    )

    env = _default_env()
    env["LITELLM_EMBEDDING_MODEL"] = "custom/provider-a"
    env["LANGMEM_EMBEDDING_DIM"] = "2048"
    dimension = next(
        step for step in build_default_model_steps(env)
        if step.title == LLM_DEFAULT_EMBED_DIM_TITLE
    )

    assert dimension.default_value_provider(
        {LLM_DEFAULT_EMBED_TITLE: "custom/provider-b"}
    ) == ""


def test_dimension_default_is_resolved_from_current_selection_at_render_time():
    from ui.textual.screens.wizard_screen import WizardScreen
    from wizard.llm_steps import (
        LLM_DEFAULT_EMBED_DIM_TITLE,
        LLM_DEFAULT_EMBED_TITLE,
        build_default_model_steps,
    )

    env = _default_env()
    env["LITELLM_EMBEDDING_MODEL"] = "custom/provider-a"
    env["LANGMEM_EMBEDDING_DIM"] = "2048"
    dimension = next(
        step for step in build_default_model_steps(env)
        if step.title == LLM_DEFAULT_EMBED_DIM_TITLE
    )

    class Prompt:
        loaded = None

        def load_step(self, step):
            self.loaded = step

        def clear_conflict(self):
            return None

    class Screen:
        _step_index = 0
        _steps = [dimension]
        _selections = {LLM_DEFAULT_EMBED_TITLE: "custom/provider-b"}
        _prompt = Prompt()
        _services = []
        _service_table = type("Table", (), {"set_cursor": lambda *_args: None})()

    screen = Screen()
    WizardScreen._render_step(screen, dimension)

    assert screen._prompt.loaded.default_value == ""


# ── test 2: default config — content options include qwen3.8:latest ───────────

def test_content_step_default_config():
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_CONTENT_TITLE

    env = _default_env()
    steps = build_default_model_steps(env)
    content_step = next(s for s in steps if s.title == LLM_DEFAULT_CONTENT_TITLE)
    assert content_step.options_provider is not None, "content step must have options_provider"

    selections = _ollama_selections("qwen3.8:latest,nomic-embed-text")
    opts = content_step.options_provider(selections)
    values = [o.value for o in opts]
    assert "ollama/qwen3.8:latest" in values, (
        f"Expected 'ollama/qwen3.8:latest' in content options, got {values}"
    )


# ── regression: embedding models must NOT appear in the chat/content picker ──

def test_content_step_excludes_embedding_models():
    """Regression for the wizard listing embedding models under 'default for
    chat'. Two failure modes are covered:
      * tagged catalog embedding model (``nomic-embed-text:latest``) — the
        catalog stores it bare (``nomic-embed-text``), so the old tag-sensitive
        lookup missed it and fell through to the content-only default.
      * non-catalog embedding model (``custom-embed-large:latest``) — not in the
        curated catalog at all, so the synthesized fallback assumed content-only.
    Both must be excluded from the content picker and routed to the embedding
    picker instead.
    """
    from wizard.llm_steps import (
        build_default_model_steps,
        LLM_DEFAULT_CONTENT_TITLE,
        LLM_DEFAULT_EMBED_TITLE,
    )
    models = (
        "custom-chat:31b,custom-embed-large:latest,nomic-embed-text:latest,"
        "qwen3.8:custom-quant,qwen3.8:latest"
    )
    env = _default_env()
    env["OLLAMA_USER_MODELS"] = models
    steps = build_default_model_steps(env)
    selections = _ollama_selections(models)

    content = next(s for s in steps if s.title == LLM_DEFAULT_CONTENT_TITLE)
    content_values = [o.value for o in content.options_provider(selections)]
    assert "ollama/custom-embed-large:latest" not in content_values, content_values
    assert "ollama/nomic-embed-text:latest" not in content_values, content_values
    assert "ollama/qwen3.8:latest" in content_values
    assert "ollama/qwen3.8:custom-quant" in content_values
    assert "ollama/custom-chat:31b" in content_values

    embed = next(s for s in steps if s.title == LLM_DEFAULT_EMBED_TITLE)
    embed_values = [o.value for o in embed.options_provider(selections)]
    assert "ollama/custom-embed-large:latest" in embed_values, embed_values
    assert "ollama/nomic-embed-text:latest" in embed_values, embed_values


def test_custom_ollama_models_are_offered_as_defaults():
    """LiteLLM registers OLLAMA_CUSTOM_MODELS, but the default pickers read
    only the models step: a custom-only selection skipped every step."""
    from wizard.llm_steps import (
        LLM_DEFAULT_CONTENT_TITLE,
        LLM_DEFAULT_EMBED_DIM_TITLE,
        LLM_DEFAULT_EMBED_TITLE,
        OLLAMA_CUSTOM_TITLE,
        build_default_model_steps,
    )

    env = {**_default_env(), "OLLAMA_USER_MODELS": ""}
    steps = {s.title: s for s in build_default_model_steps(env)}
    selections = {**_ollama_selections(""), OLLAMA_CUSTOM_TITLE: "llama3.3, mxbai-embed-large"}

    content = steps[LLM_DEFAULT_CONTENT_TITLE]
    assert not content.skip_if_prev(selections)
    assert [o.value for o in content.options_provider(selections)] == ["ollama/llama3.3"]
    embed = steps[LLM_DEFAULT_EMBED_TITLE]
    assert not embed.skip_if_prev(selections)
    # The saved LITELLM_EMBEDDING_MODEL stays listed with its "saved" badge.
    assert "ollama/mxbai-embed-large" in [o.value for o in embed.options_provider(selections)]
    selections[LLM_DEFAULT_EMBED_TITLE] = "ollama/mxbai-embed-large"
    assert not steps[LLM_DEFAULT_EMBED_DIM_TITLE].skip_if_prev(selections)


# ── test 3: embedding step default_value + caveat text ──────────────────────

def test_embed_step_default_value_and_caveat():
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_EMBED_TITLE

    env = _default_env()
    # The current saved LITELLM_EMBEDDING_MODEL is the 768-dim default
    steps = build_default_model_steps(env)
    embed_step = next(s for s in steps if s.title == LLM_DEFAULT_EMBED_TITLE)

    # default_value must be the current saved embedding model
    assert embed_step.default_value == "ollama/nomic-embed-text", (
        f"Expected default_value='ollama/nomic-embed-text', got {embed_step.default_value!r}"
    )
    # heading and subtitle must mention the dimension caveat
    combined_text = (embed_step.heading or "") + " " + (embed_step.subtitle or "")
    caveat_keywords = ["dimension", "pgvector"]
    for kw in caveat_keywords:
        assert kw in combined_text, (
            f"Embedding caveat keyword {kw!r} not found in heading/subtitle. "
            f"heading={embed_step.heading!r}, subtitle={embed_step.subtitle!r}"
        )


def test_embed_step_fallback_when_no_saved_value():
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_EMBED_TITLE

    env = _default_env()
    env["LITELLM_EMBEDDING_MODEL"] = ""  # no saved value → must fall back
    steps = build_default_model_steps(env)
    embed_step = next(s for s in steps if s.title == LLM_DEFAULT_EMBED_TITLE)
    assert embed_step.default_value == "ollama/nomic-embed-text", (
        f"Fallback default should be 'ollama/nomic-embed-text', got {embed_step.default_value!r}"
    )


def test_embed_options_auto_match_768_dim_first():
    """Auto-match: the 768-dim model sorts to index 0 (the pre-selected
    default) even when a non-768 model is selected ahead of it."""
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_EMBED_TITLE

    steps = build_default_model_steps(_default_env())
    embed_step = next(s for s in steps if s.title == LLM_DEFAULT_EMBED_TITLE)
    # qwen3-embedding:0.6b (1024-dim) selected BEFORE nomic-embed-text (768-dim).
    selections = _ollama_selections("qwen3-embedding:0.6b,nomic-embed-text")
    values = [o.value for o in embed_step.options_provider(selections)]
    assert "ollama/nomic-embed-text" in values
    assert "ollama/qwen3-embedding:0.6b" in values
    assert values[0] == "ollama/nomic-embed-text", (
        f"768-dim model must auto-sort to index 0 despite CSV order, got {values!r}"
    )


# ── test 4: vision step always includes value=="" (none/skip) first ──────────

def test_vision_step_always_has_none_option_first():
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_VISION_TITLE

    env = _default_env()
    steps = build_default_model_steps(env)
    vision_step = next(s for s in steps if s.title == LLM_DEFAULT_VISION_TITLE)
    assert vision_step.options_provider is not None

    selections = _ollama_selections("qwen3.8:latest")
    opts = vision_step.options_provider(selections)
    assert opts, "Vision step must return at least the none/skip option"
    first = opts[0]
    assert first.value == "", (
        f"First vision option must be the none/skip sentinel (value=''), got {first.value!r}"
    )


# ── test 5: cloud-only config — content options include openai model names ────

def test_cloud_only_config_content_options():
    from wizard.llm_steps import (
        build_default_model_steps,
        LLM_DEFAULT_CONTENT_TITLE,
        cloud_models_title,
        cloud_secret_title,
    )
    from utils.llm_catalog import cloud_entries

    # Grab a real openai model name from the catalog
    openai_catalog = cloud_entries("openai")
    assert openai_catalog, "OpenAI catalog must not be empty for this test"
    openai_model_name = openai_catalog[0].name

    env = {
        "LLM_PROVIDER_SOURCE": "none",   # Ollama disabled
        "OLLAMA_USER_MODELS": "",
        "LITELLM_EMBEDDING_MODEL": "",
        "CLOUD_OPENAI_SOURCE": "enabled",
        "OPENAI_API_KEY": "sk-test",
        "OPENAI_USER_MODELS": openai_model_name,
        "CLOUD_ANTHROPIC_SOURCE": "disabled",
        "ANTHROPIC_API_KEY": "",
        "CLOUD_OPENROUTER_SOURCE": "disabled",
        "OPENROUTER_API_KEY": "",
    }
    steps = build_default_model_steps(env)
    content_step = next(s for s in steps if s.title == LLM_DEFAULT_CONTENT_TITLE)

    # Simulate wizard selections: OpenAI secret kept, models selected
    selections = {
        "LLM Engine  ·  source": "none",
        cloud_secret_title("OpenAI"): "sk-test",
        cloud_models_title("OpenAI"): openai_model_name,
    }
    opts = content_step.options_provider(selections)
    values = [o.value for o in opts]
    # Cloud model names are bare (not prefixed with "openai/")
    assert openai_model_name in values, (
        f"Expected {openai_model_name!r} in content options for cloud-only config, got {values}"
    )


# ── test 6: _litellm_id helper ───────────────────────────────────────────────

def test_litellm_id_ollama():
    from wizard.llm_steps import _litellm_id
    assert _litellm_id("ollama", "x") == "ollama/x"
    assert _litellm_id("ollama", "qwen3.8:latest") == "ollama/qwen3.8:latest"


def test_litellm_id_cloud():
    from wizard.llm_steps import _litellm_id
    assert _litellm_id("openai", "gpt-5") == "gpt-5"
    assert _litellm_id("anthropic", "claude-opus-4-5") == "claude-opus-4-5"
    assert _litellm_id("openrouter", "meta-llama/llama-3") == "meta-llama/llama-3"


# ── test 7: _selections_to_args drains answers into default_model_selections ──

def test_selections_to_args_default_model_selections():
    """_selections_to_args must drain the default-model answers into
    stack_options['default_model_selections'] with correct sentinel semantics."""
    import sys
    import os
    sys.path.insert(0, str(
        __import__("pathlib").Path(__file__).resolve().parent.parent
    ))
    from ui.textual.integration import _selections_to_args
    from ui.textual.widgets.prompt_panel import SECRET_KEEP
    from wizard.llm_steps import (
        LLM_DEFAULT_CONTENT_TITLE,
        LLM_DEFAULT_EMBED_DIM_TITLE,
        LLM_DEFAULT_EMBED_TITLE,
        LLM_DEFAULT_VISION_TITLE,
    )

    # Minimal services_info stub — only needs the dict access pattern
    class _SvcInfo:
        display_name = "LLM Engine"
        key = "llm_provider"
        current_value = "ollama-container-cpu"

    services_info = []  # empty — no source selections, just model defaults

    selections = {
        LLM_DEFAULT_CONTENT_TITLE: "ollama/qwen3.8:latest",
        LLM_DEFAULT_EMBED_TITLE: "custom/acme-embedder",
        LLM_DEFAULT_EMBED_DIM_TITLE: "1024",
        LLM_DEFAULT_VISION_TITLE: "",   # explicit skip
        "Base port  ·  range": "",
        "Cold start  ·  rebuild": "no",
        "Hosts setup  ·  /etc/hosts": "default",
        "Confirm  ·  launch the stack": "no",
    }
    _, stack_options = _selections_to_args(
        selections, services_info, current_base_port=63000, env_vars={},
    )
    dms = stack_options["default_model_selections"]
    assert dms.get("LITELLM_DEFAULT_MODEL") == "ollama/qwen3.8:latest"
    assert dms.get("LITELLM_EMBEDDING_MODEL") == "custom/acme-embedder"
    assert dms.get("LANGMEM_EMBEDDING_DIM") == "1024"
    # vision "" is a valid explicit skip — must be persisted
    assert "LITELLM_VISION_MODEL" in dms
    assert dms["LITELLM_VISION_MODEL"] == ""


def test_embedding_selection_explicitly_aligns_existing_langmem_override():
    from ui.textual.integration import _selections_to_args
    from wizard.llm_steps import (
        LLM_DEFAULT_EMBED_DIM_TITLE,
        LLM_DEFAULT_EMBED_TITLE,
    )

    selections = {
        LLM_DEFAULT_EMBED_TITLE: "custom/provider-b",
        LLM_DEFAULT_EMBED_DIM_TITLE: "1024",
        "Base port  ·  range": "",
        "Cold start  ·  rebuild": "no",
        "Hosts setup  ·  /etc/hosts": "default",
        "Confirm  ·  launch the stack": "no",
    }
    _, stack_options = _selections_to_args(
        selections,
        [],
        current_base_port=63000,
        env_vars={"LANGMEM_EMBEDDING_MODEL": "custom/provider-a"},
    )

    contract = stack_options["default_model_selections"]
    assert contract["LITELLM_EMBEDDING_MODEL"] == "custom/provider-b"
    assert contract["LANGMEM_EMBEDDING_MODEL"] == "custom/provider-b"
    assert contract["LANGMEM_EMBEDDING_DIM"] == "1024"


def test_embedding_dimension_text_is_restored_after_back_navigation():
    from ui.textual.screens.wizard_screen import _restored_primary_defaults
    from wizard.llm_steps import LLM_DEFAULT_EMBED_DIM_TITLE, build_default_model_steps

    step = next(
        item for item in build_default_model_steps(_default_env())
        if item.title == LLM_DEFAULT_EMBED_DIM_TITLE
    )
    default, values, restored = _restored_primary_defaults(
        step, {LLM_DEFAULT_EMBED_DIM_TITLE: "1024"}
    )

    assert default == ""
    assert values == []
    assert restored == "1024"


def test_selections_to_args_secret_keep_content_omitted():
    """A SECRET_KEEP answer for the content step must be omitted (not written to .env)."""
    from ui.textual.integration import _selections_to_args
    from ui.textual.widgets.prompt_panel import SECRET_KEEP
    from wizard.llm_steps import (
        LLM_DEFAULT_CONTENT_TITLE,
        LLM_DEFAULT_EMBED_TITLE,
        LLM_DEFAULT_VISION_TITLE,
    )

    selections = {
        LLM_DEFAULT_CONTENT_TITLE: SECRET_KEEP,   # must be omitted
        LLM_DEFAULT_EMBED_TITLE: "ollama/nomic-embed-text",
        LLM_DEFAULT_VISION_TITLE: SECRET_KEEP,    # must be omitted
        "Base port  ·  range": "",
        "Cold start  ·  rebuild": "no",
        "Hosts setup  ·  /etc/hosts": "default",
        "Confirm  ·  launch the stack": "no",
    }
    _, stack_options = _selections_to_args(
        selections, [], current_base_port=63000, env_vars={},
    )
    dms = stack_options["default_model_selections"]
    assert "LITELLM_DEFAULT_MODEL" not in dms, (
        "SECRET_KEEP content answer must not write LITELLM_DEFAULT_MODEL"
    )
    assert "LITELLM_VISION_MODEL" not in dms, (
        "SECRET_KEEP vision answer must not write LITELLM_VISION_MODEL"
    )
    # Embed should still be present
    assert dms.get("LITELLM_EMBEDDING_MODEL") == "ollama/nomic-embed-text"


def test_selections_to_args_none_steps_omitted():
    """When the default-model steps were never visited (None in selections),
    no model-contract keys should appear in default_model_selections."""
    from ui.textual.integration import _selections_to_args

    selections = {
        "Base port  ·  range": "",
        "Cold start  ·  rebuild": "no",
        "Hosts setup  ·  /etc/hosts": "default",
        "Confirm  ·  launch the stack": "no",
    }
    _, stack_options = _selections_to_args(
        selections, [], current_base_port=63000, env_vars={},
    )
    dms = stack_options["default_model_selections"]
    assert "LITELLM_DEFAULT_MODEL" not in dms
    assert "LITELLM_EMBEDDING_MODEL" not in dms
    assert "LANGMEM_EMBEDDING_DIM" not in dms
    assert "LITELLM_VISION_MODEL" not in dms


# ── test 8: skip_if_prev for content/embedding when no LLM active ────────────

def test_skip_if_prev_content_skips_when_no_llm_active():
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_CONTENT_TITLE

    env = {
        "LLM_PROVIDER_SOURCE": "none",
        "OLLAMA_USER_MODELS": "",
        "LITELLM_EMBEDDING_MODEL": "",
        "CLOUD_OPENAI_SOURCE": "disabled",
        "OPENAI_API_KEY": "",
        "CLOUD_ANTHROPIC_SOURCE": "disabled",
        "ANTHROPIC_API_KEY": "",
        "CLOUD_OPENROUTER_SOURCE": "disabled",
        "OPENROUTER_API_KEY": "",
    }
    steps = build_default_model_steps(env)
    content_step = next(s for s in steps if s.title == LLM_DEFAULT_CONTENT_TITLE)
    assert content_step.skip_if_prev is not None

    # No LLM active → skip_if_prev must return True
    no_llm_selections = {"LLM Engine  ·  source": "none"}
    assert content_step.skip_if_prev(no_llm_selections), (
        "content step must be skipped when no LLM provider is active"
    )


def test_skip_if_prev_embed_skips_when_no_llm_active():
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_EMBED_TITLE

    env = {
        "LLM_PROVIDER_SOURCE": "none",
        "OLLAMA_USER_MODELS": "",
        "LITELLM_EMBEDDING_MODEL": "",
        "CLOUD_OPENAI_SOURCE": "disabled",
        "OPENAI_API_KEY": "",
        "CLOUD_ANTHROPIC_SOURCE": "disabled",
        "ANTHROPIC_API_KEY": "",
        "CLOUD_OPENROUTER_SOURCE": "disabled",
        "OPENROUTER_API_KEY": "",
    }
    steps = build_default_model_steps(env)
    embed_step = next(s for s in steps if s.title == LLM_DEFAULT_EMBED_TITLE)
    assert embed_step.skip_if_prev is not None

    no_llm_selections = {"LLM Engine  ·  source": "none"}
    assert embed_step.skip_if_prev(no_llm_selections), (
        "embedding step must be skipped when no LLM provider is active"
    )


def test_skip_if_prev_content_not_skipped_when_ollama_active():
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_CONTENT_TITLE

    env = _default_env()
    steps = build_default_model_steps(env)
    content_step = next(s for s in steps if s.title == LLM_DEFAULT_CONTENT_TITLE)
    assert content_step.skip_if_prev is not None

    ollama_selections = {"LLM Engine  ·  source": "ollama-container-cpu"}
    # Must NOT skip when Ollama is active
    assert not content_step.skip_if_prev(ollama_selections), (
        "content step must NOT be skipped when Ollama is active"
    )


# ── REGRESSION TEST: _load_current_step dispatches options_provider for kind="options" ──────
#
# This test drives the ACTUAL _load_current_step dispatch code path in
# WizardScreen. Without Fix 1 (the kind="options" synchronous dispatch block),
# _load_current_step falls through to ``live_options = self._provider_cache.get(
# self._step_index, original.options)`` without ever calling the provider —
# so original.options (the placeholder []) is used and the picker is empty.
#
# We exercise this via a minimal stub of the WizardScreen state (no Textual
# app or event loop needed): we copy _load_current_step's logic onto a simple
# namespace and assert that after the call, _provider_cache[step_index] is
# non-empty for a kind="options" step with an options_provider.


def test_load_current_step_dispatches_options_provider_for_kind_options():
    """_load_current_step must populate _provider_cache for kind='options' steps
    that carry an options_provider, so the rendered options list is non-empty.

    This test FAILS without Fix 1 (the synchronous dispatch block for
    kind='options') and PASSES with it.
    """
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_CONTENT_TITLE
    from ui.textual.screens.wizard_screen import WizardScreen

    env = _default_env()
    steps = build_default_model_steps(env)
    content_step = next(s for s in steps if s.title == LLM_DEFAULT_CONTENT_TITLE)

    # Verify the step has the right shape for this test to be meaningful.
    assert content_step.kind == "options"
    assert content_step.options_provider is not None
    assert content_step.options == [], "placeholder options must be empty before dispatch"

    # Build a minimal namespace that satisfies _load_current_step's attribute
    # accesses without a real Textual app/event-loop.
    class _FakeScreen:
        _steps = [content_step]
        _step_index = 0
        _provider_done: dict = {}
        _provider_cache: dict = {}
        _selections: dict = {}
        _rendered_options = None

        def _advance_past_skipped(self, direction):
            # content_step.skip_if_prev needs at least one LLM active to NOT skip;
            # inject ollama-active selection so the step isn't bypassed.
            self._selections = _ollama_selections("qwen3.8:latest,nomic-embed-text")

        def _render_step(self, original, *, options=None, is_loading=False):
            self._rendered_options = options

        def run_worker(self, *args, **kwargs):
            raise AssertionError("run_worker must NOT be called for kind='options' steps")

    fake = _FakeScreen()
    fake._provider_done, fake._provider_cache, fake._selections = {}, {}, {}
    footer_updates = []
    fake._footer = SimpleNamespace(update_hints=footer_updates.append)
    fake._footer_hints = lambda: [("enter", "next")]
    WizardScreen._load_current_step(fake)

    cached = fake._provider_cache[fake._step_index]
    assert len(cached) > 0, (
        "options_provider must return non-empty options for the Ollama config; "
        f"got {cached!r}"
    )
    assert len(fake._rendered_options) > 0, (
        "_render_step was called with empty options — provider was not dispatched"
    )
    assert footer_updates == [[("enter", "next")]], (
        "_load_current_step must refresh prompt-specific footer hints after rendering"
    )


# ── REGRESSION (#4): empty-options steps must be SKIPPED, not stranded ────────
#
# A kind="options" step with zero options traps the user: selected_option is
# None, so Enter is a silent no-op (only Esc/Ctrl+Q escape). skip_if_prev must
# skip content/embedding when the active provider contributes no model of that
# category — not just when no provider is active at all.

def test_skip_if_prev_content_skips_when_active_but_no_content_models():
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_CONTENT_TITLE

    steps = build_default_model_steps(_default_env())
    content_step = next(s for s in steps if s.title == LLM_DEFAULT_CONTENT_TITLE)
    # Ollama active, but ONLY an embedding model selected -> zero content options.
    embed_only = _ollama_selections("nomic-embed-text")
    assert content_step.options_provider(embed_only) == [], "precondition: no content options"
    assert content_step.skip_if_prev(embed_only), (
        "content step must be skipped when the active provider has no content models "
        "(else it renders an empty, stuck prompt)"
    )


def test_skip_if_prev_embed_skips_when_active_but_no_embed_models():
    from wizard.llm_steps import (
        build_default_model_steps,
        LLM_DEFAULT_EMBED_TITLE,
        cloud_models_title,
        cloud_secret_title,
    )
    from utils.llm_catalog import cloud_entries

    openai_model = cloud_entries("openai")[0].name  # a chat model (see test 5)
    env = {
        "LLM_PROVIDER_SOURCE": "none", "OLLAMA_USER_MODELS": "",
        "LITELLM_EMBEDDING_MODEL": "",
        "CLOUD_OPENAI_SOURCE": "enabled", "OPENAI_API_KEY": "sk-test",
        "OPENAI_USER_MODELS": openai_model,
        "CLOUD_ANTHROPIC_SOURCE": "disabled", "ANTHROPIC_API_KEY": "",
        "CLOUD_OPENROUTER_SOURCE": "disabled", "OPENROUTER_API_KEY": "",
    }
    steps = build_default_model_steps(env)
    embed_step = next(s for s in steps if s.title == LLM_DEFAULT_EMBED_TITLE)
    selections = {
        "LLM Engine  ·  source": "none",
        cloud_secret_title("OpenAI"): "sk-test",
        cloud_models_title("OpenAI"): openai_model,
    }
    assert embed_step.options_provider(selections) == [], "precondition: no embed options"
    assert embed_step.skip_if_prev(selections), (
        "embedding step must be skipped for a cloud chat-only setup with no embedding model"
    )


# ── REGRESSION (#5): vision step pre-selects the saved model, doesn't wipe ────

def test_vision_default_is_saved_value_on_rerun():
    """The old code hardcoded default_value='' (the none/skip sentinel), so a
    re-run with a saved LITELLM_VISION_MODEL silently wiped it on Enter."""
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_VISION_TITLE

    env = _default_env()
    env["LITELLM_VISION_MODEL"] = "ollama/llava:latest"
    steps = build_default_model_steps(env)
    vision_step = next(s for s in steps if s.title == LLM_DEFAULT_VISION_TITLE)
    assert vision_step.default_value == "ollama/llava:latest", (
        f"vision default must pre-select the saved model, got {vision_step.default_value!r}"
    )


def test_vision_default_empty_on_fresh_setup():
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_VISION_TITLE

    env = _default_env()  # no LITELLM_VISION_MODEL key
    steps = build_default_model_steps(env)
    vision_step = next(s for s in steps if s.title == LLM_DEFAULT_VISION_TITLE)
    assert vision_step.default_value == "", (
        f"fresh setup must default to none/skip, got {vision_step.default_value!r}"
    )


@pytest.mark.parametrize(
    "verdict, saved_source, routed",
    [
        ("<KEEP>", "disabled", False),   # #1183: a saved key no longer promotes
        ("<DISABLE>", "enabled", False),
        ("<ENABLE>", "disabled", True),
        ("<KEEP>", "enabled", True),
        (None, "disabled", False),
    ],
)
def test_only_routed_cloud_providers_count_as_active(verdict, saved_source, routed):
    """The default-model pickers offer a cloud provider only if the launch
    will route it — the same verdict ``resolve_secret_verdict`` writes."""
    from wizard.llm_steps import (
        build_default_model_steps,
        LLM_DEFAULT_CONTENT_TITLE,
        cloud_secret_title,
    )

    env = {
        **_default_env(),
        "LLM_PROVIDER_SOURCE": "none",
        "OLLAMA_USER_MODELS": "",
        "CLOUD_OPENAI_SOURCE": saved_source,
        "OPENAI_API_KEY": "sk-saved",
        "OPENAI_USER_MODELS": "gpt-5",
    }
    content = next(
        s for s in build_default_model_steps(env)
        if s.title == LLM_DEFAULT_CONTENT_TITLE
    )
    selections = {"LLM Engine  ·  source": "none"}
    if verdict is not None:
        selections[cloud_secret_title("OpenAI")] = verdict

    assert content.skip_if_prev(selections) is (not routed)


def test_cloud_only_cli_launch_repoints_inactive_ollama_defaults(tmp_path, capsys):
    """`.env.example` ships ollama/* defaults; a --llm-provider-source none
    launch (no wizard) kept them, so every default chat and embedding call
    named a model LiteLLM never registered."""
    from start import AtlasStarter

    (tmp_path / ".env").write_text(
        "LLM_PROVIDER_SOURCE=none\n"
        "CLOUD_OPENAI_SOURCE=enabled\nOPENAI_API_KEY=sk-test\nOPENAI_USER_MODELS=\n"
        "LITELLM_DEFAULT_MODEL=ollama/qwen3.8:latest\n"
        "LITELLM_VISION_MODEL=ollama/qwen3.8:latest\n"
        "LITELLM_EMBEDDING_MODEL=ollama/nomic-embed-text\n"
        "LANGMEM_EMBEDDING_MODEL=\nLANGMEM_EMBEDDING_DIM=768\n",
        encoding="utf-8",
    )
    (tmp_path / ".env.example").write_text("BASE_PORT=63000\n", encoding="utf-8")
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    starter = AtlasStarter()
    starter.config_parser.root_dir = tmp_path
    starter.config_parser.env_file_path = tmp_path / ".env"
    starter.source_override_manager.config_parser = starter.config_parser

    assert starter.reconcile_default_models() is True

    env = starter.config_parser.parse_env_file()
    assert not env["LITELLM_DEFAULT_MODEL"].startswith("ollama/")
    assert not env["LITELLM_EMBEDDING_MODEL"].startswith("ollama/")
    from utils.model_resolver import dim_for_model_id
    assert env["LANGMEM_EMBEDDING_DIM"] == str(dim_for_model_id(env["LITELLM_EMBEDDING_MODEL"]))
    assert "Ollama is not enabled" in capsys.readouterr().out


def test_no_embedding_provider_warns_about_the_backend_and_names_the_fix(capsys):
    """The old warning named failed calls only; the Backend restart-looped (#2446)."""
    from start import _default_model_replacements

    updates, reasons = _default_model_replacements({
        "LLM_PROVIDER_SOURCE": "none", "LOCAL_LLM_ATTACH_SOURCE": "localhost",
        "LOCAL_LLM_ATTACH_MODEL": "my-model",
        "LITELLM_EMBEDDING_MODEL": "ollama/nomic-embed-text",
    })
    assert "LITELLM_EMBEDDING_MODEL" in reasons and "LITELLM_EMBEDDING_MODEL" not in updates
    warning = capsys.readouterr().out
    assert "Backend restarts" in warning and "set LANGMEM_ENABLED=false" in warning


def test_ollama_engine_keeps_its_default_models(tmp_path):
    from start import AtlasStarter

    (tmp_path / ".env").write_text(
        "LLM_PROVIDER_SOURCE=ollama-container-cpu\n"
        "LITELLM_DEFAULT_MODEL=ollama/qwen3.8:latest\n", encoding="utf-8",
    )
    starter = AtlasStarter()
    starter.config_parser.env_file_path = tmp_path / ".env"
    assert starter.reconcile_default_models() is True
    assert starter.config_parser.parse_env_file()["LITELLM_DEFAULT_MODEL"] == "ollama/qwen3.8:latest"


def _reconcile_starter(tmp_path, env_text: str):
    from start import AtlasStarter

    (tmp_path / ".env").write_text(env_text, encoding="utf-8")
    (tmp_path / ".env.example").write_text("BASE_PORT=63000\n", encoding="utf-8")
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    starter = AtlasStarter()
    starter.config_parser.root_dir = tmp_path
    starter.config_parser.env_file_path = tmp_path / ".env"
    starter.source_override_manager.config_parser = starter.config_parser
    return starter


def test_reconcile_aligns_to_a_deliberate_langmem_override(tmp_path):
    """A pinned non-Ollama LANGMEM override used to make the reconcile
    raise "must be explicitly aligned" and abort the launch."""
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=none\n"
        "CLOUD_OPENAI_SOURCE=enabled\nOPENAI_API_KEY=sk-test\nOPENAI_USER_MODELS=gpt-5,text-embedding-3-small\n"
        "LITELLM_DEFAULT_MODEL=ollama/qwen3.8:latest\n"
        "LITELLM_EMBEDDING_MODEL=ollama/nomic-embed-text\n"
        "LANGMEM_EMBEDDING_MODEL=text-embedding-3-small\nLANGMEM_EMBEDDING_DIM=768\n",
    )

    assert starter.reconcile_default_models() is True

    env = starter.config_parser.parse_env_file()
    assert env["LITELLM_EMBEDDING_MODEL"] == "text-embedding-3-small"
    assert env["LANGMEM_EMBEDDING_MODEL"] == "text-embedding-3-small"


def test_reconcile_repoints_a_stale_langmem_override_to_the_active_pair(tmp_path):
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=none\n"
        "CLOUD_OPENAI_SOURCE=enabled\nOPENAI_API_KEY=sk-test\nOPENAI_USER_MODELS=gpt-5,text-embedding-3-small\n"
        "LITELLM_EMBEDDING_MODEL=text-embedding-3-small\n"
        "LANGMEM_EMBEDDING_MODEL=ollama/nomic-embed-text\nLANGMEM_EMBEDDING_DIM=768\n",
    )

    assert starter.reconcile_default_models() is True

    env = starter.config_parser.parse_env_file()
    assert env["LANGMEM_EMBEDDING_MODEL"] == "text-embedding-3-small"
    from utils.model_resolver import dim_for_model_id
    assert env["LANGMEM_EMBEDDING_DIM"] == str(dim_for_model_id("text-embedding-3-small"))


def test_reconcile_writes_no_blank_models_without_a_capable_provider(tmp_path, capsys):
    """Blanks were refilled from .env.example by the end-of-run backfill in
    the same launch, so writing them only produced noise."""
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=none\n"
        "LITELLM_DEFAULT_MODEL=ollama/qwen3.8:latest\n"
        "LITELLM_VISION_MODEL=ollama/qwen3.8:latest\n",
    )

    assert starter.reconcile_default_models() is True

    env = starter.config_parser.parse_env_file()
    assert env["LITELLM_DEFAULT_MODEL"] == "ollama/qwen3.8:latest"
    assert "(none)" not in capsys.readouterr().out


def test_reconcile_judges_providers_by_this_runs_sources(tmp_path):
    """A stale LITELLM_*_ENABLED from a previous run must not decide: the
    flags are rewritten only after the reconcile step."""
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=none\n"
        "CLOUD_OPENAI_SOURCE=disabled\nLITELLM_OPENAI_ENABLED=true\n"
        "OPENAI_API_KEY=sk-test\nOPENAI_USER_MODELS=\n"
        "LITELLM_DEFAULT_MODEL=ollama/qwen3.8:latest\n",
    )

    assert starter.reconcile_default_models() is True
    assert starter.config_parser.parse_env_file()["LITELLM_DEFAULT_MODEL"] == "ollama/qwen3.8:latest"


def test_reconcile_never_aborts_on_an_inconsistent_embedding_contract(tmp_path, capsys):
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=none\n"
        "LITELLM_EMBEDDING_MODEL=custom/embedder-x\n"
        "LANGMEM_EMBEDDING_MODEL=ollama/nomic-embed-text\nLANGMEM_EMBEDDING_DIM=1024\n",
    )

    assert starter.reconcile_default_models() is True
    assert "WARNING: default models left unchanged" in capsys.readouterr().out


def test_content_default_is_saved_value_on_rerun():
    """Same as vision: default_value=None selected option 0, so Enter on a
    re-run replaced a saved LITELLM_DEFAULT_MODEL with the top-ranked model."""
    from wizard.llm_steps import build_default_model_steps, LLM_DEFAULT_CONTENT_TITLE

    env = {
        "LLM_PROVIDER_SOURCE": "ollama-container-cpu",
        "OLLAMA_USER_MODELS": "qwen3.8:latest",
        "LITELLM_DEFAULT_MODEL": "ollama/qwen3.8:latest",
    }
    steps = build_default_model_steps(env)
    content = next(s for s in steps if s.title == LLM_DEFAULT_CONTENT_TITLE)
    # A value the picker really offers (cloud ids are bare, e.g. gpt-4o).
    assert content.default_value == "ollama/qwen3.8:latest"
    blank = build_default_model_steps({**env, "LITELLM_DEFAULT_MODEL": ""})
    assert next(s for s in blank if s.title == LLM_DEFAULT_CONTENT_TITLE).default_value is None


def test_corrected_catalog_dimension_reaches_an_existing_env(tmp_path, capsys):
    # qwen3-embedding:0.6b was catalogued as 1536 (it emits 1024); a launch
    # without the wizard must follow the corrected value.
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=ollama-container-cpu\n"
        "LITELLM_EMBEDDING_MODEL=ollama/qwen3-embedding:0.6b\n"
        "LANGMEM_EMBEDDING_DIM=1536\n",
    )
    assert starter.reconcile_default_models() is True
    assert starter.config_parser.parse_env_file()["LANGMEM_EMBEDDING_DIM"] == "1024"
    assert "1536 -> 1024" in capsys.readouterr().out


def test_catalog_dimension_repair_runs_when_a_chat_default_also_moves(tmp_path, capsys):
    """Repointing an unrouted chat default skipped the dimension repair, so the
    Backend ran that launch against the stale 1536 contract."""
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=ollama-container-cpu\n"
        "LITELLM_DEFAULT_MODEL=ollama/retired-model:1b\n"
        "LITELLM_EMBEDDING_MODEL=ollama/qwen3-embedding:0.6b\n"
        "LANGMEM_EMBEDDING_MODEL=ollama/qwen3-embedding:0.6b\n"
        "LANGMEM_EMBEDDING_DIM=1536\n",
    )
    assert starter.reconcile_default_models() is True
    env = starter.config_parser.parse_env_file()
    assert env["LITELLM_DEFAULT_MODEL"] != "ollama/retired-model:1b"
    assert env["LANGMEM_EMBEDDING_DIM"] == "1024"
    assert "1536 -> 1024" in capsys.readouterr().out


def test_custom_embedding_dimension_is_left_alone(tmp_path):
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=ollama-container-cpu\n"
        "LITELLM_EMBEDDING_MODEL=custom/acme-embedder\n"
        "LANGMEM_EMBEDDING_DIM=384\n",
    )
    assert starter.reconcile_default_models() is True
    assert starter.config_parser.parse_env_file()["LANGMEM_EMBEDDING_DIM"] == "384"


# ─── defaults are checked against the routed model set (#1359) ───────────


def test_a_default_on_a_disabled_cloud_provider_moves_to_the_resolver_pick(tmp_path, capsys):
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=none\n"
        "CLOUD_OPENAI_SOURCE=disabled\nOPENAI_API_KEY=sk-test\n"
        "CLOUD_ANTHROPIC_SOURCE=enabled\nANTHROPIC_API_KEY=sk-ant\n"
        "LITELLM_DEFAULT_MODEL=openai/gpt-5\n",
    )
    from utils.model_resolver import resolved_defaults

    assert starter.reconcile_default_models() is True

    env = starter.config_parser.parse_env_file()
    expected = resolved_defaults({**env, "LITELLM_ANTHROPIC_ENABLED": "true"})["LITELLM_DEFAULT_MODEL"]
    assert env["LITELLM_DEFAULT_MODEL"] == expected and expected
    assert "(OpenAI is not enabled)" in capsys.readouterr().out


def test_an_ollama_default_is_kept_only_while_it_is_registered(tmp_path):
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=ollama-container-cpu\nOLLAMA_USER_MODELS=qwen3:8b\n"
        "LITELLM_DEFAULT_MODEL=ollama/llama3:70b\nLITELLM_VISION_MODEL=ollama/qwen3:8b\n",
    )

    assert starter.reconcile_default_models() is True

    env = starter.config_parser.parse_env_file()
    assert env["LITELLM_DEFAULT_MODEL"] != "ollama/llama3:70b"  # not pulled, not registered
    assert env["LITELLM_VISION_MODEL"] == "ollama/qwen3:8b"  # routed: never overwritten


def test_a_routed_cloud_default_and_a_consumer_model_are_never_overwritten(tmp_path):
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=none\n"
        "CLOUD_OPENAI_SOURCE=enabled\nOPENAI_API_KEY=sk-test\nOPENAI_USER_MODELS=gpt-5,gpt-5-mini\n"
        "LITELLM_DEFAULT_MODEL=gpt-5-mini\nLITELLM_VISION_MODEL=acme-consumer-model\n",
    )

    assert starter.reconcile_default_models() is True

    env = starter.config_parser.parse_env_file()
    assert (env["LITELLM_DEFAULT_MODEL"], env["LITELLM_VISION_MODEL"]) == ("gpt-5-mini", "acme-consumer-model")


def test_defaults_the_repair_must_not_move(tmp_path, capsys):
    """The managed vLLM Metal model is routed under an `openai/...` id; an
    unkeyed provider is fixed by its key, not by re-embedding memory."""
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=none\nCLOUD_ANTHROPIC_SOURCE=enabled\nANTHROPIC_API_KEY=sk-ant\n"
        "VLLM_METAL_SOURCE=managed-localhost\nVLLM_METAL_MODEL=openai/gpt-oss-20b\n"
        "CLOUD_OPENAI_SOURCE=enabled\nOPENAI_API_KEY=\n"
        "LITELLM_DEFAULT_MODEL=openai/gpt-oss-20b\nLITELLM_EMBEDDING_MODEL=text-embedding-3-large\n",
    )

    assert starter.reconcile_default_models() is True

    env = starter.config_parser.parse_env_file()
    assert env["LITELLM_DEFAULT_MODEL"] == "openai/gpt-oss-20b"
    assert env["LITELLM_EMBEDDING_MODEL"] == "text-embedding-3-large"


def test_the_attached_host_servers_model_is_a_valid_default(tmp_path):
    starter = _reconcile_starter(
        tmp_path,
        "LLM_PROVIDER_SOURCE=none\nLOCAL_LLM_ATTACH_SOURCE=localhost\n"
        "LOCAL_LLM_ATTACH_MODEL=openai/gpt-oss-20b\nLITELLM_DEFAULT_MODEL=openai/gpt-oss-20b\n",
    )

    assert starter.reconcile_default_models() is True
    assert starter.config_parser.parse_env_file()["LITELLM_DEFAULT_MODEL"] == "openai/gpt-oss-20b"


def test_a_stale_default_with_no_replacement_is_reported(tmp_path, capsys):
    starter = _reconcile_starter(
        tmp_path, "LLM_PROVIDER_SOURCE=none\nCLOUD_OPENAI_SOURCE=disabled\nLITELLM_DEFAULT_MODEL=gpt-5\n",
    )

    assert starter.reconcile_default_models() is True

    assert starter.config_parser.parse_env_file()["LITELLM_DEFAULT_MODEL"] == "gpt-5"
    assert "LITELLM_DEFAULT_MODEL=gpt-5 is not routed (OpenAI is not enabled)" in capsys.readouterr().out
