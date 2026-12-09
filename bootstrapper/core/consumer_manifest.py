"""Consumer manifest loading for parent-owned Atlas integrations."""

from __future__ import annotations

import json
import math
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Mapping

import yaml

from services.manifests import load_yaml_strict
from utils.atomic_write import assert_safe_env_assignment, decode_env_assignment, env_lines

try:
    from utils.comfyui_custom_nodes import (
        ComfyUICustomNode,
        load_custom_nodes,
        parse_custom_nodes_strict,
    )
except ImportError:  # pragma: no cover - defensive loose-module fallback
    from comfyui_custom_nodes import (  # type: ignore[no-redef]
        ComfyUICustomNode,
        load_custom_nodes,
        parse_custom_nodes_strict,
    )


try:
    from services.managed_host import (
        HealthProbe,
        HostProcessSpec,
        ManagedHostError,
        NAME_RE as _HOST_NAME_RE,
        VenvSpec,
        split_command,
    )
except ImportError:  # pragma: no cover - defensive loose-module fallback
    from managed_host import (  # type: ignore[no-redef]
        HealthProbe,
        HostProcessSpec,
        ManagedHostError,
        NAME_RE as _HOST_NAME_RE,
        VenvSpec,
        split_command,
    )


class ConsumerManifestError(ValueError):
    """Raised when one or more consumer manifests are invalid."""


@dataclass(frozen=True)
class StorageStore:
    """One consumer-declared object store: a scoped MinIO service account
    over one primary bucket (plus optional extra buckets sharing the account).

    ``key`` is the sanitized, upper-snake identifier used for every generated
    env var (``MINIO_BUCKET_<KEY>``, ``MINIO_<KEY>_ACCESS_KEY``, …).
    ``consumer_id`` is the lower-hyphen id used as the first field of the
    ``MINIO_EXTRA_CONSUMERS`` entry (init-minio.sh policy/log name).
    """

    consumer: str
    name: str
    key: str
    consumer_id: str
    bucket: str
    extra_buckets: tuple[str, ...] = ()

    @property
    def bucket_var(self) -> str:
        return f"MINIO_BUCKET_{self.key}"

    @property
    def access_var(self) -> str:
        return f"MINIO_{self.key}_ACCESS_KEY"

    @property
    def secret_var(self) -> str:
        return f"MINIO_{self.key}_SECRET_KEY"

    def extra_bucket_var(self, index: int) -> str:
        return f"MINIO_BUCKET_{self.key}_EXTRA_{index}"

    @property
    def all_buckets(self) -> tuple[str, ...]:
        return (self.bucket, *self.extra_buckets)

    def extra_consumer_entry(self) -> str:
        """Render the init-minio.sh MINIO_EXTRA_CONSUMERS entry for this store."""
        entry = f"{self.consumer_id}:{self.bucket_var}:{self.access_var}:{self.secret_var}"
        if self.extra_buckets:
            extra_vars = ",".join(
                self.extra_bucket_var(i) for i in range(len(self.extra_buckets))
            )
            entry = f"{entry}:{extra_vars}"
        return entry


@dataclass(frozen=True)
class StorageOverlay:
    """An Atlas-generated compose overlay wiring declared storage vars into
    ``minio-init`` so the consumer never hand-writes a compose override."""

    path: Path
    content: str


@dataclass(frozen=True)
class LitellmModel:
    """One consumer-owned LiteLLM model row (#411).

    ``api_base`` is the *resolved* concrete in-network URL (Atlas endpoint
    templates already substituted); ``model`` is the OpenAI-compatible provider
    handle (``openai/<alias>``). ``api_key_var`` is a **reference** to an env var
    name — never a literal secret. ``consumer`` is the manifest-derived owner
    (non-spoofable); it is stamped into ``model_info.atlas_owner`` so a removed
    manifest can drop exactly its own rows.
    """

    consumer: str
    name: str
    api_base: str
    model: str
    api_key_var: str | None = None
    description: str | None = None
    tags: tuple[str, ...] = ()
    model_info: Mapping[str, Any] = field(default_factory=dict)

    def to_row(self) -> dict[str, Any]:
        """Render the LiteLLM ``model_list`` entry (config.yaml shape)."""
        params: dict[str, Any] = {"model": self.model, "api_base": self.api_base}
        if self.api_key_var:
            # LiteLLM resolves ``os.environ/<VAR>`` at request time (same form
            # as the stack hermes-agent row). The secret VALUE never appears here.
            params["api_key"] = f"os.environ/{self.api_key_var}"
        else:
            # A keyless openai/* row falls back to the container's
            # OPENAI_API_KEY, sending the operator's OpenAI key to the plugin;
            # pin a placeholder as the managed vLLM row does.
            params["api_key"] = "sk-noauth"
        # Ownership markers first so a consumer-supplied model_info cannot
        # override them (they are filtered out of the user block below).
        info: dict[str, Any] = {"atlas_owner": self.consumer, "atlas_managed": True}
        if self.description:
            info["description"] = self.description
        if self.tags:
            info["tags"] = list(self.tags)
        for key, value in self.model_info.items():
            if key not in ("atlas_owner", "atlas_managed"):
                info[str(key)] = value
        return {
            "model_name": self.name,
            "litellm_params": params,
            "model_info": info,
        }


@dataclass(frozen=True)
class GeneratedArtifact:
    """An Atlas-generated runtime artifact (path + content) written under the
    gitignored ``volumes/`` tree and regenerated every start (LiteLLM config,
    n8n seed plan, compose overlays, …)."""

    path: Path
    content: str


# Back-compat alias: #411 introduced this as ``LitellmArtifact``; the type is
# generic (any generated path+content artifact), so #412 reuses it under the
# neutral name while keeping the original name importable.
LitellmArtifact = GeneratedArtifact


@dataclass(frozen=True)
class N8nWebhookProbe:
    """A declared production-webhook readiness probe for a seeded workflow (#412).

    ``probe`` gates whether Atlas actually *calls* the endpoint — a GET/HEAD probe
    is safe to issue, but a POST probe can trigger workflow side effects, so it is
    opt-in (must be explicitly ``probe: true``). ``expect_status`` is the status
    that means "webhook registered / ready".
    """

    path: str
    method: str
    expect_status: int
    probe: bool


@dataclass(frozen=True)
class N8nWorkflow:
    """One consumer-owned n8n workflow to seed (#412).

    ``consumer`` is the manifest-derived owner (non-spoofable); ``id`` is a stable,
    globally-unique workflow id used as the idempotency key for import/update — so
    repeated startup never duplicates the workflow and a removed manifest drops
    only its own workflows. ``source_path`` is the resolved workflow JSON on the
    host; ``active`` is the activation policy (``fromJson`` | ``true`` | ``false``).
    """

    consumer: str
    id: str
    source_path: Path
    active: str
    checksum: str | None = None
    version: str | None = None
    webhooks: tuple[N8nWebhookProbe, ...] = ()

    @property
    def container_path(self) -> str:
        """Deterministic mount path inside the Atlas-owned n8n-seed container."""
        return f"/consumer-workflows/{self.id}.json"

    @property
    def seed_id(self) -> str:
        """The namespaced id the workflow is imported under in n8n's DB.

        The declared ``id`` is the manifest identity (globally unique across
        consumers); the imported DB id is prefixed with the Atlas-reserved
        ``atlas-consumer-`` namespace so an ``n8n import:workflow`` upsert can
        never collide with — and silently overwrite — a hand-created or
        stack-staged workflow whose id is unprefixed (e.g. ``research-simple``).
        """
        return f"{N8N_SEED_ID_NAMESPACE}{self.id}"


@dataclass(frozen=True)
class RagCorpus:
    """A RAG ingestion profile's corpus source (#413).

    Only two input modes are allowed — a consumer-mounted read-only directory
    (``mount``, a repo-relative path resolved under the backend's corpus root, so
    the ingestion API can never be pointed at an arbitrary host filesystem path)
    or a MinIO bucket/prefix (``minio``). This is the security boundary in the
    Final feasibility triage: "the API must not accept arbitrary host paths".
    """

    source: str  # "mount" | "minio"
    path: str | None = None  # mount: repo/container-relative, no leading '/' or '..'
    bucket: str | None = None  # minio
    prefix: str | None = None  # minio
    access_key_var: str | None = None  # generated from matching consumer storage
    secret_key_var: str | None = None  # generated from matching consumer storage

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"source": self.source}
        if self.source == "mount":
            out["path"] = self.path
        else:
            out["bucket"] = self.bucket
            out["prefix"] = self.prefix
            if self.access_key_var and self.secret_key_var:
                out["access_key_var"] = self.access_key_var
                out["secret_key_var"] = self.secret_key_var
        return out


@dataclass(frozen=True)
class RagChunker:
    """Chunking policy for a RAG ingestion profile (#413). ``strategy`` maps to a
    Chonkie chunker (token | recursive | semantic); room for #375 semantic."""

    strategy: str
    chunk_size: int
    overlap: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "chunk_size": self.chunk_size,
            "overlap": self.overlap,
        }


@dataclass(frozen=True)
class RagVectorTarget:
    """A vector-store write target. ``on_unavailable`` defines fail/skip semantics
    when the backend's SOURCE is disabled (never silently degrade)."""

    backend: str  # "weaviate"
    collection_prefix: str
    on_unavailable: str  # "fail" | "skip"

    def as_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "collection_prefix": self.collection_prefix,
            "on_unavailable": self.on_unavailable,
        }


@dataclass(frozen=True)
class RagGraphTarget:
    """A graph-RAG (LightRAG) write target with drain/wait + timeout."""

    backend: str  # "lightrag"
    mode: str  # "upload_documents"
    wait_for_extraction: bool
    timeout_seconds: int
    on_unavailable: str  # "fail" | "skip"

    def as_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "mode": self.mode,
            "wait_for_extraction": self.wait_for_extraction,
            "timeout_seconds": self.timeout_seconds,
            "on_unavailable": self.on_unavailable,
        }


