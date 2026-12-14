from __future__ import annotations

import json
import os
import uuid

import pytest

from redis_lease import _lease_body
from rag_ingestion.models import (
    IngestionError,
    IngestionRecord,
    RagIngestionRecordResponse,
)
from rag_ingestion.store import (
    ExecutionClaim,
    RedisIngestionStore,
    _IDX_PREFIX,
    _INDEX_SET,
    _INDEX_ZSET,
    _KEY_PREFIX,
    _LEASE_PREFIX,
)


def test_redis_execution_claim_script_supports_exact_owner_recovery() -> None:
    script = RedisIngestionStore._CLAIM_EXECUTION_SCRIPT
    assert "current == ARGV[3]" in script
    assert "ARGV[1] ~= ARGV[3]" in script
    assert ExecutionClaim("fresh", 60, "old").recovery_owner == "old"


def test_redis_dispatch_scripts_normalize_legacy_records() -> None:
    prepared_default = (
        "if record.dispatch_state == nil then record.dispatch_state = 'prepared' end"
    )
    assert prepared_default in RedisIngestionStore._CLAIM_DISPATCH_SCRIPT
    assert prepared_default in RedisIngestionStore._DISPATCH_FAILED_SCRIPT
    assert "record.dispatch_owner == ARGV[4]" in RedisIngestionStore._DISPATCHED_SCRIPT
    assert "record.dispatch_owner == owner" in RedisIngestionStore._DISPATCH_FAILED_SCRIPT
    assert "record.dispatch_claimed_at <= ARGV[3]" in RedisIngestionStore._CLAIM_DISPATCH_SCRIPT


_TEST_REDIS_URL = os.getenv("ATLAS_TEST_REDIS_URL")


def _record_payload() -> dict:
    return IngestionRecord(
        id="ing-1",
        consumer="consumer",
        profile="profile",
        revision="rev-1",
        idempotency_key="key-1",
    ).to_dict()


def test_legacy_redis_empty_errors_object_normalizes_to_list() -> None:
    payload = _record_payload()
    payload["errors"] = {}
    payload["phases"] = {}

    record = IngestionRecord.from_dict(payload)
    response = RagIngestionRecordResponse(**record.to_dict())

    assert record.errors == []
    assert record.phases == []
    assert response.errors == []
    assert response.phases == []

    record.add_error(IngestionError(phase="dispatch", message="queue unavailable"))

    assert record.errors == [
        {
            "phase": "dispatch",
            "message": "queue unavailable",
            "file": None,
            "service": None,
            "http_status": None,
            "body": None,
        }
    ]
    assert record.phases == []
    assert isinstance(record.to_dict()["errors"], list)


@pytest.mark.parametrize("field", ["errors", "phases"])
def test_nonempty_list_field_mapping_remains_invalid(field: str) -> None:
    payload = _record_payload()
    payload[field] = {"unexpected": "shape"}

    with pytest.raises(ValueError, match=rf"{field} must be a list"):
        IngestionRecord.from_dict(payload)


@pytest.mark.parametrize("value", [None, {}])
def test_absent_list_shapes_normalize_to_empty_lists(value: object) -> None:
    payload = _record_payload()
    payload["errors"] = value
    payload["phases"] = value

    record = IngestionRecord.from_dict(payload)

    assert record.errors == []
    assert record.phases == []


@pytest.mark.skipif(
    not _TEST_REDIS_URL,
    reason="set ATLAS_TEST_REDIS_URL to exercise Redis Lua persistence",
)
def test_redis_lua_roundtrip_preserves_public_list_contract() -> None:
    store = RedisIngestionStore(_TEST_REDIS_URL)
    record_id = f"regression-{uuid.uuid4()}"
    record = IngestionRecord(
        id=record_id,
        consumer="rag-showcase",
        profile="redis-regression",
        revision="rev-1",
        idempotency_key=f"key-{record_id}",
        profile_snapshot={"graph_targets": [], "chunker": {}},
    )

    try:
        created, was_created = store.create_if_absent(record)
        assert was_created is True
        assert created.errors == []

        # Redis 7.2's Lua cjson turns [] into {} during save. Reads must repair
        # that persistence shape before it reaches the status API contract.
        store.save(record)
        raw = json.loads(store._redis.get(_KEY_PREFIX + record_id))
        assert raw["errors"] == {}
        assert raw["profile_snapshot"]["graph_targets"] == {}
        assert store.get(record_id).errors == []
        snapshot = store.get(record_id).profile_snapshot
        assert snapshot == {"graph_targets": [], "chunker": {}}, "dict fields stay dicts"
        score = store._redis.zscore(_INDEX_ZSET, record_id)
        assert score is not None
        page = store.list_page(cursor=str(int(score) - 1), limit=1)
        assert page.records[0].id == record_id
        assert page.records[0].errors == []

        failed = store.fail_pending_dispatch(
            record_id,
            {"phase": "dispatch", "message": "queue unavailable"},
            ("2026-07-16T00:00:00Z", None),
        )
        assert failed is not None
        assert len(failed.errors) == 1
        assert isinstance(
            json.loads(store._redis.get(_KEY_PREFIX + record_id))["errors"], list
        )
    finally:
        store._redis.delete(_KEY_PREFIX + record_id)
        store._redis.delete(_IDX_PREFIX + record.idempotency_key)
        store._redis.srem(_INDEX_SET, record_id)
        store._redis.zrem(_INDEX_ZSET, record_id)


