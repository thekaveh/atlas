"""Durable job store for RAG ingestion records (#413).

The store is the shared state that makes a job observable across the API/worker
boundary: the Celery worker updates it as the job advances, the status endpoint
reads it. Two implementations:

- ``InMemoryIngestionStore`` — process-local dict; used only when the explicit
  single-process ``BACKEND_STATE_STORE_MODE=memory`` mode is selected.
- ``RedisIngestionStore`` — JSON blobs under ``atlas:rag:ingestions:<id>`` with a
  key→id idempotency index; the durable production default. Both keys carry a
  TTL only once the job has ended, so a memory cap cannot evict a job in flight.
  ``redis`` is imported lazily so importing this module does not construct a
  connection.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from redis_lease import LEASE_LUA, _reap_state, maybe_reap
from shared_state import backend_state_store_mode, redis_url

from .models import (
    DISPATCH_ACCEPTED,
    DISPATCH_DISPATCHING,
    DISPATCH_PREPARED,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PENDING,
    IngestionRecord,
    graph_scope,
    is_graph_target,
    weaviate_class_name,
)

_DEFAULT_TTL_SECONDS = 7 * 24 * 3600
_MIN_TTL_SECONDS = 60
_MAX_TTL_SECONDS = 365 * 24 * 3600
_STALE_RECORD_GRACE_SECONDS = 3600
_KEY_PREFIX = "atlas:rag:ingestions:"
_IDX_PREFIX = "atlas:rag:idempotency:"
_INDEX_SET = "atlas:rag:ingestion-ids"
_INDEX_ZSET = "atlas:rag:ingestion-ids:v2"
_INDEX_SEQUENCE = "atlas:rag:ingestion-ids:v2:sequence"
_INDEX_MIGRATION_CURSOR = "atlas:rag:ingestion-ids:v2:migration-cursor"
_LEASE_PREFIX = "atlas:rag:execution:"
_DELIVERY_PREFIX = "atlas:rag:delivery-starts:"
_PUBLICATION_PREFIX = "atlas:rag:publication:"
_PUBLICATION_GUARD_PREFIX = "atlas:rag:publication-guard:"
_GRAPH_DOCUMENTS_PREFIX = "atlas:rag:lightrag-documents:"
_DEFAULT_LIST_LIMIT = 100
_MAX_LIST_LIMIT = 200
_MAX_CURSOR = 2**53 - 1
_CANONICAL_CURSOR_TOKEN = re.compile(r"(?:0|[1-9][0-9]*)")


def _ttl_seconds() -> int:
    """Resolve a Redis retention TTL without making module import fallible."""
    try:
        value = int(os.getenv("RAG_INGESTION_TTL_SECONDS", str(_DEFAULT_TTL_SECONDS)))
    except ValueError:
        return _DEFAULT_TTL_SECONDS
    if _MIN_TTL_SECONDS <= value <= _MAX_TTL_SECONDS:
        return value
    return _DEFAULT_TTL_SECONDS


def _validate_execution_lease_seconds(value: Any) -> int:
    name = "RAG_INGESTION_EXECUTION_LEASE_SECONDS"
    if isinstance(value, bool) or not isinstance(value, int) or not 10 <= value <= 300:
        raise ValueError(f"{name} must be an integer from 10 through 300")
    return value


def ingestion_execution_lease_seconds() -> int:
    name = "RAG_INGESTION_EXECUTION_LEASE_SECONDS"
    try:
        value = int(os.getenv(name, "30"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer from 10 through 300") from exc
    return _validate_execution_lease_seconds(value)


_DISPATCH_FIELDS = ("dispatch_state", "dispatch_job_id", "dispatch_owner", "dispatch_claimed_at")


def _carry_dispatch_fields(record: "IngestionRecord", current: "IngestionRecord") -> None:
    """Keep the stored dispatch fields: only the dispatch transitions own them,
    and a worker saving its stale copy must not undo a later acceptance."""
    for field in _DISPATCH_FIELDS:
        setattr(record, field, getattr(current, field))


def publication_target(class_name: str) -> str:
    """One physical class, including historical consumer/profile aliases."""
    scope = json.dumps(["weaviate", class_name], separators=(",", ":"))
    return hashlib.sha256(scope.encode()).hexdigest()


def publication_targets(profile) -> List[str]:
    return sorted({publication_target(
        weaviate_class_name(target["collection_prefix"], profile.name),
    ) for target in profile.vector_targets})


@dataclass(frozen=True)
class ExecutionClaim:
    owner: str
    lease_seconds: int
    recovery_owner: Optional[str] = None


@dataclass(frozen=True)
class PublicationClaim:
    """Unique run-attempt nonce, distinct from recoverable execution owners."""

    execution_owner: str
    token: str


def _publication_token(ingestion_id: str, claim: PublicationClaim) -> str:
    return json.dumps([ingestion_id, claim.execution_owner, claim.token], separators=(",", ":"))


def _strongest_guard(values) -> Optional[str]:
    """``"dirty"`` beats ``"clean"``; ``None`` when no guard value exists."""
    states = {value.rsplit(":", 1)[-1] for value in values if value}
    return "dirty" if "dirty" in states else ("clean" if states else None)


@dataclass(frozen=True)
class IngestionPage:
    records: List[IngestionRecord]
    next_cursor: Optional[str]


def _validated_page_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_LIST_LIMIT:
        raise ValueError(f"limit must be an integer from 1 through {_MAX_LIST_LIMIT}")
    return limit


def validate_page_cursor(cursor: Optional[str | int]) -> int:
    """Return a safe cursor value after enforcing its canonical wire form."""
    if cursor is None:
        return 0
    if isinstance(cursor, bool):
        raise ValueError("cursor must be a non-negative integer")
    if isinstance(cursor, int):
        value = cursor
    elif isinstance(cursor, str) and _CANONICAL_CURSOR_TOKEN.fullmatch(cursor):
        value = int(cursor)
    else:
        raise ValueError("cursor must be a canonical non-negative decimal integer")
    if not 0 <= value <= _MAX_CURSOR:
        raise ValueError(f"cursor must be an integer from 0 through {_MAX_CURSOR}")
    return value


class IngestionStore:
    """Abstract store interface."""

    def save(self, record: IngestionRecord) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def create_if_absent(
        self, record: IngestionRecord
    ) -> tuple[IngestionRecord, bool]:  # pragma: no cover - interface
        raise NotImplementedError

    def get(self, ingestion_id: str) -> Optional[IngestionRecord]:  # pragma: no cover
        raise NotImplementedError

    def list_page(
        self, cursor: Optional[str | int] = None, limit: int = _DEFAULT_LIST_LIMIT
    ) -> IngestionPage:  # pragma: no cover - interface
        raise NotImplementedError

    def list(self) -> List[IngestionRecord]:
        """Compatibility shim: the first bounded page, never all records."""
        return self.list_page().records

    def find_by_idempotency_key(self, key: str) -> Optional[IngestionRecord]:  # pragma: no cover
        raise NotImplementedError

    def request_cancel(self, ingestion_id: str, updated_at: str) -> bool:
        raise NotImplementedError

    def fail_pending_dispatch(
        self,
        ingestion_id: str,
        error: Dict[str, object],
        update: tuple[str, Optional[str]],
    ) -> Optional[IngestionRecord]:
        raise NotImplementedError

    def claim_dispatch(
        self, ingestion_id: str, claim: tuple[str, str, str]
    ) -> bool:
        raise NotImplementedError

    def mark_dispatched(
        self, ingestion_id: str, dispatch: tuple[Optional[str], str], updated_at: str
    ) -> Optional[IngestionRecord]:
        raise NotImplementedError

    def claim_execution(self, ingestion_id: str, claim: ExecutionClaim) -> bool:
        raise NotImplementedError

    def renew_execution(
        self, ingestion_id: str, owner: str, lease_seconds: int
    ) -> bool:
        raise NotImplementedError

    def save_claimed(self, record: IngestionRecord, owner: str) -> bool:
        raise NotImplementedError

    def claim_publications(
        self, ingestion_id: str, claim: PublicationClaim, targets: Optional[List[str]] = None
    ) -> bool:
        """Reserve the targets (default: every declared one) or none of them.

        Guards have no TTL, and an identical existing claim is refused too. For
        a Weaviate class, a crashed or uncertain attempt requires verified
        quiescence and operator recovery, never execution-lease takeover. A
        LightRAG guard ends with its holder's execution lease: uploads and
        deletes there can repeat safely, and the guard is held for the whole
        extraction, so a crash is likely to meet it.
        """
        raise NotImplementedError

    def publication_guarded(self, targets: List[str]) -> Optional[str]:
        """Read-only probe: the strongest guard state among the targets.

        ``"dirty"`` when any target holds an uncertain write, ``"clean"`` when
        any other guard exists, otherwise ``None``. Admission before parse and
        embed work; ``claim_publications`` stays the atomic authority.
        """
        raise NotImplementedError

    def mark_publication(
        self, ingestion_id: str, claim: PublicationClaim, publication: tuple[str, bool]
    ) -> bool:
        raise NotImplementedError

    def settle_publication(
        self, ingestion_id: str, claim: PublicationClaim, target: str
    ) -> bool:
        """Mark this attempt's dirty guard clean after a definitive rejection.

        A rejected request is no uncertain write, but the publication proof
        keeps the in-progress token, so completed-job reuse stays invalid.
        """
        raise NotImplementedError

    def release_publications(
        self, ingestion_id: str, claim: PublicationClaim, targets: List[str]
    ) -> None:
        """Remove only this attempt's guards. A dirty Weaviate guard remains."""
        raise NotImplementedError

    def graph_documents(self, target: str) -> Dict[str, Dict[str, Any]]:
        """LightRAG documents by graph target, for every profile that shares
        the target's endpoint.

        One profile's value is ``{source: {file source: {"ids": {document id:
        track id}, "stale": bool}}}``. It is written before the upload, so
        ``ids`` is empty until the document is seen in LightRAG. The key has no
        TTL: a lost entry would leave its document in the graph for good.
        """
        raise NotImplementedError

    def save_graph_documents(
        self, ingestion_id: str, claim: PublicationClaim, graph: tuple[str, Dict[str, Any]]
    ) -> bool:
        """Replace one profile's value; refused without its dirty graph guard."""
        raise NotImplementedError

    def release_execution(self, ingestion_id: str, owner: str) -> bool:
        raise NotImplementedError

    def note_delivery(self, ingestion_id: str, ttl_seconds: int) -> int:
        """Count one Celery delivery that may run the job; return the count.

        Every Python-level exit clears it, so it only grows across deliveries
        whose worker process was killed mid-run.
        """
        raise NotImplementedError

    def undo_delivery(self, ingestion_id: str) -> None:
        """Uncount a delivery that never ran (its execution lease was busy)."""
        raise NotImplementedError

    def clear_delivery(self, ingestion_id: str) -> None:
        raise NotImplementedError