@dataclass(frozen=True)
class RagIngestionProfile:
    """One consumer-declared, versioned RAG ingestion profile (#413).

    ``consumer`` is the manifest-derived owner (non-spoofable). ``name`` is the
    stable, globally-unique profile id a submit references. ``revision`` is a
    content hash of the normalized profile — the third field of the ingestion
    idempotency key (consumer + profile + revision + corpus digest), so a profile
    edit forces a fresh ingestion while an unchanged one dedups.
    """

    consumer: str
    name: str
    corpus: RagCorpus
    parser_order: tuple[str, ...]
    chunker: RagChunker
    vector_targets: tuple[RagVectorTarget, ...]
    graph_targets: tuple[RagGraphTarget, ...]

    def normalized(self) -> dict[str, Any]:
        """The canonical (revision-independent) profile dict the backend reads."""
        return {
            "consumer": self.consumer,
            "name": self.name,
            "corpus": self.corpus.as_dict(),
            "parser_order": list(self.parser_order),
            "chunker": self.chunker.as_dict(),
            "vector_targets": [t.as_dict() for t in self.vector_targets],
            "graph_targets": [t.as_dict() for t in self.graph_targets],
        }

    @property
    def revision(self) -> str:
        import hashlib
        import json

        payload = json.dumps(self.normalized(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class LightragQueryProfile:
    """One consumer-declared, versioned LightRAG *query* profile (#414).

    A named side-by-side query flavor (mode + retrieval bounds), distinct from the
    role-specific model *defaults* (``LIGHTRAG_EXTRACT_*`` / ``LIGHTRAG_KEYWORD_*``
    / ``LIGHTRAG_QUERY_*`` env vars): those pick which model runs each LightRAG
    role, whereas a profile bundles the per-query knobs (mode, ``top_k``,
    ``chunk_top_k``, ``max_total_tokens``, ``enable_rerank``) a caller selects by
    name for evaluation or as a UI flavor.

    ``consumer`` is the manifest-derived owner (non-spoofable). ``name`` is the
    stable, globally-unique profile id. The numeric bounds are *optional*: an
    omitted field inherits the deployment ``LIGHTRAG_QUERY_*`` env default —
    precedence is request-override > profile > service-env-default. ``mode`` has no
    env default (it is runtime-selected), so it is always explicit. ``revision`` is
    a content hash of the normalized profile so a consumer can detect a changed
    flavor without re-reading the manifest.
    """

    consumer: str
    name: str
    mode: str
    top_k: int | None = None
    chunk_top_k: int | None = None
    max_total_tokens: int | None = None
    enable_rerank: bool = False
    query_llm_model: str | None = None
    embedding_model: str | None = None
    description: str | None = None
    litellm_alias: str | None = None

    def normalized(self) -> dict[str, Any]:
        """The canonical (revision-independent) profile dict the backend reads.

        Omitted numeric bounds are left out entirely so the backend falls back to
        the deployment ``LIGHTRAG_QUERY_*`` env default (documented precedence).
        Carries no secrets — only the flavor knobs and model-name references.
        """
        data: dict[str, Any] = {
            "consumer": self.consumer,
            "name": self.name,
            "mode": self.mode,
            "enable_rerank": self.enable_rerank,
        }
        if self.top_k is not None:
            data["top_k"] = self.top_k
        if self.chunk_top_k is not None:
            data["chunk_top_k"] = self.chunk_top_k
        if self.max_total_tokens is not None:
            data["max_total_tokens"] = self.max_total_tokens
        if self.query_llm_model:
            data["query_llm_model"] = self.query_llm_model
        if self.embedding_model:
            data["embedding_model"] = self.embedding_model
        if self.description:
            data["description"] = self.description
        if self.litellm_alias:
            data["litellm_alias"] = self.litellm_alias
        return data

    @property
    def revision(self) -> str:
        import hashlib
        import json

        payload = json.dumps(self.normalized(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def to_litellm_alias(self) -> "LitellmModel | None":
        """Optional #411 integration: when the profile opts in with a
        ``litellm_alias``, render a consumer-owned LiteLLM row that surfaces this
        flavor as a selectable OpenWebUI/LiteLLM model.

        The row uses the Backend base URL, whose implied ``/chat/completions``
        endpoint has no built-in handler. A consumer integration must serve it.
        Profile knobs ride along in ``model_info`` so the alias and the profile
        stay a single source of truth. Returns ``None`` when no alias is declared,
        so the coupling is strictly opt-in (a no-alias profile emits no row).
        """
        if not self.litellm_alias:
            return None
        info: dict[str, Any] = {
            "atlas_lightrag_profile": self.name,
            "lightrag_mode": self.mode,
            "lightrag_enable_rerank": self.enable_rerank,
        }
        if self.top_k is not None:
            info["lightrag_top_k"] = self.top_k
        if self.chunk_top_k is not None:
            info["lightrag_chunk_top_k"] = self.chunk_top_k
        if self.max_total_tokens is not None:
            info["lightrag_max_total_tokens"] = self.max_total_tokens
        if self.query_llm_model:
            info["lightrag_query_llm_model"] = self.query_llm_model
        return LitellmModel(
            consumer=self.consumer,
            name=self.litellm_alias,
            api_base=LITELLM_ENDPOINT_TEMPLATES["ATLAS_BACKEND_INTERNAL"],
            model=f"openai/{self.litellm_alias}",
            description=(
                self.description
                or f"LightRAG query profile {self.name!r} ({self.mode})"
            ),
            tags=("lightrag", "graph-rag", self.mode),
            model_info=info,
        )


@dataclass(frozen=True)
class ConsumerRecord:
    name: str
    manifest_path: Path
    compose_overlays: tuple[Path, ...] = ()
    backend_plugins: tuple[Path, ...] = ()
    comfyui_sidecars: tuple[Path, ...] = ()
    comfyui_custom_node_files: tuple[Path, ...] = ()
    ollama_models: tuple[str, ...] = ()
    storage: tuple[StorageStore, ...] = ()
    litellm_models: tuple[LitellmModel, ...] = ()
    n8n_workflows: tuple[N8nWorkflow, ...] = ()
    rag_ingestion_profiles: tuple[RagIngestionProfile, ...] = ()
    lightrag_query_profiles: tuple[LightragQueryProfile, ...] = ()
    managed_host_services: tuple[HostProcessSpec, ...] = ()


@dataclass(frozen=True)
class ConsumerConfig:
    consumers: tuple[ConsumerRecord, ...] = ()
    env_overrides: dict[str, str] = field(default_factory=dict)
    # Which file set each ``env_overrides`` key: the manifest path, or the
    # manifest's ``env.file``. The support bundle (#1057) reports it as the
    # place to change a wrong value.
    env_origins: dict[str, str] = field(default_factory=dict)
    env_reasons: dict[str, str] = field(default_factory=dict)
    # Deployment-profile defaults (#755): the consumer's named default profile
    # (canonical id; `dev` is normalized to `default`) and per-profile field
    # overrides merged over bootstrapper/profiles.yml by the applier.
    profile: str | None = None
    profile_overrides: dict[str, dict] = field(default_factory=dict)
    compose_overlays: list[Path] = field(default_factory=list)
    storage: tuple[StorageStore, ...] = ()
    storage_overlay: StorageOverlay | None = None
    litellm_models: tuple[LitellmModel, ...] = ()
    litellm_models_file: LitellmArtifact | None = None
    litellm_overlay: LitellmArtifact | None = None
    n8n_workflows: tuple[N8nWorkflow, ...] = ()
    # Generated seed artifacts: the normalized per-workflow JSON files (id
    # rewritten to the stable declared id) plus the plan.json the seed reads.
    n8n_artifacts: tuple[GeneratedArtifact, ...] = ()
    n8n_overlay: GeneratedArtifact | None = None
    rag_ingestion_profiles: tuple[RagIngestionProfile, ...] = ()
    # Generated profiles file the backend reads at runtime, plus a compose overlay
    # that bind-mounts it into the backend + points RAG_INGESTION_PROFILES_FILE.
    rag_ingestion_file: GeneratedArtifact | None = None
    rag_ingestion_overlay: GeneratedArtifact | None = None
    lightrag_query_profiles: tuple[LightragQueryProfile, ...] = ()
    # Generated LightRAG query-profile registry that a consumer Backend plugin can
    # read, plus a compose overlay that bind-mounts it + points
    # LIGHTRAG_QUERY_PROFILES_FILE.
    lightrag_query_profiles_file: GeneratedArtifact | None = None
    lightrag_query_profiles_overlay: GeneratedArtifact | None = None
    # #795: consumer-declared managed host processes. They run on the host, not
    # in compose, so they produce no overlay — only lifecycle + an endpoint.
    managed_host_services: tuple[HostProcessSpec, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.consumers


_BRAND_ENV_MAP = {
    "name": "BRAND_NAME",
    "tagline": "BRAND_TAGLINE",
    "version": "BRAND_VERSION",
    "author": "BRAND_AUTHOR",
    "author_email": "BRAND_AUTHOR_EMAIL",
    "license": "BRAND_LICENSE",
    "repo_url": "BRAND_REPO_URL",
    "logo_file": "BRAND_LOGO_FILE",
}


def _manifest_project_name(value: Any, manifest_path: Path) -> str:
    """Validate ``project_name`` at load: an invalid name written to .env made
    ./stop.sh refuse to run until .env was edited by hand."""
    from core.config_parser import normalize_project_name  # noqa: PLC0415 - cycle

    try:
        return normalize_project_name(str(value))
    except ValueError as exc:
        raise ConsumerManifestError(f"project_name in {manifest_path}: {exc}") from exc


def _invoker_relative_base(root_dir: Path) -> Path:
    invoker = os.environ.get("ATLAS_INVOKER_CWD", "").strip()
    if invoker:
        return Path(invoker).expanduser()
    return root_dir


def _split_manifest_env(raw: str) -> list[str]:
    pieces: list[str] = []
    for part in raw.split(os.pathsep):
        for item in part.split(","):
            item = item.strip()
            if item:
                pieces.append(item)
    return pieces


@contextmanager
def consumer_manifest_cli_paths(paths: Iterable[str], *, restore_primary: bool = True):
    """Keep explicit CLI paths lossless without changing legacy env lists."""
    selected = list(paths)
    selector = os.pathsep.join(selected)
    primary = "ATLAS_CONSUMER_MANIFEST"
    companion = "_ATLAS_CONSUMER_MANIFEST_CLI"
    previous = {key: os.environ.get(key) for key in (primary, companion)}
    os.environ[primary] = selector
    os.environ[companion] = json.dumps({
        "selector": selector, "paths": [path for path in selected if path],
    })
    try:
        yield
    finally:
        for key, value in previous.items():
            if key == primary and not restore_primary:
                continue
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _consumer_manifest_env_paths() -> list[str]:
    raw = os.environ.get("ATLAS_CONSUMER_MANIFEST", "")
    try:
        selection = json.loads(os.environ.get("_ATLAS_CONSUMER_MANIFEST_CLI", ""))
    except (ValueError, RecursionError):
        selection = None
    if isinstance(selection, dict) and set(selection) == {"selector", "paths"}:
        paths = selection["paths"]
        if (selection["selector"] == raw and isinstance(paths, list)
                and all(isinstance(path, str) and "\0" not in path for path in paths)):
            return paths
    return _split_manifest_env(raw)


def _list_items(value: str, separator: str) -> list[str]:
    """A separated list as its stripped items, so `a, b` equals `a,b`."""
    return [item.strip() for item in value.split(separator) if item.strip()]


#: Keys Atlas derives from plugins and sidecars, and the `.env` marker listing
#: which of them the last start wrote. A key whose source disappears is blanked
#: on the next start only when the marker says Atlas owns it, so a value an
#: operator set by hand is never cleared (#1368).
DERIVED_ENV_KEYS = (
    "BACKEND_PLUGINS_DIR", "COMFYUI_CUSTOM_MODELS_FILE",
    "COMFYUI_CUSTOM_NODES_FILE", "OLLAMA_CUSTOM_MODELS",
)
DERIVED_KEYS_MARKER = "ATLAS_DERIVED_KEYS"


def _apply_derived_env(
    env_overrides: dict[str, str], env_origins: dict[str, str], derived: dict[str, str]
) -> None:
    """Write plugin/sidecar-derived keys. An env.values entry for one of them
    used to be overwritten without a word (e.g. a pinned Ollama model
    dropped); a different value is now an error naming both places."""
    owned: list[str] = []
    for key, value in derived.items():
        if not value:
            continue
        separator = "," if key == "OLLAMA_CUSTOM_MODELS" else os.pathsep
        if key in env_overrides and (
            _list_items(env_overrides[key], separator) != _list_items(value, separator)
        ):
            raise ConsumerManifestError(
                f"{key} is set in {env_origins.get(key, 'env.values')} and also "
                "derived from the manifest's plugins/sidecars; declare it in one place"
            )
        # The same `.env` line guard every other manifest value passes.
        try:
            env_overrides[key] = assert_safe_env_assignment(key, value)
        except ValueError as exc:
            raise ConsumerManifestError(f"{exc} (derived from plugins/sidecars)") from exc
        owned.append(key)
    if owned:
        env_overrides[DERIVED_KEYS_MARKER] = ",".join(owned)


def discover_consumer_manifest_paths(
    root_dir: Path | str,
    *,
    explicit_paths: Iterable[str] | None = None,
) -> list[Path]:
    """Resolve consumer manifest paths from CLI paths or environment."""
    root = Path(root_dir)
    raw_paths = list(explicit_paths or [])
    if not raw_paths:
        raw_paths = _consumer_manifest_env_paths()

    base_dir = _invoker_relative_base(root)
    resolved: list[Path] = []
    for raw in raw_paths:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = base_dir / path
        resolved.append(path.resolve())
    # The same manifest named twice (./a.yml and a.yml, or via a symlink)
    # would load as two consumers and collide with itself.
    return list(dict.fromkeys(resolved))


def _read_env_overlay(path: Path) -> dict[str, str]:
    env_vars: dict[str, str] = {}
    # `env_lines`, not `splitlines()`. This is the one `.env`-format reader that
    # ingests an externally-supplied file, and it runs BEFORE
    # `assert_safe_env_assignment` — so splitting on the eight separators the
    # canonical reader ignores let `env: {file: ...}` smuggle in an assignment
    # that the byte-identical value under `env: {values: ...}` is rejected for.
    # Same manifest, same bytes, opposite outcomes. It also silently truncated a
    # legitimate secret containing one of them to its prefix.
    try:
        # utf-8-sig, as the canonical reader: a BOM became part of the first
        # key and failed the whole manifest.
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        # Every neighbouring failure mode here is a clean ConsumerManifestError;
        # this one escaped as a raw traceback out of `./start.sh`.
        raise ConsumerManifestError(
            f"env.file {path} is not valid UTF-8 ({exc})"
        ) from exc
    for line_number, line in enumerate(env_lines(text), 1):
        try:
            assignment = decode_env_assignment(line, origin=f"{path}:{line_number}")
        except ValueError as exc:
            raise ConsumerManifestError(str(exc)) from None
        if assignment is not None:
            key, value = assignment
            env_vars[key] = value
    return env_vars


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _resolve_existing_file(base_dir: Path, raw_path: str, *, label: str) -> Path:
    path = Path(str(raw_path)).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    path = path.resolve()
    if not path.is_file():
        raise ConsumerManifestError(f"{label} does not exist or is not a file: {path}")
    return path


def _resolve_existing_dir(base_dir: Path, raw_path: str, *, label: str) -> Path:
    path = Path(str(raw_path)).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    path = path.resolve()
    if not path.is_dir():
        raise ConsumerManifestError(f"{label} does not exist or is not a directory: {path}")
    return path


def _merge_profile_overrides_block(
    acc: dict[str, dict],
    new: Mapping,
    origin: str,
) -> None:
    """Accumulate one manifest's ``profile_overrides:`` into ``acc`` (#755).

    Two-level deep merge (profile -> field -> scalar|map). Differing scalar
    leaves from different manifests conflict loudly (mirrors ``_set_scalar``);
    ``sources``/``env`` maps merge per-key with the same conflict rule."""
    # Local import: keeps this module's import surface small, matching the other
    # profiles.py uses further down.
    from services.profiles import canonical_profile

    for prof_name, fields_raw in new.items():
        if not isinstance(fields_raw, Mapping):
            raise ConsumerManifestError(
                f"profile_overrides.{prof_name} must be a mapping ({origin})"
            )
        # Bucket by the CANONICAL profile name. `dev` aliases `default` at apply
        # time (services/profiles.py), so bucketing by the raw name puts a `dev:`
        # block and a `default:` block in different buckets — the conflict
        # detector below never fires, and which value survives is decided by YAML
        # key order rather than by an error the author can see.
        bucket = acc.setdefault(canonical_profile(str(prof_name)), {})
        for field_name, value in fields_raw.items():
            fname = str(field_name)
            if fname in {"sources", "env"} and not isinstance(value, Mapping):
                raise ConsumerManifestError(
                    f"profile_overrides.{prof_name}.{fname} must be a mapping "
                    f"({origin})"
                )
            if isinstance(value, Mapping):
                sub = bucket.setdefault(fname, {})
                if not isinstance(sub, dict):
                    raise ConsumerManifestError(
                        f"profile_overrides.{prof_name}.{fname} has conflicting "
                        f"shapes across consumer manifests ({origin})"
                    )
                for k, v in value.items():
                    # `"" if v is None` matches the scalar branch below and
                    # `services/profiles.py`; `str(None)` produced the literal
                    # string "None", so the load-time validation path and the
                    # apply-time path disagreed about the same manifest.
                    # Booleans spelled for .env, as env.values does (_env_text).
                    ks, vs = str(k), ("" if v is None else str(_env_text(v)))
                    if ks in sub and sub[ks] != vs:
                        raise ConsumerManifestError(
                            f"profile_overrides.{prof_name}.{fname}.{ks} has "
                            f"conflicting consumer manifest values ({origin})"
                        )
                    sub[ks] = vs
            else:
                vs = "" if value is None else str(value)
                if fname in bucket and bucket[fname] != vs:
                    raise ConsumerManifestError(
                        f"profile_overrides.{prof_name}.{fname} has conflicting "
                        f"consumer manifest values ({origin})"
                    )
                bucket[fname] = vs


def _set_scalar(
    env: dict[str, str],
    origins: dict[str, str],
    key: str,
    value: Any,
    origin: str,
) -> None:
    # Both the key and the value are attacker-controlled here: a consumer
    # manifest can come from a third-party repo that vendors Atlas. `.env` is
    # line-oriented and resolved last-wins, and entries are emitted as
    # `KEY=VALUE`, so a newline on either side appends a further assignment
    # that beats the real one — a YAML block scalar is the natural way to write
    # one by accident. `assert_safe_env_assignment` is the single
    # implementation of that check, shared with every `.env` writer so the
    # parse boundary and the write boundaries cannot drift apart; it is
    # re-raised here as a manifest error so the author gets the origin.
    if key == "PROJECT_NAME":
        # Every route, not just `project_name:`: an invalid name reaching
        # .env through env.values or env.file made ./stop.sh refuse to run.
        value = _manifest_project_name(value, Path(origin))
    try:
        rendered = assert_safe_env_assignment(key, value)
    except ValueError as exc:
        raise ConsumerManifestError(f"{exc} ({origin})") from exc
    if key in env and env[key] != rendered:
        raise ConsumerManifestError(
            f"{key} has conflicting consumer manifest values: "
            f"{origins[key]}, {origin}"
        )
    env[key] = rendered
    origins[key] = origin


_CONDITIONAL_ENV_KEYS = frozenset({"enabled_if_env", "then", "else"})


def _env_pin(key: str, value: Any, manifest_path: Path) -> tuple[Any, str | None]:
    if not isinstance(value, Mapping) or not {"value", "reason"}.intersection(value):
        return value, None
    if "value" not in value or set(value) - {"value", "reason"}:
        raise ConsumerManifestError(
            f"env.values['{key}'] requires {{value: SCALAR, reason?: TEXT}} in {manifest_path}"
        )
    if isinstance(value["value"], (Mapping, list, tuple, set)):
        raise ConsumerManifestError(f"env.values['{key}'].value must be a scalar in {manifest_path}")
    return value["value"], _env_pin_reason(key, value, manifest_path)


def _env_pin_reason(key: str, value: Mapping, manifest_path: Path) -> str | None:
    reason = value.get("reason")
    if "reason" in value and (
        not isinstance(reason, str) or not reason.strip()
        or any(separator in reason for separator in "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")
    ):
        raise ConsumerManifestError(
            f"env.values['{key}'].reason must be non-empty single-line text in {manifest_path}"
        )
    return reason.strip() if reason is not None else None


def _set_env_reason(reasons: dict[str, str], key: str, reason: str | None) -> None:
    reasons.pop(key, None)
    if reason is not None:
        reasons[key] = reason


def _clear_env_reasons_at_origin(reasons: dict[str, str], origins: dict[str, str], origin: str) -> None:
    for key in tuple(reasons):
        if origins[key] == origin:
            reasons.pop(key)


def _env_text(value: Any) -> Any:
    """``.env`` spelling of a YAML scalar. YAML 1.1 reads ``yes``/``on``/``true``
    as booleans, and ``str(True)`` wrote ``True``, which shell scripts checking
    ``true|false`` (e.g. BACKUP_DATABASES) reject. Quote other values whose
    YAML type would change their text (``0755``, ``1.10``, ``12:30``)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def _resolve_env_value(key: str, value: Any, manifest_path: Path) -> Any:
    """Resolve a consumer ``env.values`` entry that may be a **key-gated
    conditional** form, so a consumer can enable a paid provider iff its key is
    present without a wrapper script (#722):

        env:
          values:
            FAL_SOURCE:
              enabled_if_env: FAL_API_KEY   # env var name (required)
              then: enabled                 # value when set+non-empty (default "enabled")
              else: disabled                # value when unset/empty (required)

    Scalars pass through unchanged. The gate reads ``os.environ`` at load time
    (matching the shell-invocation semantics the wrapper used).
    """
    if not isinstance(value, Mapping):
        return value  # scalar; _set_scalar stringifies
    var = value.get("enabled_if_env")
    unknown = set(map(str, value.keys())) - _CONDITIONAL_ENV_KEYS
    if var is None or "else" not in value or unknown:
        raise ConsumerManifestError(
            f"env.values['{key}'] must be a scalar or a conditional "
            f"{{enabled_if_env: VAR, then?: X, else: Y}} form in {manifest_path}; "
            f"got {dict(value)!r}"
        )
    if not isinstance(var, str) or not _LITELLM_ENV_VAR_RE.match(var):
        raise ConsumerManifestError(
            f"env.values['{key}'].enabled_if_env must be an env var name "
            f"matching ^[A-Z][A-Z0-9_]*$ in {manifest_path}; got {var!r}"
        )
    then_value = value.get("then", "enabled")
    else_value = value["else"]
    present = bool((os.environ.get(var, "") or "").strip())
    resolved = then_value if present else else_value
    # YAML `null` means empty here too, as for a plain env.values scalar.
    return "" if resolved is None else resolved


def _ordered_union(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        value = value.strip()
        if not value or value in seen:
            continue
        out.append(value)
        seen.add(value)
    return out


def _load_manifest(path: Path) -> Mapping[str, Any]:
    if not path.is_file():
        raise ConsumerManifestError(f"consumer manifest does not exist: {path}")
    try:
        data = load_yaml_strict(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConsumerManifestError(f"could not parse consumer manifest {path}: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ConsumerManifestError(f"consumer manifest must be a mapping: {path}")
    return data


# ─── Consumer object-storage contract (#404) ─────────────────────────
#
# A consumer declares object stores in its manifest; Atlas compiles each to
# the existing #409 ``MINIO_EXTRA_CONSUMERS`` provisioning grammar (no init
# logic is duplicated) and exports stable per-store endpoint/credential fields
# for #345 to wire. The generated overlay injects the dynamic bucket/key vars
# into ``minio-init`` so the consumer writes no compose override.

# Generated minio-init storage overlay lives under the gitignored volumes/
# runtime-artifacts tree (never hand-edited; regenerated every start).
MINIO_STORAGE_OVERLAY_PATH = Path("volumes/minio/consumer-storage.compose.yml")

# Default bucket names Atlas provisions for its own built-in consumers. A
# consumer store may not reuse one of these (they are operator-configurable
# via MINIO_BUCKET_*, but the defaults are the safe collision set).
_BUILTIN_BUCKET_NAMES = frozenset(
    {
        "comfyui", "backend", "n8n", "jupyter", "docling", "langfuse",
        "mlflow", "label-studio", "lakehouse", "jars", "checkpoints", "landing",
        "raw-assets", "spark-history", "asset-worker", "asset-baker",
    }
)


def _stack_minio_reservations(
    runtime_env: Mapping[str, str] | None = None,
) -> tuple[frozenset, frozenset]:
    """(env var names, bucket defaults) the stack's own MinIO wiring uses.

    A store's generated MINIO_BUCKET_<KEY> / MINIO_<KEY>_ACCESS_KEY must not
    alias one (consumer "asset" + store "baker" took over asset-baker's
    credentials and policy). Read from .env.example so new stack buckets are
    covered; the static bucket list is the fallback. Reserve effective bucket
    names too when startup supplies its resolved environment.
    """
    import re

    example = Path(__file__).resolve().parents[2] / ".env.example"
    try:
        text = example.read_text(encoding="utf-8")
    except OSError:
        return frozenset(), _BUILTIN_BUCKET_NAMES
    pattern = re.compile(
        r"^((?:MINIO_BUCKET_\w+|ASSET_\w+_MINIO_BUCKET|MINIO_\w+_(?:ACCESS|SECRET)_KEY))=(.*)$",
        re.M,
    )
    names, buckets = set(), set(_BUILTIN_BUCKET_NAMES)
    for name, value in pattern.findall(text):
        names.add(name)
        if "BUCKET" in name and value.strip():
            buckets.add(value.strip())
    if runtime_env is not None:
        buckets.update(
            str(runtime_env[name]).strip()
            for name in names
            if "BUCKET" in name and runtime_env.get(name)
        )
    return frozenset(names), frozenset(buckets)

_STORE_NAME_RE = __import__("re").compile(r"^[a-z0-9][a-z0-9-]*$")
_BUCKET_NAME_RE = __import__("re").compile(r"^[a-z0-9][a-z0-9.-]*[a-z0-9]$")
_IPV4_RE = __import__("re").compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def _sanitize_token(value: str) -> str:
    """Upper-snake identifier for env-var names (MINIO_BUCKET_<TOKEN>)."""
    import re

    return re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_").upper()


def _sanitize_consumer_id(value: str) -> str:
    """Lower-hyphen id for the MINIO_EXTRA_CONSUMERS entry / policy name."""
    import re

    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def _validate_bucket_name(name: str, *, origin: str) -> None:
    """Enforce S3-compatible bucket naming (MinIO path-style)."""
    if not (3 <= len(name) <= 63):
        raise ConsumerManifestError(
            f"storage bucket {name!r} must be 3-63 characters ({origin})"
        )
    if not _BUCKET_NAME_RE.match(name):
        raise ConsumerManifestError(
            f"storage bucket {name!r} must be lowercase alphanumeric with "
            f"hyphens/dots, starting and ending alphanumeric ({origin})"
        )
    # MinIO and S3 also reject '.-' and '-.'; accepting them made minio-init's
    # `mc mb` fail at start (2026-10-08 run, cycle 31).
    if any(seq in name for seq in ("..", ".-", "-.")) or _IPV4_RE.match(name):
        raise ConsumerManifestError(
            f"storage bucket {name!r} may not contain '..', '.-' or '-.' or be IP-formatted ({origin})"
        )


def _parse_storage_block(
    data: Mapping[str, Any], consumer_name: str, manifest_path: Path
) -> list[StorageStore]:
    """Parse + validate a manifest ``storage:`` block into StorageStore rows."""
    raw_storage = data.get("storage")
    if not raw_storage:
        return []
    if not isinstance(raw_storage, Mapping):
        raise ConsumerManifestError(f"storage must be a mapping in {manifest_path}")
    _host_mapping(
        raw_storage, frozenset({"buckets"}), label="storage", origin=str(manifest_path)
    )
    raw_buckets = raw_storage.get("buckets")
    if raw_buckets is None:
        return []
    if not isinstance(raw_buckets, list) or not raw_buckets:
        raise ConsumerManifestError(
            f"storage.buckets must be a non-empty list in {manifest_path}"
        )

    origin = str(manifest_path)
    consumer_id_base = _sanitize_consumer_id(consumer_name)
    if not consumer_id_base:
        raise ConsumerManifestError(
            f"consumer name {consumer_name!r} yields an empty storage id ({origin})"
        )

    stores: list[StorageStore] = []
    seen_names: set[str] = set()
    for raw in raw_buckets:
        if not isinstance(raw, Mapping):
            raise ConsumerManifestError(
                f"storage.buckets entries must be mappings in {manifest_path}"
            )
        _host_mapping(
            raw, frozenset({"name", "bucket", "extra_buckets"}),
            label="storage.buckets entry", origin=origin,
        )
        name = str(raw.get("name") or "").strip()
        if not name:
            raise ConsumerManifestError(
                f"storage bucket entry requires a name in {manifest_path}"
            )
        if not _STORE_NAME_RE.match(name):
            raise ConsumerManifestError(
                f"storage bucket name {name!r} must match [a-z0-9][a-z0-9-]* ({origin})"
            )
        if name in seen_names:
            raise ConsumerManifestError(
                f"duplicate storage bucket name {name!r} for consumer "
                f"{consumer_name!r} ({origin})"
            )
        seen_names.add(name)

        bucket = str(raw.get("bucket") or f"{consumer_id_base}-{name}").strip()
        _validate_bucket_name(bucket, origin=origin)
        extra_raw = _as_list(raw.get("extra_buckets"))
        extra_buckets: list[str] = []
        for extra in extra_raw:
            extra_name = str(extra).strip()
            _validate_bucket_name(extra_name, origin=origin)
            extra_buckets.append(extra_name)

        key = f"{_sanitize_token(consumer_name)}_{_sanitize_token(name)}"
        consumer_id = f"{consumer_id_base}-{name}"
        stores.append(
            StorageStore(
                consumer=consumer_name,
                name=name,
                key=key,
                consumer_id=consumer_id,
                bucket=bucket,
                extra_buckets=tuple(extra_buckets),
            )
        )
    return stores


def _claim_store_vars(store: StorageStore, claimed: set[str]) -> None:
    """Reserve every env var a store generates, rejecting any already taken."""
    store_vars = [store.bucket_var, store.access_var, store.secret_var] + [
        store.extra_bucket_var(index) for index in range(len(store.extra_buckets))
    ]
    for var in store_vars:
        if var in claimed:
            raise ConsumerManifestError(
                f"storage store {store.consumer}/{store.name} generates {var}, "
                "which a stack service or another store already uses; rename the store"
            )
        claimed.add(var)


def _validate_storage_collisions(
    stores: Iterable[StorageStore], runtime_env: Mapping[str, str] | None = None,
) -> None:
    """Reject bucket-name, key, and consumer-id collisions across all stores."""
    bucket_owner: dict[str, str] = {}
    keys: set[str] = set()
    consumer_ids: set[str] = set()
    stack_vars, stack_buckets = _stack_minio_reservations(runtime_env)
    generated_vars: set[str] = set(stack_vars)
    for store in stores:
        if store.key in keys:
            raise ConsumerManifestError(
                f"storage key collision: {store.key} declared by two stores"
            )
        keys.add(store.key)
        if store.consumer_id in consumer_ids:
            raise ConsumerManifestError(
                f"storage consumer-id collision: {store.consumer_id}"
            )
        consumer_ids.add(store.consumer_id)
        _claim_store_vars(store, generated_vars)
        for bucket in store.all_buckets:
            if bucket in stack_buckets:
                raise ConsumerManifestError(
                    f"storage bucket {bucket!r} collides with a built-in Atlas bucket"
                )
            if bucket in bucket_owner and bucket_owner[bucket] != store.key:
                raise ConsumerManifestError(
                    f"storage bucket {bucket!r} declared by multiple stores "
                    f"({bucket_owner[bucket]} and {store.key})"
                )
            bucket_owner[bucket] = store.key


def compile_storage_provisioning(stores: Iterable[StorageStore]) -> dict[str, str]:
    """Compile stores to #409 provisioning env: bucket vars + MINIO_EXTRA_CONSUMERS.

    Credentials are intentionally NOT emitted here — they are generated once by
    KeyGenerator (blank-only) so restarts don't rotate scoped secrets.
    """
    env: dict[str, str] = {}
    entries: list[str] = []
    for store in stores:
        env[store.bucket_var] = store.bucket
        for i, extra in enumerate(store.extra_buckets):
            env[store.extra_bucket_var(i)] = extra
        entries.append(store.extra_consumer_entry())
    if entries:
        env["MINIO_EXTRA_CONSUMERS"] = " ".join(entries)
    return env


def compile_storage_exports(
    stores: Iterable[StorageStore],
    *,
    minio_endpoint: str,
    minio_public_endpoint: str,
    minio_region: str,
) -> dict[str, str]:
    """Stable per-store export fields consumed by #345 endpoint wiring.

    Endpoints are resolved values (so they track BASE_PORT/host changes);
    credentials are exported as *references* (var names) — never copied as raw
    secret values into another variable.
    """
    env: dict[str, str] = {}
    for store in stores:
        prefix = f"ATLAS_STORE_{store.key}"
        env[f"{prefix}_BUCKET"] = store.bucket
        env[f"{prefix}_INTERNAL_ENDPOINT"] = minio_endpoint
        env[f"{prefix}_PUBLIC_ENDPOINT"] = minio_public_endpoint
        env[f"{prefix}_REGION"] = minio_region
        env[f"{prefix}_ACCESS_KEY_VAR"] = store.access_var
        env[f"{prefix}_SECRET_KEY_VAR"] = store.secret_var
        if store.extra_buckets:
            env[f"{prefix}_EXTRA_BUCKETS"] = ",".join(store.extra_buckets)
    return env


def storage_credential_tokens(stores: Iterable[StorageStore]) -> list[str]:
    """Return the ``<KEY>`` tokens whose MINIO_<KEY>_ACCESS/SECRET_KEY vars the
    KeyGenerator must backfill (blank-only)."""
    out: list[str] = []
    seen: set[str] = set()
    for store in stores:
        if store.key not in seen:
            out.append(store.key)
            seen.add(store.key)
    return out


def render_minio_storage_overlay(stores: Iterable[StorageStore]) -> str:
    """Render a compose overlay that provisions the declared stores via
    ``minio-init``. The overlay — NOT ``.env`` — is the single source of truth
    for storage provisioning: bucket names are literal and the store's
    ``MINIO_EXTRA_CONSUMERS`` entries are appended to any operator/``_user``
    value via ``${MINIO_EXTRA_CONSUMERS:-}``. Because the overlay is regenerated
    (or removed) from the current manifest every start, removing a store leaves
    no dangling ``.env`` provisioning that would crash ``minio-init`` on a warm
    restart. Only the scoped credentials are sourced from ``.env`` (generated
    once, blank-only, so they persist across restarts).
    """
    stores = list(stores)
    prov = compile_storage_provisioning(stores)
    entries = prov.get("MINIO_EXTRA_CONSUMERS", "")
    lines = [
        "# AUTO-GENERATED by Atlas consumer storage contract (#404) — do not edit.",
        "# Provisions manifest-declared MinIO stores; regenerated every start.",
        "services:",
        "  minio-init:",
        "    environment:",
        # Merge with any operator/_user MINIO_EXTRA_CONSUMERS from .env.
        f'      MINIO_EXTRA_CONSUMERS: "${{MINIO_EXTRA_CONSUMERS:-}} {entries}"',
    ]
    for store in stores:
        # Bucket names are literal (source of truth is the manifest).
        lines.append(f'      {store.bucket_var}: "{store.bucket}"')
        for i, extra in enumerate(store.extra_buckets):
            lines.append(f'      {store.extra_bucket_var(i)}: "{extra}"')
        # Scoped credentials come from .env (persisted, blank-only).
        lines.append(f"      {store.access_var}: ${{{store.access_var}:-}}")
        lines.append(f"      {store.secret_var}: ${{{store.secret_var}:-}}")
    return "\n".join(lines) + "\n"


# ─── Consumer LiteLLM model contract (#411) ──────────────────────────
#
# A consumer declares OpenAI-compatible model aliases (typically served by its
# own #402 backend plugin routes) in a versioned ``litellm_models:`` block.
# Atlas resolves each ``api_base`` against an allowlist of approved in-network
# Atlas endpoints, stamps manifest-derived ownership, and compiles the rows to a
# generated file that ``litellm-init`` merges into the LiteLLM config BEFORE
# LiteLLM starts (declarative merge — no admin API calls). A companion compose
# overlay injects the referenced api-key env vars into the ``litellm`` container
# so it can resolve ``os.environ/<VAR>`` at request time. Both artifacts are
# regenerated every start, so removing a manifest drops only its rows.

# Generated LiteLLM artifacts live under the gitignored volumes/ runtime tree.
LITELLM_CONSUMER_MODELS_PATH = Path("volumes/litellm/consumer-models.yaml")
LITELLM_CONSUMER_OVERLAY_PATH = Path("volumes/litellm/consumer-models.compose.yml")

# Approved Atlas in-network endpoint templates for consumer ``api_base``. A
# consumer references a token (``${ATLAS_BACKEND_INTERNAL}``) and Atlas
# substitutes the concrete in-network base URL. This is an *allowlist*: the
# resolved host:port MUST be one of these Atlas services, so a generated LiteLLM
# row can never point at an arbitrary external host (SSRF / exfiltration surface)
# and arbitrary unresolved ``${...}`` interpolation or a URL that carries a
# credential (userinfo / query / fragment) is rejected. In-network URLs use fixed
# container-internal ports, so they are BASE_PORT-independent and resolve without env.
LITELLM_ENDPOINT_TEMPLATES: dict[str, str] = {
    # Atlas backend (FastAPI) — where #402 backend plugins mount their
    # OpenAI-compatible routes. The container listens on a fixed internal :8000.
    "ATLAS_BACKEND_INTERNAL": "http://backend:8000",
}

# The two runtime-stitched stack rows (see init.py hermes/lightrag). The full
# reserved set (``_reserved_litellm_aliases()``) unions these with every YAML
# catalog model name so a consumer can't hijack a stack model alias.
_RESERVED_LITELLM_ALIASES_BASE = frozenset({"hermes-agent", "lightrag", "fal-image", "tei-rerank"})

# Only these keys are accepted on a model entry; ``api_key`` (a literal secret)
# is rejected with a dedicated message pointing at ``api_key_var``.
_LITELLM_ALLOWED_MODEL_KEYS = frozenset(
    {"name", "api_base", "api_key_var", "description", "tags", "model_info", "owner"}
)

_LITELLM_ALIAS_RE = __import__("re").compile(r"^[a-z0-9][a-z0-9._-]*$")
_LITELLM_ENV_VAR_RE = __import__("re").compile(r"^[A-Z][A-Z0-9_]*$")
_LITELLM_TOKEN_RE = __import__("re").compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _reserved_litellm_aliases() -> frozenset[str]:
    """Stack-owned aliases a consumer may not claim.

    Unions the two runtime-stitched rows (hermes-agent, lightrag) with every
    model name declared in the YAML catalogs (openai/anthropic/openrouter/ollama),
    so a consumer alias like ``gpt-4o`` or ``nomic-embed-text`` is rejected up
    front instead of silently shadowing the stack row in ``model_list``. The set
    is catalog-derived (single source of truth). A catalog-load failure degrades
    to the static pair — init.py's merge-time skip still protects the stack rows
    regardless (defense in depth), so this stays a fail-fast convenience.
    """
    reserved = set(_RESERVED_LITELLM_ALIASES_BASE)
    try:
        try:
            from utils import llm_catalog  # bootstrapper package context
        except ImportError:
            import llm_catalog  # container / loose-import context
        for entry in llm_catalog.all_catalog_entries():
            name = str(getattr(entry, "name", "")).strip().lower()
            if name:
                reserved.add(name)
    except Exception:  # noqa: BLE001 — best-effort; init.py is the hard guard
        pass
    return frozenset(reserved)


def _approved_litellm_hosts() -> set[str]:
    import urllib.parse

    return {
        urllib.parse.urlparse(base).netloc
        for base in LITELLM_ENDPOINT_TEMPLATES.values()
    }


def _resolve_litellm_api_base(raw: str, *, alias: str, origin: str) -> str:
    """Resolve + validate a consumer ``api_base`` to a concrete in-network URL.

    Substitutes approved ``${ATLAS_*}`` templates, then rejects (a) any remaining
    interpolation, (b) a URL carrying a credential — userinfo, query string, or
    fragment (structural, so no denylist to bypass), and (c) a resolved host that
    is not an approved Atlas endpoint. The result is a clean ``scheme://host/path``.
    """
    import urllib.parse

    value = str(raw).strip()
    if not value:
        raise ConsumerManifestError(
            f"litellm_models entry {alias!r} requires a non-empty api_base ({origin})"
        )

    def _sub(match: "Any") -> str:
        token = match.group(1)
        if token not in LITELLM_ENDPOINT_TEMPLATES:
            raise ConsumerManifestError(
                f"litellm_models entry {alias!r} references unapproved endpoint "
                f"template ${{{token}}}; approved: "
                f"{', '.join(sorted(LITELLM_ENDPOINT_TEMPLATES))} ({origin})"
            )
        return LITELLM_ENDPOINT_TEMPLATES[token]

    resolved = _LITELLM_TOKEN_RE.sub(_sub, value)
    if "${" in resolved or "$(" in resolved:
        raise ConsumerManifestError(
            f"litellm_models entry {alias!r} api_base has unresolved interpolation "
            f"after template substitution ({origin})"
        )
    try:
        parsed = urllib.parse.urlparse(resolved)
    except ValueError:
        raise ConsumerManifestError(
            f"litellm_models entry {alias!r} api_base is not a valid URL ({origin})"
        ) from None
    if parsed.scheme not in ("http", "https"):
        raise ConsumerManifestError(
            f"litellm_models entry {alias!r} api_base must be an http(s) URL ({origin})"
        )
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise ConsumerManifestError(
            f"litellm_models entry {alias!r} api_base may not embed userinfo "
            f"credentials ({origin})"
        )
    # A LiteLLM api_base is a clean base URL (scheme://host/path). A query string
    # or fragment has no legitimate role here and is the usual carrier for a
    # credential literal (?authorization=…, ?api_key=…, #token). Reject the whole
    # class STRUCTURALLY rather than denylisting parameter names — a denylist
    # ("api_key=" only) misses "authorization=", bare bearer tokens, and %-encoded
    # variants, leaking the secret into the generated file and the init log.
    if parsed.query or parsed.fragment:
        raise ConsumerManifestError(
            f"litellm_models entry {alias!r} api_base may not contain a query string "
            f"or fragment (credentials belong in api_key_var, not the URL) ({origin})"
        )
    allowed = _approved_litellm_hosts()
    if parsed.netloc not in allowed:
        raise ConsumerManifestError(
            f"litellm_models entry {alias!r} api_base host {parsed.netloc!r} is not an "
            f"approved Atlas endpoint; resolve via one of "
            f"{', '.join('${' + t + '}' for t in sorted(LITELLM_ENDPOINT_TEMPLATES))} "
            f"(approved hosts: {', '.join(sorted(allowed))}) ({origin})"
        )
    # Strip a trailing slash for byte-stable output; LiteLLM expects a bare base.
    return resolved.rstrip("/")


@lru_cache(maxsize=1)
def _litellm_container_env_names() -> frozenset[str]:
    """Env vars the stack's litellm service already sets. The models overlay
    writes `<api_key_var>: ${<api_key_var>:-}` into that environment, so a
    reference named DATABASE_URL / REDIS_HOST / UI_PASSWORD blanked it."""
    compose = Path(__file__).resolve().parents[2] / "services" / "litellm" / "compose.yml"
    try:
        service = (yaml.safe_load(compose.read_text(encoding="utf-8")) or {})["services"]["litellm"]
    except (OSError, KeyError, TypeError, yaml.YAMLError):
        return frozenset()
    env = service.get("environment") or {}
    names = env.keys() if isinstance(env, Mapping) else (str(item).split("=", 1)[0] for item in env)
    return frozenset(names)


def _checked_api_key_var(api_key_var: str, name: str, origin: str) -> str:
    if not _LITELLM_ENV_VAR_RE.match(api_key_var):
        raise ConsumerManifestError(
            f"litellm_models entry {name!r} api_key_var {api_key_var!r} must be an "
            f"UPPER_SNAKE env var NAME (a reference, not a literal secret) ({origin})"
        )
    if api_key_var in _litellm_container_env_names():
        raise ConsumerManifestError(
            f"litellm_models entry {name!r} api_key_var {api_key_var!r} is already set on the "
            f"stack's litellm container; the generated overlay would replace it. Use a "
            f"consumer-specific name ({origin})"
        )
    return api_key_var


def _parse_litellm_models_block(
    data: Mapping[str, Any], consumer_name: str, manifest_path: Path
) -> list[LitellmModel]:
    """Parse + validate a manifest ``litellm_models:`` block into rows."""
    raw_block = data.get("litellm_models")
    if not raw_block:
        return []
    origin = str(manifest_path)
    if not isinstance(raw_block, Mapping):
        raise ConsumerManifestError(f"litellm_models must be a mapping in {manifest_path}")
    version = raw_block.get("version")
    if version != 1:
        raise ConsumerManifestError(
            f"litellm_models.version must be 1 (got {version!r}) in {manifest_path}"
        )
    raw_models = raw_block.get("models")
    if not isinstance(raw_models, list) or not raw_models:
        raise ConsumerManifestError(
            f"litellm_models.models must be a non-empty list in {manifest_path}"
        )

    reserved = _reserved_litellm_aliases()
    models: list[LitellmModel] = []
    seen: set[str] = set()
    for raw in raw_models:
        if not isinstance(raw, Mapping):
            raise ConsumerManifestError(
                f"litellm_models.models entries must be mappings in {manifest_path}"
            )
        keys = {str(k) for k in raw.keys()}
        if "api_key" in keys:
            raise ConsumerManifestError(
                f"litellm_models entry may not set a literal api_key; use api_key_var "
                f"(an env var NAME) for secret references ({origin})"
            )
        unknown = keys - _LITELLM_ALLOWED_MODEL_KEYS
        if unknown:
            raise ConsumerManifestError(
                f"litellm_models entry has unknown field(s) {sorted(unknown)}; allowed: "
                f"{sorted(_LITELLM_ALLOWED_MODEL_KEYS)} ({origin})"
            )
        name = str(raw.get("name") or "").strip()
        if not name:
            raise ConsumerManifestError(
                f"litellm_models entry requires a name in {manifest_path}"
            )
        if not _LITELLM_ALIAS_RE.match(name):
            raise ConsumerManifestError(
                f"litellm_models alias {name!r} must match [a-z0-9][a-z0-9._-]* ({origin})"
            )
        if name in reserved:
            raise ConsumerManifestError(
                f"litellm_models alias {name!r} is reserved for a stack-owned model "
                f"(a runtime row or a YAML catalog model) — pick a distinct alias ({origin})"
            )
        if name in seen:
            raise ConsumerManifestError(
                f"duplicate litellm_models alias {name!r} for consumer "
                f"{consumer_name!r} ({origin})"
            )
        seen.add(name)

        # Ownership is derived from the manifest; an explicit owner may only
        # RESTATE the consumer's own name, never claim another's.
        owner = raw.get("owner")
        if owner is not None and str(owner).strip() != consumer_name:
            raise ConsumerManifestError(
                f"litellm_models entry {name!r} declares owner {str(owner)!r} but "
                f"ownership is derived from the manifest ({consumer_name!r}) and cannot "
                f"be spoofed ({origin})"
            )

        raw_api_base = raw.get("api_base")
        if raw_api_base is None:
            raise ConsumerManifestError(
                f"litellm_models entry {name!r} requires an api_base ({origin})"
            )
        api_base = _resolve_litellm_api_base(str(raw_api_base), alias=name, origin=origin)

        api_key_var = raw.get("api_key_var")
        if api_key_var is not None:
            api_key_var = _checked_api_key_var(str(api_key_var).strip(), name, origin)

        description = raw.get("description")
        if description is not None:
            description = str(description)
        tags = tuple(
            str(tag).strip() for tag in _as_list(raw.get("tags")) if str(tag).strip()
        )
        model_info_raw = raw.get("model_info") or {}
        if model_info_raw and not isinstance(model_info_raw, Mapping):
            raise ConsumerManifestError(
                f"litellm_models entry {name!r} model_info must be a mapping ({origin})"
            )

        models.append(
            LitellmModel(
                consumer=consumer_name,
                name=name,
                api_base=api_base,
                model=f"openai/{name}",
                api_key_var=api_key_var or None,
                description=description,
                tags=tags,
                model_info=dict(model_info_raw),
            )
        )
    return models


def _validate_litellm_collisions(models: Iterable[LitellmModel]) -> None:
    """Reject alias collisions across every consumer (aliases are globally unique
    in the single generated LiteLLM config)."""
    owner: dict[str, str] = {}
    for model in models:
        if model.name in owner and owner[model.name] != model.consumer:
            raise ConsumerManifestError(
                f"litellm_models alias {model.name!r} declared by multiple consumers "
                f"({owner[model.name]} and {model.consumer})"
            )
        if model.name in owner:
            raise ConsumerManifestError(
                f"duplicate litellm_models alias {model.name!r} for consumer "
                f"{model.consumer!r}"
            )
        owner[model.name] = model.consumer


def _validate_custom_node_collisions(
    nodes: Iterable[tuple[str, ComfyUICustomNode]], atlas_names: frozenset[str]
) -> None:
    """Reject consumer custom-node names that collide with Atlas-shipped nodes
    or with another consumer's node under a divergent repo/ref. Identical
    repo+ref across consumers dedupes benignly (benign multi-consumer reuse)."""
    seen: dict[str, tuple[str, str, str]] = {}
    for consumer, node in nodes:
        if node.name in atlas_names:
            raise ConsumerManifestError(
                f"custom_nodes entry {node.name!r} collides with an Atlas-shipped "
                f"node (declared by consumer {consumer!r})"
            )
        prior = seen.get(node.name)
        if prior is not None:
            prior_consumer, prior_repo, prior_ref = prior
            if prior_repo != node.repo or prior_ref != node.ref:
                raise ConsumerManifestError(
                    f"custom_nodes entry {node.name!r} declared with divergent "
                    f"repo/ref by consumers {prior_consumer!r} and {consumer!r}"
                )
        else:
            seen[node.name] = (consumer, node.repo, node.ref)


def compile_litellm_model_rows(models: Iterable[LitellmModel]) -> list[dict[str, Any]]:
    """Compile rows to the LiteLLM ``model_list`` shape (deterministic order)."""
    return [model.to_row() for model in models]


def render_litellm_models_file(models: Iterable[LitellmModel]) -> str:
    """Render the generated ``consumer-models.yaml`` merged by litellm-init."""
    rows = compile_litellm_model_rows(models)
    body = yaml.safe_dump({"model_list": rows}, sort_keys=False, default_flow_style=False)
    header = (
        "# AUTO-GENERATED by Atlas consumer LiteLLM contract (#411) — do not edit.\n"
        "# Consumer-owned model rows merged into the LiteLLM config by\n"
        "# services/litellm/init/scripts/init.py BEFORE LiteLLM starts.\n"
        "# Regenerated every ./start.sh from the consumer manifest(s); a removed\n"
        "# manifest removes only its rows — stack rows (hermes/lightrag) untouched.\n"
    )
    return header + body


def litellm_credential_vars(models: Iterable[LitellmModel]) -> list[str]:
    """Ordered-unique api-key var NAMES the litellm container must receive."""
    out: list[str] = []
    seen: set[str] = set()
    for model in models:
        if model.api_key_var and model.api_key_var not in seen:
            out.append(model.api_key_var)
            seen.add(model.api_key_var)
    return out


def render_litellm_models_overlay(models: Iterable[LitellmModel]) -> str | None:
    """Render a compose overlay injecting consumer api-key *references* into the
    ``litellm`` container. Returns None when no model declares an api_key_var
    (nothing to inject). Only var NAMES appear — never resolved secret values."""
    cred_vars = litellm_credential_vars(models)
    if not cred_vars:
        return None
    lines = [
        "# AUTO-GENERATED by Atlas consumer LiteLLM contract (#411) — do not edit.",
        "# Injects consumer-declared api-key references into the litellm container",
        "# so it resolves os.environ/<VAR> at request time. Regenerated every start.",
        "services:",
        "  litellm:",
        "    environment:",
    ]
    for var in cred_vars:
        # Reference only — the value is sourced from .env (consumer-supplied).
        lines.append(f"      {var}: ${{{var}:-}}")
    return "\n".join(lines) + "\n"


# ─── Consumer n8n workflow seeding contract (#412) ───────────────────
#
# A consumer declares n8n workflows to seed in a versioned ``n8n_workflows``
# block. Atlas normalizes each workflow JSON to a stable, consumer-owned id (the
# idempotency key), strips it of embedded credential material, compiles a seed
# plan, and generates a compose overlay that runs an Atlas-owned ``n8n-seed``
# container (the n8n image, sharing the n8n schema) which imports/updates each
# workflow AFTER n8n is healthy — keyed by the stable id so repeated startup
# never duplicates an active workflow and never touches another consumer's or a
# user's workflow. Declared production webhooks can be probed for readiness
# (opt-in; a POST probe requires explicit ``probe: true`` because it can trigger
# side effects). All artifacts are regenerated every start, so removing a
# manifest drops only that consumer's workflows.

# Generated artifacts live under the gitignored volumes/ runtime tree.
N8N_CONSUMER_WORKFLOWS_DIR = Path("volumes/n8n/consumer-workflows")
N8N_CONSUMER_PLAN_PATH = N8N_CONSUMER_WORKFLOWS_DIR / "plan.json"
N8N_CONSUMER_OVERLAY_PATH = Path("volumes/n8n/consumer-workflows.compose.yml")

# Atlas-reserved id namespace for seeded workflows. Every imported workflow's DB
# id is prefixed with this so an upsert can never collide with a user/stack
# workflow — Atlas owns (and may reconcile/delete) exactly the ids under it.
N8N_SEED_ID_NAMESPACE = "atlas-consumer-"
_N8N_MAX_WORKFLOW_ID = 36  # n8n workflow_entity.id is varchar(36)

# Top-level workflow fields stripped during normalization: they carry runtime
# state / pinned execution payloads (a secret-leak carrier) and have no place in
# a fresh seed template.
_N8N_STRIPPED_FIELDS = ("staticData", "pinData")

_N8N_ID_RE = __import__("re").compile(r"^[a-z0-9][a-z0-9._-]*$")
_N8N_ACTIVE_POLICIES = frozenset({"fromJson", "true", "false"})
_N8N_WEBHOOK_METHODS = frozenset({"GET", "HEAD", "POST"})
_N8N_ALLOWED_WORKFLOW_KEYS = frozenset(
    {"id", "path", "active", "checksum", "version", "required_webhooks", "owner"}
)
_N8N_ALLOWED_WEBHOOK_KEYS = frozenset({"path", "method", "expect_status", "probe"})


def _parse_n8n_webhook(
    raw: Any, *, workflow_id: str, origin: str
) -> N8nWebhookProbe:
    if not isinstance(raw, Mapping):
        raise ConsumerManifestError(
            f"n8n_workflows[{workflow_id!r}].required_webhooks entries must be "
            f"mappings ({origin})"
        )
    unknown = {str(k) for k in raw.keys()} - _N8N_ALLOWED_WEBHOOK_KEYS
    if unknown:
        raise ConsumerManifestError(
            f"n8n_workflows[{workflow_id!r}] webhook has unknown field(s) "
            f"{sorted(unknown)}; allowed: {sorted(_N8N_ALLOWED_WEBHOOK_KEYS)} ({origin})"
        )
    path = str(raw.get("path") or "").strip()
    if not path.startswith("/"):
        raise ConsumerManifestError(
            f"n8n_workflows[{workflow_id!r}] webhook path {path!r} must start with "
            f"'/' ({origin})"
        )
    method = str(raw.get("method") or "GET").strip().upper()
    if method not in _N8N_WEBHOOK_METHODS:
        raise ConsumerManifestError(
            f"n8n_workflows[{workflow_id!r}] webhook method {method!r} must be one of "
            f"{sorted(_N8N_WEBHOOK_METHODS)} ({origin})"
        )
    raw_status = raw.get("expect_status", 200)
    if isinstance(raw_status, bool) or not isinstance(raw_status, int):
        raise ConsumerManifestError(
            f"n8n_workflows[{workflow_id!r}] webhook expect_status must be an integer "
            f"({origin})"
        )
    raw_probe = raw.get("probe", False)
    if not isinstance(raw_probe, bool):
        raise ConsumerManifestError(
            f"n8n_workflows[{workflow_id!r}] webhook probe must be a boolean ({origin})"
        )
    # A POST probe can trigger workflow side effects, so it is opt-in: it is only
    # actually issued when explicitly ``probe: true``. (Non-probe POST webhooks
    # are still tracked for route-collision detection but never called.)
    return N8nWebhookProbe(
        path=path, method=method, expect_status=int(raw_status), probe=bool(raw_probe)
    )


def _parse_n8n_workflows_block(
    data: Mapping[str, Any],
    consumer_name: str,
    base_dir: Path,
    manifest_path: Path,
) -> list[N8nWorkflow]:
    """Parse + validate a manifest ``n8n_workflows:`` block into rows."""
    raw_block = data.get("n8n_workflows")
    if not raw_block:
        return []
    origin = str(manifest_path)
    if not isinstance(raw_block, Mapping):
        raise ConsumerManifestError(f"n8n_workflows must be a mapping in {manifest_path}")
    version = raw_block.get("version")
    if version != 1:
        raise ConsumerManifestError(
            f"n8n_workflows.version must be 1 (got {version!r}) in {manifest_path}"
        )
    raw_workflows = raw_block.get("workflows")
    if not isinstance(raw_workflows, list) or not raw_workflows:
        raise ConsumerManifestError(
            f"n8n_workflows.workflows must be a non-empty list in {manifest_path}"
        )

    workflows: list[N8nWorkflow] = []
    seen: set[str] = set()
    for raw in raw_workflows:
        if not isinstance(raw, Mapping):
            raise ConsumerManifestError(
                f"n8n_workflows.workflows entries must be mappings in {manifest_path}"
            )
        unknown = {str(k) for k in raw.keys()} - _N8N_ALLOWED_WORKFLOW_KEYS
        if unknown:
            raise ConsumerManifestError(
                f"n8n_workflows entry has unknown field(s) {sorted(unknown)}; allowed: "
                f"{sorted(_N8N_ALLOWED_WORKFLOW_KEYS)} ({origin})"
            )
        wid = str(raw.get("id") or "").strip()
        if not wid:
            raise ConsumerManifestError(
                f"n8n_workflows entry requires a stable id in {manifest_path}"
            )
        if not _N8N_ID_RE.match(wid):
            raise ConsumerManifestError(
                f"n8n_workflows id {wid!r} must match [a-z0-9][a-z0-9._-]* ({origin})"
            )
        if len(N8N_SEED_ID_NAMESPACE + wid) > _N8N_MAX_WORKFLOW_ID:
            # n8n stores workflow_entity.id as varchar(36); a longer seed id
            # fails the import, which the seed logs and exits 0 on.
            raise ConsumerManifestError(
                f"n8n_workflows id {wid!r} is too long: at most "
                f"{_N8N_MAX_WORKFLOW_ID - len(N8N_SEED_ID_NAMESPACE)} characters ({origin})"
            )
        if wid == N8N_CONSUMER_PLAN_PATH.stem:
            # <id>.json shares the directory with plan.json, which overwrote
            # the workflow and was then imported as one.
            raise ConsumerManifestError(
                f"n8n_workflows id {wid!r} is reserved for the seed plan ({origin})"
            )
        if wid in seen:
            raise ConsumerManifestError(
                f"duplicate n8n_workflows id {wid!r} for consumer {consumer_name!r} "
                f"({origin})"
            )
        seen.add(wid)

        # Ownership is derived from the manifest; an explicit owner may only
        # RESTATE the consumer's own name, never claim another's.
        owner = raw.get("owner")
        if owner is not None and str(owner).strip() != consumer_name:
            raise ConsumerManifestError(
                f"n8n_workflows entry {wid!r} declares owner {str(owner)!r} but ownership "
                f"is derived from the manifest ({consumer_name!r}) and cannot be spoofed "
                f"({origin})"
            )

        raw_path = raw.get("path")
        if raw_path is None:
            raise ConsumerManifestError(
                f"n8n_workflows entry {wid!r} requires a path ({origin})"
            )
        source_path = _resolve_existing_file(
            base_dir, str(raw_path), label=f"n8n_workflows[{wid!r}].path"
        )

        # `active: false` unquoted is a YAML boolean, and `False or "fromJson"`
        # is "fromJson" — so the one value that means "keep this workflow OFF"
        # silently became "do whatever the JSON says", which for a shipped
        # workflow file usually means active: true and a live webhook. The
        # asymmetry gives the bug away: `active: true` renders "True", which is
        # not a policy and is loudly rejected two lines below. Map the booleans
        # explicitly before falling back.
        raw_active = raw.get("active")
        if isinstance(raw_active, bool):
            active = "true" if raw_active else "false"
        elif raw_active is None:
            active = "fromJson"
        else:
            # Anything else is rendered and validated below. The previous
            # `raw_active or "fromJson"` covered only `False`, so `0`, `""`,
            # `[]` and `{}` all fell through to "do whatever the JSON says" —
            # which for a shipped workflow usually means active: true and a
            # live webhook — while the mirror-image `1` was loudly rejected.
            active = str(raw_active).strip()
        if active not in _N8N_ACTIVE_POLICIES:
            raise ConsumerManifestError(
                f"n8n_workflows entry {wid!r} active {active!r} must be one of "
                f"{sorted(_N8N_ACTIVE_POLICIES)} ({origin})"
            )

        checksum = raw.get("checksum")
        if checksum is not None:
            checksum = str(checksum).strip()
            _validate_n8n_checksum(source_path, checksum, workflow_id=wid, origin=origin)

        version_field = raw.get("version")
        version_field = None if version_field is None else str(version_field)

        webhooks = tuple(
            _parse_n8n_webhook(w, workflow_id=wid, origin=origin)
            for w in _as_list(raw.get("required_webhooks"))
        )

        # Load + validate the workflow JSON (parseable, mapping, credential-safe).
        _load_and_check_workflow_json(source_path, workflow_id=wid, origin=origin)

        workflows.append(
            N8nWorkflow(
                consumer=consumer_name,
                id=wid,
                source_path=source_path,
                active=active,
                checksum=checksum,
                version=version_field,
                webhooks=webhooks,
            )
        )
    return workflows


def _validate_n8n_checksum(
    path: Path, checksum: str, *, workflow_id: str, origin: str
) -> None:
    """Verify an optional ``sha256:<hex>`` checksum against the workflow file."""
    import hashlib

    algo, _, expected = checksum.partition(":")
    if algo.lower() != "sha256" or not expected:
        raise ConsumerManifestError(
            f"n8n_workflows[{workflow_id!r}] checksum must be 'sha256:<hex>' ({origin})"
        )
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual.lower() != expected.strip().lower():
        raise ConsumerManifestError(
            f"n8n_workflows[{workflow_id!r}] checksum mismatch for {path}: expected "
            f"{expected}, got {actual} ({origin})"
        )


def _load_and_check_workflow_json(
    path: Path, *, workflow_id: str, origin: str
) -> dict[str, Any]:
    """Load a workflow JSON and reject embedded credential material.

    n8n stores credential *secrets* separately; a node references a credential by
    a ``{id, name}`` mapping only. Anything else under a node's ``credentials`` —
    a string/list value (a raw secret), or a mapping with keys beyond id/name (a
    ``data`` payload) — means secret material was exported into the workflow,
    which must never live in a seeded file or a generated log. Malformed JSON is
    rejected here so a bad file surfaces at load, not at container runtime.

    Note: ``staticData`` (runtime cursor/token state) and ``pinData`` (pinned
    execution payloads, which routinely carry response bodies with tokens) are
    the other secret carriers in an n8n export; they are *stripped* during
    normalization (see ``compile_n8n_normalized_workflow``) rather than rejected,
    since a fresh seed template has no business shipping either.
    """
    import json

    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ConsumerManifestError(
            f"n8n_workflows[{workflow_id!r}] {path} is not valid JSON: {exc} ({origin})"
        ) from exc
    if not isinstance(doc, dict):
        raise ConsumerManifestError(
            f"n8n_workflows[{workflow_id!r}] {path} must be a JSON object ({origin})"
        )
    for node in doc.get("nodes", []) or []:
        if not isinstance(node, Mapping):
            continue
        creds = node.get("credentials")
        if creds is None:
            continue
        # A real n8n export always emits ``credentials`` as a type-keyed mapping
        # ({cred_type: {id, name}}). A non-mapping CONTAINER (a list/string/number)
        # is a hand-crafted attempt to smuggle secret material in a shape the
        # per-type loop below would never inspect — reject it outright rather than
        # skip it (skipping is exactly the fail-open hole that let a list/string
        # credential value reach the seeded file).
        if not isinstance(creds, Mapping):
            raise ConsumerManifestError(
                f"n8n_workflows[{workflow_id!r}] node credentials must be a mapping of "
                f"{{credential_type: {{id, name}}}}, not a {type(creds).__name__}; "
                f"never embed secrets ({origin})"
            )
        for cred_type, cred_ref in creds.items():
            # A credential reference MUST be a mapping of exactly {id, name}. A
            # non-mapping value (string/list/number) is a raw inline secret; a
            # mapping with extra keys is an embedded credential ``data`` payload.
            if not isinstance(cred_ref, Mapping):
                raise ConsumerManifestError(
                    f"n8n_workflows[{workflow_id!r}] credential {cred_type!r} must be a "
                    f"{{id, name}} reference, not an inline value; never embed secrets "
                    f"({origin})"
                )
            extra = {str(k) for k in cred_ref.keys()} - {"id", "name"}
            if extra:
                raise ConsumerManifestError(
                    f"n8n_workflows[{workflow_id!r}] embeds credential material "
                    f"({cred_type}: {sorted(extra)}); reference credentials by "
                    f"id/name only, never inline secrets ({origin})"
                )
    return doc


def _validate_n8n_collisions(workflows: Iterable[N8nWorkflow]) -> None:
    """Reject id collisions across consumers and duplicate webhook routes."""
    owner: dict[str, str] = {}
    route_owner: dict[str, str] = {}
    for wf in workflows:
        if wf.id in owner and owner[wf.id] != wf.consumer:
            raise ConsumerManifestError(
                f"n8n_workflows id {wf.id!r} declared by multiple consumers "
                f"({owner[wf.id]} and {wf.consumer})"
            )
        if wf.id in owner:
            raise ConsumerManifestError(
                f"duplicate n8n_workflows id {wf.id!r} for consumer {wf.consumer!r}"
            )
        owner[wf.id] = wf.consumer
        for probe in wf.webhooks:
            key = f"{probe.method} {probe.path}"
            if key in route_owner:
                raise ConsumerManifestError(
                    f"n8n_workflows webhook route {key!r} declared by two workflows "
                    f"({route_owner[key]} and {wf.id})"
                )
            route_owner[key] = wf.id


def compile_n8n_normalized_workflow(workflow: N8nWorkflow) -> str:
    """Render the normalized workflow JSON the seed imports.

    The top-level ``id`` is set to the Atlas-reserved namespaced ``seed_id`` (the
    idempotency key that can't collide with a user/stack workflow), the
    activation policy is baked in when it is not ``fromJson`` (so
    ``n8n import:workflow`` upserts with the intended active state), and
    runtime/pinned state fields that could carry secrets are stripped.
    """
    import json

    doc = _load_and_check_workflow_json(
        workflow.source_path, workflow_id=workflow.id, origin=str(workflow.source_path)
    )
    doc["id"] = workflow.seed_id
    if workflow.active == "true":
        doc["active"] = True
    elif workflow.active == "false":
        doc["active"] = False
    # ``fromJson`` leaves the file's own ``active`` field untouched.
    for stripped in _N8N_STRIPPED_FIELDS:
        doc.pop(stripped, None)
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def compile_n8n_plan(workflows: Iterable[N8nWorkflow]) -> str:
    """Render the seed plan the n8n-seed container reads (deterministic)."""
    import json

    plan = {
        "version": 1,
        # The reserved id namespace the seed reconciles: any workflow in n8n
        # under this prefix that is NOT in ``workflows`` below is an orphan from a
        # since-removed manifest entry and is deactivated + deleted by the seed.
        "namespace": N8N_SEED_ID_NAMESPACE,
        "workflows": [
            {
                "id": wf.id,               # declared id (manifest identity, logs)
                "seed_id": wf.seed_id,     # namespaced DB id (import/activate key)
                "consumer": wf.consumer,
                "file": wf.container_path,
                "active": wf.active,
                "webhooks": [
                    {
                        "path": p.path,
                        "method": p.method,
                        "expect_status": p.expect_status,
                        "probe": p.probe,
                    }
                    for p in wf.webhooks
                ],
            }
            for wf in workflows
        ],
    }
    return json.dumps(plan, indent=2, sort_keys=True) + "\n"


def compile_n8n_artifacts(
    workflows: Iterable[N8nWorkflow], root: Path
) -> list[GeneratedArtifact]:
    """Build every generated seed file: one normalized workflow JSON per row plus
    the plan.json the seed container reads."""
    workflows = list(workflows)
    artifacts: list[GeneratedArtifact] = []
    for wf in workflows:
        artifacts.append(
            GeneratedArtifact(
                path=root / N8N_CONSUMER_WORKFLOWS_DIR / f"{wf.id}.json",
                content=compile_n8n_normalized_workflow(wf),
            )
        )
    artifacts.append(
        GeneratedArtifact(
            path=root / N8N_CONSUMER_PLAN_PATH,
            content=compile_n8n_plan(workflows),
        )
    )
    return artifacts


def render_n8n_seed_overlay(workflows: Iterable[N8nWorkflow]) -> str:
    """Render the compose overlay that runs the Atlas-owned ``n8n-seed`` container.

    The container uses the n8n image (so it has the ``n8n`` CLI + the n8n schema)
    and imports the normalized workflows AFTER n8n is healthy. Bind-mount paths
    are repo-root-relative because the overlay is merged via ``-f`` (project
    directory = repo root), NOT the native ``include:`` directive.
    """
    workflows = list(workflows)
    lines = [
        "# AUTO-GENERATED by Atlas consumer n8n workflow contract (#412) — do not edit.",
        "# Seeds consumer-declared workflows into n8n after it is healthy, keyed by",
        "# a stable id (idempotent). Regenerated every start; a removed manifest",
        "# drops only its own workflows.",
        "services:",
        "  n8n-seed:",
        "    image: ${N8N_IMAGE}",
        "    container_name: ${PROJECT_NAME}-n8n-seed",
        '    restart: "no"',
        "    depends_on:",
        "      n8n:",
        "        condition: service_healthy",
        "    environment:",
        "      DB_TYPE: postgresdb",
        "      DB_POSTGRESDB_HOST: ${SUPAVISOR_DB_HOST:-supabase-db}",
        "      DB_POSTGRESDB_PORT: ${SUPAVISOR_DB_PORT_VALUE:-5432}",
        "      DB_POSTGRESDB_DATABASE: ${SUPABASE_DB_NAME}",
        "      DB_POSTGRESDB_USER: ${SUPAVISOR_DB_USER:-${N8N_DB_USER:?N8N_DB_USER is required}}",
        "      DB_POSTGRESDB_PASSWORD: ${N8N_DB_PASSWORD:?N8N_DB_PASSWORD is required}",
        "      DB_POSTGRESDB_SCHEMA: n8n",
        "      DB_SCHEMA: n8n",
        "      N8N_ENCRYPTION_KEY: ${N8N_ENCRYPTION_KEY}",
        "      # Public-API key (optional) — when set, the seed activates workflows",
        "      # via the API so production webhooks register on the RUNNING n8n",
        "      # without a restart. Empty → import-only; webhook registers next boot.",
        "      N8N_API_KEY: ${N8N_API_KEY:-}",
        "      # In-network base URL the seed uses for /healthz + webhook probes.",
        "      N8N_SEED_BASE_URL: http://n8n:5678",
        "      N8N_SEED_PLAN: /consumer-workflows/plan.json",
        "      N8N_SEED_HTTP_TIMEOUT_MS: ${N8N_SEED_HTTP_TIMEOUT_MS:-10000}",
        "      N8N_SEED_COMMAND_TIMEOUT_MS: ${N8N_SEED_COMMAND_TIMEOUT_MS:-120000}",
        "      N8N_SEED_MAX_RESPONSE_BYTES: ${N8N_SEED_MAX_RESPONSE_BYTES:-1048576}",
        '    entrypoint: ["/bin/sh", "/scripts/seed-workflows.sh"]',
        "    volumes:",
        "      - ./services/n8n/init/scripts:/scripts:ro",
        "      - ./volumes/n8n/consumer-workflows:/consumer-workflows:ro",
        "    networks:",
        "      - backend-network",
    ]
    return "\n".join(lines) + "\n"


# ─── Consumer RAG ingestion profile contract (#413) ──────────────────
#
# A consumer declares versioned ``rag_ingestion_profiles`` describing a
# repeatable ingestion lifecycle (discover → parse → chunk → embed → vector
# write → LightRAG upload → drain → finalize) over an Atlas-mounted corpus or a
# MinIO prefix. Atlas validates + normalizes each profile, hashes it into a
# stable ``revision`` (the third field of the ingestion idempotency key), and
# compiles a single JSON profiles file the backend reads at runtime plus a
# compose overlay that bind-mounts it into the backend and points
# ``RAG_INGESTION_PROFILES_FILE`` at it. The backend owns the ingestion engine;
# the manifest owns only the declarative profile. All artifacts regenerate every
# start, so removing a manifest drops only that consumer's profiles.

RAG_INGESTION_PROFILES_PATH = Path("volumes/backend/rag-ingestion-profiles.json")
RAG_INGESTION_OVERLAY_PATH = Path("volumes/backend/rag-ingestion-profiles.compose.yml")
# Fixed path the profiles file is mounted at inside the backend container.
# Lives under the reserved /atlas-consumer-config/ directory — NOT /app —
# because /app is already a host-directory source bind; Docker Desktop/
# VirtioFS rejects creating a nested single-file mountpoint inside it
# ("mountpoint … is outside of rootfs", #533). The reserved directory is an
# internal Atlas container contract for generated consumer registries.
RAG_INGESTION_CONTAINER_PATH = "/atlas-consumer-config/rag-ingestion-profiles.json"

_RAG_NAME_RE = __import__("re").compile(r"^[a-z0-9][a-z0-9._-]*$")
# collection_prefix must start uppercase: Weaviate silently capitalizes the
# first letter of a stored class name, but the backend's reconcile step issues a
# case-sensitive GraphQL `Get { <class> }` with the un-capitalized name. A
# lowercase-first prefix therefore writes to `Ragshowcase_…` but queries
# `ragshowcase_…` → unknown field → the vector_write phase fails. Rejecting it
# here (fail-fast, clear error) beats a cryptic runtime failure.
_RAG_IDENT_RE = __import__("re").compile(r"^[A-Z][A-Za-z0-9_]*$")
_RAG_CLASS_SANITIZE_RE = __import__("re").compile(r"[^0-9A-Za-z]")


def _weaviate_class_name(collection_prefix: str, profile_name: str) -> str:
    """Backend-equivalent Weaviate class-name composition (see the backend's
    rag_ingestion.service.weaviate_class_name). The profile name's non-alnum
    chars (`.`/`-`) are sanitized to `_` so collision detection here matches the
    class name the backend actually writes/reconciles."""
    return f"{collection_prefix}_{_RAG_CLASS_SANITIZE_RE.sub('_', profile_name)}"
_RAG_CORPUS_SOURCES = frozenset({"mount", "minio"})
_RAG_PARSERS = frozenset({"docling", "tika", "plain_text"})
_RAG_CHUNK_STRATEGIES = frozenset({"token", "recursive", "semantic"})
_RAG_VECTOR_BACKENDS = frozenset({"weaviate"})
_RAG_GRAPH_BACKENDS = frozenset({"lightrag"})
_RAG_GRAPH_MODES = frozenset({"upload_documents"})
_RAG_UNAVAIL = frozenset({"fail", "skip"})
_RAG_ALLOWED_PROFILE_KEYS = frozenset(
    {"name", "owner", "corpus", "parser_order", "chunker", "vector_targets", "graph_targets"}
)
_RAG_ALLOWED_CORPUS_KEYS = frozenset({"source", "path", "bucket", "prefix"})
_RAG_ALLOWED_CHUNKER_KEYS = frozenset({"strategy", "chunk_size", "overlap"})
_RAG_ALLOWED_VECTOR_KEYS = frozenset({"backend", "collection_prefix", "on_unavailable"})
_RAG_ALLOWED_GRAPH_KEYS = frozenset(
    {"backend", "mode", "wait_for_extraction", "timeout_seconds", "on_unavailable"}
)


def _rag_int(raw: Any, *, field_name: str, profile: str, origin: str, minimum: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] {field_name} must be an integer ({origin})"
        )
    if raw < minimum:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] {field_name} must be >= {minimum} ({origin})"
        )
    return int(raw)


_HOST_ALLOWED_KEYS = frozenset(
    {"name", "command", "port", "workdir", "bind", "env", "venv", "install",
     "health", "allow_remote"}
)
_HOST_VENV_KEYS = frozenset({"python", "metal", "requirements", "packages"})
_HOST_HEALTH_KEYS = frozenset({"kind", "path", "expect_json", "timeout"})
_HOST_HEALTH_KINDS = frozenset({"tcp", "http"})


def _contained_path(base_dir: Path, raw_path: str, *, label: str, must_be: str) -> Path:
    """Resolve a declared path and refuse one that escapes the consumer root.

    Stricter than the sibling ``_resolve_existing_*`` helpers on purpose: a
    managed host service declares things Atlas *executes*, so a manifest that
    reaches outside its own tree for a working directory or a requirements
    file is a mistake worth failing on rather than resolving quietly.
    """
    path = Path(str(raw_path)).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    path = path.resolve()
    root = base_dir.resolve()
    if not path.is_relative_to(root):
        raise ConsumerManifestError(
            f"{label} resolves outside the consumer root ({path} not under {root}); "
            f"a managed host service may only reference paths it owns"
        )
    if must_be == "dir" and not path.is_dir():
        raise ConsumerManifestError(f"{label} does not exist or is not a directory: {path}")
    if must_be == "file" and not path.is_file():
        raise ConsumerManifestError(f"{label} does not exist or is not a file: {path}")
    return path


def _parse_host_venv(raw: Any, *, name: str, base_dir: Path, origin: str) -> VenvSpec | None:
    if raw is None:
        return None
    raw = _host_mapping(
        raw, _HOST_VENV_KEYS,
        label=f"managed_host_services[{name!r}].venv", origin=origin,
    )
    requirements = raw.get("requirements")
    resolved = (
        _contained_path(
            base_dir, str(requirements),
            label=f"managed_host_services[{name!r}].venv.requirements", must_be="file",
        )
        if requirements is not None
        else None
    )
    python = str(raw.get("python") or "python3").strip()
    # `3.13` is the natural thing to write and means the `python3.13` binary.
    if python and python[0].isdigit():
        python = f"python{python}"
    return VenvSpec(
        python=python,
        metal=_host_boolean(
            raw.get("metal", False),
            label=f"managed_host_services[{name!r}].venv.metal",
            origin=origin,
        ),
        requirements=resolved,
        packages=tuple(str(pkg) for pkg in _as_list(raw.get("packages"))),
    )


def _apply_blender_mcp_block(data: Mapping[str, Any], env_state: tuple, origin: str) -> None:
    """``blender_mcp: {instances: N}`` (#851) sets BLENDER_MCP_INSTANCES."""
    block = data.get("blender_mcp")
    if block is not None and block != {}:  # an empty block declares nothing
        env_overrides, env_origins = env_state
        value = _blender_mcp_instances(data["blender_mcp"], origin)
        _set_scalar(env_overrides, env_origins, "BLENDER_MCP_INSTANCES", value, origin)


def _blender_mcp_instances(raw: Any, origin: str) -> str:
    block = _host_mapping(raw, frozenset({"instances"}), label="blender_mcp", origin=origin)
    instances = block.get("instances", 1)
    if isinstance(instances, bool) or not isinstance(instances, int) or not 1 <= instances <= 16:
        raise ConsumerManifestError(
            f"blender_mcp.instances must be an integer from 1 to 16, got {instances!r} ({origin})"
        )
    return str(instances)


def _host_mapping(raw: Any, allowed: frozenset, *, label: str, origin: str) -> Mapping[str, Any]:
    """Shared shape guard: must be a mapping, may only use known keys."""
    if not isinstance(raw, Mapping):
        raise ConsumerManifestError(f"{label} must be a mapping ({origin})")
    unknown = {str(k) for k in raw.keys()} - allowed
    if unknown:
        raise ConsumerManifestError(
            f"{label} has unknown field(s) {sorted(unknown)}; "
            f"allowed: {sorted(allowed)} ({origin})"
        )
    return raw


def _host_health_kind(raw: Mapping[str, Any], *, label: str, origin: str) -> str:
    # A declared path implies an HTTP probe; requiring both is a trap that
    # silently degrades a real health check into a bare port knock.
    kind = str(raw.get("kind") or ("http" if raw.get("path") else "tcp")).strip().lower()
    if kind not in _HOST_HEALTH_KINDS:
        raise ConsumerManifestError(
            f"{label}.kind {kind!r} must be one of {sorted(_HOST_HEALTH_KINDS)} ({origin})"
        )
    return kind


def _parse_host_health(raw: Any, *, name: str, origin: str) -> HealthProbe:
    if raw is None:
        return HealthProbe()
    label = f"managed_host_services[{name!r}].health"
    block = _host_mapping(raw, _HOST_HEALTH_KEYS, label=label, origin=origin)
    expect = block.get("expect_json") or {}
    if not isinstance(expect, Mapping):
        raise ConsumerManifestError(f"{label}.expect_json must be a mapping ({origin})")
    raw_timeout = block.get("timeout", 5.0)
    try:
        if isinstance(raw_timeout, bool):
            raise ValueError
        timeout = float(raw_timeout)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ConsumerManifestError(
            f"{label}.timeout must be a finite positive number ({origin})"
        ) from None
    path = str(block.get("path") or "/")
    if not path.startswith("/"):
        # `health` became http://127.0.0.1:PORThealth (cycle 39).
        raise ConsumerManifestError(f"{label}.path must start with '/' ({origin})")
    return HealthProbe(
        kind=_host_health_kind(block, label=label, origin=origin),
        path=path,
        expect_json=dict(expect),
        timeout=timeout,
    )


def _parse_host_port(raw: Any, *, name: str, origin: str) -> int:
    try:
        if isinstance(raw, bool) or not isinstance(raw, (int, str)):
            raise ValueError
        port = int(raw)
    except (TypeError, ValueError):
        raise ConsumerManifestError(
            f"managed_host_services[{name!r}].port must be an integer ({origin})"
        ) from None
    if not 1 <= port <= 65535:
        raise ConsumerManifestError(
            f"managed_host_services[{name!r}].port {port} is out of range 1-65535 ({origin})"
        )
    return port


_BUILTIN_MANAGED_HOSTS = frozenset({"comfyui-mps", "vllm-metal", "blender-mcp"})


def _stack_endpoint_names() -> frozenset[str]:
    """Stack services the endpoints export names ATLAS_<NAME>_HOST_ENDPOINT;
    a host service with one of these names overrode that export."""
    try:
        from core.endpoints_contract import CONSUMER_SERVICES
    except ImportError:  # loose-import context
        return frozenset()
    return frozenset(svc.service.lower().replace("_", "-") for svc in CONSUMER_SERVICES)


def _host_service_name(raw: Mapping[str, Any], *, origin: str, seen: set[str]) -> str:
    name = str(raw.get("name") or "").strip()
    if not _HOST_NAME_RE.match(name):
        raise ConsumerManifestError(
            f"managed_host_services name {name!r} must match [a-z0-9][a-z0-9-]* — it "
            f"becomes a state directory and an env-var name ({origin})"
        )
    if name in _BUILTIN_MANAGED_HOSTS or name in _stack_endpoint_names():
        # Same ~/.atlas/<name>/<name>.pid as the built-in: a declared host
        # with this name could stop the built-in's process or remove its
        # checkout and venv.
        raise ConsumerManifestError(
            f"managed_host_services name {name!r} is reserved for Atlas's built-in "
            f"managed host ({origin})"
        )
    if name in seen:
        raise ConsumerManifestError(
            f"duplicate managed_host_services name {name!r} ({origin})"
        )
    seen.add(name)
    return name


def _host_workdir(raw: Mapping[str, Any], *, name: str, base_dir: Path) -> Path:
    """Defaults to the declaring manifest's own directory."""
    workdir = raw.get("workdir")
    if workdir is None:
        return base_dir.resolve()
    return _contained_path(
        base_dir, str(workdir),
        label=f"managed_host_services[{name!r}].workdir", must_be="dir",
    )


def _host_environment(raw: Mapping[str, Any], *, name: str, origin: str) -> dict[str, str]:
    if "env" not in raw:
        return {}
    value = raw["env"]
    if not isinstance(value, Mapping):
        raise ConsumerManifestError(
            f"managed_host_services[{name!r}].env must be a mapping ({origin})"
        )
    if any(item is None for item in value.values()):
        raise ConsumerManifestError(
            f"managed_host_services[{name!r}].env values must not be null ({origin})"
        )
    # _env_text spelling: str(True) wrote "True", as env.values once did.
    return {str(key): str(_env_text(item)) for key, item in value.items()}


def _host_boolean(value: Any, *, label: str, origin: str) -> bool:
    if not isinstance(value, bool):
        raise ConsumerManifestError(f"{label} must be a boolean ({origin})")
    return value


def _host_allow_remote(raw: Mapping[str, Any], *, name: str, origin: str) -> bool:
    return _host_boolean(
        raw.get("allow_remote", False),
        label=f"managed_host_services[{name!r}].allow_remote",
        origin=origin,
    )


def _parse_host_service(
    raw: Any, *, consumer_name: str, base_dir: Path, origin: str, seen: set[str]
) -> HostProcessSpec:
    raw = _host_mapping(
        raw, _HOST_ALLOWED_KEYS, label="managed_host_services entry", origin=origin
    )
    name = _host_service_name(raw, origin=origin, seen=seen)
    try:
        command = split_command(
            raw.get("command"), origin=origin,
            field_name=f"managed_host_services[{name!r}].command",
        )
        install = tuple(
            split_command(
                step, origin=origin,
                field_name=f"managed_host_services[{name!r}].install[{index}]",
            )
            for index, step in enumerate(_as_list(raw.get("install")))
        )
    except ManagedHostError as exc:
        raise ConsumerManifestError(str(exc)) from exc
    return HostProcessSpec(
        name=name,
        command=command,
        port=_parse_host_port(raw.get("port"), name=name, origin=origin),
        workdir=_host_workdir(raw, name=name, base_dir=base_dir),
        bind=str(raw.get("bind") or "127.0.0.1").strip(),
        env=_host_environment(raw, name=name, origin=origin),
        venv=_parse_host_venv(raw.get("venv"), name=name, base_dir=base_dir, origin=origin),
        install=install,
        health=_parse_host_health(raw.get("health"), name=name, origin=origin),
        allow_remote=_host_allow_remote(raw, name=name, origin=origin),
        owner=consumer_name,
    )


def _validate_host_service_collisions(
    specs: list[HostProcessSpec],
) -> list[HostProcessSpec]:
    """Two declarations cannot claim one host service; returns ``specs``
    with exact repeats (the same manifest loaded twice) collapsed.

    The name is the state directory (``~/.atlas/<name>``) AND the endpoint
    env var, so a collision is not a merge — it is two lifecycles writing one
    pid file. Any differing declaration of a name is rejected, including two
    manifests whose consumers share a ``name`` (and so an owner).
    """
    by_name: dict[str, HostProcessSpec] = {}
    for spec in specs:
        prior = by_name.get(spec.name)
        if prior is not None and prior != spec:
            raise ConsumerManifestError(
                f"managed_host_services name {spec.name!r} is declared twice "
                f"(by {prior.owner!r} and {spec.owner!r}) with different settings; "
                f"the name owns ~/.atlas/{spec.name} and {spec.endpoint_var} "
                f"and cannot be shared"
            )
        by_name.setdefault(spec.name, spec)
    return list(by_name.values())


def _parse_managed_host_services_block(
    data: Mapping[str, Any], consumer_name: str, base_dir: Path, manifest_path: Path
) -> list[HostProcessSpec]:
    """Parse + validate a manifest ``managed_host_services:`` block (#795)."""
    raw_block = data.get("managed_host_services")
    if not raw_block:
        return []
    if not isinstance(raw_block, list):
        raise ConsumerManifestError(
            f"managed_host_services must be a list in {manifest_path}"
        )
    seen: set[str] = set()
    return [
        _parse_host_service(
            raw, consumer_name=consumer_name, base_dir=base_dir,
            origin=str(manifest_path), seen=seen,
        )
        for raw in raw_block
    ]


def _parse_rag_corpus(raw: Any, *, profile: str, origin: str) -> RagCorpus:
    if not isinstance(raw, Mapping):
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] corpus must be a mapping ({origin})"
        )
    unknown = {str(k) for k in raw.keys()} - _RAG_ALLOWED_CORPUS_KEYS
    if unknown:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] corpus has unknown field(s) "
            f"{sorted(unknown)}; allowed: {sorted(_RAG_ALLOWED_CORPUS_KEYS)} ({origin})"
        )
    source = str(raw.get("source") or "").strip()
    if source not in _RAG_CORPUS_SOURCES:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] corpus.source {source!r} must be one of "
            f"{sorted(_RAG_CORPUS_SOURCES)} ({origin})"
        )
    if source == "mount":
        path = str(raw.get("path") or "").strip()
        if not path:
            raise ConsumerManifestError(
                f"rag_ingestion_profiles[{profile!r}] corpus.path is required for source=mount "
                f"({origin})"
            )
        # Security boundary: a mount corpus is a repo/container-relative path only.
        # An absolute path or a '..' segment could escape the read-only corpus root
        # and point the ingestion engine at an arbitrary host location.
        if path.startswith("/") or path.startswith("~"):
            raise ConsumerManifestError(
                f"rag_ingestion_profiles[{profile!r}] corpus.path {path!r} must be relative "
                f"(no leading '/' or '~') — arbitrary host paths are not allowed ({origin})"
            )
        if ".." in Path(path).parts:
            raise ConsumerManifestError(
                f"rag_ingestion_profiles[{profile!r}] corpus.path {path!r} must not contain "
                f"'..' — it may not escape the corpus root ({origin})"
            )
        return RagCorpus(source="mount", path=path)
    bucket = str(raw.get("bucket") or "").strip()
    prefix = str(raw.get("prefix") or "").strip()
    if not bucket or not prefix:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] corpus source=minio requires both bucket "
            f"and prefix ({origin})"
        )
    return RagCorpus(source="minio", bucket=bucket, prefix=prefix)