@pytest.mark.skipif(
    not _TEST_REDIS_URL,
    reason="set ATLAS_TEST_REDIS_URL to exercise exact-owner Redis claims",
)
def test_live_redis_execution_claim_exact_owner_contract() -> None:
    store = RedisIngestionStore(_TEST_REDIS_URL)
    suffix = uuid.uuid4().hex
    record = IngestionRecord(
        id=f"claim-{suffix}",
        consumer="acme",
        profile="default",
        revision="1",
        idempotency_key=f"claim-key-{suffix}",
    )
    store.create_if_absent(record)
    lease_key = _LEASE_PREFIX + record.id
    record_key = _KEY_PREFIX + record.id
    try:
        assert store.claim_execution(record.id, ExecutionClaim("owner-a", 30)) is True
        assert store._redis.ttl(lease_key) == -1  # TTL-free (#1040)
        assert store.claim_execution(
            record.id, ExecutionClaim("owner-b", 30, "unrelated-owner")
        ) is False
        assert store.claim_execution(
            record.id, ExecutionClaim("owner-b", 30, "owner-a")
        ) is True
        assert _lease_body(store._redis.get(lease_key)) == "owner-b"
        assert store.renew_execution(record.id, "owner-a", 30) is False
        assert store.renew_execution(record.id, "owner-b", 20) is True
        assert store._redis.ttl(lease_key) == -1  # TTL-free (#1040)
        assert store.claim_execution(
            record.id, ExecutionClaim("owner-c", 30, "owner-a")
        ) is False
        assert store.release_execution(record.id, "owner-a") is False
        assert store.release_execution(record.id, "owner-b") is True

        persisted = store.get(record.id)
        assert persisted is not None
        persisted.status = "completed"
        store._redis.set(record_key, json.dumps(persisted.to_dict()), ex=30)
        assert store.claim_execution(
            record.id, ExecutionClaim("owner-terminal", 30)
        ) is False
    finally:
        store._redis.delete(record_key, lease_key)
        store._redis.delete(_IDX_PREFIX + record.idempotency_key)
        store._redis.srem(_INDEX_SET, record.id)
        store._redis.zrem(_INDEX_ZSET, record.id)


@pytest.mark.parametrize("live_redis", [False, True])
def test_worker_save_does_not_undo_a_later_dispatch_acceptance(live_redis: bool) -> None:
    """The worker reads the record while `dispatching`; the API then records
    `accepted`. The worker's later save must not restore its stale copy, on
    the claimed write path production uses or on the unfenced one."""
    from rag_ingestion.store import InMemoryIngestionStore
    from tests.conftest import disposable_redis_url

    # Built here, not in the parametrize list: the Redis URL check skips.
    store = RedisIngestionStore(disposable_redis_url()) if live_redis else InMemoryIngestionStore()
    rid = str(uuid.uuid4())
    record = IngestionRecord(
        id=rid, consumer="acme", profile="default", revision="1",
        idempotency_key=rid,
    )
    store.create_if_absent(record)
    assert store.claim_dispatch(rid, ("api", "2026-01-01T00:00:01", "2026-01-01"))
    worker_copy, legacy_copy = store.get(rid), store.get(rid)
    assert store.mark_dispatched(rid, ("job-1", "api"), "2026-01-01T00:00:02")
    assert store.claim_execution(rid, ExecutionClaim("worker", 60))

    worker_copy.status = legacy_copy.status = "running"
    for persist in (lambda: store.save_claimed(worker_copy, "worker"),
                    lambda: store.save(legacy_copy) is None):
        assert persist()
        stored = store.get(rid)
        assert stored.status == "running"
        assert stored.dispatch_state == "accepted"
        assert stored.dispatch_job_id == "job-1"


@pytest.mark.parametrize("live_redis", [False, True])
def test_stale_dispatch_owner_cannot_settle_a_reclaimed_claim(live_redis: bool) -> None:
    """A dispatcher whose claim was reclaimed must neither accept nor fail the
    job the new owner is dispatching, on the production Redis store too."""
    from rag_ingestion.store import InMemoryIngestionStore
    from tests.conftest import disposable_redis_url

    store = RedisIngestionStore(disposable_redis_url()) if live_redis else InMemoryIngestionStore()
    rid = str(uuid.uuid4())
    store.create_if_absent(IngestionRecord(
        id=rid, consumer="acme", profile="default", revision="1",
        idempotency_key=rid,
    ))
    assert store.claim_dispatch(rid, ("owner-a", "2026-01-01T00:00:01", "2026-01-01"))
    # An explicit stale_before past owner-a's claim time reclaims it.
    assert store.claim_dispatch(rid, ("owner-b", "2026-01-01T00:00:05", "2026-01-01T00:00:02"))

    store.mark_dispatched(rid, ("job-a", "owner-a"), "2026-01-01T00:00:06")
    store.fail_pending_dispatch(
        rid, {"phase": "dispatch", "message": "queue unavailable"},
        ("2026-01-01T00:00:07", "owner-a"),
    )
    stored = store.get(rid)
    assert (stored.status, stored.dispatch_state, stored.dispatch_owner) == (
        "pending", "dispatching", "owner-b"
    )


def test_redis_save_scripts_keep_dispatch_fields() -> None:
    for script in (
        RedisIngestionStore._SAVE_SCRIPT, RedisIngestionStore._SAVE_CLAIMED_SCRIPT
    ):
        assert "for _, field in ipairs(DISPATCH_FIELDS) do" in script
        assert "incoming[field] = current[field]" in script
