from __future__ import annotations

import os
import json
import logging
from typing import Any

from celery import Celery, states
from celery.signals import worker_process_init

from observability import configure_celery_otel
from redis_lease import LEASE_LUA, _lease_body, maybe_reap


logger = logging.getLogger(__name__)


def _redis_url() -> str:
    return os.getenv("CELERY_BROKER_URL") or os.getenv("REDIS_URL", "")


def _positive_int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _load_worker_limits() -> dict[str, int]:
    limits = {
        "worker_concurrency": _positive_int_env("CELERY_WORKER_CONCURRENCY", 2),
        "worker_prefetch_multiplier": _positive_int_env(
            "CELERY_WORKER_PREFETCH_MULTIPLIER", 1
        ),
        "task_soft_time_limit": _positive_int_env(
            "CELERY_TASK_SOFT_TIME_LIMIT_SECONDS", 840
        ),
        "task_time_limit": _positive_int_env(
            "CELERY_TASK_TIME_LIMIT_SECONDS", 900
        ),
        "visibility_timeout": _positive_int_env(
            "CELERY_BROKER_VISIBILITY_TIMEOUT_SECONDS", 3600
        ),
    }
    if limits["task_soft_time_limit"] >= limits["task_time_limit"]:
        raise ValueError(
            "CELERY_TASK_SOFT_TIME_LIMIT_SECONDS must be less than "
            "CELERY_TASK_TIME_LIMIT_SECONDS"
        )
    if limits["visibility_timeout"] <= limits["task_time_limit"]:
        raise ValueError(
            "CELERY_BROKER_VISIBILITY_TIMEOUT_SECONDS must be greater than "
            "CELERY_TASK_TIME_LIMIT_SECONDS"
        )
    return limits


def _rag_limit_env(name: str, floor: int, global_name: str, global_default: int) -> int:
    """An explicit value, or the larger of ``floor`` and the global limit, so an
    operator who raised the global limits for large corpora keeps them."""
    if (os.getenv(name) or "").strip():
        return _positive_int_env(name, floor)
    return max(floor, _positive_int_env(global_name, global_default))


def load_rag_ingestion_limits() -> dict[str, int]:
    """The rag_ingestion task's own soft/hard limits (#1352).

    One ingestion runs every phase, including the LightRAG drain that waits up
    to each graph target's timeout_seconds (default 3600), so the global 840 s
    soft limit cut large corpora short."""
    limits = {
        "soft": _rag_limit_env("RAG_INGESTION_TASK_SOFT_TIME_LIMIT_SECONDS", 3840,
                               "CELERY_TASK_SOFT_TIME_LIMIT_SECONDS", 840),
        "hard": _rag_limit_env("RAG_INGESTION_TASK_TIME_LIMIT_SECONDS", 3900,
                               "CELERY_TASK_TIME_LIMIT_SECONDS", 900),
    }
    if limits["soft"] >= limits["hard"]:
        raise ValueError(
            "RAG_INGESTION_TASK_SOFT_TIME_LIMIT_SECONDS must be less than "
            "RAG_INGESTION_TASK_TIME_LIMIT_SECONDS"
        )
    return limits


def effective_visibility_timeout(configured: int, longest_task: int) -> int:
    """Never below the longest task's hard limit plus 300 s: the Redis broker
    re-delivers an unacknowledged (still running) task once this elapses, which
    would start a second copy of a long ingestion."""
    return max(configured, longest_task + 300)


celery_app = Celery(
    "atlas_backend",
    broker=_redis_url(),
    backend=os.getenv("CELERY_RESULT_BACKEND") or _redis_url(),
    include=["celery_tasks"],
)

_worker_limits = _load_worker_limits()
_rag_limits = load_rag_ingestion_limits()
# The longest a delivery may stay unacknowledged: the RAG hard limit, or a
# busy memory retry's countdown (the task hard limit + 60 s). Below the
# countdown, the done-marker (same TTL) expired before the retry fired and
# consolidation ran twice; the broker also redelivered the held ETA message.
_visibility_timeout = effective_visibility_timeout(
    _worker_limits["visibility_timeout"],
    max(_rag_limits["hard"], _worker_limits["task_time_limit"] + 60),
)
celery_app.conf.update(
    task_default_queue=os.getenv("CELERY_QUEUE", "atlas"),
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    result_accept_content=["json"],
    task_track_started=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_concurrency=_worker_limits["worker_concurrency"],
    worker_prefetch_multiplier=_worker_limits["worker_prefetch_multiplier"],
    task_soft_time_limit=_worker_limits["task_soft_time_limit"],
    task_time_limit=_worker_limits["task_time_limit"],
    task_annotations={
        "rag_ingestion": {
            "soft_time_limit": _rag_limits["soft"],
            "time_limit": _rag_limits["hard"],
        }
    },
    broker_transport_options={"visibility_timeout": _visibility_timeout},
    result_backend_transport_options={
        "visibility_timeout": _visibility_timeout,
        "global_keyprefix": "atlas:celery:",
        "retry_policy": {"timeout": 5.0},
    },
    visibility_timeout=_visibility_timeout,
)


@worker_process_init.connect(weak=False)
def _configure_worker_otel(*_args, **_kwargs) -> None:
    configure_celery_otel(service_name="backend-celery-worker")