def _parse_rag_chunker(raw: Any, *, profile: str, origin: str) -> RagChunker:
    if raw is None:
        # A sensible default so a minimal profile just works.
        return RagChunker(strategy="recursive", chunk_size=700, overlap=120)
    if not isinstance(raw, Mapping):
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] chunker must be a mapping ({origin})"
        )
    unknown = {str(k) for k in raw.keys()} - _RAG_ALLOWED_CHUNKER_KEYS
    if unknown:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] chunker has unknown field(s) "
            f"{sorted(unknown)}; allowed: {sorted(_RAG_ALLOWED_CHUNKER_KEYS)} ({origin})"
        )
    strategy = str(raw.get("strategy") or "recursive").strip()
    if strategy not in _RAG_CHUNK_STRATEGIES:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] chunker.strategy {strategy!r} must be one of "
            f"{sorted(_RAG_CHUNK_STRATEGIES)} ({origin})"
        )
    # Bounds mirror the backend ChunkRequest limits (chunk_size <= 8192,
    # overlap <= 2048) so an out-of-range value is rejected here rather than
    # crashing the chunk phase at ingestion time.
    chunk_size = _rag_int(
        raw.get("chunk_size", 700), field_name="chunker.chunk_size", profile=profile,
        origin=origin, minimum=1,
    )
    if chunk_size > 8192:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] chunker.chunk_size ({chunk_size}) must be "
            f"<= 8192 ({origin})"
        )
    overlap = _rag_int(
        raw.get("overlap", 0), field_name="chunker.overlap", profile=profile,
        origin=origin, minimum=0,
    )
    if overlap > 2048:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] chunker.overlap ({overlap}) must be <= 2048 "
            f"({origin})"
        )
    if overlap >= chunk_size:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] chunker.overlap ({overlap}) must be < "
            f"chunk_size ({chunk_size}) ({origin})"
        )
    return RagChunker(strategy=strategy, chunk_size=chunk_size, overlap=overlap)


