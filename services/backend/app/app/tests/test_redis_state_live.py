"""Disposable-Redis contracts for bounded shared state (Task 13)."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from contextlib import contextmanager

import pytest
from redis.exceptions import ResponseError

from media_operation_store import (
    RedisMediaOperationStore,
    _KEY_PREFIX as MEDIA_KEY_PREFIX,
    _PENDING_LEDGER_KEY,
    _PENDING_LEDGER_SEQUENCE,
    _PENDING_LEDGER_ZSET,
)
from redis_lease import _reap_state, reap_expired_leases
from rag_ingestion.models import IngestionRecord
from rag_ingestion.store import (
    ExecutionClaim,
    RedisIngestionStore,
    _LEASE_PREFIX,
    _INDEX_SEQUENCE,
    _INDEX_SET,
    _INDEX_ZSET,
    _KEY_PREFIX as RAG_KEY_PREFIX,
)
from tests.conftest import DISPOSABLE_REDIS_SKIP, redis_url_is_disposable


_REDIS_URL = os.getenv("ATLAS_TEST_REDIS_URL")
_INDEX_MIGRATION_CURSOR = "atlas:rag:ingestion-ids:v2:migration-cursor"
_PENDING_LEDGER_MIGRATION_CURSOR = (
    "atlas:media:pending-ledger-intents:v2:migration-cursor"
)
pytestmark = pytest.mark.skipif(
    not redis_url_is_disposable(_REDIS_URL),
    reason=DISPOSABLE_REDIS_SKIP,
)


def _rag_record(record_id: str) -> IngestionRecord:
    return IngestionRecord(
        id=record_id,
        consumer="acme",
        profile="default",
        revision="1",
        idempotency_key=f"key-{record_id}",
    )


def _pending_media(operation_id: str) -> dict:
    return {
        "operation_id": operation_id,
        "provider": "fal",
        "modality": "image",
        "model": "fal-ai/flux/dev",
        "owner_scope": "service",
        "budget_tracked": True,
        "reconciled": False,
        "last_payload": {
            "operation_id": operation_id,
            "status": "queued",
            "provider": "fal",
            "modality": "image",
            "model": "fal-ai/flux/dev",
            "provenance": {"ledger_attach_pending": True},
        },
    }


def test_rag_set_only_upgrade_resume_and_mixed_writer_have_no_skips() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    redis = store._redis
    redis.delete(_INDEX_SET, _INDEX_ZSET, _INDEX_SEQUENCE, _INDEX_MIGRATION_CURSOR)
    prefix = f"upgrade-{uuid.uuid4().hex}-"
    legacy_ids = [prefix + suffix for suffix in ("z", "a", "m", "b", "y")]
    for record_id in legacy_ids:
        redis.set(RAG_KEY_PREFIX + record_id, json.dumps(_rag_record(record_id).to_dict()))
        redis.sadd(_INDEX_SET, record_id)
    assert redis.smembers(_INDEX_SET) == set(legacy_ids)

    first = store.list_page(limit=2)
    assert len(first.records) == 2
    assert first.next_cursor is not None  # exactly-limit migration still continues
    assert redis.smembers(_INDEX_SET) == set(legacy_ids)

    late_id = prefix + "aa"  # sorts behind the prior page lexically
    redis.set(RAG_KEY_PREFIX + late_id, json.dumps(_rag_record(late_id).to_dict()))
    redis.sadd(_INDEX_SET, late_id)  # simulate an old replica after paging began
    assert redis.smembers(_INDEX_SET) == set(legacy_ids + [late_id])

    restarted = RedisIngestionStore(_REDIS_URL)
    seen = [record.id for record in first.records]
    cursor = first.next_cursor
    for _ in range(10):
        page = restarted.list_page(cursor=cursor, limit=2)
        assert redis.smembers(_INDEX_SET) == set(legacy_ids + [late_id])
        seen.extend(record.id for record in page.records)
        cursor = page.next_cursor
        if cursor is None:
            break

    assert set(seen) == set(legacy_ids + [late_id])
    assert len(seen) == len(set(seen))

    new_record = _rag_record(prefix + "new-version")
    restarted.create_if_absent(new_record)
    assert redis.sismember(_INDEX_SET, new_record.id)
    assert redis.zscore(_INDEX_ZSET, new_record.id) is not None

    redis.delete(*[RAG_KEY_PREFIX + record_id for record_id in legacy_ids + [late_id, new_record.id]])
    redis.delete(_INDEX_SET, _INDEX_ZSET, _INDEX_SEQUENCE, _INDEX_MIGRATION_CURSOR)


def test_rag_delivery_count_keeps_a_ttl_and_never_goes_negative() -> None:
    """The worker-loss budget: INCR keeps the TTL, an undo never creates a
    TTL-less key, and a clear removes the count."""
    from rag_ingestion.store import _DELIVERY_PREFIX

    store = RedisIngestionStore(_REDIS_URL)
    key = _DELIVERY_PREFIX + "delivery-live"
    store._redis.delete(key)

    assert store.note_delivery("delivery-live", 120) == 1
    assert store.note_delivery("delivery-live", 120) == 2
    assert 0 < store._redis.ttl(key) <= 120
    store.undo_delivery("delivery-live")
    assert store._redis.get(key) == "1"
    store.clear_delivery("delivery-live")
    assert store._redis.exists(key) == 0
    store.undo_delivery("delivery-live")
    assert store._redis.exists(key) == 0


def test_rag_migration_reserves_only_actual_new_members() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    redis = store._redis
    redis.delete(_INDEX_SET, _INDEX_ZSET, _INDEX_SEQUENCE, _INDEX_MIGRATION_CURSOR)
    redis.set(_INDEX_SEQUENCE, 0)

    assert store._migrate_legacy_index(100)[0] == 0
    assert redis.get(_INDEX_SEQUENCE) == "0"

    record_id = f"rag-one-{uuid.uuid4().hex}"
    redis.set(RAG_KEY_PREFIX + record_id, json.dumps(_rag_record(record_id).to_dict()))
    redis.sadd(_INDEX_SET, record_id)
    redis.set(_INDEX_SEQUENCE, 2**53 - 2)

    migrated, _scan_cursor = store._migrate_legacy_index(100)
    assert migrated == 1
    assert redis.get(_INDEX_SEQUENCE) == str(2**53 - 1)
    assert redis.zscore(_INDEX_ZSET, record_id) == 2**53 - 1
    assert redis.sismember(_INDEX_SET, record_id)

    redis.delete(RAG_KEY_PREFIX + record_id)
    redis.delete(_INDEX_SET, _INDEX_ZSET, _INDEX_SEQUENCE, _INDEX_MIGRATION_CURSOR)


def test_rag_stale_cleanup_rechecks_concurrent_recreate() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    redis = store._redis
    record_id = f"recreated-{uuid.uuid4().hex}"
    redis.sadd(_INDEX_SET, record_id)
    redis.zadd(_INDEX_ZSET, {record_id: 1})
    redis.set(RAG_KEY_PREFIX + record_id, json.dumps(_rag_record(record_id).to_dict()))

    redis.eval(
        store._REMOVE_STALE_INDEX_SCRIPT,
        2,
        _INDEX_SET,
        _INDEX_ZSET,
        RAG_KEY_PREFIX,
        record_id,
    )

    assert redis.sismember(_INDEX_SET, record_id)
    assert redis.zscore(_INDEX_ZSET, record_id) is not None
    redis.delete(RAG_KEY_PREFIX + record_id)
    redis.srem(_INDEX_SET, record_id)
    redis.zrem(_INDEX_ZSET, record_id)


def test_rag_sequence_recovers_from_missing_or_behind_counter() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    redis = store._redis
    redis.delete(_INDEX_SET, _INDEX_ZSET, _INDEX_SEQUENCE, _INDEX_MIGRATION_CURSOR)
    prefix = f"rag-sequence-{uuid.uuid4().hex}-"
    existing_ids = [prefix + "existing-a", prefix + "existing-b"]
    for score, record_id in enumerate(existing_ids, start=10):
        redis.set(RAG_KEY_PREFIX + record_id, json.dumps(_rag_record(record_id).to_dict()))
        redis.zadd(_INDEX_ZSET, {record_id: score})

    assert redis.get(_INDEX_SEQUENCE) is None
    created_id = prefix + "new"
    store.create_if_absent(_rag_record(created_id))
    assert redis.zscore(_INDEX_ZSET, created_id) == 12
    assert redis.get(_INDEX_SEQUENCE) == "12"

    migrated_id = prefix + "legacy"
    redis.delete(_INDEX_SET, _INDEX_MIGRATION_CURSOR)
    redis.set(RAG_KEY_PREFIX + migrated_id, json.dumps(_rag_record(migrated_id).to_dict()))
    redis.sadd(_INDEX_SET, migrated_id)
    redis.set(_INDEX_SEQUENCE, 1)
    migrated, _scan_cursor = store._migrate_legacy_index(1)
    assert migrated == 1
    assert redis.zscore(_INDEX_ZSET, migrated_id) == 13
    assert redis.get(_INDEX_SEQUENCE) == "13"

    seen = []
    cursors = []
    cursor = None
    while True:
        page = store.list_page(cursor=cursor, limit=1)
        seen.extend(record.id for record in page.records)
        cursor = page.next_cursor
        cursors.append(cursor)
        if cursor is None:
            break
    assert seen == existing_ids + [created_id, migrated_id]
    assert cursors == ["10", "11", "12", None]

    redis.delete(*[RAG_KEY_PREFIX + record_id for record_id in seen])
    redis.delete(_INDEX_SET, _INDEX_ZSET, _INDEX_SEQUENCE, _INDEX_MIGRATION_CURSOR)


def test_rag_create_rejects_corrupt_or_exhausted_sequence_without_partial_write() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    redis = store._redis
    redis.delete(_INDEX_SET, _INDEX_ZSET, _INDEX_SEQUENCE)
    record = _rag_record(f"rag-atomic-{uuid.uuid4().hex}")

    for invalid_sequence in ("not-an-integer", "1.5", "-1", str(2**53 - 1)):
        redis.set(_INDEX_SEQUENCE, invalid_sequence)
        with pytest.raises(ResponseError):
            store.create_if_absent(record)
        assert redis.get(RAG_KEY_PREFIX + record.id) is None
        assert redis.get(f"atlas:rag:idempotency:{record.idempotency_key}") is None
        assert not redis.sismember(_INDEX_SET, record.id)
        assert redis.zscore(_INDEX_ZSET, record.id) is None
        assert redis.get(_INDEX_SEQUENCE) == invalid_sequence

    redis.delete(_INDEX_SET, _INDEX_ZSET, _INDEX_SEQUENCE, _INDEX_MIGRATION_CURSOR)


def test_rag_create_rejects_wrong_typed_legacy_index_without_partial_write() -> None:
    """The legacy set is first written after the record and the sequence, and
    Lua errors do not roll back, so its type guard must run before any write."""
    store = RedisIngestionStore(_REDIS_URL)
    redis = store._redis
    record = _rag_record(f"rag-legacy-type-{uuid.uuid4().hex}")
    idempotency_key = f"atlas:rag:idempotency:{record.idempotency_key}"
    redis.delete(_INDEX_SET, _INDEX_ZSET, _INDEX_SEQUENCE)
    try:
        redis.set(_INDEX_SET, "not-a-set")
        with pytest.raises(ResponseError):
            store.create_if_absent(record)
        assert redis.get(RAG_KEY_PREFIX + record.id) is None
        assert redis.get(idempotency_key) is None
        assert redis.zscore(_INDEX_ZSET, record.id) is None
        assert redis.get(_INDEX_SEQUENCE) is None
    finally:
        # _INDEX_SET is shared: other live tests expect it to be a set.
        redis.delete(
            _INDEX_SET, _INDEX_ZSET, _INDEX_SEQUENCE,
            RAG_KEY_PREFIX + record.id, idempotency_key,
        )


def test_media_set_only_upgrade_is_atomic_resumable_and_race_safe() -> None:
    async def scenario() -> None:
        store = RedisMediaOperationStore(_REDIS_URL)
        redis = store._redis
        await redis.delete(
            _PENDING_LEDGER_KEY,
            _PENDING_LEDGER_ZSET,
            _PENDING_LEDGER_SEQUENCE,
            _PENDING_LEDGER_MIGRATION_CURSOR,
        )
        prefix = f"media-upgrade-{uuid.uuid4().hex}-"
        legacy_ids = [prefix + suffix for suffix in ("z", "a", "m", "b", "y")]
        for operation_id in legacy_ids:
            await redis.set(
                MEDIA_KEY_PREFIX + operation_id,
                json.dumps(_pending_media(operation_id)),
            )
            await redis.sadd(_PENDING_LEDGER_KEY, operation_id)
        assert await redis.smembers(_PENDING_LEDGER_KEY) == set(legacy_ids)

        first = await store.pending_ledger_intent_page(limit=2)
        assert len(first.records) == 2
        assert first.next_cursor is not None
        assert await redis.smembers(_PENDING_LEDGER_KEY) == set(legacy_ids)
        late_id = prefix + "aa"
        await redis.set(MEDIA_KEY_PREFIX + late_id, json.dumps(_pending_media(late_id)))
        await redis.sadd(_PENDING_LEDGER_KEY, late_id)
        assert await redis.smembers(_PENDING_LEDGER_KEY) == set(legacy_ids + [late_id])

        restarted = RedisMediaOperationStore(_REDIS_URL)
        seen = [record["operation_id"] for record in first.records]
        cursor = first.next_cursor
        for _ in range(10):
            page = await restarted.pending_ledger_intent_page(
                cursor=cursor, limit=2
            )
            assert await redis.smembers(_PENDING_LEDGER_KEY) == set(
                legacy_ids + [late_id]
            )
            seen.extend(record["operation_id"] for record in page.records)
            cursor = page.next_cursor
            if cursor is None:
                break
        assert set(seen) == set(legacy_ids + [late_id])
        assert len(seen) == len(set(seen))

        new_id = prefix + "new-version"
        await restarted.create(_pending_media(new_id))
        assert await redis.sismember(_PENDING_LEDGER_KEY, new_id)
        assert await redis.zscore(_PENDING_LEDGER_ZSET, new_id) is not None

        # Migration validates the sequence before writing anything and only
        # SSCANs the legacy set, so a corrupt counter cannot drop an intent from it.
        rollback_id = prefix + "rollback"
        await redis.delete(_PENDING_LEDGER_KEY)
        await redis.sadd(_PENDING_LEDGER_KEY, rollback_id)
        await redis.delete(_PENDING_LEDGER_SEQUENCE)
        await redis.rpush(_PENDING_LEDGER_SEQUENCE, "wrong-type")
        with pytest.raises(ResponseError):
            await restarted.pending_ledger_intent_page(limit=1)
        assert await redis.sismember(_PENDING_LEDGER_KEY, rollback_id)
        await redis.delete(_PENDING_LEDGER_SEQUENCE)

        # A candidate observed missing/nonpending is re-read by Lua; a pending
        # concurrent recreation must retain membership in both indexes.
        recreated_id = prefix + "recreated"
        await redis.set(
            MEDIA_KEY_PREFIX + recreated_id,
            json.dumps(_pending_media(recreated_id)),
        )
        await redis.sadd(_PENDING_LEDGER_KEY, recreated_id)
        await redis.zadd(_PENDING_LEDGER_ZSET, {recreated_id: 9999})
        await redis.eval(
            restarted._REMOVE_STALE_PENDING_SCRIPT,
            2,
            _PENDING_LEDGER_KEY,
            _PENDING_LEDGER_ZSET,
            MEDIA_KEY_PREFIX,
            recreated_id,
        )
        assert await redis.sismember(_PENDING_LEDGER_KEY, recreated_id)
        assert await redis.zscore(_PENDING_LEDGER_ZSET, recreated_id) is not None

        nonpending_id = prefix + "nonpending"
        nonpending = _pending_media(nonpending_id)
        nonpending["last_payload"].pop("provenance")
        await redis.set(MEDIA_KEY_PREFIX + nonpending_id, json.dumps(nonpending))
        await redis.sadd(_PENDING_LEDGER_KEY, nonpending_id)
        await redis.zadd(_PENDING_LEDGER_ZSET, {nonpending_id: 10000})
        await redis.eval(
            restarted._REMOVE_STALE_PENDING_SCRIPT,
            2,
            _PENDING_LEDGER_KEY,
            _PENDING_LEDGER_ZSET,
            MEDIA_KEY_PREFIX,
            nonpending_id,
        )
        assert not await redis.sismember(_PENDING_LEDGER_KEY, nonpending_id)
        assert await redis.zscore(_PENDING_LEDGER_ZSET, nonpending_id) is None

        cleanup_ids = legacy_ids + [
            late_id,
            new_id,
            rollback_id,
            recreated_id,
            nonpending_id,
        ]
        await redis.delete(*[MEDIA_KEY_PREFIX + operation_id for operation_id in cleanup_ids])
        await redis.delete(
            _PENDING_LEDGER_KEY,
            _PENDING_LEDGER_ZSET,
            _PENDING_LEDGER_SEQUENCE,
            _PENDING_LEDGER_MIGRATION_CURSOR,
        )
        await store.aclose()
        await restarted.aclose()

    asyncio.run(scenario())


def test_media_migration_reserves_only_actual_new_members() -> None:
    async def scenario() -> None:
        store = RedisMediaOperationStore(_REDIS_URL)
        redis = store._redis
        await redis.delete(
            _PENDING_LEDGER_KEY,
            _PENDING_LEDGER_ZSET,
            _PENDING_LEDGER_SEQUENCE,
            _PENDING_LEDGER_MIGRATION_CURSOR,
        )
        await redis.set(_PENDING_LEDGER_SEQUENCE, 0)

        migrated, _scan_cursor = await store._migrate_legacy_pending(100)
        assert migrated == 0
        assert await redis.get(_PENDING_LEDGER_SEQUENCE) == "0"

        operation_id = f"media-one-{uuid.uuid4().hex}"
        await redis.set(
            MEDIA_KEY_PREFIX + operation_id,
            json.dumps(_pending_media(operation_id)),
        )
        await redis.sadd(_PENDING_LEDGER_KEY, operation_id)
        await redis.set(_PENDING_LEDGER_SEQUENCE, 2**53 - 2)

        migrated, _scan_cursor = await store._migrate_legacy_pending(100)
        assert migrated == 1
        assert await redis.get(_PENDING_LEDGER_SEQUENCE) == str(2**53 - 1)
        assert await redis.zscore(_PENDING_LEDGER_ZSET, operation_id) == 2**53 - 1
        assert await redis.sismember(_PENDING_LEDGER_KEY, operation_id)

        await redis.delete(MEDIA_KEY_PREFIX + operation_id)
        await redis.delete(
            _PENDING_LEDGER_KEY,
            _PENDING_LEDGER_ZSET,
            _PENDING_LEDGER_SEQUENCE,
            _PENDING_LEDGER_MIGRATION_CURSOR,
        )
        await store.aclose()

    asyncio.run(scenario())


def test_media_sequence_recovers_from_missing_or_behind_counter() -> None:
    async def scenario() -> None:
        store = RedisMediaOperationStore(_REDIS_URL)
        redis = store._redis
        await redis.delete(
            _PENDING_LEDGER_KEY,
            _PENDING_LEDGER_ZSET,
            _PENDING_LEDGER_SEQUENCE,
            _PENDING_LEDGER_MIGRATION_CURSOR,
        )
        prefix = f"media-sequence-{uuid.uuid4().hex}-"
        existing_ids = [prefix + "existing-a", prefix + "existing-b"]
        for score, operation_id in enumerate(existing_ids, start=10):
            await redis.set(
                MEDIA_KEY_PREFIX + operation_id,
                json.dumps(_pending_media(operation_id)),
            )
            await redis.zadd(_PENDING_LEDGER_ZSET, {operation_id: score})

        assert await redis.get(_PENDING_LEDGER_SEQUENCE) is None
        created_id = prefix + "new"
        await store.create(_pending_media(created_id))
        assert await redis.zscore(_PENDING_LEDGER_ZSET, created_id) == 12
        assert await redis.get(_PENDING_LEDGER_SEQUENCE) == "12"

        migrated_id = prefix + "legacy"
        await redis.delete(_PENDING_LEDGER_KEY, _PENDING_LEDGER_MIGRATION_CURSOR)
        await redis.set(
            MEDIA_KEY_PREFIX + migrated_id,
            json.dumps(_pending_media(migrated_id)),
        )
        await redis.sadd(_PENDING_LEDGER_KEY, migrated_id)
        await redis.set(_PENDING_LEDGER_SEQUENCE, 1)
        migrated, _scan_cursor = await store._migrate_legacy_pending(1)
        assert migrated == 1
        assert await redis.zscore(_PENDING_LEDGER_ZSET, migrated_id) == 13
        assert await redis.get(_PENDING_LEDGER_SEQUENCE) == "13"

        seen = []
        cursors = []
        cursor = None
        while True:
            page = await store.pending_ledger_intent_page(cursor=cursor, limit=1)
            seen.extend(record["operation_id"] for record in page.records)
            cursor = page.next_cursor
            cursors.append(cursor)
            if cursor is None:
                break
        assert seen == existing_ids + [created_id, migrated_id]
        assert cursors == ["10", "11", "12", None]

        await redis.delete(*[MEDIA_KEY_PREFIX + operation_id for operation_id in seen])
        await redis.delete(
            _PENDING_LEDGER_KEY,
            _PENDING_LEDGER_ZSET,
            _PENDING_LEDGER_SEQUENCE,
            _PENDING_LEDGER_MIGRATION_CURSOR,
        )
        await store.aclose()

    asyncio.run(scenario())


def test_media_transition_wrongtype_is_atomic() -> None:
    async def scenario() -> None:
        store = RedisMediaOperationStore(_REDIS_URL)
        redis = store._redis
        await redis.delete(
            _PENDING_LEDGER_KEY, _PENDING_LEDGER_ZSET, _PENDING_LEDGER_SEQUENCE
        )
        operation_id = f"media-atomic-{uuid.uuid4().hex}"
        operation = _pending_media(operation_id)
        operation["last_payload"].pop("provenance")
        original_blob = json.dumps(operation)
        await redis.set(MEDIA_KEY_PREFIX + operation_id, original_blob)
        await redis.set(_PENDING_LEDGER_ZSET, "wrong-type")

        next_payload = dict(operation["last_payload"])
        next_payload["provenance"] = {"ledger_attach_pending": True}
        with pytest.raises(ResponseError):
            await store.transition_payload(operation_id, next_payload)

        assert await redis.get(MEDIA_KEY_PREFIX + operation_id) == original_blob
        assert not await redis.sismember(_PENDING_LEDGER_KEY, operation_id)
        assert await redis.get(_PENDING_LEDGER_ZSET) == "wrong-type"
        assert await redis.get(_PENDING_LEDGER_SEQUENCE) is None

        await redis.delete(
            MEDIA_KEY_PREFIX + operation_id,
            _PENDING_LEDGER_KEY,
            _PENDING_LEDGER_ZSET,
            _PENDING_LEDGER_SEQUENCE,
        )
        await store.aclose()

    asyncio.run(scenario())


def test_media_failed_intent_defers_to_tail_before_later_writer() -> None:
    async def scenario() -> None:
        store = RedisMediaOperationStore(_REDIS_URL)
        redis = store._redis
        await redis.delete(
            _PENDING_LEDGER_KEY,
            _PENDING_LEDGER_ZSET,
            _PENDING_LEDGER_SEQUENCE,
            _PENDING_LEDGER_MIGRATION_CURSOR,
        )
        prefix = f"media-defer-{uuid.uuid4().hex}-"
        failed_id = prefix + "failed"
        existing_id = prefix + "existing"
        later_id = prefix + "later"
        await store.create(_pending_media(failed_id))
        await store.create(_pending_media(existing_id))

        first = await store.pending_ledger_intent_page(limit=1)
        assert [item["operation_id"] for item in first.records] == [failed_id]
        assert await store.defer_pending_ledger_intent(failed_id) is True
        await store.create(_pending_media(later_id))

        seen = []
        cursor = first.next_cursor
        while True:
            page = await store.pending_ledger_intent_page(cursor=cursor, limit=1)
            seen.extend(item["operation_id"] for item in page.records)
            cursor = page.next_cursor
            if cursor is None:
                break
        assert seen == [existing_id, failed_id, later_id]

        await redis.delete(
            *[MEDIA_KEY_PREFIX + operation_id for operation_id in (failed_id, existing_id, later_id)]
        )
        await redis.delete(
            _PENDING_LEDGER_KEY,
            _PENDING_LEDGER_ZSET,
            _PENDING_LEDGER_SEQUENCE,
            _PENDING_LEDGER_MIGRATION_CURSOR,
        )
        await store.aclose()

    asyncio.run(scenario())


def test_in_flight_budget_tracked_media_record_never_expires() -> None:
    """An attached, budget-tracked operation nobody polls for the TTL lost its
    record while its ledger row stayed SUBMITTED; nothing settled it (#1447).
    The in-memory store never expires; the Redis store now agrees."""
    from media_operation_store import InMemoryMediaOperationStore

    def operation(operation_id: str, budget_tracked: bool) -> dict:
        return {
            "operation_id": operation_id, "provider": "fal", "modality": "image",
            "model": "fal-ai/flux/dev", "owner_scope": "service",
            "budget_tracked": budget_tracked, "reconciled": False,
            "last_payload": {"operation_id": operation_id, "status": "queued",
                             "provenance": {"ledger_attach_protection_clear_pending": True}},
        }

    async def scenario():
        redis_store = RedisMediaOperationStore(_REDIS_URL)
        memory_store = InMemoryMediaOperationStore()
        tracked, untracked = f"tracked-{uuid.uuid4().hex}", f"untracked-{uuid.uuid4().hex}"
        for store in (redis_store, memory_store):
            for operation_id, budget in ((tracked, True), (untracked, False)):
                await store.create(operation(operation_id, budget))
                await store.complete_attach_protection_clear(operation_id)
                await store.transition_payload(operation_id, {"operation_id": operation_id, "status": "running"})
        redis = redis_store._redis
        assert await redis.ttl("atlas:media:operations:" + tracked) == -1
        assert await redis.ttl("atlas:media:operations:" + untracked) > 0
        assert await memory_store.get(tracked) is not None
        # Settling restores the normal TTL.
        for store in (redis_store, memory_store):
            await store.transition_payload(tracked, {"operation_id": tracked, "status": "succeeded"})
            await store.mark_reconciled(tracked)
        assert await redis.ttl("atlas:media:operations:" + tracked) > 0
        await redis.delete("atlas:media:operations:" + tracked, "atlas:media:operations:" + untracked)
        await redis_store.aclose()

    asyncio.run(scenario())


def test_a_recovered_ledger_attach_keeps_the_in_flight_record() -> None:
    """An attach that failed at submit and was recovered later sets only
    provenance.ledger_attach_completed (budget_tracked stays False); its
    record still expired with the ledger row SUBMITTED (cycle 1 of the
    2026-10-08 run, a gap in #1447)."""
    from media_operation_store import InMemoryMediaOperationStore

    def payload(operation_id: str, status: str, **provenance) -> dict:
        return {"operation_id": operation_id, "status": status, "provenance": provenance}

    async def scenario():
        redis_store = RedisMediaOperationStore(_REDIS_URL)
        memory_store = InMemoryMediaOperationStore()
        operation_id = f"recovered-{uuid.uuid4().hex}"
        key = "atlas:media:operations:" + operation_id
        for store in (redis_store, memory_store):
            await store.create({
                "operation_id": operation_id, "provider": "fal", "modality": "image",
                "model": "fal-ai/flux/dev", "owner_scope": "service",
                "budget_tracked": False, "reconciled": False,
                "last_payload": payload(operation_id, "queued", ledger_attach_pending=True),
            })
            await store.transition_payload(operation_id, payload(
                operation_id, "queued", ledger_attach_completed=True,
                ledger_attach_protection_clear_pending=True))
            await store.complete_attach_protection_clear(operation_id)
            if store is redis_store:
                # Checked before the next transition, which resets the TTL and
                # hid a clear script that dropped attach_completed (cycle 22).
                assert await redis_store._redis.ttl(key) == -1
            await store.transition_payload(operation_id, payload(
                operation_id, "running", ledger_attach_completed=True))
        assert await redis_store._redis.ttl(key) == -1
        assert await memory_store.get(operation_id) is not None
        for store in (redis_store, memory_store):
            await store.transition_payload(operation_id, payload(
                operation_id, "succeeded", ledger_attach_completed=True))
            await store.mark_reconciled(operation_id)
        assert await redis_store._redis.ttl(key) > 0
        await redis_store._redis.delete(key)
        await redis_store.aclose()

    asyncio.run(scenario())


def test_an_adopted_reconciliation_that_is_no_longer_pending_keeps_a_ttl() -> None:
    """The adopt script always dropped the TTL; with mark_reconciled failing,
    the next sweep removed the id from the index and the record never
    expired (2026-10-08 run, cycle 49)."""
    async def scenario():
        store = RedisMediaOperationStore(_REDIS_URL)
        operation_id = f"adopt-{uuid.uuid4().hex}"
        key = "atlas:media:operations:" + operation_id
        await store.create({
            "operation_id": operation_id, "provider": "fal", "modality": "image",
            "model": "fal-ai/flux/dev", "owner_scope": "service",
            "budget_tracked": False, "reconciled": False,
            "last_payload": {"operation_id": operation_id, "status": "succeeded", "provenance": {
                "manual_reconciliation_outcome": "committed", "ledger_reconciliation_pending": True}},
        })
        _, changed = await store.adopt_ledger_reconciliation(
            operation_id, "committed",
            {"operation_id": operation_id, "status": "succeeded",
             "provenance": {"manual_reconciliation_outcome": "committed"}})
        ttl = await store._redis.ttl(key)
        await store._redis.delete(key)
        await store.aclose()
        return changed, ttl

    changed, ttl = asyncio.run(scenario())
    assert changed is True
    assert ttl > 0


@pytest.mark.parametrize(
    "case",
    [
        ("cancellation_requested", "cancellation_requested", True, False, True),
        ("cancellation_requested", "cancellation_requested", True, None, True),
        ("cancellation_requested", "cancellation_requested", False, False, False),
        ("cancellation_requested", "cancellation_requested", 1, False, False),
        ("cancellation_requested", "cancellation_requested", "true", False, False),
        ("queued", "cancellation_requested", True, False, False),
        ("cancellation_requested", "running", True, False, False),
        ("cancellation_requested", "succeeded", True, False, False),
    ],
)
def test_transition_lua_keeps_confirmed_cancellation_like_in_memory(case) -> None:
    """Production runs the transition Lua, not _preserve_confirmed_cancellation:
    a stale poll keeps a confirmed cancellation identically in both stores."""
    from media_operation_store import InMemoryMediaOperationStore

    current_status, next_status, confirmed, incoming, expected = case

    async def transition(store, operation_id: str) -> dict:
        operation = _pending_media(operation_id)
        operation["budget_tracked"] = False
        operation["last_payload"].update(status=current_status, provenance={
            "provider_cancellation_requested": confirmed,
            "old_observation": "do not merge",
        })
        await store.create(operation)
        provenance = {"poll_observation": "fresh"}
        if incoming is not None:
            provenance["provider_cancellation_requested"] = incoming
        payload = {**operation["last_payload"], "status": next_status, "provenance": provenance}
        persisted, changed = await store.transition_payload(
            operation_id, payload, expected_status=current_status
        )
        assert changed is True
        return persisted["last_payload"]

    async def scenario() -> list[dict]:
        redis_store = RedisMediaOperationStore(_REDIS_URL)
        operation_id = f"media-cancel-{uuid.uuid4().hex}"
        try:
            return [await transition(store, operation_id)
                    for store in (redis_store, InMemoryMediaOperationStore())]
        finally:
            await redis_store._redis.delete(MEDIA_KEY_PREFIX + operation_id)
            await redis_store.aclose()

    redis_payload, memory_payload = asyncio.run(scenario())
    assert redis_payload == memory_payload
    assert redis_payload["status"] == next_status
    assert redis_payload["provenance"]["provider_cancellation_requested"] is expected
    assert "old_observation" not in redis_payload["provenance"]


def test_media_redis_store_round_trips_empty_lists_through_lua_rewrites() -> None:
    """Lua cjson re-encodes [] as {}. A provider's empty lists must still come
    back as lists after a transition and mark_reconciled, as in memory."""
    from media_operation_store import InMemoryMediaOperationStore

    async def round_trip(store, operation_id: str) -> dict:
        operation = _pending_media(operation_id)
        operation.update(budget_tracked=False, artifacts=[])
        operation["last_payload"]["provenance"] = {}
        await store.create(operation)
        payload = {
            **operation["last_payload"], "status": "running", "artifacts": [],
            "raw": {"status": {"status": "IN_PROGRESS", "logs": []}},
            "provenance": {"provider_fields": {"texture_urls": []}},
        }
        transitioned, changed = await store.transition_payload(operation_id, payload)
        assert changed is True
        assert transitioned["last_payload"] == payload
        assert await store.mark_reconciled(operation_id)
        return await store.get(operation_id)

    async def scenario() -> list[dict]:
        redis_store = RedisMediaOperationStore(_REDIS_URL)
        operation_id = f"media-lists-{uuid.uuid4().hex}"
        try:
            return [await round_trip(store, operation_id)
                    for store in (redis_store, InMemoryMediaOperationStore())]
        finally:
            await redis_store._redis.delete(MEDIA_KEY_PREFIX + operation_id)
            await redis_store.aclose()

    redis_record, memory_record = asyncio.run(scenario())
    assert redis_record["artifacts"] == []
    assert redis_record["last_payload"]["raw"]["status"]["logs"] == []
    assert redis_record["last_payload"]["provenance"]["provider_fields"] == {"texture_urls": []}
    assert redis_record == memory_record


# ── TTL-free execution leases (#1040) ───────────────────────────────


def _lease_key(record_id: str) -> str:
    return _LEASE_PREFIX + record_id


def test_expired_lease_is_claimable_and_a_live_lease_is_not() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    redis = store._redis
    record_id = f"lease-{uuid.uuid4().hex}"
    store.save(_rag_record(record_id))
    assert store.claim_execution(record_id, ExecutionClaim(owner="a", lease_seconds=1))
    assert not store.claim_execution(record_id, ExecutionClaim(owner="b", lease_seconds=60))
    assert redis.ttl(_lease_key(record_id)) == -1
    time.sleep(1.2)
    assert store.claim_execution(record_id, ExecutionClaim(owner="b", lease_seconds=60))


def test_renew_extends_the_lease_and_release_deletes_it() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    redis = store._redis
    record_id = f"lease-{uuid.uuid4().hex}"
    store.save(_rag_record(record_id))
    assert store.claim_execution(record_id, ExecutionClaim(owner="a", lease_seconds=1))
    assert store.renew_execution(record_id, "a", 60)
    assert not store.renew_execution(record_id, "b", 60)
    time.sleep(1.2)
    assert not store.claim_execution(record_id, ExecutionClaim(owner="b", lease_seconds=60))
    assert store.release_execution(record_id, "a")
    assert redis.exists(_lease_key(record_id)) == 0
    assert store.claim_execution(record_id, ExecutionClaim(owner="b", lease_seconds=60))


def test_a_lease_written_with_ex_by_older_code_still_blocks_a_second_owner() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    redis = store._redis
    record_id = f"lease-{uuid.uuid4().hex}"
    store.save(_rag_record(record_id))
    redis.set(_lease_key(record_id), "a", ex=60)
    assert not store.claim_execution(record_id, ExecutionClaim(owner="b", lease_seconds=60))


def test_reaper_deletes_only_expired_leases() -> None:
    redis = RedisIngestionStore(_REDIS_URL)._redis
    prefix = f"atlas:test-leases:{uuid.uuid4().hex}:"
    expired, live, legacy = prefix + "expired", prefix + "live", prefix + "legacy"
    now = int(time.time() * 1000)
    redis.set(expired, f"owner@{now - 5000}")
    redis.set(live, f"owner@{now + 60000}")
    redis.set(legacy, "owner", ex=60)
    deleted = 0
    while True:
        deleted += reap_expired_leases(redis, prefix, count=1000)
        if _reap_state[prefix]["cursor"] == 0:
            break
    assert deleted == 1
    assert redis.exists(expired) == 0
    assert redis.exists(live) == 1
    assert redis.exists(legacy) == 1


@contextmanager
def _memory_cap(redis, maxmemory: int):
    """Cap the disposable Redis under ``volatile-lru``, then restore it."""
    old = {name: redis.config_get(name)[name] for name in ("maxmemory", "maxmemory-policy")}
    try:
        redis.config_set("maxmemory-policy", "volatile-lru")
        redis.config_set("maxmemory", maxmemory)
        yield
    finally:
        for name, value in old.items():
            redis.config_set(name, value)


@contextmanager
def _volatile_lru_pressure(redis):
    """Churn cache keys through a small cap until Redis has evicted some."""
    churn = f"atlas:test-pressure:{uuid.uuid4().hex}:"
    redis.config_resetstat()
    used = int(redis.info("memory")["used_memory"])
    try:
        with _memory_cap(redis, used + 2 * 1024 * 1024):
            for index in range(200_000):
                redis.set(f"{churn}{index}", "x" * 1024, ex=600)
                if index % 500 == 0 and int(redis.info("stats")["evicted_keys"]) > 2000:
                    break
            assert int(redis.info("stats")["evicted_keys"]) > 0
            yield
    finally:
        for key in redis.scan_iter(match=f"{churn}*", count=1000):
            redis.delete(key)


def test_live_rag_lease_survives_volatile_lru_pressure() -> None:
    store = RedisIngestionStore(_REDIS_URL)
    redis = store._redis
    record_id = f"lease-{uuid.uuid4().hex}"
    store.save(_rag_record(record_id))
    assert store.claim_execution(record_id, ExecutionClaim(owner="a", lease_seconds=600))
    with _volatile_lru_pressure(redis):
        assert redis.exists(_lease_key(record_id)) == 1
        assert not store.claim_execution(record_id, ExecutionClaim(owner="b", lease_seconds=60))