class InMemoryIngestionStore(IngestionStore):
    def __init__(self) -> None:
        self._records: Dict[str, str] = {}
        self._index: Dict[str, str] = {}
        self._leases: Dict[str, tuple[str, float]] = {}
        self._publications: Dict[str, str] = {}
        self._publication_guards: Dict[str, str] = {}
        self._graph_documents: Dict[str, str] = {}
        self._record_sequence: Dict[str, int] = {}
        self._next_sequence = 0
        self._deliveries: Dict[str, int] = {}
        self._lock = threading.Lock()

    def _save_locked(self, record: IngestionRecord) -> None:
        if record.id not in self._record_sequence:
            self._next_sequence += 1
            self._record_sequence[record.id] = self._next_sequence
        self._records[record.id] = json.dumps(record.to_dict())
        if record.is_dedup_candidate:
            if self._index.get(record.idempotency_key) in (None, record.id):
                self._index[record.idempotency_key] = record.id
        elif self._index.get(record.idempotency_key) == record.id:
            del self._index[record.idempotency_key]

    def save(self, record: IngestionRecord) -> None:
        with self._lock:
            current_blob = self._records.get(record.id)
            if current_blob:
                current = IngestionRecord.from_dict(json.loads(current_blob))
                if current.is_terminal:
                    return
                if current.cancel_requested:
                    record.cancel_requested = True
                _carry_dispatch_fields(record, current)
            if not current_blob and record.publication_targets is not None:
                return  # Expired managed jobs are never recreated by a stale save.
            self._save_locked(record)

    def create_if_absent(self, record: IngestionRecord) -> tuple[IngestionRecord, bool]:
        with self._lock:
            current_id = self._index.get(record.idempotency_key)
            current_blob = self._records.get(current_id) if current_id else None
            if current_blob:
                current = IngestionRecord.from_dict(json.loads(current_blob))
                reusable = current.is_dedup_candidate
                if current.status == STATUS_COMPLETED:
                    targets = current.publication_targets
                    reusable = reusable and targets is not None and (
                        targets == record.publication_targets
                        and all(self._publications.get(target) == current.id for target in targets)
                    )
                if reusable:
                    return current, False
            if current_id:
                self._index.pop(record.idempotency_key, None)
            self._save_locked(record)
            return IngestionRecord.from_dict(json.loads(self._records[record.id])), True

    def get(self, ingestion_id: str) -> Optional[IngestionRecord]:
        with self._lock:
            blob = self._records.get(ingestion_id)
        return IngestionRecord.from_dict(json.loads(blob)) if blob else None

    def list_page(
        self, cursor: Optional[str | int] = None, limit: int = _DEFAULT_LIST_LIMIT
    ) -> IngestionPage:
        limit = _validated_page_limit(limit)
        cursor_value = validate_page_cursor(cursor)
        with self._lock:
            ordered = sorted(
                (sequence, record_id)
                for record_id, sequence in self._record_sequence.items()
                if sequence > cursor_value and record_id in self._records
            )
            selected_pairs = ordered[:limit]
            selected = [record_id for _sequence, record_id in selected_pairs]
            blobs = [self._records[record_id] for record_id in selected]
            next_cursor = (
                str(selected_pairs[-1][0]) if len(ordered) > limit else None
            )
        return IngestionPage(
            [IngestionRecord.from_dict(json.loads(blob)) for blob in blobs],
            next_cursor,
        )

    def find_by_idempotency_key(self, key: str) -> Optional[IngestionRecord]:
        with self._lock:
            ingestion_id = self._index.get(key)
        return self.get(ingestion_id) if ingestion_id else None

    def request_cancel(self, ingestion_id: str, updated_at: str = "") -> bool:
        with self._lock:
            blob = self._records.get(ingestion_id)
            if blob is None:
                return False
            record = IngestionRecord.from_dict(json.loads(blob))
            if not record.is_terminal:
                record.cancel_requested = True
                if updated_at:
                    record.updated_at = updated_at
                self._save_locked(record)
            return True

    def fail_pending_dispatch(
        self,
        ingestion_id: str,
        error: Dict[str, object],
        update: tuple[str, Optional[str]],
    ) -> Optional[IngestionRecord]:
        updated_at, owner = update
        with self._lock:
            blob = self._records.get(ingestion_id)
            if blob is None:
                return None
            record = IngestionRecord.from_dict(json.loads(blob))
            claim_matches = (
                record.dispatch_state == DISPATCH_PREPARED and owner is None
            ) or (
                record.dispatch_state == DISPATCH_DISPATCHING
                and record.dispatch_owner == owner
            )
            if record.status == STATUS_PENDING and claim_matches:
                record.status = STATUS_FAILED
                record.updated_at = updated_at
                record.errors.append(dict(error))
                self._save_locked(record)
            return record

    def claim_dispatch(
        self, ingestion_id: str, claim: tuple[str, str, str]
    ) -> bool:
        owner, updated_at, stale_before = claim
        with self._lock:
            blob = self._records.get(ingestion_id)
            if blob is None:
                return False
            record = IngestionRecord.from_dict(json.loads(blob))
            reclaimable = (
                record.dispatch_state == DISPATCH_DISPATCHING
                and (
                    record.dispatch_claimed_at is None
                    or record.dispatch_claimed_at <= stale_before
                )
            )
            if record.status != STATUS_PENDING or not (
                record.dispatch_state == DISPATCH_PREPARED or reclaimable
            ):
                return False
            record.dispatch_state = DISPATCH_DISPATCHING
            record.dispatch_owner = owner
            record.dispatch_claimed_at = updated_at
            record.updated_at = updated_at
            self._save_locked(record)
            return True

    def mark_dispatched(
        self, ingestion_id: str, dispatch: tuple[Optional[str], str], updated_at: str
    ) -> Optional[IngestionRecord]:
        job_id, owner = dispatch
        with self._lock:
            blob = self._records.get(ingestion_id)
            if blob is None:
                return None
            record = IngestionRecord.from_dict(json.loads(blob))
            if (
                record.status not in {STATUS_FAILED, STATUS_CANCELLED}
                and record.dispatch_state == DISPATCH_DISPATCHING
                and record.dispatch_owner == owner
            ):
                record.dispatch_state = DISPATCH_ACCEPTED
                record.dispatch_job_id = job_id
                record.dispatch_owner = None
                record.dispatch_claimed_at = None
                record.updated_at = updated_at
                self._save_locked(record)
            return record

    def claim_execution(self, ingestion_id: str, claim: ExecutionClaim) -> bool:
        with self._lock:
            blob = self._records.get(ingestion_id)
            if blob is None:
                return False
            record = IngestionRecord.from_dict(json.loads(blob))
            if record.is_terminal:
                return False
            now = time.monotonic()
            current = self._leases.get(ingestion_id)
            if current is not None and current[1] > now:
                current_owner = current[0]
                if (
                    claim.recovery_owner != current_owner
                    or claim.owner == current_owner
                ):
                    return False
            self._leases[ingestion_id] = (
                claim.owner,
                now + claim.lease_seconds,
            )
            return True

    def renew_execution(
        self, ingestion_id: str, owner: str, lease_seconds: int
    ) -> bool:
        with self._lock:
            current = self._leases.get(ingestion_id)
            now = time.monotonic()
            if current is None or current[0] != owner or current[1] <= now:
                return False
            self._leases[ingestion_id] = (owner, now + lease_seconds)
            return True

    def save_claimed(self, record: IngestionRecord, owner: str) -> bool:
        with self._lock:
            current_lease = self._leases.get(record.id)
            now = time.monotonic()
            if (
                current_lease is None
                or current_lease[0] != owner
                or current_lease[1] <= now
            ):
                return False
            current_blob = self._records.get(record.id)
            if not current_blob:
                return False
            if current_blob:
                current = IngestionRecord.from_dict(json.loads(current_blob))
                if current.is_terminal:
                    return False
                if current.cancel_requested:
                    record.cancel_requested = True
                _carry_dispatch_fields(record, current)
            self._save_locked(record)
            return True

    def _publication_record_locked(self, ingestion_id: str, owner: str):
        lease = self._leases.get(ingestion_id)
        blob = self._records.get(ingestion_id)
        if not blob or not lease or lease[0] != owner or lease[1] <= time.monotonic():
            return None
        record = IngestionRecord.from_dict(json.loads(blob))
        return None if record.is_terminal or record.publication_targets is None else record

    def _held_guard_locked(self, target: str) -> Optional[str]:
        guard = self._publication_guards.get(target)
        if guard and is_graph_target(target):
            holder, owner, _attempt = json.loads(guard.rsplit(":", 1)[0])
            lease = self._leases.get(holder)
            if not lease or lease[0] != owner or lease[1] <= time.monotonic():
                return None
        return guard

    def claim_publications(
        self, ingestion_id: str, claim: PublicationClaim, targets: Optional[List[str]] = None
    ) -> bool:
        with self._lock:
            record = self._publication_record_locked(ingestion_id, claim.execution_owner)
            if record is None:
                return False
            targets = record.publication_targets if targets is None else targets
            if any(self._held_guard_locked(target) for target in targets):
                return False
            token = _publication_token(ingestion_id, claim)
            self._publication_guards.update((target, token + ":clean") for target in targets)
            return True

    def publication_guarded(self, targets: List[str]) -> Optional[str]:
        with self._lock:
            return _strongest_guard([self._held_guard_locked(target) for target in targets])

    def mark_publication(
        self, ingestion_id: str, claim: PublicationClaim, publication: tuple[str, bool]
    ) -> bool:
        target, published = publication
        token = _publication_token(ingestion_id, claim)
        expected = token + (":dirty" if published else ":clean")
        with self._lock:
            record = self._publication_record_locked(ingestion_id, claim.execution_owner)
            if record is None or target not in record.publication_targets:
                return False
            if self._publication_guards.get(target) != expected:
                return False
            if published and self._publications.get(target) != token:
                return False
            self._publications[target] = ingestion_id if published else token
            self._publication_guards[target] = token + (":clean" if published else ":dirty")
            return True

    def settle_publication(
        self, ingestion_id: str, claim: PublicationClaim, target: str
    ) -> bool:
        token = _publication_token(ingestion_id, claim)
        with self._lock:
            record = self._publication_record_locked(ingestion_id, claim.execution_owner)
            if record is None or target not in record.publication_targets:
                return False
            if self._publication_guards.get(target) != token + ":dirty":
                return False
            self._publication_guards[target] = token + ":clean"
            return True

    def release_publications(
        self, ingestion_id: str, claim: PublicationClaim, targets: List[str]
    ) -> None:
        token = _publication_token(ingestion_id, claim)
        with self._lock:
            for target in targets:
                own = {token + ":clean"} | ({token + ":dirty"} if is_graph_target(target) else set())
                if self._publication_guards.get(target) in own:
                    del self._publication_guards[target]

    def graph_documents(self, target: str) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {
                name: json.loads(blob) for name, blob in self._graph_documents.items()
                if graph_scope(name) == graph_scope(target)
            }

    def save_graph_documents(
        self, ingestion_id: str, claim: PublicationClaim, graph: tuple[str, Dict[str, Any]]
    ) -> bool:
        target, documents = graph
        token = _publication_token(ingestion_id, claim)
        with self._lock:
            record = self._publication_record_locked(ingestion_id, claim.execution_owner)
            if record is None or self._publication_guards.get(target) != token + ":dirty":
                return False
            self._graph_documents[target] = json.dumps(documents)
            return True

    def release_execution(self, ingestion_id: str, owner: str) -> bool:
        with self._lock:
            current = self._leases.get(ingestion_id)
            if current is None or current[0] != owner:
                return False
            del self._leases[ingestion_id]
            return True

    def note_delivery(self, ingestion_id: str, ttl_seconds: int) -> int:
        with self._lock:
            self._deliveries[ingestion_id] = self._deliveries.get(ingestion_id, 0) + 1
            return self._deliveries[ingestion_id]

    def undo_delivery(self, ingestion_id: str) -> None:
        with self._lock:
            if self._deliveries.get(ingestion_id, 0) > 0:
                self._deliveries[ingestion_id] -= 1

    def clear_delivery(self, ingestion_id: str) -> None:
        with self._lock:
            self._deliveries.pop(ingestion_id, None)