def _parse_rag_vector_target(raw: Any, *, profile: str, origin: str) -> RagVectorTarget:
    if not isinstance(raw, Mapping):
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] vector_targets entries must be mappings ({origin})"
        )
    unknown = {str(k) for k in raw.keys()} - _RAG_ALLOWED_VECTOR_KEYS
    if unknown:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] vector target has unknown field(s) "
            f"{sorted(unknown)}; allowed: {sorted(_RAG_ALLOWED_VECTOR_KEYS)} ({origin})"
        )
    backend = str(raw.get("backend") or "").strip()
    if backend not in _RAG_VECTOR_BACKENDS:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] vector target backend {backend!r} must be one "
            f"of {sorted(_RAG_VECTOR_BACKENDS)} ({origin})"
        )
    prefix = str(raw.get("collection_prefix") or "").strip()
    if not _RAG_IDENT_RE.match(prefix):
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] vector target collection_prefix {prefix!r} must "
            f"match {_RAG_IDENT_RE.pattern} (a valid Weaviate class prefix) ({origin})"
        )
    on_unavailable = str(raw.get("on_unavailable") or "fail").strip()
    if on_unavailable not in _RAG_UNAVAIL:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] vector target on_unavailable {on_unavailable!r} "
            f"must be one of {sorted(_RAG_UNAVAIL)} ({origin})"
        )
    return RagVectorTarget(
        backend=backend, collection_prefix=prefix, on_unavailable=on_unavailable
    )


