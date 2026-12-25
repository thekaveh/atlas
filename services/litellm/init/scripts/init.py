#!/usr/bin/env python3
"""
services/litellm/init/scripts/init.py — provision the LiteLLM Postgres
database and render ``volumes/litellm/config.yaml`` from the active model
set computed by ``model_resolver`` (YAML catalogs + env vars).

Replaces the previous alpine + ensure-litellm-db.sh approach. The
existing shell script only handled DB creation; this Python script
also renders the config.yaml that LiteLLM reads at startup.

Order of operations:
  1. Wait for Postgres to be reachable.
  2. CREATE DATABASE for LiteLLM's own Prisma schema if not present
     (LiteLLM's recommended layout — separate logical DB on the same
     server as Supabase).
  3. Compute the active model set via ``model_resolver.active_models()``
     (reads YAML catalogs + env vars — no DB query needed).
  4. For host-side Ollama sources with ``OLLAMA_AUTO_IMPORT_LOCAL_MODELS``
     enabled, also fetch ``/api/tags`` from the upstream to union in any
     locally-pulled models not in the curated catalog.
  5. Render config.yaml with model_list entries built per-provider
     and the standard settings block.
  6. Write to ``/litellm-config/config.yaml`` (host bind mount →
     ``volumes/litellm/config.yaml``). The file is OVERWRITTEN every
     run — env vars / YAML catalogs are the editable surface.

The host-side stub generator
(``bootstrapper/utils/litellm_config_generator.py``) checks our
sentinel header before clobbering this file with a fresh stub, but
the asymmetry is intentional: this script is authoritative for the
real config, so it always writes; the host generator is the polite
one that defers when our output is present.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable

import yaml

# Operator hint for every missing-catalog exit: the mount lives in the
# litellm-init service of services/litellm/compose.yml.
_CATALOG_MOUNT_HINT = (
    "the ``../../bootstrapper/utils:/catalog:ro`` bind mount is missing or "
    "misconfigured. Check the litellm-init service block in "
    "services/litellm/compose.yml."
)


def _load_shared_settings():
    """Import ``litellm_settings`` from the bind-mounted /catalog dir.

    Sibling mount of /scripts (see services/litellm/compose.yml). Register in sys.modules before
    exec_module so dataclass / future-annotations machinery resolves
    cleanly.

    Fails loudly when the bind mount is misconfigured: a silent fallback
    that duplicates ``litellm_settings.base_settings()`` here would
    eventually drift, and a missing mount means the operator's
    services/litellm/compose.yml needs fixing — surfacing it now is more honest
    than papering over it.
    """
    path = _catalog_dir() / "litellm_settings.py"
    if not path.exists():
        sys.exit(f"❌ {path} not found — {_CATALOG_MOUNT_HINT}")
    spec = importlib.util.spec_from_file_location("litellm_settings", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["litellm_settings"] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module.base_settings(os.environ)


# ─── env ──────────────────────────────────────────────────────────────

# DB credentials — used ONLY by ensure_litellm_db() (CREATE DATABASE).
# No longer used to query public.llms; the active model set now comes
# from model_resolver (YAML catalogs + env) instead.
PG_HOST = os.environ.get("PGHOST", "supabase-db")
PG_PORT = int(os.environ.get("PGPORT", "5432"))
PG_USER = os.environ.get("PGUSER", "postgres")
PG_PASSWORD = os.environ.get("PGPASSWORD", "")
LITELLM_DB_NAME = os.environ.get("LITELLM_DB_NAME", "litellm")

LITELLM_OLLAMA_UPSTREAM = os.environ.get("LITELLM_OLLAMA_UPSTREAM", "http://ollama:11434").strip()

# Hermes Agent — appended as a `hermes-agent` model_list entry when
# HERMES_SOURCE != disabled. Hermes is a *runtime* (programmable agent
# loop), not a model provider, so it's deliberately kept out of the
# llm_catalog YAML taxonomy and stitched in here. Open WebUI,
# n8n, backend, jupyterhub all see it for free via LiteLLM.
HERMES_SOURCE = os.environ.get("HERMES_SOURCE", "disabled").strip().lower()
HERMES_ENDPOINT = os.environ.get("HERMES_ENDPOINT", "").strip()

CONFIG_OUT = Path(os.environ.get("LITELLM_CONFIG_OUT", "/litellm-config/config.yaml"))

# Consumer-owned model rows (#411) — a bootstrapper-generated, fully-resolved
# YAML file (``model_list: [...]``) written under the shared /litellm-config
# mount. Atlas resolves ownership + api_base + secret references host-side, so
# init.py only *merges* the rows; it never resolves templates or credentials.
# Default lives in the same bind mount as CONFIG_OUT — no extra mount needed.
CONSUMER_MODELS_FILE = Path(
    os.environ.get(
        "LITELLM_CONSUMER_MODELS_FILE", "/litellm-config/consumer-models.yaml"
    )
)


# ─── DB connection ────────────────────────────────────────────────────
# NOTE: psycopg2 is imported lazily inside ensure_litellm_db() so that
# tests (and the resolver path) can load this module without needing
# the psycopg2-binary package from the container image.

def connect(dbname: str, autocommit: bool = False, retries: int = 30, delay: float = 2.0):
    """Connect with retry. Used ONLY for CREATE DATABASE (ensure_litellm_db).

    litellm-init no longer queries ``public.llms``; the active model set
    now comes from ``model_resolver`` instead (see ``fetch_active_models``).
    """
    import psycopg2  # noqa: PLC0415 — lazy import; not needed by resolver path

    last: Exception | None = None
    for attempt in range(retries):
        try:
            conn = psycopg2.connect(
                host=PG_HOST, port=PG_PORT, dbname=dbname,
                user=PG_USER, password=PG_PASSWORD, connect_timeout=5,
            )
            conn.autocommit = autocommit
            return conn
        except psycopg2.Error as e:
            last = e
            print(f"  ↳ DB '{dbname}' not ready (attempt {attempt + 1}/{retries}): {e}", flush=True)
            time.sleep(delay)
    sys.exit(f"❌ Could not connect to Postgres '{dbname}' after {retries} attempts: {last}")


def ensure_litellm_db() -> None:
    """CREATE DATABASE for LiteLLM if it doesn't already exist.

    Connects to the maintenance ``postgres`` DB because CREATE
    DATABASE can't run from inside the database it creates.
    """
    print(f"litellm-init: ensuring database '{LITELLM_DB_NAME}' exists", flush=True)
    conn = connect("postgres", autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s;",
                (LITELLM_DB_NAME,),
            )
            if cur.fetchone():
                print(f"  ↳ '{LITELLM_DB_NAME}' already exists", flush=True)
                return
            # CREATE DATABASE doesn't accept parameterised identifiers — quote manually.
            # LITELLM_DB_NAME is operator-controlled (.env), not user input.
            quoted = LITELLM_DB_NAME.replace('"', '""')
            cur.execute(f'CREATE DATABASE "{quoted}";')
            print(f"  ↳ created '{LITELLM_DB_NAME}'", flush=True)
    finally:
        conn.close()


# ─── catalog module loader ─────────────────────────────────────────────

def _catalog_dir() -> Path:
    """Resolve the catalog directory containing the shared bootstrapper utils,
    and make it importable.

    Search order (mirrors llm_catalog._find_models_dir's philosophy):
      1. ``ATLAS_CATALOG_DIR`` env var — test override.
      2. ``/catalog`` — the container bind-mount target (normal runtime).

    The resolved directory is also inserted onto ``sys.path`` (idempotently).
    The loaders below exec-load modules — notably ``model_resolver`` — whose
    CONTAINER code path uses loose sibling imports (``import llm_catalog``,
    ``from cloud_providers import CLOUD_PROVIDERS``) because there is no
    ``utils`` package inside ``/catalog``. ``importlib.exec_module`` does NOT
    add the module's own directory to ``sys.path``, so without this those
    fallback imports raise ``ModuleNotFoundError`` and litellm-init aborts.
    (In the bootstrapper venv ``utils`` IS a package, so the loose fallback is
    never taken — which is why this only bit the container.)

    Exits loudly when neither location exists so that misconfigured compose
    bind mounts surface immediately rather than silently yielding wrong config.
    """
    env_dir = os.environ.get("ATLAS_CATALOG_DIR")
    if env_dir:
        catalog = Path(env_dir)
    elif Path("/catalog").is_dir():
        catalog = Path("/catalog")
    else:
        sys.exit(
            "❌ /catalog not found and ATLAS_CATALOG_DIR is not set — "
            + _CATALOG_MOUNT_HINT
        )
    if catalog.is_dir() and str(catalog) not in sys.path:
        sys.path.insert(0, str(catalog))
    return catalog


def _load_catalog_module(name: str):
    """Import a module from the bind-mounted ``/catalog`` directory.

    Uses the same importlib pattern as ``_load_shared_settings`` — load the
    file at ``<catalog_dir>/<name>.py`` and register it in ``sys.modules`` so
    intra-module imports (e.g. ``model_resolver`` → ``llm_catalog``) resolve
    cleanly against the same instances.

    The catalog directory is resolved by ``_catalog_dir()``:
      • In the container it is ``/catalog`` (the bind mount).
      • In tests it is the path set by ``ATLAS_CATALOG_DIR`` (pointing at
        ``bootstrapper/utils``), so the same modules are exercised without
        needing a running container.

    Exits loudly when the catalog is misconfigured: a silent fallback would
    hide operator errors that must be fixed in compose.yml.
    """
    if name in sys.modules:
        return sys.modules[name]
    catalog = _catalog_dir()
    path = catalog / f"{name}.py"
    if not path.exists():
        sys.exit(f"❌ {path} not found — {_CATALOG_MOUNT_HINT}")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


# ─── config rendering ─────────────────────────────────────────────────

def _maybe_fetch_ollama_tags() -> list[str] | None:
    """For host-side Ollama sources with auto-import enabled, query the
    upstream ``/api/tags`` so host-pulled models (beyond the curated
    catalog) land in the config.

    Returns ``None`` (skip auto-import) for container sources or when
    ``OLLAMA_AUTO_IMPORT_LOCAL_MODELS`` is not truthy.  Gating rules:
      • ``LLM_PROVIDER_SOURCE`` must start with ``ollama-localhost``
      • ``OLLAMA_AUTO_IMPORT_LOCAL_MODELS`` must be truthy

    Uses ``/catalog/ollama_discovery.py`` (the same module the wizard's
    ollama_discovery use) so discovery behaviour is consistent.
    Returns an empty list (not None) on fetch failure — resolver treats
    an empty list the same as no auto-import.
    """
    source = os.environ.get("LLM_PROVIDER_SOURCE", "").strip().lower()
    if not source.startswith("ollama-localhost"):
        return None
    auto = os.environ.get("OLLAMA_AUTO_IMPORT_LOCAL_MODELS", "").strip().lower()
    if auto not in ("true", "1", "yes", "on", "enabled"):
        return None
    try:
        od = _load_catalog_module("ollama_discovery")
        # strict: a down or slow host daemon used to read as "0 tags" and
        # skip this warning, leaving host-tag defaults unrouted silently.
        tags = od.list_pulled_models(LITELLM_OLLAMA_UPSTREAM, timeout=10.0, strict=True)
        print(
            f"  ↳ auto-import: fetched {len(tags)} tag(s) from "
            f"{LITELLM_OLLAMA_UPSTREAM}/api/tags",
            flush=True,
        )
        return tags
    except Exception as exc:  # noqa: BLE001
        print(
            f"  ⚠ auto-import: failed to fetch /api/tags from "
            f"{LITELLM_OLLAMA_UPSTREAM}: {exc} — continuing without auto-import tags",
            flush=True,
        )
        return []


def fetch_active_models() -> list[Any]:
    """Return typed catalog entries for every active model, computed from
    the YAML catalogs + env vars via ``model_resolver`` — no DB query.

    Previously this function queried ``SELECT provider, name FROM
    public.llms WHERE active = true``.  The active model set is now
    derived entirely from the YAML catalogs (``services/ollama/models.yaml``,
    ``services/litellm/models.yaml``) and the env vars the wizard writes
    (``LLM_PROVIDER_SOURCE``, ``OLLAMA_USER_MODELS``, ``LITELLM_*_ENABLED``,
    cloud ``*_API_KEY``, etc.), making litellm-init DB-free for config
    rendering.
    """
    mr = _load_catalog_module("model_resolver")
    tags = _maybe_fetch_ollama_tags()
    return mr.active_models(os.environ, ollama_tags=tags)


_CLOUD_PROVIDERS = frozenset({"openai", "anthropic", "openrouter"})


# LiteLLM model access group holding every embedding model (#1885).
EMBEDDING_ACCESS_GROUP = "atlas-embeddings"


def _model_info(
    row: Any,
    *,
    kind: str,
    adapter: str,
    inferred_fields: list[str],
) -> dict[str, Any]:
    """Render LiteLLM-known flags plus Atlas' versioned metadata namespace."""
    capabilities = dict(getattr(row, "capabilities", {}) or {})
    # A guessed `mode` on a cloud row overrode LiteLLM's own model map: it is
    # written into litellm.model_cost, so a Responses-only model (gpt-5-pro,
    # *-codex, o3-pro, *-deep-research) lost its `responses` mode and every
    # chat call went to /v1/chat/completions and was rejected. Only a declared
    # kind, or a local provider LiteLLM's map does not know, sets it.
    info: dict[str, Any] = (
        {} if "kind" in inferred_fields and row.provider in _CLOUD_PROVIDERS else {"mode": kind}
    )
    known_flags = {
        "tools": "supports_function_calling",
        "vision": "supports_vision",
        "reasoning": "supports_reasoning",
        "structured_output": "supports_response_schema",
    }
    for capability, litellm_key in known_flags.items():
        if capability in capabilities:
            info[litellm_key] = capabilities[capability]
    dimension = getattr(row, "dim", None)
    if kind == "embedding":
        if dimension is not None:
            info["output_vector_size"] = dimension
        # Weaviate's virtual key is limited to this group, so anonymous
        # Weaviate callers cannot reach chat models or admin routes (#1885).
        info["access_groups"] = [EMBEDDING_ACCESS_GROUP]
    info["atlas_model_metadata"] = {
        "metadata_version": getattr(row, "metadata_version", None) or 0,
        "inferred": bool(inferred_fields),
        "inferred_fields": inferred_fields,
        "provider": row.provider,
        "catalog_name": row.name,
        "kind": kind,
        "adapter": adapter,
        "capabilities": capabilities,
        "recommended_roles": list(getattr(row, "recommended_roles", []) or []),
    }
    return info


def _resolved_metadata(row: Any) -> tuple[str, str, list[str]]:
    """Resolve only missing fields and reject contradictory declarations."""
    inferred_fields: list[str] = []
    kind = getattr(row, "kind", None)
    if kind is None:
        if getattr(row, "embeddings", 0) and not (
            getattr(row, "content", 0) or getattr(row, "vision", 0)
        ):
            kind = "embedding"
        else:
            kind = "embedding" if "embed" in row.name.lower() else "chat"
        inferred_fields.append("kind")

    catalog = _load_catalog_module("llm_catalog")
    required_adapter = catalog.expected_adapter(row.provider, kind)
    adapter = getattr(row, "adapter", None)
    if adapter is None:
        adapter = required_adapter or row.provider
        inferred_fields.append("adapter")
    elif required_adapter is not None and adapter != required_adapter:
        raise ValueError(
            f"{row.provider}/{row.name} provider {row.provider} requires adapter "
            f"{required_adapter} for kind {kind}; got {adapter}"
        )
    return kind, adapter, inferred_fields


def _with_provider_prefix(provider: str, name: str) -> str:
    """LiteLLM routes by the leading provider segment; add it once."""
    return name if name.startswith(f"{provider}/") else f"{provider}/{name}"


def _ollama_price_lookup() -> Callable[[str], dict[str, float]]:
    """Model name -> the prices a consumer set for that Ollama model (#2437).

    The bootstrapper checks them before it writes the variable. A value broken
    by hand costs only the price: the models still register, with a warning."""
    raw = os.environ.get("OLLAMA_CUSTOM_MODEL_PRICES", "")
    if not raw.strip():
        return lambda name: {}
    module = _load_catalog_module("ollama_prices")
    prices = module.load_prices(
        raw, lambda problem: print(f"  ⚠ OLLAMA_CUSTOM_MODEL_PRICES: {problem}", flush=True)
    )
    return lambda name: prices.get(module.tagged(name), {})


def render_model_list(active_rows: list[Any]) -> list[dict[str, Any]]:
    """Build LiteLLM's ``model_list`` from active model rows.

    Per-provider routing rules:
      • ollama       → model: ollama/{name}, api_base: $LITELLM_OLLAMA_UPSTREAM
      • openai       → model: openai/{name}, api_key: os.environ/OPENAI_API_KEY
      • anthropic    → model: anthropic/{name}, api_key: os.environ/ANTHROPIC_API_KEY
      • openrouter   → model: openrouter/{name}, api_key: os.environ/OPENROUTER_API_KEY
                       (each prefix is added only when the name lacks it)
    """
    out: list[dict[str, Any]] = []
    ollama_price = _ollama_price_lookup()
    for row in active_rows:
        provider = row.provider
        name = row.name
        legacy = getattr(row, "metadata_version", None) is None
        kind, adapter, inferred_fields = _resolved_metadata(row)
        if legacy:
            print(
                f"  ⚠ model '{provider}/{name}' is missing capability metadata; "
                "using legacy name/provider inference",
                flush=True,
            )
        elif inferred_fields:
            missing = " and ".join(inferred_fields)
            print(
                f"  ⚠ model '{provider}/{name}' is missing {missing} metadata; "
                "using provider/section inference",
                flush=True,
            )
        model_info = _model_info(
            row,
            kind=kind,
            adapter=adapter,
            inferred_fields=inferred_fields,
        )

        if provider == "ollama":
            # Register Ollama models under BOTH names so every consumer
            # path works:
            #   • ``ollama/{name}`` — historical prefixed form used by
            #     backend's ``LITELLM_EMBEDDING_MODEL``, weaviate-init's
            #     ``/shared/weaviate-config.env``, and any code that
            #     uses LiteLLM's path-style routing convention.
            #   • bare ``{name}`` — what clients like Hermes Agent send
            #     after their internal prefix-stripper treats ``ollama/``
            #     as a provider hint and removes it before forwarding.
            #     Cloud providers (openai, anthropic, openrouter) are
            #     already registered under bare names in the branches
            #     below; this keeps Ollama consistent with them.
            # Both entries point at the same upstream so latency / spend
            # tracking aren't doubled — LiteLLM just sees two model_name
            # aliases for the same backing config.
            #
            # Adapter selection — ``ollama_chat`` for chat models,
            # ``ollama`` for embeddings:
            #   • ``ollama/X``      → LiteLLM hits Ollama's
            #     /api/generate (single-prompt completion). Tool calls
            #     do not work, multi-turn chat history is flattened,
            #     and the Ollama ``think`` parameter is silently
            #     dropped — so any thinking-capable model (qwen3,
            #     gpt-oss, deepseek-r1) gets cut off mid-``<think>``
            #     and returns an empty ``content`` field via this
            #     path. This breaks Hermes, Open WebUI, n8n,
            #     jupyterhub, and backend.
            #   • ``ollama_chat/X`` → LiteLLM hits Ollama's /api/chat
            #     (real OpenAI-shaped chat completions). Tool calls,
            #     chat history, vision payloads, and the ``think``
            #     param all flow through correctly. **This is what
            #     every chat consumer expects.**
            #
            # Curated metadata is authoritative. Only metadata-free custom or
            # live-discovered models retain the warned name heuristic.
            ollama_params = {
                "model": f"{adapter}/{name}",
                "api_base": LITELLM_OLLAMA_UPSTREAM,
            }
            # LiteLLM looks a price up per deployment, so both aliases below
            # carry it.
            model_info.update(ollama_price(name))
            if legacy and kind == "chat":
                ollama_params["think"] = False
            else:
                ollama_params.update(getattr(row, "request_defaults", {}) or {})
            out.append({
                "model_name": f"ollama/{name}",
                "litellm_params": dict(ollama_params),
                "model_info": dict(model_info),
            })
            out.append({
                "model_name": name,
                "litellm_params": dict(ollama_params),
                "model_info": dict(model_info),
            })
            continue
        if provider == "openai":
            entry = {
                "model_name": name,
                "litellm_params": {
                    # Explicit provider: a bare id LiteLLM's model map does not
                    # know yet (a newly released gpt-*) fails provider lookup.
                    "model": name if name.startswith("openai/") else f"openai/{name}",
                    "api_key": "os.environ/OPENAI_API_KEY",
                },
            }
        elif provider == "anthropic":
            entry = {
                "model_name": name,
                "litellm_params": {
                    "model": _with_provider_prefix("anthropic", name),
                    "api_key": "os.environ/ANTHROPIC_API_KEY",
                },
            }
        elif provider == "openrouter":
            entry = {
                "model_name": name,
                "litellm_params": {
                    # Only the wizard adds the prefix; a bare "vendor/model"
                    # from a flag or manifest went to that vendor's API with
                    # the OpenRouter key.
                    "model": _with_provider_prefix("openrouter", name),
                    "api_key": "os.environ/OPENROUTER_API_KEY",
                },
            }
        else:
            print(f"  ⚠ skipping unknown provider '{provider}' for model '{name}'", flush=True)
            continue
        entry["model_info"] = model_info
        out.append(entry)
    return out


def hermes_model_entry() -> dict[str, Any] | None:
    """Return a model_list entry for `hermes-agent` when Hermes is alive.

    Returns None when HERMES_SOURCE is disabled OR HERMES_ENDPOINT is
    empty (which the bootstrapper sets for disabled / unresolved
    sources). Uses LiteLLM's openai-compatible passthrough — Hermes
    speaks the same /v1/chat/completions surface as OpenAI, so
    `model: openai/<name>` + `api_base` + `api_key` is sufficient.

    The leading `openai/` prefix is LiteLLM-specific routing syntax —
    Hermes itself sees the request as a normal chat-completion call.
    """
    if HERMES_SOURCE == "disabled" or not HERMES_ENDPOINT:
        return None
    # Trim trailing slash, append /v1 if not already present.
    base = HERMES_ENDPOINT.rstrip("/")
    if not base.endswith("/v1"):
        base = f"{base}/v1"
    return {
        "model_name": "hermes-agent",
        "litellm_params": {
            "model": "openai/hermes-agent",
            "api_base": base,
            "api_key": "os.environ/HERMES_API_KEY",
        },
    }


def lightrag_model_entry() -> dict[str, Any] | None:
    """Return a model_list entry for `lightrag` when LightRAG is enabled.

    Uses the `ollama_chat/` adapter: it POSTs to `<api_base>/api/chat`,
    which matches LightRAG's Ollama-compatible shim path exactly. The
    earlier `openai/` adapter targeted `<api_base>/chat/completions`, a
    path LightRAG doesn't expose — caused 404 on every query.
    """
    # Normalize like HERMES_SOURCE above — a padded/cased value must
    # not sneak a lightrag model row into /v1/models.
    if os.environ.get("LIGHTRAG_SOURCE", "disabled").strip().lower() == "disabled":
        return None
    endpoint = os.environ.get("LIGHTRAG_ENDPOINT", "")
    if not endpoint:
        return None
    return {
        "model_name": "lightrag",
        "litellm_params": {
            "model": "ollama_chat/lightrag",
            "api_base": endpoint.rstrip("/"),
            # Env directive (not a literal), like the Hermes and FAL rows:
            # config.yaml is world-readable on the host bind mount, and this
            # key authorises LightRAG's document routes (DELETE /documents).
            # The litellm server resolves it from its own environment.
            "api_key": "os.environ/LIGHTRAG_API_KEY",
        },
        "model_info": {
            "mode": "chat",
            "description": (
                "LightRAG graph-augmented RAG. Encode query mode as a prefix "
                "on the last user message: /local|/global|/hybrid|/naive|/mix|"
                "/bypass (default mix)."
            ),
        },
    }


def vllm_metal_model_entry() -> dict[str, Any] | None:
    """Return a model_list entry for the managed vLLM Metal model (#379).

    Returns None unless VLLM_METAL_SOURCE == ``managed-localhost`` AND both
    VLLM_METAL_ENDPOINT and VLLM_METAL_MODEL are non-empty (the bootstrapper
    blanks the endpoint for disabled sources). vLLM's OpenAI-compatible
    server lives at ``<endpoint>/v1``, so LiteLLM's ``openai/<model>``
    passthrough is sufficient — the same shape used for Hermes.

    The served model name IS the Hugging Face id the managed process was
    launched with (VLLM_METAL_MODEL), so the LiteLLM alias and the upstream
    model name match, keeping ``/v1/models`` honest. Env is re-read here
    (not captured at import) so the entry is unit-testable in isolation.

    The managed process binds 127.0.0.1 and runs without auth, so a
    placeholder api_key is sent (LiteLLM's openai adapter rejects an empty
    key) and ignored upstream.
    """
    if os.environ.get("VLLM_METAL_SOURCE", "disabled").strip().lower() != "managed-localhost":
        return None
    endpoint = os.environ.get("VLLM_METAL_ENDPOINT", "").strip()
    if not endpoint:
        return None
    model = os.environ.get("VLLM_METAL_MODEL", "").strip()
    if not model:
        return None
    base = endpoint.rstrip("/")
    if not base.endswith("/v1"):
        base = f"{base}/v1"
    return {
        "model_name": model,
        "litellm_params": {
            "model": f"openai/{model}",
            "api_base": base,
            "api_key": "sk-noauth",
        },
        "model_info": {
            "mode": "chat",
            "description": (
                "Managed vLLM Metal (Apple-silicon) model served on the host "
                "and fronted by LiteLLM."
            ),
        },
    }


def local_llm_attach_model_entry() -> dict[str, Any] | None:
    """Return a model_list entry for the user's own host LLM server (#1211).

    Returns None unless LOCAL_LLM_ATTACH_SOURCE == ``localhost`` and both the
    endpoint and the model are set. The alias is the server's own model id, so
    ``/v1/models`` names what is served. A key stays out of config.yaml: the
    proxy resolves the ``os.environ/`` reference at request time.
    """
    if os.environ.get("LOCAL_LLM_ATTACH_SOURCE", "disabled").strip().lower() != "localhost":
        return None
    endpoint = os.environ.get("LOCAL_LLM_ATTACH_ENDPOINT", "").strip().rstrip("/")
    model = os.environ.get("LOCAL_LLM_ATTACH_MODEL", "").strip()
    if not endpoint or not model:
        return None
    has_key = bool(os.environ.get("LOCAL_LLM_ATTACH_API_KEY", "").strip())
    return {
        "model_name": model,
        "litellm_params": {
            "model": f"openai/{model}",
            "api_base": f"{endpoint}/v1",
            # LiteLLM's openai adapter rejects an empty key.
            "api_key": "os.environ/LOCAL_LLM_ATTACH_API_KEY" if has_key else "sk-noauth",
        },
        "model_info": {
            "mode": "chat",
            "description": "Model served by the user's own OpenAI-compatible host server.",
        },
    }


def fal_model_entry() -> dict[str, Any] | None:
    """Return a model_list entry for fal.ai text→image (#515).

    Returns None unless FAL_SOURCE == ``enabled`` AND both FAL_API_KEY and
    FAL_MODEL are non-empty. Uses LiteLLM's native ``fal_ai`` image provider
    (``model: fal_ai/<fal-endpoint>``, callable at ``POST /v1/images/generations``)
    so OpenAI-shaped image clients reach fal through the one gateway.

    Scope is **text→image only**: fal image→3D and video/audio stay on the
    Backend media gateway (LiteLLM has no 3D/video modality). Env is re-read
    here (not captured at import) so the entry is unit-testable in isolation.

    The provider key is referenced as ``os.environ/FAL_AI_API_KEY`` — a directive
    the LiteLLM *server* resolves at request time (the compose fragment sets
    ``FAL_AI_API_KEY=${FAL_API_KEY}`` on the litellm container). init only needs
    to see FAL_API_KEY to decide whether to register the row.
    """
    if os.environ.get("FAL_SOURCE", "disabled").strip().lower() != "enabled":
        return None
    # Gate on key presence — the server resolves the actual value at runtime.
    if not os.environ.get("FAL_API_KEY", "").strip():
        return None
    model = os.environ.get("FAL_MODEL", "").strip()
    if not model:
        return None
    return {
        "model_name": "fal-image",
        "litellm_params": {
            "model": f"fal_ai/{model}",
            "api_key": "os.environ/FAL_AI_API_KEY",
        },
        "model_info": {
            "mode": "image_generation",
            "description": (
                "fal.ai text→image via LiteLLM's native fal_ai provider. "
                "Image→3D and video/audio remain on the Backend media gateway."
            ),
        },
    }


def tei_rerank_model_entry() -> dict[str, Any] | None:
    """Return a model_list entry for TEI reranking via LiteLLM's /v1/rerank (#516).

    Returns None unless TEI_RERANKER_SOURCE != ``disabled`` AND both
    TEI_RERANKER_ENDPOINT and TEI_RERANKER_MODEL_ID are non-empty (the
    bootstrapper blanks the endpoint for the disabled source).

    Uses LiteLLM's ``huggingface/<model>`` rerank provider pointed at the
    self-hosted TEI endpoint. This matters: the ``huggingface`` provider speaks
    TEI's native ``{query, texts}`` wire shape, whereas the ``infinity`` /
    ``jina`` / ``cohere`` prefixes send ``{query, documents}`` and would break
    against TEI (the mismatch documented in services/lightrag/service.yml). The
    result is a stack-standard, Cohere-shaped ``POST /v1/rerank`` fronting TEI —
    ``/v1/rerank`` is not an OpenAI modality, so no api_key directive is needed
    (TEI is unauthenticated in-network). Env is re-read here so the entry is
    unit-testable in isolation.
    """
    if os.environ.get("TEI_RERANKER_SOURCE", "disabled").strip().lower() == "disabled":
        return None
    endpoint = os.environ.get("TEI_RERANKER_ENDPOINT", "").strip()
    if not endpoint:
        return None
    model_id = os.environ.get("TEI_RERANKER_MODEL_ID", "").strip()
    if not model_id:
        return None
    return {
        "model_name": "tei-rerank",
        "litellm_params": {
            # `huggingface/` (NOT infinity/jina/cohere) → TEI's {query, texts}.
            "model": f"huggingface/{model_id}",
            "api_base": endpoint.rstrip("/"),
        },
        "model_info": {
            "mode": "rerank",
            "description": (
                "Cross-encoder reranking via self-hosted TEI, exposed as the "
                "stack-standard Cohere-shaped /v1/rerank through LiteLLM."
            ),
        },
    }


def load_consumer_model_rows() -> list[dict[str, Any]]:
    """Load bootstrapper-generated consumer-owned model rows (#411).

    The file is produced host-side by the Atlas consumer LiteLLM contract with
    ownership, api_base, and secret references already resolved. init.py trusts
    it (it is Atlas-owned, gitignored, regenerated every start) and only merges
    valid ``model_name`` rows. A missing/empty/malformed file is non-fatal — the
    stack and catalog rows still render — so a bad consumer artifact degrades to
    "no consumer models" rather than crashing litellm-init.
    """
    if not CONSUMER_MODELS_FILE.is_file():
        return []
    try:
        data = yaml.safe_load(CONSUMER_MODELS_FILE.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        print(
            f"  ⚠ could not parse consumer models file {CONSUMER_MODELS_FILE}: {exc} "
            "— skipping consumer model rows",
            flush=True,
        )
        return []
    if not isinstance(data, dict):
        print(
            f"  ⚠ consumer models file {CONSUMER_MODELS_FILE} is not a mapping "
            "— skipping consumer model rows",
            flush=True,
        )
        return []
    rows = data.get("model_list") or []
    if not isinstance(rows, list):
        print(
            f"  ⚠ consumer models file {CONSUMER_MODELS_FILE} model_list is not a list "
            "— skipping consumer model rows",
            flush=True,
        )
        return []
    valid: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, dict) and row.get("model_name"):
            valid.append(row)
        else:
            print(
                f"  ⚠ skipping malformed consumer model row: {row!r}",
                flush=True,
            )
    return valid


def _unique_model_names(model_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One stack row per model_name, first wins. LiteLLM load-balances rows
    sharing a name, so OPENAI_USER_MODELS=openai/gpt-5 plus the same name in
    OPENROUTER_USER_MODELS split one alias across two providers and bills
    (2026-10-08 run, cycle 54)."""
    seen: dict[str, str] = {}
    unique: list[dict[str, Any]] = []
    for entry in model_list:
        name = entry.get("model_name")
        routed = (entry.get("litellm_params") or {}).get("model")
        if name in seen:
            print(
                f"  ⚠ model '{name}' is declared twice (→ {seen[name]} and → {routed}); "
                f"keeping the first, skipping → {routed}",
                flush=True,
            )
            continue
        seen[name] = routed
        unique.append(entry)
    return unique


def render_config(active_rows: list[Any]) -> dict[str, Any]:
    """Build the complete config.yaml dict (model_list + settings).
    The settings half comes from bootstrapper/utils/litellm_settings.py
    via the bind-mounted /catalog dir — single source of truth shared
    with the bootstrapper's host-side stub writer.

    Hermes Agent and LightRAG are stitched in here (they are runtime
    services, not catalog models) — see hermes_model_entry() and
    lightrag_model_entry() for details.
    """
    model_list = render_model_list(active_rows)
    hermes_entry = hermes_model_entry()
    if hermes_entry is not None:
        model_list.append(hermes_entry)
        print(
            f"  ↳ appended hermes-agent entry → {hermes_entry['litellm_params']['api_base']}",
            flush=True,
        )
    lightrag_entry = lightrag_model_entry()
    if lightrag_entry is not None:
        model_list.append(lightrag_entry)
        print(
            f"  ↳ appended lightrag entry → {lightrag_entry['litellm_params']['api_base']}",
            flush=True,
        )
    vllm_metal_entry = vllm_metal_model_entry()
    if vllm_metal_entry is not None:
        model_list.append(vllm_metal_entry)
        print(
            f"  ↳ appended vllm-metal entry ({vllm_metal_entry['model_name']}) → "
            f"{vllm_metal_entry['litellm_params']['api_base']}",
            flush=True,
        )
    attach_entry = local_llm_attach_model_entry()
    if attach_entry is not None:
        model_list.append(attach_entry)
        print(
            f"  ↳ appended local-llm-attach entry ({attach_entry['model_name']}) → "
            f"{attach_entry['litellm_params']['api_base']}",
            flush=True,
        )
    fal_entry = fal_model_entry()
    if fal_entry is not None:
        model_list.append(fal_entry)
        print(
            f"  ↳ appended fal image entry ({fal_entry['model_name']}) → "
            f"{fal_entry['litellm_params']['model']}",
            flush=True,
        )
    tei_rerank_entry = tei_rerank_model_entry()
    if tei_rerank_entry is not None:
        model_list.append(tei_rerank_entry)
        print(
            f"  ↳ appended tei-rerank entry ({tei_rerank_entry['model_name']}) → "
            f"{tei_rerank_entry['litellm_params']['api_base']}",
            flush=True,
        )
    model_list = _unique_model_names(model_list)
    # Consumer-owned rows (#411) merge last so a downstream integration's models
    # appear in /v1/models alongside the stack's — Open WebUI, n8n, backend all
    # discover them for free. Ordering after the stack rows keeps the stack
    # deterministic; a removed manifest simply drops its rows from this file.
    #
    # Authoritative anti-hijack guard: the stack rows are rendered FIRST, so
    # ``existing`` holds every stack/catalog/ollama/hermes/lightrag model_name.
    # A consumer row whose alias collides is SKIPPED (never appended) — LiteLLM
    # treats duplicate model_names as one load-balanced deployment group, so an
    # un-skipped collision would silently route a fraction of a stack model's
    # traffic to the consumer's endpoint. Skipping here (using the ACTUAL rendered
    # set, so no drift vs a re-derivation) makes the stack row always win, even if
    # the host-side reserved-alias check was bypassed. The bootstrapper rejects
    # catalog collisions up front; this is the last-line defense in depth.
    existing = {
        row.get("model_name")
        for row in model_list
        if isinstance(row, dict) and row.get("model_name")
    }
    for row in load_consumer_model_rows():
        name = row["model_name"]
        owner = row.get("model_info", {}).get("atlas_owner", "?")
        if name in existing:
            print(
                f"  ⚠ consumer model '{name}' (owner={owner}) collides with an "
                "existing stack model — skipping to protect the stack row",
                flush=True,
            )
            continue
        existing.add(name)
        model_list.append(row)
        print(
            f"  ↳ appended consumer model '{name}' (owner={owner}) → "
            f"{row.get('litellm_params', {}).get('api_base', '?')}",
            flush=True,
        )
    return {
        "model_list": model_list,
        **_load_shared_settings(),
    }


def write_config(config: dict[str, Any]) -> None:
    # Atomic write: a crash partway through the body would leave the
    # sentinel header on disk without a model_list. The bootstrapper's
    # stub writer keys off the sentinel to decide whether to preserve
    # the file, so a torn write would persist a broken config across
    # subsequent ./start.sh runs. Write to a tmp sibling first, then
    # os.replace(): on POSIX the rename is atomic within the same
    # filesystem (the bind mount lives on a single host fs).
    CONFIG_OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = CONFIG_OUT.with_suffix(CONFIG_OUT.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        # The "Generated by litellm-init" header line is also our
        # managed-by sentinel — bootstrapper/utils/litellm_config_generator.py
        # checks for it before deciding whether to overwrite the file
        # with a stub.
        fh.write("# Generated by litellm-init/init.py from YAML catalogs via model_resolver.\n")
        fh.write("# DO NOT edit by hand — change models via the wizard or\n")
        fh.write("# OLLAMA_USER_MODELS / LITELLM_*_ENABLED env vars in .env.\n")
        fh.write("# This file is OVERWRITTEN on every ./start.sh.\n\n")
        yaml.safe_dump(config, fh, sort_keys=False, default_flow_style=False)
    os.replace(tmp_path, CONFIG_OUT)


# ─── main ─────────────────────────────────────────────────────────────

def main() -> int:
    print("litellm-init: starting", flush=True)
    print(
        f"  ↳ env: PGHOST={PG_HOST} LITELLM_DB={LITELLM_DB_NAME} "
        f"OLLAMA_UPSTREAM={LITELLM_OLLAMA_UPSTREAM} CONFIG_OUT={CONFIG_OUT} "
        f"LLM_SOURCE={os.environ.get('LLM_PROVIDER_SOURCE', '(unset)')}",
        flush=True,
    )
    try:
        ensure_litellm_db()
        rows = fetch_active_models()
        if rows:
            first = f"{rows[0].provider}/{rows[0].name}"
            last = f"{rows[-1].provider}/{rows[-1].name}"
            print(
                f"  ↳ {len(rows)} active model(s) from YAML catalogs "
                f"(first={first}, last={last})",
                flush=True,
            )
        else:
            print(
                "  ⚠ 0 active models resolved — LiteLLM will start "
                "with an empty model_list. Check LLM_PROVIDER_SOURCE, "
                "OLLAMA_USER_MODELS, and LITELLM_*_ENABLED in .env.",
                flush=True,
            )
        config = render_config(rows)
        write_config(config)
        n_entries = len(config.get("model_list", []))
        print(
            f"  ↳ wrote {CONFIG_OUT} ({n_entries} model_list entries "
            f"from {len(rows)} active model(s))",
            flush=True,
        )
    except Exception as exc:
        print(f"❌ litellm-init failed: {exc}", flush=True)
        traceback.print_exc()
        return 1
    print("litellm-init: done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