# KEYS: v2 index, legacy index. ARGV: index cursor, page size, stale-before
# timestamp, grace seconds, then the record, pointer and lease key prefixes.
_REAP_RECORDS_SCRIPT = LEASE_LUA + """
local page = redis.call('ZRANGEBYSCORE', KEYS[1], ARGV[1], '+inf',
    'WITHSCORES', 'LIMIT', 0, ARGV[2])
local reaped = 0
for i = 1, #page, 2 do
    local id = page[i]
    local key = ARGV[5] .. id
    local ttl = redis.call('TTL', key)
    if ttl == -2 then
        redis.call('SREM', KEYS[2], id)
        redis.call('ZREM', KEYS[1], id)
    elseif ttl == -1 and not lease_get(ARGV[7] .. id) then
        -- An unreadable record counts as stale: an error here would repeat on
        -- this page for ever and stop the cleanup of every later record.
        local ok, record = pcall(cjson.decode, redis.call('GET', key))
        if not ok or type(record) ~= 'table' then record = {} end
        local updated = record.updated_at
        if type(updated) ~= 'string' or updated < ARGV[3] then
            redis.call('EXPIRE', key, ARGV[4])
            local pointer = ARGV[6] .. tostring(record.idempotency_key)
            if redis.call('GET', pointer) == id then
                redis.call('EXPIRE', pointer, ARGV[4])
            end
            reaped = reaped + 1
        end
    end
end
local cursor = '0'
if #page == 2 * tonumber(ARGV[2]) then cursor = '(' .. page[#page] end
return {cursor, reaped}
"""