def _parse_rag_graph_target(raw: Any, *, profile: str, origin: str) -> RagGraphTarget:
    if not isinstance(raw, Mapping):
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] graph_targets entries must be mappings ({origin})"
        )
    unknown = {str(k) for k in raw.keys()} - _RAG_ALLOWED_GRAPH_KEYS
    if unknown:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] graph target has unknown field(s) "
            f"{sorted(unknown)}; allowed: {sorted(_RAG_ALLOWED_GRAPH_KEYS)} ({origin})"
        )
    backend = str(raw.get("backend") or "").strip()
    if backend not in _RAG_GRAPH_BACKENDS:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] graph target backend {backend!r} must be one of "
            f"{sorted(_RAG_GRAPH_BACKENDS)} ({origin})"
        )
    mode = str(raw.get("mode") or "upload_documents").strip()
    if mode not in _RAG_GRAPH_MODES:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] graph target mode {mode!r} must be one of "
            f"{sorted(_RAG_GRAPH_MODES)} ({origin})"
        )
    wait = raw.get("wait_for_extraction", True)
    if not isinstance(wait, bool):
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] graph target wait_for_extraction must be a "
            f"boolean ({origin})"
        )
    timeout = _rag_int(
        raw.get("timeout_seconds", 3600), field_name="graph target timeout_seconds",
        profile=profile, origin=origin, minimum=1,
    )
    on_unavailable = str(raw.get("on_unavailable") or "skip").strip()
    if on_unavailable not in _RAG_UNAVAIL:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles[{profile!r}] graph target on_unavailable {on_unavailable!r} "
            f"must be one of {sorted(_RAG_UNAVAIL)} ({origin})"
        )
    return RagGraphTarget(
        backend=backend, mode=mode, wait_for_extraction=bool(wait),
        timeout_seconds=timeout, on_unavailable=on_unavailable,
    )


