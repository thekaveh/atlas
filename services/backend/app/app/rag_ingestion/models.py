"""Data model for the generic RAG ingestion job contract (#413).

The engine records a durable, machine-readable job with per-phase status, counts,
timing, and actionable per-file errors. These are plain dataclasses (serialized to
JSON for the store + the status endpoint) plus the Pydantic request/response
models the FastAPI surface uses. Nothing here does I/O.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid

from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field
from redis.exceptions import RedisError


if TYPE_CHECKING:
    from .profiles import LoadedProfile


def ingestion_idempotency_key(
    profile: LoadedProfile, corpus: Dict[str, Any], corpus_fingerprint: str,
    embedding_model: str = "",
) -> str:
    # The embedding model is part of the job identity: an unchanged corpus
    # resubmitted after LITELLM_EMBEDDING_MODEL changes must re-embed, not
    # return the old job (#1364).
    payload = "|".join(
        [
            profile.consumer,
            profile.name,
            profile.revision,
            json.dumps(corpus, sort_keys=True, separators=(",", ":")),
            corpus_fingerprint,
        ]
        + ([f"embedding_model={embedding_model}"] if embedding_model else [])
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def weaviate_class_name(collection_prefix: str, profile_name: str) -> str:
    """Compose a valid Weaviate class name from a (validated uppercase-first)
    collection_prefix and a profile name.

    Weaviate class names must match ``^[A-Z][_0-9A-Za-z]*$``, but a profile name
    may legitimately contain ``.``/``-`` (e.g. ``showcase-default``). Left raw,
    ``{prefix}_{name}`` would 422 on ensure_class and the case-sensitive
    reconcile ``Get {{ <class> }}`` query would 404. Sanitize every non-alnum
    char in the name to ``_`` so the derived class name is always valid and the
    write + reconcile paths agree.
    """
    safe_name = re.sub(r"[^0-9A-Za-z]", "_", profile_name)
    return f"{collection_prefix}_{safe_name}"

def graph_target(endpoint: str, profile_name: str) -> str:
    """One profile in one LightRAG: ``lightrag:<endpoint digest>:<profile>``."""
    return f"lightrag:{hashlib.sha256(endpoint.encode()).hexdigest()}:{profile_name}"


def is_graph_target(target: str) -> bool:
    return target.startswith("lightrag:")


def graph_scope(target: str) -> str:
    """The endpoint digest: profiles that share one LightRAG share its documents."""
    return target.split(":", 2)[1]


def weaviate_objects(class_name: str, profile, chunks) -> list:
    """Weaviate payloads for this run's chunks.

    The id is `uuid5(class|profile|source|index)`, so re-running the same
    corpus overwrites rather than duplicating, and two profiles never share
    an id (#1364) — and `source` is carried as a property so the
    reconcile can preserve per-document.
    """
    return [
        {
            "id": str(uuid.uuid5(
                uuid.NAMESPACE_URL, f"{class_name}|{profile.name}|{c['source']}|{c['index']}"
            )),
            "properties": {
                "content": c["content"], "source": c["source"],
                "profile": profile.name, "chunkIndex": c["index"],
            },
            "vector": c["vector"],
        }
        for c in chunks
    ]


# Ordered ingestion lifecycle. Every phase is recorded even when skipped, so a
# status reader can see exactly where a job is (or why a target was skipped).
PHASES = (
    "discover",
    "parse",
    "chunk",
    "embed",
    "vector_write",
    "lightrag_upload",
    "drain",
    "finalize",
)

# Terminal + active job statuses.
STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
DISPATCH_PREPARED = "prepared"
DISPATCH_DISPATCHING = "dispatching"
DISPATCH_ACCEPTED = "accepted"
_TERMINAL = frozenset({STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED})
# A prior job with one of these statuses satisfies an idempotent re-submit (we do
# NOT re-run it). A failed job is allowed to be retried under the same key.
_DEDUP_STATUSES = frozenset({STATUS_PENDING, STATUS_RUNNING, STATUS_COMPLETED})
# The pending vector_write note per observed collection guard state. The atomic
# claim does not report which guard refused it (key None).
PUBLICATION_WAIT_NOTES = {
    "clean": "waiting for collection publication; another job holds the class",
    "dirty": "waiting for collection publication; an interrupted write requires operator recovery",
    None: "waiting for collection publication; another job is writing the class, "
          "or an interrupted write requires operator recovery",
}
GRAPH_WAIT_NOTE = "waiting for LightRAG; another job of this profile holds it"
# profile_snapshot keys that are always lists (profiles.LoadedProfile.to_dict).
_SNAPSHOT_LIST_FIELDS = ("parser_order", "vector_targets", "graph_targets")


@dataclass
class PhaseRecord:
    name: str
    status: str = STATUS_PENDING  # pending | running | completed | failed | skipped
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    duration_ms: Optional[int] = None
    counts: Dict[str, int] = field(default_factory=dict)
    note: Optional[str] = None
    error: Optional[Dict[str, Any]] = None


def http_error_details(exc: Exception) -> tuple[Optional[int], Optional[str]]:
    response = getattr(exc, "response", None)
    if response is None:
        return None, None
    status = getattr(response, "status_code", None)
    body = (getattr(response, "text", "") or "")[:500] or None
    return status, body


@dataclass
class IngestionError:
    """An actionable failure record: which file, phase, upstream service, and the
    HTTP status/body when the failure came from an upstream call."""

    phase: str
    message: str
    file: Optional[str] = None
    service: Optional[str] = None
    http_status: Optional[int] = None
    body: Optional[str] = None


# The record is rewritten after every phase, so its file list stays bounded.
MAX_RECORDED_FILES = 1000


class PhaseFatal(RuntimeError):
    """A phase failure that aborts the remaining phases and fails the job (a
    capability ``on_unavailable: fail`` target, or a drain timeout)."""

    def __init__(self, error: IngestionError):
        super().__init__(error.message)
        self.error = error


class IngestionCancelled(RuntimeError):
    pass


class IngestionExecutionLeaseLost(RuntimeError):
    """Raised when a worker can no longer persist under its execution lease."""


TRANSIENT_EXCEPTIONS = (
    TimeoutError,
    ConnectionError,
    httpx.TimeoutException,
    httpx.NetworkError,
    RedisError,
)


def describe_exc(exc: BaseException) -> str:
    """Render an exception with at least its class name.

    Some transport exceptions (notably ``httpx.ReadTimeout``) have an empty
    ``str()``, which would otherwise record a blank, non-actionable error such
    as ``unexpected error:`` (#673). Always prefix the class name so the
    failure is diagnosable even when the message is empty.
    """
    message = str(exc).strip()
    name = type(exc).__name__
    return f"{name}: {message}" if message else name


@dataclass
class IngestionRecord:
    id: str
    consumer: str
    profile: str
    revision: str
    idempotency_key: str
    status: str = STATUS_PENDING
    phases: List[PhaseRecord] = field(default_factory=list)
    counts: Dict[str, int] = field(default_factory=dict)
    errors: List[Dict[str, Any]] = field(default_factory=list)
    content_digest: Optional[str] = None
    profile_snapshot: Optional[Dict[str, Any]] = None
    corpus: Optional[Dict[str, Any]] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    cancel_requested: bool = False
    dispatch_state: str = DISPATCH_PREPARED
    dispatch_job_id: Optional[str] = None
    dispatch_owner: Optional[str] = None
    dispatch_claimed_at: Optional[str] = None
    # None denotes legacy records without proof of their current publication.
    publication_targets: Optional[List[str]] = None
    # Provenance (#2465). None: written by an older release, or not known yet.
    trace_id: Optional[str] = None
    embedding_model: Optional[str] = None
    files: Optional[List[Dict[str, str]]] = None
    files_truncated: Optional[bool] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "IngestionRecord":
        def list_field(name: str) -> List[Any]:
            value = data.get(name, [])
            # Redis Lua cjson represents an empty table as {}, losing whether
            # Python originally supplied [] or {}. Both persisted list fields
            # are unambiguous here, so repair only absent/empty legacy shapes.
            if value is None or value == {}:
                return []
            if not isinstance(value, list):
                raise ValueError(f"{name} must be a list")
            return value

        phases = [PhaseRecord(**p) for p in list_field("phases")]
        payload = {k: v for k, v in data.items() if k != "phases"}
        payload["errors"] = list_field("errors")
        for name in ("publication_targets", "files"):
            if payload.get(name) == {}:
                payload[name] = []
        snapshot = payload.get("profile_snapshot")
        if isinstance(snapshot, dict):
            # The snapshot's list fields lose their shape the same way.
            payload["profile_snapshot"] = {**snapshot, **{
                key: [] for key in _SNAPSHOT_LIST_FIELDS if snapshot.get(key) == {}
            }}
        return cls(phases=phases, **payload)

    def phase(self, name: str) -> PhaseRecord:
        for p in self.phases:
            if p.name == name:
                return p
        record = PhaseRecord(name=name)
        self.phases.append(record)
        return record

    def add_error(self, error: IngestionError) -> None:
        self.errors.append(asdict(error))

    def has_fatal_phase(self) -> bool:
        return any(p.status == STATUS_FAILED for p in self.phases)

    def mark_failed_phase(self, name: str, error: IngestionError) -> None:
        phase = self.phase(name)
        phase.status = STATUS_FAILED
        phase.error = {
            "message": error.message,
            "service": error.service,
            "http_status": error.http_status,
            "body": error.body,
        }

    def defer_retry(self, note: str, phase: Optional[str] = None) -> None:
        """Return the job to ``pending``; the note lands on ``phase`` when
        named, otherwise on the running phase (``finalize`` if none runs)."""
        running = self.phase(phase) if phase else next(
            (p for p in self.phases if p.status == STATUS_RUNNING),
            self.phase("finalize"),
        )
        running.status = STATUS_PENDING
        running.started_at = running.ended_at = running.duration_ms = None
        running.error = None
        running.note = note
        self.status = STATUS_PENDING

    @property
    def is_terminal(self) -> bool:
        return self.status in _TERMINAL

    @property
    def is_dedup_candidate(self) -> bool:
        # Discovery used content different from the submission's identity.
        if self.counts.get("dedup_invalidated") == 1:
            return False
        # A job the caller asked to stop is not "the existing job" a resubmit
        # should be folded into (it would end cancelled).
        if self.status != STATUS_COMPLETED and self.cancel_requested:
            return False
        return self.status in _DEDUP_STATUSES


# ─── FastAPI request/response models ─────────────────────────────────

class RagIngestionRequest(BaseModel):
    profile: str = Field(..., min_length=1, max_length=128, description="Declared profile name.")
    # Optional corpus override — still resolved through the same path-safety
    # boundary as the profile's declared corpus (never an arbitrary host path).
    corpus_path: Optional[str] = Field(
        default=None,
        max_length=1024,
        description="Override the profile's mount corpus path (relative, no '..').",
    )


class RagIngestionQueuedResponse(BaseModel):
    ingestion_id: str
    job_id: Optional[str] = None
    status: str
    message: str
    task: str = "rag_ingestion"


class RagIngestionRecordResponse(BaseModel):
    id: str
    consumer: str
    profile: str
    revision: str
    idempotency_key: str
    status: str
    phases: List[Dict[str, Any]]
    counts: Dict[str, int]
    errors: List[Dict[str, Any]]
    content_digest: Optional[str] = None
    profile_snapshot: Optional[Dict[str, Any]] = None
    corpus: Optional[Dict[str, Any]] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    cancel_requested: bool = False
    dispatch_state: str = DISPATCH_PREPARED
    dispatch_job_id: Optional[str] = None
    trace_id: Optional[str] = None
    embedding_model: Optional[str] = None
    # Name and SHA-256 of each source file, at most MAX_RECORDED_FILES of them.
    files: Optional[List[Dict[str, str]]] = None
    files_truncated: Optional[bool] = None