def celery_is_enabled() -> bool:
    return (
        os.getenv("CELERY_SOURCE", "disabled") == "container"
        and bool(os.getenv("CELERY_BROKER_URL"))
        and bool(os.getenv("CELERY_RESULT_BACKEND"))
    )


def _memory_execution_key(task_id: str) -> str:
    return f"atlas:celery:memory-execution:{task_id}"


#: Finite transport bounds for the coordination clients (#1172). The pinned
#: redis-py 6.4.0 defaults both socket timeouts to None, so a blackholed
#: Redis could hold a memory worker until the 900 s task limit; the RAG
#: store already pins 3 s. Constants, not env knobs — tests patch them.
_REDIS_CONNECT_TIMEOUT_SECONDS = 3
_REDIS_SOCKET_TIMEOUT_SECONDS = 5


def _coordination_redis():
    """A bounded synchronous Redis client for memory-execution coordination.

    Ambiguity contract on timeout: every operation here is a compare-and-set
    on the caller's exact ownership token, so a reply lost AFTER a
    successful write is recovered idempotently — re-claiming with
    ``recovery_owner`` set to the same token re-acquires the caller's own
    live lease, a completed task is answered by its ``done:`` marker instead
    of re-running, and release/complete simply fail closed (0) when the
    token no longer matches. Callers therefore retry with the SAME owner
    token and never mint a new one mid-task.
    """
    from redis import Redis

    return Redis.from_url(
        _redis_url(),
        decode_responses=True,
        socket_connect_timeout=_REDIS_CONNECT_TIMEOUT_SECONDS,
        socket_timeout=_REDIS_SOCKET_TIMEOUT_SECONDS,
    )


_MEMORY_EXECUTION_PREFIX = "atlas:celery:memory-execution:"


def memory_execution_lease_seconds() -> int:
    return _worker_limits["task_time_limit"] + 60


def claim_memory_execution(
    task_id: str, owner: str, recovery_owner: str | None = None
) -> tuple[str, dict[str, Any] | None]:
    """Claim consolidation execution or return its completed result."""

    client = _coordination_redis()
    try:
        key = _memory_execution_key(task_id)
        maybe_reap(client, _MEMORY_EXECUTION_PREFIX)
        if client.eval(
            LEASE_LUA
            + "if lease_get(KEYS[1]) == nil then "
            "lease_put(KEYS[1], ARGV[1], tonumber(ARGV[2])) return 1 end return 0",
            1,
            key,
            f"running:{owner}",
            memory_execution_lease_seconds(),
        ):
            return "claimed", None
        current = _lease_body(client.get(key)) or ""
        if current.startswith("done:"):
            return "done", json.loads(current.removeprefix("done:"))
        if recovery_owner and current == f"running:{recovery_owner}":
            refreshed = client.eval(
                LEASE_LUA
                + "if lease_get(KEYS[1]) == ARGV[1] then "
                "lease_put(KEYS[1], ARGV[2], tonumber(ARGV[3])) return 1 "
                "else return 0 end",
                1,
                key,
                f"running:{recovery_owner}",
                f"running:{owner}",
                memory_execution_lease_seconds(),
            )
            return ("claimed", None) if refreshed else ("busy", None)
        return "busy", None
    finally:
        client.close()


def release_memory_execution(task_id: str, owner: str) -> bool:
    """Release only the caller's live consolidation execution lease."""

    client = _coordination_redis()
    try:
        return bool(
            client.eval(
                LEASE_LUA
                + "if lease_get(KEYS[1]) == ARGV[1] then "
                "return redis.call('DEL', KEYS[1]) else return 0 end",
                1,
                _memory_execution_key(task_id),
                f"running:{owner}",
            )
        )
    finally:
        client.close()


def complete_memory_execution(
    task_id: str, owner: str, result: dict[str, Any]
) -> bool:
    """Atomically replace the caller's lease with a bounded result marker."""

    client = _coordination_redis()
    try:
        return bool(
            client.eval(
                LEASE_LUA
                + "if lease_get(KEYS[1]) ~= ARGV[1] then return 0 end "
                "lease_put(KEYS[1], ARGV[2], tonumber(ARGV[3])); return 1",
                1,
                _memory_execution_key(task_id),
                f"running:{owner}",
                "done:" + json.dumps(result, separators=(",", ":"), sort_keys=True),
                _visibility_timeout,
            )
        )
    finally:
        client.close()


def _normalize_status(status: str) -> str:
    mapping = {
        "PENDING": "pending",
        "RECEIVED": "pending",
        "STARTED": "running",
        "RETRY": "retry",
        "SUCCESS": "success",
        "FAILURE": "failure",
        "REVOKED": "revoked",
    }
    return mapping.get((status or "").upper(), (status or "unknown").lower())


def get_celery_job_status(job_id: str) -> dict[str, Any]:
    result = celery_app.AsyncResult(job_id)
    raw_status = result.status
    status = _normalize_status(raw_status)
    ready = raw_status in states.READY_STATES
    successful = raw_status == states.SUCCESS
    failed = raw_status == states.FAILURE

    payload: dict[str, Any] = {
        "job_id": job_id,
        "status": status,
        "ready": ready,
        "successful": successful,
        "failed": failed,
        "result": None,
        "error": None,
        "traceback": None,
    }
    if successful:
        payload["result"] = result.result
    elif failed:
        logger.error(
            "Celery job %s failed (error_type=%s)",
            job_id,
            type(result.result).__name__,
        )
        payload["error"] = "Background job failed"
    return payload