def _parse_rag_ingestion_profiles_block(
    data: Mapping[str, Any],
    consumer_name: str,
    manifest_path: Path,
) -> list[RagIngestionProfile]:
    block = data.get("rag_ingestion_profiles")
    if block is None:
        return []
    origin = str(manifest_path)
    if not isinstance(block, Mapping):
        raise ConsumerManifestError(
            f"rag_ingestion_profiles must be a mapping with version + profiles ({origin})"
        )
    if block.get("version") != 1:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles.version must be 1 ({origin})"
        )
    raw_profiles = block.get("profiles")
    if not isinstance(raw_profiles, list) or not raw_profiles:
        raise ConsumerManifestError(
            f"rag_ingestion_profiles.profiles must be a non-empty list ({origin})"
        )

    profiles: list[RagIngestionProfile] = []
    seen: set[str] = set()
    for raw in raw_profiles:
        if not isinstance(raw, Mapping):
            raise ConsumerManifestError(
                f"rag_ingestion_profiles.profiles entries must be mappings ({origin})"
            )
        unknown = {str(k) for k in raw.keys()} - _RAG_ALLOWED_PROFILE_KEYS
        if unknown:
            raise ConsumerManifestError(
                f"rag_ingestion_profiles entry has unknown field(s) {sorted(unknown)}; "
                f"allowed: {sorted(_RAG_ALLOWED_PROFILE_KEYS)} ({origin})"
            )
        name = str(raw.get("name") or "").strip()
        if not _RAG_NAME_RE.match(name):
            raise ConsumerManifestError(
                f"rag_ingestion_profiles name {name!r} must match {_RAG_NAME_RE.pattern} ({origin})"
            )
        if name in seen:
            raise ConsumerManifestError(
                f"duplicate rag_ingestion_profiles name {name!r} for consumer "
                f"{consumer_name!r} ({origin})"
            )
        seen.add(name)

        # Ownership is manifest-derived; an explicit owner may only RESTATE it.
        owner = raw.get("owner")
        if owner is not None and str(owner).strip() != consumer_name:
            raise ConsumerManifestError(
                f"rag_ingestion_profiles entry {name!r} declares owner {str(owner)!r} but "
                f"ownership is derived from the manifest ({consumer_name!r}) and cannot be "
                f"spoofed ({origin})"
            )

        corpus = _parse_rag_corpus(raw.get("corpus"), profile=name, origin=origin)

        parser_raw = raw.get("parser_order")
        if parser_raw is None:
            parser_order = ["plain_text"]
        else:
            if not isinstance(parser_raw, list) or not parser_raw:
                raise ConsumerManifestError(
                    f"rag_ingestion_profiles[{name!r}] parser_order must be a non-empty list "
                    f"({origin})"
                )
            parser_order = [str(p).strip() for p in parser_raw]
            bad = [p for p in parser_order if p not in _RAG_PARSERS]
            if bad:
                raise ConsumerManifestError(
                    f"rag_ingestion_profiles[{name!r}] parser_order has invalid parser(s) "
                    f"{bad}; allowed: {sorted(_RAG_PARSERS)} ({origin})"
                )
        # plain_text is the always-available last-resort fallback; append it if
        # the consumer omitted it so a parse phase can never dead-end.
        if "plain_text" not in parser_order:
            parser_order.append("plain_text")

        chunker = _parse_rag_chunker(raw.get("chunker"), profile=name, origin=origin)

        vector_targets = tuple(
            _parse_rag_vector_target(v, profile=name, origin=origin)
            for v in _as_list(raw.get("vector_targets"))
        )
        graph_targets = tuple(
            _parse_rag_graph_target(g, profile=name, origin=origin)
            for g in _as_list(raw.get("graph_targets"))
        )
        if len(graph_targets) > 1:
            # Every graph target uploads to the single LIGHTRAG_ENDPOINT, so a
            # second one only doubled the uploads and the reported count.
            raise ConsumerManifestError(
                f"rag_ingestion_profiles[{name!r}] declares more than one graph_target; "
                f"Atlas has one LightRAG endpoint ({origin})"
            )
        if not vector_targets and not graph_targets:
            raise ConsumerManifestError(
                f"rag_ingestion_profiles[{name!r}] must declare at least one vector_target or "
                f"graph_target ({origin})"
            )

        profiles.append(
            RagIngestionProfile(
                consumer=consumer_name,
                name=name,
                corpus=corpus,
                parser_order=tuple(parser_order),
                chunker=chunker,
                vector_targets=vector_targets,
                graph_targets=graph_targets,
            )
        )
    return profiles


def _validate_rag_ingestion_collisions(profiles: Iterable[RagIngestionProfile]) -> None:
    """Reject profile-name collisions across consumers and duplicate Weaviate
    collections (a shared class would let one profile clobber another's vectors)."""
    owner: dict[str, str] = {}
    collection_owner: dict[str, str] = {}
    for profile in profiles:
        if profile.name in owner and owner[profile.name] != profile.consumer:
            raise ConsumerManifestError(
                f"rag_ingestion_profiles name {profile.name!r} declared by multiple consumers "
                f"({owner[profile.name]} and {profile.consumer})"
            )
        if profile.name in owner:
            # Two manifests of one consumer (the name defaults to the parent
            # directory): the backend serves only the first, silently.
            raise ConsumerManifestError(
                f"duplicate rag_ingestion_profiles name {profile.name!r} for consumer "
                f"{profile.consumer}"
            )
        owner[profile.name] = profile.consumer
        for target in profile.vector_targets:
            # The backend namespaces the class as ``{prefix}_{profile}`` (with the
            # profile name sanitized to valid Weaviate chars) — reject a collision
            # so two profiles can't write into the same Weaviate class.
            collection = _weaviate_class_name(target.collection_prefix, profile.name)
            if collection in collection_owner:
                raise ConsumerManifestError(
                    f"rag_ingestion_profiles Weaviate collection {collection!r} declared by two "
                    f"profiles ({collection_owner[collection]} and {profile.name})"
                )
            collection_owner[collection] = profile.name


