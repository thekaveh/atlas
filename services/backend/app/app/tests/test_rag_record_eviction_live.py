"""Disposable-Redis contracts for RAG job records under a memory cap (#2287).

``volatile-lru`` evicts only keys with a TTL. A job record and its idempotency
pointer therefore get one when the job ends, and a reaper bounds the records
of jobs that never end.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone

import pytest
from redis.exceptions import OutOfMemoryError

from redis_lease import _reap_state
from rag_ingestion.models import IngestionRecord
from rag_ingestion.store import (
    ExecutionClaim,
    PublicationClaim,
    RedisIngestionStore,
    _IDX_PREFIX,
    _INDEX_SET,
    _INDEX_ZSET,
    _KEY_PREFIX as RAG_KEY_PREFIX,
    _PUBLICATION_PREFIX,
    reap_stale_records,
)
from tests.conftest import DISPOSABLE_REDIS_SKIP, redis_url_is_disposable
from tests.test_redis_state_live import (
    _REDIS_URL,
    _memory_cap,
    _rag_record,
    _volatile_lru_pressure,
)

pytestmark = pytest.mark.skipif(
    not redis_url_is_disposable(_REDIS_URL),
    reason=DISPOSABLE_REDIS_SKIP,
)


def _submitted(store: RedisIngestionStore, name: str = "job") -> IngestionRecord:
    record = _rag_record(f"{name}-{uuid.uuid4().hex}")
    record.created_at = record.updated_at = datetime.now(timezone.utc).isoformat()
    store.create_if_absent(record)
    return record


def _ttls(store: RedisIngestionStore, record: IngestionRecord) -> tuple[int, int]:
    """Redis TTLs of the job record and its idempotency pointer (-2: no key)."""
    return (store._redis.ttl(RAG_KEY_PREFIX + record.id),
            store._redis.ttl(_IDX_PREFIX + record.idempotency_key))


def test_rag_record_and_pointer_gain_a_ttl_only_when_the_job_completes() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    record = _submitted(store)
    seen = [_ttls(store, record)]
    store.claim_dispatch(record.id, ("api", "2026-12-23T00:00:01", "2026-12-23T00:00:00"))
    seen.append(_ttls(store, record))
    store.mark_dispatched(record.id, ("job-1", "api"), "2026-12-23T00:00:02")
    seen.append(_ttls(store, record))
    store.claim_execution(record.id, ExecutionClaim("worker", 60))
    record.status = "running"
    assert store.save_claimed(record, "worker")
    seen.append(_ttls(store, record))
    store.save(record)
    seen.append(_ttls(store, record))
    store.request_cancel(record.id, "2026-12-23T00:00:03")
    seen.append(_ttls(store, record))
    assert seen == [(-1, -1)] * 6

    store._ttl_seconds = 1
    record.status = "completed"
    assert store.save_claimed(record, "worker")
    assert min(_ttls(store, record)) >= 0
    time.sleep(1.2)
    assert store.get(record.id) is None
    assert store.find_by_idempotency_key(record.idempotency_key) is None


@pytest.mark.parametrize("ending", ["failed", "cancelled", "dispatch-failed"])
def test_a_rag_job_that_ends_without_a_result_expires_and_drops_its_pointer(ending: str) -> None:
    store = RedisIngestionStore(_REDIS_URL)
    record = _submitted(store)
    if ending == "dispatch-failed":
        store.fail_pending_dispatch(record.id, {"phase": "dispatch"}, ("2026-12-23T00:00:01", None))
    else:
        record.status = ending
        store.save(record)
    record_ttl, pointer_ttl = _ttls(store, record)
    assert 0 < record_ttl <= store._ttl_seconds
    assert pointer_ttl == -2


def test_in_flight_rag_records_survive_volatile_lru_pressure() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    pending, running = _submitted(store, "pending"), _submitted(store, "running")
    store.claim_execution(running.id, ExecutionClaim("worker", 600))
    running.status = "running"
    assert store.save_claimed(running, "worker")
    time.sleep(2)  # the LRU clock ticks once a second: make these the oldest keys
    with _volatile_lru_pressure(store._redis):
        for record in (pending, running):
            assert store.get(record.id).status == record.status
            # Still the job a resubmit is folded into, not a second run.
            assert store.create_if_absent(record)[1] is False


def test_a_redis_full_of_durable_keys_refuses_a_new_rag_job() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    pending = _submitted(store)
    refused = _rag_record(f"refused-{uuid.uuid4().hex}")
    with _memory_cap(store._redis, 1):
        with pytest.raises(OutOfMemoryError):  # a RedisError: the API answers 503
            store.create_if_absent(refused)
        assert store.get(pending.id).status == "pending"
    assert store.get(refused.id) is None
    assert store._redis.zscore(_INDEX_ZSET, refused.id) is None


# ── The publication key while a collection is written (#2442) ───────


def _writing(store: RedisIngestionStore) -> tuple[IngestionRecord, PublicationClaim, str]:
    """A running job that has started to write one reserved collection."""
    record = _submitted(store, "writer")
    target = f"target-{uuid.uuid4().hex}"
    store.claim_execution(record.id, ExecutionClaim("worker", 600))
    record.status, record.publication_targets = "running", [target]
    assert store.save_claimed(record, "worker")
    claim = PublicationClaim("worker", "attempt")
    assert store.claim_publications(record.id, claim)
    assert store.mark_publication(record.id, claim, (target, False))
    return record, claim, target


def test_publication_key_gains_a_ttl_only_when_the_write_ends() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    seen = {}
    for ending in ("published", "rejected"):
        record, claim, target = _writing(store)
        during = store._redis.ttl(_PUBLICATION_PREFIX + target)
        if ending == "published":
            assert store.mark_publication(record.id, claim, (target, True))
        else:
            assert store.settle_publication(record.id, claim, target)
        after = store._redis.ttl(_PUBLICATION_PREFIX + target)
        seen[ending] = (during, 0 < after <= store._ttl_seconds)
    assert seen == {"published": (-1, True), "rejected": (-1, True)}


def test_a_job_that_writes_a_collection_completes_after_volatile_lru_pressure() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    record, claim, target = _writing(store)
    time.sleep(2)  # the LRU clock ticks once a second: make this the oldest key
    with _volatile_lru_pressure(store._redis):
        assert store.mark_publication(record.id, claim, (target, True))


# ── The reaper for RAG jobs that never end (#2287) ──────────────────

_LONG_AGO = "2026-01-01T00:00:00+00:00"
_RECORD_REAP_STATE = {"cursor": 0, "next_at": 0.0}


@pytest.fixture
def idle_rag_store(monkeypatch) -> RedisIngestionStore:
    """An empty Redis and a Backend process that has not run the reaper yet."""
    store = RedisIngestionStore(_REDIS_URL)
    store._redis.flushdb()
    monkeypatch.setitem(_reap_state, RAG_KEY_PREFIX, dict(_RECORD_REAP_STATE))
    return store


def _abandoned(store: RedisIngestionStore, name: str) -> IngestionRecord:
    """A job last updated long ago, written without running the reaper."""
    record = _rag_record(f"{name}-{uuid.uuid4().hex}")
    record.created_at = record.updated_at = _LONG_AGO
    store.save(record)
    return record


def test_reaper_expires_a_dead_job_with_its_pointer_and_no_other(idle_rag_store) -> None:
    store = idle_rag_store
    waiting = _submitted(store, "waiting")  # first: a submit runs the reaper
    never_ran, worker_died, running = (
        _abandoned(store, name) for name in ("never-ran", "worker-died", "running"))
    finished = _abandoned(store, "finished")
    finished.status = "completed"
    store.save(finished)
    assert store.claim_execution(worker_died.id, ExecutionClaim("dead", 1))
    assert store.claim_execution(running.id, ExecutionClaim("alive", 600))
    time.sleep(1.2)

    reaped = reap_stale_records(store._redis)

    observed = {name: _ttls(store, record) for name, record in (
        ("never-ran", never_ran), ("worker-died", worker_died),
        ("running", running), ("waiting", waiting))}
    assert observed.pop("running") == observed.pop("waiting") == (-1, -1)
    assert reaped == 2
    assert all(3590 < ttl <= 3600 for pair in observed.values() for ttl in pair), observed
    assert min(_ttls(store, finished)) > 3600


def test_reaper_walks_the_whole_index_and_drops_members_without_a_record(idle_rag_store) -> None:
    """The oldest page alone would hide every later dead job behind members
    whose record is gone or whose job still runs."""
    store = idle_rag_store
    redis = store._redis
    gone, running = _abandoned(store, "gone"), _abandoned(store, "running")
    redis.delete(RAG_KEY_PREFIX + gone.id)
    store.claim_execution(running.id, ExecutionClaim("alive", 600))
    dead = [_abandoned(store, "dead") for _ in range(5)]

    assert [reap_stale_records(redis, count=2) for _ in range(4)] == [0, 2, 2, 1]
    assert all(0 < min(_ttls(store, record)) for record in dead)
    assert redis.zscore(_INDEX_ZSET, gone.id) is None
    assert not redis.sismember(_INDEX_SET, gone.id)
    # The walk starts again at the oldest member once it reaches the end.
    late = _abandoned(store, "late")
    assert sum(reap_stale_records(redis, count=2) for _ in range(4)) == 1
    assert store._redis.ttl(RAG_KEY_PREFIX + late.id) > 0


@pytest.mark.parametrize("blob", ["{not json", "7", "{}"])
def test_an_unreadable_record_does_not_stop_the_reaper(idle_rag_store, blob: str) -> None:
    """An error in the script would repeat on this page for ever."""
    store = idle_rag_store
    broken, dead = _abandoned(store, "broken"), _abandoned(store, "dead")
    store._redis.set(RAG_KEY_PREFIX + broken.id, blob)

    assert reap_stale_records(store._redis) == 2
    assert 0 < store._redis.ttl(RAG_KEY_PREFIX + broken.id) <= 3600
    assert min(_ttls(store, dead)) > 0


def test_submitting_a_job_reaps_at_most_once_a_minute_and_after_a_restart(idle_rag_store, monkeypatch) -> None:
    store = idle_rag_store
    first = _abandoned(store, "first")
    _submitted(store)
    assert 0 < store._redis.ttl(RAG_KEY_PREFIX + first.id) <= 3600
    second = _abandoned(store, "second")
    _submitted(store)
    assert _ttls(store, second) == (-1, -1)

    monkeypatch.setitem(_reap_state, RAG_KEY_PREFIX, dict(_RECORD_REAP_STATE))
    _submitted(RedisIngestionStore(_REDIS_URL))  # a restarted Backend
    assert min(_ttls(store, second)) > 0


def test_resubmitting_a_reaped_job_revives_the_record_and_its_pointer(idle_rag_store) -> None:
    """The resubmit itself runs the reaper. A pointer left to expire an hour
    later would let a third submit start a second copy of the queued job."""
    store = idle_rag_store
    record = _abandoned(store, "prepared")
    existing, created = store.create_if_absent(_rag_record(record.id))
    assert (existing.id, created) == (record.id, False)
    assert min(_ttls(store, record)) > 0
    now = datetime.now(timezone.utc).isoformat()
    assert store.claim_dispatch(record.id, ("api", now, _LONG_AGO))
    assert _ttls(store, record) == (-1, -1)


def test_a_full_redis_frees_the_records_of_dead_jobs(idle_rag_store) -> None:
    store = idle_rag_store
    dead = _abandoned(store, "dead")
    with _memory_cap(store._redis, 1):
        with pytest.raises(OutOfMemoryError):
            store.create_if_absent(_rag_record(f"refused-{uuid.uuid4().hex}"))
        assert store.get(dead.id) is None