def reap_stale_records(client: Any, count: int = 20) -> int:
    """Expire the records of jobs that will never end (#2287).

    An unfinished record has no TTL. If its worker died for good, or its queue
    message was lost, nothing else would ever remove it. One call reads one
    index page, oldest first, and the next call continues from there. A record
    with no update for the retention period and no live execution lease gets a
    one-hour TTL, and so does its pointer. Any later save makes both permanent
    again. Index members whose record is gone are dropped, so the index stays
    as short as the set of live records.
    """
    state = _reap_state.setdefault(_KEY_PREFIX, {"cursor": 0, "next_at": 0.0})
    stale_before = datetime.now(timezone.utc) - timedelta(seconds=_ttl_seconds())
    cursor, reaped = client.eval(
        _REAP_RECORDS_SCRIPT,
        2,
        _INDEX_ZSET,
        _INDEX_SET,
        state["cursor"],
        count,
        stale_before.isoformat(),
        _STALE_RECORD_GRACE_SECONDS,
        _KEY_PREFIX,
        _IDX_PREFIX,
        _LEASE_PREFIX,
    )
    state["cursor"] = cursor
    return int(reaped)


class RedisIngestionStore(IngestionStore):
    # One call can block this long (socket_timeout below); the heartbeat stops
    # retrying a renewal early enough that its last call ends before expiry.
    call_timeout_seconds = 3.0

    def __init__(self, url: str) -> None:
        import redis  # lazy — keeps main.py import closure redis-free

        self._redis = redis.Redis.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=3,
            socket_timeout=3,
        )
        self._ttl_seconds = _ttl_seconds()

    # volatile-lru evicts only keys with a TTL, so a job record, and the
    # idempotency pointer that names it, get one only when the job ends (#2287).
    # reap_stale_records() bounds the records of jobs that never end.
    _PUT_RECORD_SCRIPT = """
local function put_record(key, blob, record, seconds)
    if record.status == 'completed' or record.status == 'failed'
       or record.status == 'cancelled' then
        redis.call('SET', key, blob, 'EX', seconds)
    else
        redis.call('SET', key, blob)
    end
end
"""

    _SCORE_RESERVATION_SCRIPT = _PUT_RECORD_SCRIPT + """
local DISPATCH_FIELDS = {"dispatch_state", "dispatch_job_id", "dispatch_owner", "dispatch_claimed_at"}

local function is_dedup_candidate(record)
    if record.counts and record.counts.dedup_invalidated == 1 then return false end
    return record.status == 'completed'
        or ((record.status == 'pending' or record.status == 'running')
            and record.cancel_requested ~= true)
end

local function reserve_score(legacy_key, index_key, sequence_key, member)
    local legacy_type = redis.call('TYPE', legacy_key).ok
    local index_type = redis.call('TYPE', index_key).ok
    local sequence_type = redis.call('TYPE', sequence_key).ok
    if legacy_type ~= 'none' and legacy_type ~= 'set' then
        return nil, 'legacy ingestion index must be a set'
    end
    if index_type ~= 'none' and index_type ~= 'zset' then
        return nil, 'v2 ingestion index must be a sorted set'
    end
    if sequence_type ~= 'none' and sequence_type ~= 'string' then
        return nil, 'ingestion index sequence must be a string'
    end
    local sequence_value = redis.call('GET', sequence_key)
    local sequence_number = tonumber(sequence_value)
    if sequence_value and (not sequence_number or sequence_number < 0
       or sequence_number ~= math.floor(sequence_number)
       or sequence_number > 9007199254740991) then
        return nil, 'ingestion index sequence must be an integer'
    end
    if redis.call('ZSCORE', index_key, member) then return false, nil end
    local sequence = tonumber(sequence_value or '0')
    local highest = redis.call('ZREVRANGE', index_key, 0, 0, 'WITHSCORES')
    if #highest > 0 and sequence < tonumber(highest[2]) then
        sequence = math.floor(tonumber(highest[2]))
    end
    if sequence >= 9007199254740991 then
        return nil, 'ingestion index sequence exhausted'
    end
    local score = sequence + 1
    redis.call('SET', sequence_key, string.format('%.0f', score))
    return score, nil
end
"""

    _CREATE_SCRIPT = _SCORE_RESERVATION_SCRIPT + """
local incoming = cjson.decode(ARGV[2])
local current_id = redis.call('GET', KEYS[1])
if current_id then
    local current_blob = redis.call('GET', ARGV[1] .. current_id)
    if current_blob then
        local current = cjson.decode(current_blob)
        local reusable = is_dedup_candidate(current)
        if current.status == 'completed' then
            local targets = current.publication_targets
            local requested = incoming.publication_targets
            reusable = reusable and targets ~= nil and targets ~= cjson.null
                and requested ~= nil and requested ~= cjson.null
            if reusable then
                reusable = #targets == #requested
                for i, target in ipairs(targets) do
                    if requested[i] ~= target
                       or redis.call('GET', ARGV[5] .. target) ~= current.id then
                        reusable = false
                    end
                end
            end
        end
        if reusable then return {0, current_blob} end
    end
end
local score, score_error = reserve_score(KEYS[3], KEYS[4], KEYS[5], ARGV[4])
if score_error then return redis.error_reply(score_error) end
if current_id then redis.call('DEL', KEYS[1]) end
put_record(KEYS[2], ARGV[2], incoming, ARGV[3])
redis.call('SADD', KEYS[3], ARGV[4])
if score then redis.call('ZADD', KEYS[4], 'NX', score, ARGV[4]) end
put_record(KEYS[1], ARGV[4], incoming, ARGV[3])
return {1, ARGV[2]}
"""

    _SAVE_SCRIPT = _SCORE_RESERVATION_SCRIPT + """
local incoming = cjson.decode(ARGV[1])
local current_blob = redis.call('GET', KEYS[1])
if not current_blob and incoming.publication_targets ~= nil
   and incoming.publication_targets ~= cjson.null then return false end
if current_blob then
    local current = cjson.decode(current_blob)
    if current.status == 'completed' or current.status == 'failed'
       or current.status == 'cancelled' then
        return current_blob
    end
    if current.cancel_requested == true then
        incoming.cancel_requested = true
    end
    -- Dispatch fields belong to the dispatch scripts; a worker's stale copy
    -- must not undo an acceptance recorded after it read the record.
    for _, field in ipairs(DISPATCH_FIELDS) do
        incoming[field] = current[field]
    end
end
local blob = cjson.encode(incoming)
local score, score_error = reserve_score(KEYS[3], KEYS[4], KEYS[5], incoming.id)
if score_error then return redis.error_reply(score_error) end
put_record(KEYS[1], blob, incoming, ARGV[2])
redis.call('SADD', KEYS[3], incoming.id)
if score then redis.call('ZADD', KEYS[4], 'NX', score, incoming.id) end
if is_dedup_candidate(incoming) then
    local index_owner = redis.call('GET', KEYS[2])
    if not index_owner or index_owner == incoming.id then
        put_record(KEYS[2], incoming.id, incoming, ARGV[2])
    end
elseif redis.call('GET', KEYS[2]) == incoming.id then
    redis.call('DEL', KEYS[2])
end
return blob
"""

    _CANCEL_SCRIPT = _PUT_RECORD_SCRIPT + """
local blob = redis.call('GET', KEYS[1])
if not blob then return false end
local record = cjson.decode(blob)
if record.status ~= 'completed' and record.status ~= 'failed'
   and record.status ~= 'cancelled' then
    record.cancel_requested = true
    record.updated_at = ARGV[1]
    blob = cjson.encode(record)
    put_record(KEYS[1], blob, record, ARGV[2])
end
return blob
"""

    # The Lua state literals in the dispatch scripts mirror models.DISPATCH_*/STATUS_*.
    _DISPATCH_FAILED_SCRIPT = _PUT_RECORD_SCRIPT + """
local blob = redis.call('GET', KEYS[1])
if not blob then return false end
local record = cjson.decode(blob)
if record.dispatch_state == nil then record.dispatch_state = 'prepared' end
local owner = ARGV[4]
local claim_matches = (record.dispatch_state == 'prepared' and owner == '')
    or (record.dispatch_state == 'dispatching' and record.dispatch_owner == owner)
if record.status == 'pending' and claim_matches then
    record.status = 'failed'
    record.updated_at = ARGV[2]
    table.insert(record.errors, cjson.decode(ARGV[1]))
    blob = cjson.encode(record)
    put_record(KEYS[1], blob, record, ARGV[3])
    if redis.call('GET', KEYS[2]) == record.id then
        redis.call('DEL', KEYS[2])
    end
end
return blob
"""

    _CLAIM_DISPATCH_SCRIPT = _PUT_RECORD_SCRIPT + """
local blob = redis.call('GET', KEYS[1])
if not blob then return 0 end
local record = cjson.decode(blob)
if record.dispatch_state == nil then record.dispatch_state = 'prepared' end
local reclaimable = record.dispatch_state == 'dispatching'
    and (record.dispatch_claimed_at == nil or record.dispatch_claimed_at <= ARGV[3])
if record.status ~= 'pending'
   or (record.dispatch_state ~= 'prepared' and not reclaimable) then
    return 0
end
record.dispatch_state = 'dispatching'
record.dispatch_owner = ARGV[1]
record.updated_at = ARGV[2]
record.dispatch_claimed_at = ARGV[2]
put_record(KEYS[1], cjson.encode(record), record, ARGV[4])
-- A resubmit revives a job the reaper had already marked: its pointer must
-- outlive the reaper's grace too, or a second job could start beside it.
local pointer = ARGV[5] .. record.idempotency_key
if redis.call('GET', pointer) == record.id then redis.call('PERSIST', pointer) end
return 1
"""

    _DISPATCHED_SCRIPT = _PUT_RECORD_SCRIPT + """
local blob = redis.call('GET', KEYS[1])
if not blob then return false end
local record = cjson.decode(blob)
if record.status ~= 'failed' and record.status ~= 'cancelled'
   and record.dispatch_state == 'dispatching'
   and record.dispatch_owner == ARGV[4] then
    record.dispatch_state = 'accepted'
    if ARGV[1] ~= '' then
        record.dispatch_job_id = ARGV[1]
    else
        record.dispatch_job_id = cjson.null
    end
    record.dispatch_owner = cjson.null
    record.dispatch_claimed_at = cjson.null
    record.updated_at = ARGV[2]
    blob = cjson.encode(record)
    put_record(KEYS[1], blob, record, ARGV[3])
end
return blob
"""

    _CLAIM_EXECUTION_SCRIPT = LEASE_LUA + """
local blob = redis.call('GET', KEYS[1])
if not blob then return 0 end
local record = cjson.decode(blob)
if record.status == 'completed' or record.status == 'failed'
   or record.status == 'cancelled' then
    return 0
end
local current = lease_get(KEYS[2])
if not current then
    lease_put(KEYS[2], ARGV[1], tonumber(ARGV[2]))
    return 1
end
if ARGV[3] ~= '' and current == ARGV[3] and ARGV[1] ~= ARGV[3] then
    lease_put(KEYS[2], ARGV[1], tonumber(ARGV[2]))
    return 1
end
return 0
"""

    _RENEW_EXECUTION_SCRIPT = LEASE_LUA + """
if lease_get(KEYS[1]) ~= ARGV[1] then return 0 end
lease_put(KEYS[1], ARGV[1], tonumber(ARGV[2]))
return 1
"""

    _SAVE_CLAIMED_SCRIPT = LEASE_LUA + _SCORE_RESERVATION_SCRIPT + """
if lease_get(KEYS[4]) ~= ARGV[3] then return 0 end
local incoming = cjson.decode(ARGV[1])
local current_blob = redis.call('GET', KEYS[1])
if not current_blob then return 0 end
local current = cjson.decode(current_blob)
if current.status == 'completed' or current.status == 'failed'
   or current.status == 'cancelled' then
    return 0
end
if current.cancel_requested == true then
    incoming.cancel_requested = true
end
for _, field in ipairs(DISPATCH_FIELDS) do
    incoming[field] = current[field]
end
local blob = cjson.encode(incoming)
local score, score_error = reserve_score(KEYS[3], KEYS[5], KEYS[6], incoming.id)
if score_error then return redis.error_reply(score_error) end
put_record(KEYS[1], blob, incoming, ARGV[2])
redis.call('SADD', KEYS[3], incoming.id)
if score then redis.call('ZADD', KEYS[5], 'NX', score, incoming.id) end
if is_dedup_candidate(incoming) then
    local index_owner = redis.call('GET', KEYS[2])
    if not index_owner or index_owner == incoming.id then
        put_record(KEYS[2], incoming.id, incoming, ARGV[2])
    end
elseif redis.call('GET', KEYS[2]) == incoming.id then
    redis.call('DEL', KEYS[2])
end
return 1
"""

    _MIGRATE_LEGACY_INDEX_SCRIPT = """
local legacy_type = redis.call('TYPE', KEYS[1]).ok
local index_type = redis.call('TYPE', KEYS[2]).ok
local sequence_type = redis.call('TYPE', KEYS[3]).ok
local cursor_type = redis.call('TYPE', KEYS[4]).ok
if legacy_type ~= 'none' and legacy_type ~= 'set' then
    return redis.error_reply('legacy ingestion index must be a set')
end
if index_type ~= 'none' and index_type ~= 'zset' then
    return redis.error_reply('v2 ingestion index must be a sorted set')
end
if sequence_type ~= 'none' and sequence_type ~= 'string' then
    return redis.error_reply('ingestion index sequence must be a string')
end
if cursor_type ~= 'none' and cursor_type ~= 'string' then
    return redis.error_reply('ingestion migration cursor must be a string')
end
local sequence_value = redis.call('GET', KEYS[3])
local sequence_number = tonumber(sequence_value)
if sequence_value and (not sequence_number or sequence_number < 0
   or sequence_number ~= math.floor(sequence_number)
   or sequence_number > 9007199254740991) then
    return redis.error_reply('ingestion index sequence must be an integer')
end
local scan = redis.call(
    'SSCAN', KEYS[1], redis.call('GET', KEYS[4]) or '0', 'COUNT', ARGV[1])
local next_cursor = scan[1]
local missing = {}
for _, member in ipairs(scan[2]) do
    if not redis.call('ZSCORE', KEYS[2], member) then
        table.insert(missing, member)
    end
end
local actual = #missing
local highest = redis.call('ZREVRANGE', KEYS[2], 0, 0, 'WITHSCORES')
local sequence = tonumber(sequence_value or '0')
if #highest > 0 and sequence < tonumber(highest[2]) then
    sequence = math.floor(tonumber(highest[2]))
end
if sequence + actual > 9007199254740991 then
    return redis.error_reply('ingestion index sequence exhausted')
end
if actual > 0 then
    redis.call('SET', KEYS[3], string.format('%.0f', sequence + actual))
    for index, member in ipairs(missing) do
        redis.call('ZADD', KEYS[2], 'NX', sequence + index, member)
    end
end
if next_cursor == '0' then
    redis.call('DEL', KEYS[4])
else
    redis.call('SET', KEYS[4], next_cursor)
end
return {actual, next_cursor, #scan[2]}
"""

    _REMOVE_STALE_INDEX_SCRIPT = """
local legacy_type = redis.call('TYPE', KEYS[1]).ok
local index_type = redis.call('TYPE', KEYS[2]).ok
if legacy_type ~= 'none' and legacy_type ~= 'set' then
    return redis.error_reply('legacy ingestion index must be a set')
end
if index_type ~= 'none' and index_type ~= 'zset' then
    return redis.error_reply('v2 ingestion index must be a sorted set')
end
for i = 2, #ARGV do
    if redis.call('EXISTS', ARGV[1] .. ARGV[i]) == 0 then
        redis.call('SREM', KEYS[1], ARGV[i])
        redis.call('ZREM', KEYS[2], ARGV[i])
    end
end
return 1
"""

    _PUBLICATION_RECORD_SCRIPT = LEASE_LUA + """
if lease_get(KEYS[2]) ~= ARGV[1] then return 0 end
local blob = redis.call('GET', KEYS[1])
if not blob then return 0 end
local record = cjson.decode(blob)
if record.status == 'completed' or record.status == 'failed'
   or record.status == 'cancelled' then return 0 end
if not record.publication_targets or record.publication_targets == cjson.null then
    return 0
end
"""

    # A LightRAG guard counts only while its holder still has the execution lease.
    _HELD_GUARD_SCRIPT = """
local function held_guard(target, guard_prefix, lease_prefix)
    local guard = redis.call('GET', guard_prefix .. target)
    if not guard or string.sub(target, 1, 9) ~= 'lightrag:' then return guard end
    local holder = cjson.decode(string.match(guard, '^(.*):%a+$'))
    if lease_get(lease_prefix .. holder[1]) == holder[2] then return guard end
    return false
end
"""

    _GUARD_STATE_SCRIPT = LEASE_LUA + _HELD_GUARD_SCRIPT + """
local guards = {}
for i = 3, #ARGV do
    guards[#guards + 1] = held_guard(ARGV[i], ARGV[1], ARGV[2]) or ''
end
return guards
"""

    _CLAIM_PUBLICATIONS_SCRIPT = _PUBLICATION_RECORD_SCRIPT + _HELD_GUARD_SCRIPT + """
local targets = record.publication_targets
if #ARGV > 4 then targets = {unpack(ARGV, 5)} end
-- Normal admission refusal writes nothing: read all targets before any SET.
-- Lua runtime errors do not roll back earlier writes. Retain clean orphans;
-- no caller may mutate a class unless this entire script returned success.
for _, target in ipairs(targets) do
    if held_guard(target, ARGV[3], ARGV[4]) then return 0 end
end
for _, target in ipairs(targets) do
    redis.call('SET', ARGV[3] .. target, ARGV[2] .. ':clean')
end
return 1
"""

    _DECLARED_PUBLICATION_SCRIPT = _PUBLICATION_RECORD_SCRIPT + """
local declared = false
for _, target in ipairs(record.publication_targets) do
    if target == ARGV[3] then declared = true end
end
if not declared then return 0 end
"""

    # The proof key gets its TTL when the write ends. With a TTL during the
    # write, volatile-lru could evict it, and the job could not finish (#2442).
    _PUBLICATION_SCRIPT = _DECLARED_PUBLICATION_SCRIPT + """
local token = ARGV[2]
if ARGV[4] == '0' then
    if redis.call('GET', KEYS[4]) ~= token .. ':clean' then return 0 end
    redis.call('SET', KEYS[4], token .. ':dirty')
    redis.call('SET', KEYS[3], token)
else
    if redis.call('GET', KEYS[4]) ~= token .. ':dirty'
       or redis.call('GET', KEYS[3]) ~= token then return 0 end
    redis.call('SET', KEYS[3], record.id, 'EX', ARGV[5])
    redis.call('SET', KEYS[4], token .. ':clean')
end
return 1
"""

    # The proof key keeps the in-progress token: a rejection never restores
    # completed-job reuse, it only ends the uncertain-write block.
    _SETTLE_PUBLICATION_SCRIPT = _DECLARED_PUBLICATION_SCRIPT + """
if redis.call('GET', KEYS[3]) ~= ARGV[2] .. ':dirty' then return 0 end
redis.call('SET', KEYS[3], ARGV[2] .. ':clean')
redis.call('EXPIRE', KEYS[4], ARGV[4])
return 1
"""

    _RELEASE_PUBLICATIONS_SCRIPT = """
for i, key in ipairs(KEYS) do
    local guard = redis.call('GET', key)
    if guard == ARGV[1] .. ':clean' or (guard == ARGV[1] .. ':dirty' and ARGV[i + 1] == '1') then
        redis.call('DEL', key)
    end
end
return 1
"""

    _SAVE_GRAPH_DOCUMENTS_SCRIPT = _DECLARED_PUBLICATION_SCRIPT + """
if redis.call('GET', KEYS[3]) ~= ARGV[2] .. ':dirty' then return 0 end
redis.call('HSET', KEYS[4], ARGV[3], ARGV[4])
return 1
"""

    _RELEASE_EXECUTION_SCRIPT = LEASE_LUA + """
if lease_get(KEYS[1]) ~= ARGV[1] then return 0 end
redis.call('DEL', KEYS[1])
return 1
"""

    def save(self, record: IngestionRecord) -> None:
        blob = json.dumps(record.to_dict())
        self._redis.eval(
            self._SAVE_SCRIPT,
            5,
            _KEY_PREFIX + record.id,
            _IDX_PREFIX + record.idempotency_key,
            _INDEX_SET,
            _INDEX_ZSET,
            _INDEX_SEQUENCE,
            blob,
            self._ttl_seconds,
        )

    def create_if_absent(self, record: IngestionRecord) -> tuple[IngestionRecord, bool]:
        # Before the write, so a Redis that is full of abandoned records frees them.
        maybe_reap(self._redis, _KEY_PREFIX, lambda client, _prefix: reap_stale_records(client))
        blob = json.dumps(record.to_dict())
        created, persisted = self._redis.eval(
            self._CREATE_SCRIPT,
            5,
            _IDX_PREFIX + record.idempotency_key,
            _KEY_PREFIX + record.id,
            _INDEX_SET,
            _INDEX_ZSET,
            _INDEX_SEQUENCE,
            _KEY_PREFIX,
            blob,
            self._ttl_seconds,
            record.id,
            _PUBLICATION_PREFIX,
        )
        return IngestionRecord.from_dict(json.loads(persisted)), bool(created)

    def get(self, ingestion_id: str) -> Optional[IngestionRecord]:
        blob = self._redis.get(_KEY_PREFIX + ingestion_id)
        return IngestionRecord.from_dict(json.loads(blob)) if blob else None

    def _legacy_only_members(self) -> Optional[int]:
        """Members in the legacy set but not the v2 index (server-side,
        no round trip per member), or None when the server cannot say
        (ZINTERCARD needs Redis 7)."""
        try:
            # One MULTI/EXEC: a writer adding to both keys between two
            # separate calls made a lone set-only member read as 0.
            pipe = self._redis.pipeline(transaction=True)
            pipe.scard(_INDEX_SET)
            pipe.zintercard(2, [_INDEX_SET, _INDEX_ZSET])
            total, both = pipe.execute()
            return int(total) - int(both)
        except Exception:  # noqa: BLE001 - fall back to the bounded scan
            return None

    def _migrate_legacy_index(self, limit: int) -> tuple[int, str]:
        """Non-destructively scan legacy members and add missing v2 scores.

        Redis treats SSCAN ``COUNT`` as a work hint, not a strict result cap;
        the API record page and MGET remain hard-capped by ``limit``.
        """
        if self._legacy_only_members() == 0:
            # Writers still SADD the legacy set (rolling-upgrade
            # compatibility), so an SSCAN pass never "finished": every list
            # traversal re-scanned it and padded the listing with empty pages
            # (#1452). Nothing set-only is left to migrate: skip the scan.
            self._redis.delete(_INDEX_MIGRATION_CURSOR)
            return 0, "0"
        migrated, scan_cursor, _scanned = self._redis.eval(
            self._MIGRATE_LEGACY_INDEX_SCRIPT,
            4,
            _INDEX_SET,
            _INDEX_ZSET,
            _INDEX_SEQUENCE,
            _INDEX_MIGRATION_CURSOR,
            limit,
        )
        return int(migrated), str(scan_cursor)

    def list_page(
        self, cursor: Optional[str | int] = None, limit: int = _DEFAULT_LIST_LIMIT
    ) -> IngestionPage:
        limit = _validated_page_limit(limit)
        cursor_value = validate_page_cursor(cursor)
        _migrated, migration_cursor = self._migrate_legacy_index(limit)
        minimum = f"({cursor_value}" if cursor_value else "-inf"
        probed_with_scores = list(
            self._redis.zrangebyscore(
                _INDEX_ZSET,
                minimum,
                "+inf",
                start=0,
                num=limit + 1,
                withscores=True,
            )
        )
        selected_with_scores = probed_with_scores[:limit]
        selected = [member for member, _score in selected_with_scores]
        if not selected:
            # A full migration batch can consist entirely of legacy-set
            # duplicates that already sit at or before this cursor. Keep the
            # same exclusive cursor so another bounded call can migrate the
            # remaining set-only members instead of ending traversal early.
            continuation = str(cursor_value) if migration_cursor != "0" else None
            return IngestionPage([], continuation)
        blobs = self._redis.mget([_KEY_PREFIX + ingestion_id for ingestion_id in selected])
        records: List[IngestionRecord] = []
        stale: List[str] = []
        for ingestion_id, blob in zip(selected, blobs):
            if blob:
                records.append(IngestionRecord.from_dict(json.loads(blob)))
            else:
                stale.append(ingestion_id)
        if stale:
            self._redis.eval(
                self._REMOVE_STALE_INDEX_SCRIPT,
                2,
                _INDEX_SET,
                _INDEX_ZSET,
                _KEY_PREFIX,
                *stale,
            )
        has_more = len(probed_with_scores) > limit or migration_cursor != "0"
        next_cursor = (
            str(int(selected_with_scores[-1][1])) if has_more else None
        )
        return IngestionPage(records, next_cursor)

    def find_by_idempotency_key(self, key: str) -> Optional[IngestionRecord]:
        ingestion_id = self._redis.get(_IDX_PREFIX + key)
        return self.get(ingestion_id) if ingestion_id else None

    def request_cancel(self, ingestion_id: str, updated_at: str = "") -> bool:
        result = self._redis.eval(
            self._CANCEL_SCRIPT,
            1,
            _KEY_PREFIX + ingestion_id,
            updated_at,
            self._ttl_seconds,
        )
        return bool(result)

    def fail_pending_dispatch(
        self,
        ingestion_id: str,
        error: Dict[str, object],
        update: tuple[str, Optional[str]],
    ) -> Optional[IngestionRecord]:
        updated_at, owner = update
        record = self.get(ingestion_id)
        if record is None:
            return None
        result = self._redis.eval(
            self._DISPATCH_FAILED_SCRIPT,
            2,
            _KEY_PREFIX + ingestion_id,
            _IDX_PREFIX + record.idempotency_key,
            json.dumps(error),
            updated_at,
            self._ttl_seconds,
            owner or "",
        )
        return IngestionRecord.from_dict(json.loads(result)) if result else None

    def claim_dispatch(
        self, ingestion_id: str, claim: tuple[str, str, str]
    ) -> bool:
        owner, updated_at, stale_before = claim
        return bool(
            self._redis.eval(
                self._CLAIM_DISPATCH_SCRIPT,
                1,
                _KEY_PREFIX + ingestion_id,
                owner,
                updated_at,
                stale_before,
                self._ttl_seconds,
                _IDX_PREFIX,
            )
        )

    def mark_dispatched(
        self, ingestion_id: str, dispatch: tuple[Optional[str], str], updated_at: str
    ) -> Optional[IngestionRecord]:
        job_id, owner = dispatch
        result = self._redis.eval(
            self._DISPATCHED_SCRIPT,
            1,
            _KEY_PREFIX + ingestion_id,
            job_id or "",
            updated_at,
            self._ttl_seconds,
            owner,
        )
        return IngestionRecord.from_dict(json.loads(result)) if result else None

    def claim_execution(self, ingestion_id: str, claim: ExecutionClaim) -> bool:
        maybe_reap(self._redis, _LEASE_PREFIX)
        return bool(
            self._redis.eval(
                self._CLAIM_EXECUTION_SCRIPT,
                2,
                _KEY_PREFIX + ingestion_id,
                _LEASE_PREFIX + ingestion_id,
                claim.owner,
                claim.lease_seconds,
                claim.recovery_owner or "",
            )
        )

    def renew_execution(
        self, ingestion_id: str, owner: str, lease_seconds: int
    ) -> bool:
        return bool(
            self._redis.eval(
                self._RENEW_EXECUTION_SCRIPT,
                1,
                _LEASE_PREFIX + ingestion_id,
                owner,
                lease_seconds,
            )
        )

    def save_claimed(self, record: IngestionRecord, owner: str) -> bool:
        return bool(
            self._redis.eval(
                self._SAVE_CLAIMED_SCRIPT,
                6,
                _KEY_PREFIX + record.id,
                _IDX_PREFIX + record.idempotency_key,
                _INDEX_SET,
                _LEASE_PREFIX + record.id,
                _INDEX_ZSET,
                _INDEX_SEQUENCE,
                json.dumps(record.to_dict()),
                self._ttl_seconds,
                owner,
            )
        )

    def claim_publications(
        self, ingestion_id: str, claim: PublicationClaim, targets: Optional[List[str]] = None
    ) -> bool:
        if targets is not None and not targets:
            return True
        return bool(self._redis.eval(
            self._CLAIM_PUBLICATIONS_SCRIPT, 2,
            _KEY_PREFIX + ingestion_id, _LEASE_PREFIX + ingestion_id,
            claim.execution_owner, _publication_token(ingestion_id, claim),
            _PUBLICATION_GUARD_PREFIX, _LEASE_PREFIX, *(targets or ()),
        ))

    def publication_guarded(self, targets: List[str]) -> Optional[str]:
        return _strongest_guard(self._redis.eval(
            self._GUARD_STATE_SCRIPT, 0,
            _PUBLICATION_GUARD_PREFIX, _LEASE_PREFIX, *sorted(set(targets)),
        ))

    def mark_publication(
        self, ingestion_id: str, claim: PublicationClaim, publication: tuple[str, bool]
    ) -> bool:
        target, published = publication
        return bool(self._redis.eval(
            self._PUBLICATION_SCRIPT, 4,
            _KEY_PREFIX + ingestion_id, _LEASE_PREFIX + ingestion_id,
            _PUBLICATION_PREFIX + target, _PUBLICATION_GUARD_PREFIX + target,
            claim.execution_owner, _publication_token(ingestion_id, claim), target,
            "1" if published else "0", self._ttl_seconds,
        ))

    def settle_publication(
        self, ingestion_id: str, claim: PublicationClaim, target: str
    ) -> bool:
        return bool(self._redis.eval(
            self._SETTLE_PUBLICATION_SCRIPT, 4,
            _KEY_PREFIX + ingestion_id, _LEASE_PREFIX + ingestion_id,
            _PUBLICATION_GUARD_PREFIX + target, _PUBLICATION_PREFIX + target,
            claim.execution_owner, _publication_token(ingestion_id, claim), target,
            self._ttl_seconds,
        ))

    def release_publications(
        self, ingestion_id: str, claim: PublicationClaim, targets: List[str]
    ) -> None:
        targets = sorted(set(targets))
        self._redis.eval(
            self._RELEASE_PUBLICATIONS_SCRIPT, len(targets),
            *(_PUBLICATION_GUARD_PREFIX + target for target in targets),
            _publication_token(ingestion_id, claim),
            *(int(is_graph_target(target)) for target in targets),
        )

    def graph_documents(self, target: str) -> Dict[str, Dict[str, Any]]:
        stored = self._redis.hgetall(_GRAPH_DOCUMENTS_PREFIX + graph_scope(target))
        return {name: json.loads(blob) for name, blob in stored.items()}

    def save_graph_documents(
        self, ingestion_id: str, claim: PublicationClaim, graph: tuple[str, Dict[str, Any]]
    ) -> bool:
        target, documents = graph
        return bool(self._redis.eval(
            self._SAVE_GRAPH_DOCUMENTS_SCRIPT, 4,
            _KEY_PREFIX + ingestion_id, _LEASE_PREFIX + ingestion_id,
            _PUBLICATION_GUARD_PREFIX + target,
            _GRAPH_DOCUMENTS_PREFIX + graph_scope(target),
            claim.execution_owner, _publication_token(ingestion_id, claim), target,
            json.dumps(documents),
        ))

    def release_execution(self, ingestion_id: str, owner: str) -> bool:
        return bool(
            self._redis.eval(
                self._RELEASE_EXECUTION_SCRIPT,
                1,
                _LEASE_PREFIX + ingestion_id,
                owner,
            )
        )

    # DECR on a missing key would create a counter with no TTL.
    _UNDO_DELIVERY_SCRIPT = """
if redis.call('EXISTS', KEYS[1]) == 1 and tonumber(redis.call('GET', KEYS[1])) > 0 then
    return redis.call('DECR', KEYS[1])
end
return 0
"""

    def note_delivery(self, ingestion_id: str, ttl_seconds: int) -> int:
        pipe = self._redis.pipeline()
        pipe.incr(_DELIVERY_PREFIX + ingestion_id)
        pipe.expire(_DELIVERY_PREFIX + ingestion_id, max(1, int(ttl_seconds)))
        return int(pipe.execute()[0])

    def undo_delivery(self, ingestion_id: str) -> None:
        self._redis.eval(self._UNDO_DELIVERY_SCRIPT, 1, _DELIVERY_PREFIX + ingestion_id)

    def clear_delivery(self, ingestion_id: str) -> None:
        self._redis.delete(_DELIVERY_PREFIX + ingestion_id)


def default_store() -> IngestionStore:
    """Build the explicitly selected shared-state implementation."""
    if backend_state_store_mode() == "memory":
        return InMemoryIngestionStore()
    return RedisIngestionStore(redis_url())