def _bind_rag_minio_credentials(
    profiles: Iterable[RagIngestionProfile],
    stores: Iterable[StorageStore],
) -> list[RagIngestionProfile]:
    stores = list(stores)
    bound: list[RagIngestionProfile] = []
    for profile in profiles:
        if profile.corpus.source != "minio":
            bound.append(profile)
            continue
        store = next(
            (
                candidate
                for candidate in stores
                if candidate.consumer == profile.consumer
                and profile.corpus.bucket in candidate.all_buckets
            ),
            None,
        )
        if store is None:
            raise ConsumerManifestError(
                f"rag_ingestion_profiles[{profile.name!r}] MinIO bucket "
                f"{profile.corpus.bucket!r} must be declared under storage.buckets "
                f"by consumer {profile.consumer!r}"
            )
        corpus = replace(
            profile.corpus,
            access_key_var=store.access_var,
            secret_key_var=store.secret_var,
        )
        bound.append(replace(profile, corpus=corpus))
    return bound


def compile_rag_ingestion_profiles_file(profiles: Iterable[RagIngestionProfile]) -> str:
    """Render the deterministic JSON profiles file the backend reads at runtime.

    Each profile carries its ``revision`` (content hash) so the backend can build
    the ingestion idempotency key without re-hashing the source manifest.
    """
    import json

    doc = {
        "version": 1,
        "profiles": [
            {**profile.normalized(), "revision": profile.revision}
            for profile in profiles
        ],
    }
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def render_rag_ingestion_overlay(profiles: Iterable[RagIngestionProfile]) -> str:
    """Render the compose overlay that bind-mounts the generated profiles file into
    the API and worker and points ``RAG_INGESTION_PROFILES_FILE`` at it.

    Bind-mount paths are repo-root-relative because the overlay is merged via
    ``-f`` (project directory = repo root), NOT the native ``include:`` directive.
    """
    profiles = list(profiles)
    credential_vars = sorted(
        {
            var
            for profile in profiles
            for var in (
                profile.corpus.access_key_var,
                profile.corpus.secret_key_var,
            )
            if var
        }
    )
    lines = [
        "# AUTO-GENERATED by Atlas consumer RAG ingestion contract (#413) — do not edit.",
        "# Mounts the compiled rag_ingestion_profiles into the API and worker so",
        "# both execution paths resolve the same profile by name. Regenerated",
        "# every start; a removed manifest drops the file + this overlay.",
        "services:",
        "  backend:",
        "    environment:",
        f"      RAG_INGESTION_PROFILES_FILE: {RAG_INGESTION_CONTAINER_PATH}",
        *[f"      {var}: ${{{var}:-}}" for var in credential_vars],
        "    volumes:",
        f"      - ./{RAG_INGESTION_PROFILES_PATH.as_posix()}:{RAG_INGESTION_CONTAINER_PATH}:ro",
        "  celery-worker:",
        "    environment:",
        f"      RAG_INGESTION_PROFILES_FILE: {RAG_INGESTION_CONTAINER_PATH}",
        *[f"      {var}: ${{{var}:-}}" for var in credential_vars],
        "    volumes:",
        f"      - ./{RAG_INGESTION_PROFILES_PATH.as_posix()}:{RAG_INGESTION_CONTAINER_PATH}:ro",
    ]
    return "\n".join(lines) + "\n"


# ─── Consumer LightRAG query profile registry (#414) ─────────────────
#
# A consumer declares versioned ``lightrag_query_profiles`` — named, side-by-side
# LightRAG query flavors (mode + retrieval bounds) that a backend plugin, the
# doctor, or an Open WebUI model alias can select by name. This is distinct from
# the role-specific model *defaults* (``LIGHTRAG_EXTRACT_*`` / ``LIGHTRAG_KEYWORD_*``
# / ``LIGHTRAG_QUERY_*`` env vars), which pick which model runs each LightRAG role
# for the single deployment-wide default: a profile bundles the per-query knobs a
# caller picks by name for evaluation / UI flavors. Atlas validates + normalizes
# each profile, hashes it to a stable ``revision``, and compiles one deterministic
# JSON registry that a consumer Backend plugin can read, plus a compose overlay
# that mounts it and points ``LIGHTRAG_QUERY_PROFILES_FILE`` at it. All artifacts
# regenerate every start, so a deployment with no profiles stays byte/behavior
# compatible and a removed manifest drops only that consumer's profiles.
#
# Precedence (documented + carried in the artifact): a per-request query parameter
# overrides the profile, which overrides the deployment ``LIGHTRAG_QUERY_*`` env
# default. An omitted numeric bound therefore inherits the env default at runtime.

LIGHTRAG_QUERY_PROFILES_PATH = Path("volumes/backend/lightrag-query-profiles.json")
LIGHTRAG_QUERY_PROFILES_OVERLAY_PATH = Path(
    "volumes/backend/lightrag-query-profiles.compose.yml"
)
# Fixed path the profiles registry is mounted at inside the backend container.
# Under the reserved /atlas-consumer-config/ directory (see
# RAG_INGESTION_CONTAINER_PATH above for the VirtioFS rationale, #533).
LIGHTRAG_QUERY_PROFILES_CONTAINER_PATH = "/atlas-consumer-config/lightrag-query-profiles.json"

# The five LightRAG-supported retrieval modes (HKUDS/LightRAG QueryParam.mode).
# ``LIGHTRAG_QUERY_MODE`` is NOT an Atlas env var — mode is runtime-selected — so a
# profile's ``mode`` is always explicit (no env default to inherit).
_LIGHTRAG_QUERY_MODES = frozenset({"local", "global", "hybrid", "mix", "naive"})
# Optional model references (query LLM / embedding) are model-handle strings, never
# secrets — a LiteLLM alias or ``provider/model`` handle (``/`` is legitimate, e.g.
# ``openai/gpt-4o``). The value is recorded as an opaque reference, never resolved as
# a filesystem path, so the charset only needs to bar whitespace and shell/interpolation
# metacharacters (``$``, ``{`` etc. are excluded) rather than ``..`` path segments.
_LIGHTRAG_MODEL_REF_RE = __import__("re").compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_LIGHTRAG_ALLOWED_PROFILE_KEYS = frozenset(
    {
        "name",
        "owner",
        "mode",
        "top_k",
        "chunk_top_k",
        "max_total_tokens",
        "enable_rerank",
        "query_llm_model",
        "embedding_model",
        "description",
        "litellm_alias",
    }
)
# Upper bounds catch fat-finger configs (a top_k of 100000 would OOM the backend);
# the lower bound is a strict positive (>0) — zero/negative retrieval is unsupported.
_LIGHTRAG_INT_BOUNDS = {
    "top_k": 10_000,
    "chunk_top_k": 10_000,
    "max_total_tokens": 2_000_000,
}


def _lightrag_optional_int(
    raw: Any, *, field_name: str, profile: str, origin: str
) -> int | None:
    """Validate an optional bounded positive-int profile bound.

    ``None`` (omitted) is allowed — the runtime inherits the ``LIGHTRAG_QUERY_*``
    env default. A present value must be a real ``int`` (``bool`` is rejected —
    ``isinstance(True, int)`` is truthy in Python), strictly positive, and within
    the field's sane upper bound.
    """
    if raw is None:
        return None
    maximum = _LIGHTRAG_INT_BOUNDS[field_name]
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ConsumerManifestError(
            f"lightrag_query_profiles[{profile!r}] {field_name} must be an integer "
            f"({origin})"
        )
    if raw <= 0:
        raise ConsumerManifestError(
            f"lightrag_query_profiles[{profile!r}] {field_name} must be a positive "
            f"integer (> 0); got {raw} ({origin})"
        )
    if raw > maximum:
        raise ConsumerManifestError(
            f"lightrag_query_profiles[{profile!r}] {field_name} ({raw}) exceeds the "
            f"maximum {maximum} ({origin})"
        )
    return int(raw)


def _lightrag_optional_model_ref(
    raw: Any, *, field_name: str, profile: str, origin: str
) -> str | None:
    if raw is None:
        return None
    value = str(raw).strip()
    if not value:
        return None
    if not _LIGHTRAG_MODEL_REF_RE.match(value):
        raise ConsumerManifestError(
            f"lightrag_query_profiles[{profile!r}] {field_name} {value!r} must match "
            f"{_LIGHTRAG_MODEL_REF_RE.pattern} (a model-name reference, not a secret) "
            f"({origin})"
        )
    return value


def _rerank_adapter_required_error(name: str, origin: str) -> ConsumerManifestError:
    return ConsumerManifestError(
        f"lightrag_query_profiles[{name!r}] enable_rerank=true requires the LightRAG "
        f"rerank adapter to be enabled: set LIGHTRAG_RERANK_ADAPTER_ENABLED=true (with "
        f"TEI_RERANKER_SOURCE enabled) so LightRAG reranks through the backend adapter "
        f"instead of directly at TEI (#415) ({origin})"
    )


def _rerank_profile_origins(
    profiles: Iterable[LightragQueryProfile], origin: str
) -> list[tuple[str, str]]:
    return [(profile.name, origin) for profile in profiles if profile.enable_rerank]


def _check_rerank_adapter_gate(
    rerank_profile_origins: list[tuple[str, str]],
    env_overrides: Mapping[str, Any],
    host_enabled: bool,
) -> None:
    """Gate rerank profiles on the EFFECTIVE adapter flag (#654): a consumer
    manifest env value overrides the base `.env`, merged across EVERY
    manifest so the outcome does not depend on manifest order."""
    if not rerank_profile_origins:
        return
    override = env_overrides.get("LIGHTRAG_RERANK_ADAPTER_ENABLED")
    enabled = (
        host_enabled if override is None
        else str(override).strip().lower() == "true"
    )
    if not enabled:
        raise _rerank_adapter_required_error(*rerank_profile_origins[0])


def _parse_lightrag_query_profiles_block(
    data: Mapping[str, Any],
    consumer_name: str,
    manifest_path: Path,
    *,
    adapter_enabled: bool = False,
) -> list[LightragQueryProfile]:
    block = data.get("lightrag_query_profiles")
    if block is None:
        return []
    origin = str(manifest_path)
    if not isinstance(block, Mapping):
        raise ConsumerManifestError(
            f"lightrag_query_profiles must be a mapping with version + profiles ({origin})"
        )
    if block.get("version") != 1:
        raise ConsumerManifestError(
            f"lightrag_query_profiles.version must be 1 ({origin})"
        )
    raw_profiles = block.get("profiles")
    if not isinstance(raw_profiles, list) or not raw_profiles:
        raise ConsumerManifestError(
            f"lightrag_query_profiles.profiles must be a non-empty list ({origin})"
        )

    reserved_aliases = _reserved_litellm_aliases()
    profiles: list[LightragQueryProfile] = []
    seen: set[str] = set()
    for raw in raw_profiles:
        if not isinstance(raw, Mapping):
            raise ConsumerManifestError(
                f"lightrag_query_profiles.profiles entries must be mappings ({origin})"
            )
        unknown = {str(k) for k in raw.keys()} - _LIGHTRAG_ALLOWED_PROFILE_KEYS
        if unknown:
            raise ConsumerManifestError(
                f"lightrag_query_profiles entry has unknown field(s) {sorted(unknown)}; "
                f"allowed: {sorted(_LIGHTRAG_ALLOWED_PROFILE_KEYS)} ({origin})"
            )
        name = str(raw.get("name") or "").strip()
        if not _RAG_NAME_RE.match(name):
            raise ConsumerManifestError(
                f"lightrag_query_profiles name {name!r} must match {_RAG_NAME_RE.pattern} "
                f"({origin})"
            )
        if name in seen:
            raise ConsumerManifestError(
                f"duplicate lightrag_query_profiles name {name!r} for consumer "
                f"{consumer_name!r} ({origin})"
            )
        seen.add(name)

        # Ownership is manifest-derived; an explicit owner may only RESTATE it.
        owner = raw.get("owner")
        if owner is not None and str(owner).strip() != consumer_name:
            raise ConsumerManifestError(
                f"lightrag_query_profiles entry {name!r} declares owner {str(owner)!r} but "
                f"ownership is derived from the manifest ({consumer_name!r}) and cannot be "
                f"spoofed ({origin})"
            )

        mode = str(raw.get("mode") or "").strip()
        if mode not in _LIGHTRAG_QUERY_MODES:
            raise ConsumerManifestError(
                f"lightrag_query_profiles[{name!r}] mode {mode!r} must be one of "
                f"{sorted(_LIGHTRAG_QUERY_MODES)} ({origin})"
            )

        top_k = _lightrag_optional_int(
            raw.get("top_k"), field_name="top_k", profile=name, origin=origin
        )
        chunk_top_k = _lightrag_optional_int(
            raw.get("chunk_top_k"), field_name="chunk_top_k", profile=name, origin=origin
        )
        max_total_tokens = _lightrag_optional_int(
            raw.get("max_total_tokens"),
            field_name="max_total_tokens",
            profile=name,
            origin=origin,
        )

        rerank_raw = raw.get("enable_rerank", False)
        if not isinstance(rerank_raw, bool):
            raise ConsumerManifestError(
                f"lightrag_query_profiles[{name!r}] enable_rerank must be a boolean ({origin})"
            )
        if rerank_raw and not adapter_enabled:
            # LightRAG's built-in rerank clients POST {query, documents} while
            # TEI's /rerank expects {query, texts}; the two are wire-incompatible.
            # #415 adds a backend adapter route that translates between them, but
            # it must be explicitly enabled. Reject rerank-on profiles when the
            # adapter is off rather than silently pointing them at TEI (which
            # would 4xx/5xx at query time).
            raise _rerank_adapter_required_error(name, origin)

        query_llm_model = _lightrag_optional_model_ref(
            raw.get("query_llm_model"),
            field_name="query_llm_model",
            profile=name,
            origin=origin,
        )
        embedding_model = _lightrag_optional_model_ref(
            raw.get("embedding_model"),
            field_name="embedding_model",
            profile=name,
            origin=origin,
        )

        description = raw.get("description")
        if description is not None:
            description = str(description)

        litellm_alias = raw.get("litellm_alias")
        if litellm_alias is not None:
            litellm_alias = str(litellm_alias).strip()
            if not litellm_alias:
                litellm_alias = None
        if litellm_alias is not None:
            # The alias becomes a real #411 LiteLLM row, so it must satisfy the same
            # alias contract (charset + not a stack-reserved name). Cross-consumer
            # global uniqueness is enforced later by _validate_litellm_collisions on
            # the merged row list.
            if not _LITELLM_ALIAS_RE.match(litellm_alias):
                raise ConsumerManifestError(
                    f"lightrag_query_profiles[{name!r}] litellm_alias {litellm_alias!r} must "
                    f"match {_LITELLM_ALIAS_RE.pattern} ({origin})"
                )
            if litellm_alias in reserved_aliases:
                raise ConsumerManifestError(
                    f"lightrag_query_profiles[{name!r}] litellm_alias {litellm_alias!r} is "
                    f"reserved for a stack-owned model — pick a distinct alias ({origin})"
                )

        profiles.append(
            LightragQueryProfile(
                consumer=consumer_name,
                name=name,
                mode=mode,
                top_k=top_k,
                chunk_top_k=chunk_top_k,
                max_total_tokens=max_total_tokens,
                enable_rerank=rerank_raw,
                query_llm_model=query_llm_model,
                embedding_model=embedding_model,
                description=description,
                litellm_alias=litellm_alias,
            )
        )
    return profiles


def _validate_lightrag_query_profiles_collisions(
    profiles: Iterable[LightragQueryProfile],
) -> None:
    """Reject profile-name collisions across consumers (names are the global,
    namespaced selection key in the single generated registry)."""
    owner: dict[str, str] = {}
    for profile in profiles:
        if profile.name in owner and owner[profile.name] != profile.consumer:
            raise ConsumerManifestError(
                f"lightrag_query_profiles name {profile.name!r} declared by multiple consumers "
                f"({owner[profile.name]} and {profile.consumer})"
            )
        if profile.name in owner:
            raise ConsumerManifestError(
                f"duplicate lightrag_query_profiles name {profile.name!r} for consumer "
                f"{profile.consumer!r}"
            )
        owner[profile.name] = profile.consumer


def compile_lightrag_query_profiles_file(
    profiles: Iterable[LightragQueryProfile],
) -> str:
    """Render the deterministic JSON registry that a consumer Backend plugin can read.

    Carries a top-level ``precedence`` contract (request > profile > service env
    default) so a runtime consumer resolves an omitted bound against the deployment
    ``LIGHTRAG_QUERY_*`` env default. Each profile carries its ``revision`` (content
    hash). Secrets never appear — only flavor knobs + model-name references.
    """
    import json

    doc = {
        "version": 1,
        "precedence": ["request", "profile", "service_env_default"],
        "profiles": [
            {**profile.normalized(), "revision": profile.revision}
            for profile in profiles
        ],
    }
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def render_lightrag_query_profiles_overlay(
    profiles: Iterable[LightragQueryProfile],
) -> str:
    """Render the compose overlay that bind-mounts the generated registry into the
    backend and points ``LIGHTRAG_QUERY_PROFILES_FILE`` at it.

    Bind-mount paths are repo-root-relative because the overlay is merged via
    ``-f`` (project directory = repo root), NOT the native ``include:`` directive.
    """
    list(profiles)  # accept any iterable; content is path-only (registry is separate)
    lines = [
        "# AUTO-GENERATED by Atlas consumer LightRAG query profile registry (#414) — do not edit.",
        "# Mounts the compiled lightrag_query_profiles into the backend so a plugin",
        "# can resolve query flavors by name. Regenerated every start; a removed manifest drops",
        "# the file + this overlay (deployments with no profiles stay compatible).",
        "services:",
        "  backend:",
        "    environment:",
        f"      LIGHTRAG_QUERY_PROFILES_FILE: {LIGHTRAG_QUERY_PROFILES_CONTAINER_PATH}",
        "    volumes:",
        f"      - ./{LIGHTRAG_QUERY_PROFILES_PATH.as_posix()}:{LIGHTRAG_QUERY_PROFILES_CONTAINER_PATH}:ro",
    ]
    return "\n".join(lines) + "\n"


# Every top-level key `load_consumer_config` consumes from a consumer manifest.
# The loader reads each known key with `data.get(...)`, so a typo'd or unknown
# top-level key (e.g. `compose_overlay:` missing the `s`, or `model_sidecar:`)
# would otherwise be silently ignored — the block simply goes missing and the
# consumer `doctor` reports the manifest valid. Mirrors the nested
# `_*_ALLOWED_*_KEYS` allow-sets so the top level is validated too (#649).
_CONSUMER_ALLOWED_TOP_LEVEL_KEYS = frozenset(
    {
        "name",
        "project_name",
        "profile",
        "profile_overrides",
        "brand",
        "env",
        "compose_overlays",
        "backend_plugins",
        "model_sidecars",
        "custom_nodes",
        "storage",
        "litellm_models",
        "n8n_workflows",
        "rag_ingestion_profiles",
        "lightrag_query_profiles",
        "managed_host_services",
        "blender_mcp",
    }
)


def load_consumer_config(
    root_dir: Path | str,
    *,
    explicit_paths: Iterable[str] | None = None,
    lightrag_rerank_adapter_enabled: bool = False,
) -> ConsumerConfig:
    """Load and validate all configured consumer manifests.

    ``lightrag_rerank_adapter_enabled`` reflects the deployment's
    ``LIGHTRAG_RERANK_ADAPTER_ENABLED`` flag (#415). It gates whether a
    consumer's LightRAG query profile may set ``enable_rerank=true`` — rerank-on
    profiles are only valid when the backend adapter route is enabled.
    """
    root = Path(root_dir)
    manifest_paths = discover_consumer_manifest_paths(root, explicit_paths=explicit_paths)
    if not manifest_paths:
        return ConsumerConfig()

    env_overrides: dict[str, str] = {}
    env_origins: dict[str, str] = {}
    env_reasons: dict[str, str] = {}
    declared_profile: str | None = None
    declared_profile_origin = ""
    profile_overrides_acc: dict[str, dict] = {}
    consumers: list[ConsumerRecord] = []
    compose_overlays: list[Path] = []
    backend_plugins: list[Path] = []
    comfyui_sidecars: list[Path] = []
    comfyui_custom_node_files: list[Path] = []
    ollama_models: list[str] = []
    all_storage: list[StorageStore] = []
    all_litellm: list[LitellmModel] = []
    all_custom_nodes: list[tuple[str, ComfyUICustomNode]] = []
    all_n8n: list[N8nWorkflow] = []
    all_rag: list[RagIngestionProfile] = []
    all_lightrag_profiles: list[LightragQueryProfile] = []
    rerank_profile_origins: list[tuple[str, str]] = []
    all_host_services: list[HostProcessSpec] = []

    for manifest_path in manifest_paths:
        data = _load_manifest(manifest_path)
        base_dir = manifest_path.parent
        consumer_name = str(data.get("name") or manifest_path.parent.name)
        origin = str(manifest_path)

        # Reject unknown/typo'd top-level keys BEFORE consuming any block, so a
        # misspelling surfaces as a clear error instead of a silently-absent
        # overlay/sidecar/model block (#649). The nested brand/env/
        # model_sidecars/custom_nodes/storage blocks are guarded where read.
        unknown_top = {str(k) for k in data.keys()} - _CONSUMER_ALLOWED_TOP_LEVEL_KEYS
        if unknown_top:
            raise ConsumerManifestError(
                f"consumer manifest has unknown top-level key(s) {sorted(unknown_top)}; "
                f"allowed: {sorted(_CONSUMER_ALLOWED_TOP_LEVEL_KEYS)} ({origin})"
            )

        if project_name := data.get("project_name"):
            project_name = _manifest_project_name(project_name, manifest_path)
            _set_scalar(env_overrides, env_origins, "PROJECT_NAME", project_name, origin)

        if raw_profile := data.get("profile"):
            from services.profiles import CANONICAL_PROFILES, canonical_profile

            cprof = canonical_profile(str(raw_profile))
            if cprof not in CANONICAL_PROFILES:
                raise ConsumerManifestError(
                    f"profile '{raw_profile}' is not a known deployment profile "
                    f"(default/dev/prod) in {manifest_path}"
                )
            if declared_profile is not None and declared_profile != cprof:
                raise ConsumerManifestError(
                    f"profile has conflicting consumer manifest values: "
                    f"{declared_profile_origin}={declared_profile!r}, {origin}={cprof!r}"
                )
            declared_profile = cprof
            declared_profile_origin = origin

        profile_overrides_block = data.get("profile_overrides", {})
        if not isinstance(profile_overrides_block, Mapping):
            raise ConsumerManifestError(
                f"profile_overrides must be a mapping in {manifest_path}"
            )
        if profile_overrides_block:
            from services.profiles import (
                ProfileConfigError,
                load_profile_bundles,
                merge_consumer_profile_overrides,
            )

            try:
                # Shape/name validation now, so a typo fails at manifest load
                # (and in `doctor`) rather than at profile-apply time.
                merge_consumer_profile_overrides(
                    load_profile_bundles(),
                    {str(k): v for k, v in profile_overrides_block.items()},
                    origin=origin,
                )
            except ProfileConfigError as exc:
                raise ConsumerManifestError(str(exc)) from exc
            _merge_profile_overrides_block(
                profile_overrides_acc, profile_overrides_block, origin
            )

        brand = data.get("brand") or {}
        if brand:
            if not isinstance(brand, Mapping):
                raise ConsumerManifestError(f"brand must be a mapping in {manifest_path}")
            _host_mapping(brand, frozenset(_BRAND_ENV_MAP), label="brand", origin=origin)
            for key, env_key in _BRAND_ENV_MAP.items():
                if key in brand and brand[key] is not None:
                    value = brand[key]
                    if key.endswith("_file"):
                        value_path = Path(str(value)).expanduser()
                        if not value_path.is_absolute():
                            value = str((base_dir / value_path).resolve())
                    _set_scalar(env_overrides, env_origins, env_key, value, origin)

        _apply_blender_mcp_block(data, (env_overrides, env_origins), origin)
        _clear_env_reasons_at_origin(env_reasons, env_origins, origin)

        env_block = data.get("env") or {}
        if env_block:
            if not isinstance(env_block, Mapping):
                raise ConsumerManifestError(f"env must be a mapping in {manifest_path}")
            _host_mapping(
                env_block, frozenset({"file", "values"}), label="env", origin=origin
            )
            for raw_file in _as_list(env_block.get("file")):
                env_path = _resolve_existing_file(base_dir, str(raw_file), label="env.file")
                for key, value in _read_env_overlay(env_path).items():
                    _set_scalar(env_overrides, env_origins, key, value, str(env_path))
                    env_reasons.pop(key, None)
            values = env_block.get("values") or {}
            if values:
                if not isinstance(values, Mapping):
                    raise ConsumerManifestError(f"env.values must be a mapping in {manifest_path}")
                for key, value in values.items():
                    value, reason = _env_pin(str(key), value, manifest_path)
                    # A YAML `null` means "empty", not the string "None" —
                    # matching the `profile_overrides` scalar branch and the
                    # `brand` block, both of which already handle it.
                    resolved = (
                        "" if value is None
                        else _resolve_env_value(str(key), value, manifest_path)
                    )
                    _set_scalar(
                        env_overrides, env_origins, str(key), _env_text(resolved), origin
                    )
                    _set_env_reason(env_reasons, str(key), reason)

        record_overlays: list[Path] = []
        for raw_overlay in _as_list(data.get("compose_overlays")):
            overlay = _resolve_existing_file(
                base_dir, str(raw_overlay), label="compose_overlays entry"
            )
            if overlay not in compose_overlays:
                compose_overlays.append(overlay)
            record_overlays.append(overlay)

        record_plugins: list[Path] = []
        for raw_plugins in _as_list(data.get("backend_plugins")):
            plugin_dir = _resolve_existing_dir(
                base_dir, str(raw_plugins), label="backend_plugins entry"
            )
            if plugin_dir not in backend_plugins:
                backend_plugins.append(plugin_dir)
            record_plugins.append(plugin_dir)

        model_sidecars = data.get("model_sidecars") or {}
        record_comfyui: list[Path] = []
        record_ollama: list[str] = []
        if model_sidecars:
            if not isinstance(model_sidecars, Mapping):
                raise ConsumerManifestError(f"model_sidecars must be a mapping in {manifest_path}")
            _host_mapping(
                model_sidecars, frozenset({"comfyui", "ollama"}),
                label="model_sidecars", origin=origin,
            )
            for raw_sidecar in _as_list(model_sidecars.get("comfyui")):
                sidecar = _resolve_existing_file(
                    base_dir, str(raw_sidecar), label="model_sidecars.comfyui entry"
                )
                if sidecar not in comfyui_sidecars:
                    comfyui_sidecars.append(sidecar)
                record_comfyui.append(sidecar)
            for raw_model in _as_list(model_sidecars.get("ollama")):
                model = str(raw_model).strip()
                if model and model not in ollama_models:
                    ollama_models.append(model)
                if model:
                    record_ollama.append(model)

        custom_nodes_block = data.get("custom_nodes", {})
        record_custom_node_files: list[Path] = []
        if not isinstance(custom_nodes_block, Mapping):
            raise ConsumerManifestError(
                f"custom_nodes must be a mapping in {manifest_path}"
            )
        if custom_nodes_block:
            _host_mapping(
                custom_nodes_block, frozenset({"comfyui"}),
                label="custom_nodes", origin=origin,
            )
            for raw_node_file in _as_list(custom_nodes_block.get("comfyui")):
                node_file = _resolve_existing_file(
                    base_dir,
                    str(raw_node_file),
                    label="custom_nodes.comfyui entry",
                )
                if node_file not in comfyui_custom_node_files:
                    comfyui_custom_node_files.append(node_file)
                record_custom_node_files.append(node_file)
                # Strict-parse at load time: a malformed consumer node (bad SHA,
                # non-GitHub repo, unsafe name) fails loud here rather than
                # surfacing as a missing workflow node at runtime — the same
                # fail-loud discipline as every other consumer block.
                try:
                    parsed_nodes = parse_custom_nodes_strict(node_file)
                except (ValueError, yaml.YAMLError) as exc:
                    raise ConsumerManifestError(
                        f"custom_nodes.comfyui file {node_file} is invalid: {exc}"
                    ) from exc
                for node in parsed_nodes:
                    all_custom_nodes.append((consumer_name, node))

        record_storage = _parse_storage_block(data, consumer_name, manifest_path)
        all_storage.extend(record_storage)

        record_litellm = _parse_litellm_models_block(data, consumer_name, manifest_path)
        all_litellm.extend(record_litellm)

        record_n8n = _parse_n8n_workflows_block(
            data, consumer_name, base_dir, manifest_path
        )
        all_n8n.extend(record_n8n)

        record_rag = _parse_rag_ingestion_profiles_block(
            data, consumer_name, manifest_path
        )
        all_rag.extend(record_rag)

        # Gate rerank profiles on the EFFECTIVE adapter flag, not just the host
        # `.env` value (#654). The consumer's own `env` overlay (its `env.file` /
        # `env.values`, parsed above into ``env_overrides``) may set
        # ``LIGHTRAG_RERANK_ADAPTER_ENABLED=true``; per Atlas's documented env
        # precedence a consumer manifest env value overrides the base `.env`, so
        # a fresh checkout can enable the adapter and declare ``enable_rerank``
        # in one manifest without pre-editing the submodule's ignored `.env`.
        # A rerank profile still fails clearly when the merged flag is false or
        # absent.
        # The gate is checked after the loop against the env merged from
        # EVERY manifest, so the result does not depend on manifest order.
        record_lightrag_profiles = _parse_lightrag_query_profiles_block(
            data,
            consumer_name,
            manifest_path,
            adapter_enabled=True,
        )
        all_lightrag_profiles.extend(record_lightrag_profiles)
        rerank_profile_origins.extend(
            _rerank_profile_origins(record_lightrag_profiles, origin)
        )

        record_host_services = _parse_managed_host_services_block(
            data, consumer_name, base_dir, manifest_path
        )
        all_host_services.extend(record_host_services)
        # Optional #411 integration (opt-in, not coupled): a profile with a
        # litellm_alias becomes a consumer-owned LiteLLM row on the Backend base
        # URL. Atlas serves no /chat/completions there, so a consumer
        # integration must (see LightragQueryProfile.to_litellm_alias). Merge
        # those rows into the litellm accumulation so they are collision-checked
        # with every other alias and attributed to this consumer for removal
        # semantics.
        profile_aliases = [
            alias
            for alias in (p.to_litellm_alias() for p in record_lightrag_profiles)
            if alias is not None
        ]
        if profile_aliases:
            record_litellm = list(record_litellm) + profile_aliases
            all_litellm.extend(profile_aliases)

        consumers.append(
            ConsumerRecord(
                name=consumer_name,
                manifest_path=manifest_path,
                compose_overlays=tuple(record_overlays),
                backend_plugins=tuple(record_plugins),
                comfyui_sidecars=tuple(record_comfyui),
                comfyui_custom_node_files=tuple(record_custom_node_files),
                ollama_models=tuple(_ordered_union(record_ollama)),
                storage=tuple(record_storage),
                litellm_models=tuple(record_litellm),
                n8n_workflows=tuple(record_n8n),
                rag_ingestion_profiles=tuple(record_rag),
                lightrag_query_profiles=tuple(record_lightrag_profiles),
                managed_host_services=tuple(record_host_services),
            )
        )

    derived = {
        "BACKEND_PLUGINS_DIR": os.pathsep.join(str(path) for path in backend_plugins),
        "COMFYUI_CUSTOM_MODELS_FILE": os.pathsep.join(str(path) for path in comfyui_sidecars),
        "COMFYUI_CUSTOM_NODES_FILE": os.pathsep.join(
            str(path) for path in comfyui_custom_node_files
        ),
        "OLLAMA_CUSTOM_MODELS": ",".join(_ordered_union(ollama_models)),
    }
    _apply_derived_env(env_overrides, env_origins, derived)

    if all_custom_nodes:
        # Reject a consumer node whose name collides with an Atlas-shipped node
        # or with another consumer's node under a divergent repo/ref. Identical
        # repo+ref across consumers dedupes benignly.
        atlas_node_names = frozenset(n.name for n in load_custom_nodes({}))
        _validate_custom_node_collisions(all_custom_nodes, atlas_node_names)

    storage_overlay: StorageOverlay | None = None
    if all_storage:
        _validate_storage_collisions(all_storage)
        # Provisioning (bucket names + MINIO_EXTRA_CONSUMERS entries) lives ONLY
        # in the generated overlay — never persisted to .env — so removing a
        # store leaves no dangling entry to crash minio-init on a warm restart.
        # The overlay merges its entries onto any operator/_user
        # MINIO_EXTRA_CONSUMERS via ${MINIO_EXTRA_CONSUMERS:-}. Only scoped
        # credentials persist in .env (generated blank-only).
        storage_overlay = StorageOverlay(
            path=root / MINIO_STORAGE_OVERLAY_PATH,
            content=render_minio_storage_overlay(all_storage),
        )

    litellm_models_file: LitellmArtifact | None = None
    litellm_overlay: LitellmArtifact | None = None
    if all_litellm:
        # Aliases are globally unique across consumers (one generated config).
        _validate_litellm_collisions(all_litellm)
        litellm_models_file = LitellmArtifact(
            path=root / LITELLM_CONSUMER_MODELS_PATH,
            content=render_litellm_models_file(all_litellm),
        )
        overlay_content = render_litellm_models_overlay(all_litellm)
        if overlay_content:
            litellm_overlay = LitellmArtifact(
                path=root / LITELLM_CONSUMER_OVERLAY_PATH,
                content=overlay_content,
            )

    n8n_artifacts: tuple[GeneratedArtifact, ...] = ()
    n8n_overlay: GeneratedArtifact | None = None
    if all_n8n:
        # Workflow ids are globally unique + webhook routes non-colliding.
        _validate_n8n_collisions(all_n8n)
        n8n_artifacts = tuple(compile_n8n_artifacts(all_n8n, root))
        n8n_overlay = GeneratedArtifact(
            path=root / N8N_CONSUMER_OVERLAY_PATH,
            content=render_n8n_seed_overlay(all_n8n),
        )

    rag_ingestion_file: GeneratedArtifact | None = None
    rag_ingestion_overlay: GeneratedArtifact | None = None
    if all_rag:
        all_rag = _bind_rag_minio_credentials(all_rag, all_storage)
        # Profile names are globally unique + Weaviate collections non-colliding.
        _validate_rag_ingestion_collisions(all_rag)
        rag_ingestion_file = GeneratedArtifact(
            path=root / RAG_INGESTION_PROFILES_PATH,
            content=compile_rag_ingestion_profiles_file(all_rag),
        )
        rag_ingestion_overlay = GeneratedArtifact(
            path=root / RAG_INGESTION_OVERLAY_PATH,
            content=render_rag_ingestion_overlay(all_rag),
        )

    lightrag_query_profiles_file: GeneratedArtifact | None = None
    lightrag_query_profiles_overlay: GeneratedArtifact | None = None
    if all_host_services:
        all_host_services = _validate_host_service_collisions(all_host_services)

    _check_rerank_adapter_gate(
        rerank_profile_origins, env_overrides, lightrag_rerank_adapter_enabled
    )

    if all_lightrag_profiles:
        # Profile names are globally unique across consumers (single registry).
        _validate_lightrag_query_profiles_collisions(all_lightrag_profiles)
        lightrag_query_profiles_file = GeneratedArtifact(
            path=root / LIGHTRAG_QUERY_PROFILES_PATH,
            content=compile_lightrag_query_profiles_file(all_lightrag_profiles),
        )
        lightrag_query_profiles_overlay = GeneratedArtifact(
            path=root / LIGHTRAG_QUERY_PROFILES_OVERLAY_PATH,
            content=render_lightrag_query_profiles_overlay(all_lightrag_profiles),
        )

    return ConsumerConfig(
        consumers=tuple(consumers),
        env_overrides=env_overrides,
        env_origins=env_origins,
        env_reasons=env_reasons,
        profile=declared_profile,
        profile_overrides=profile_overrides_acc,
        compose_overlays=compose_overlays,
        storage=tuple(all_storage),
        storage_overlay=storage_overlay,
        litellm_models=tuple(all_litellm),
        litellm_models_file=litellm_models_file,
        litellm_overlay=litellm_overlay,
        n8n_workflows=tuple(all_n8n),
        n8n_artifacts=n8n_artifacts,
        n8n_overlay=n8n_overlay,
        rag_ingestion_profiles=tuple(all_rag),
        rag_ingestion_file=rag_ingestion_file,
        rag_ingestion_overlay=rag_ingestion_overlay,
        lightrag_query_profiles=tuple(all_lightrag_profiles),
        managed_host_services=tuple(all_host_services),
        lightrag_query_profiles_file=lightrag_query_profiles_file,
        lightrag_query_profiles_overlay=lightrag_query_profiles_overlay,
    )
